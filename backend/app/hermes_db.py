from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .indexer import JsonlIndex


def discover_hermes_dbs() -> list[tuple[str, Path]]:
    """Return all local Hermes state.db files as (profile_name, db_path) across Windows/macOS/Linux."""
    roots: list[Path] = []
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        roots.append(Path(local_app) / "hermes")
    roots.append(Path.home() / ".hermes")

    seen: set[Path] = set()
    found: list[tuple[str, Path]] = []
    for root in roots:
        if not root.is_dir():
            continue
        default_db = root / "state.db"
        if default_db.is_file():
            resolved = default_db.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(("default", resolved))
        profiles_dir = root / "profiles"
        if profiles_dir.is_dir():
            for child in sorted(profiles_dir.iterdir()):
                if not child.is_dir():
                    continue
                pdb = child / "state.db"
                if pdb.is_file():
                    resolved = pdb.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        found.append((child.name, resolved))
    return found


def resolve_hermes_uri(uri: str) -> tuple[str, str, Path]:
    """Parse 'hermes://<profile>/<session_id>' and locate the matching state.db."""
    rest = uri.removeprefix("hermes://")
    if "/" not in rest:
        raise ValueError(f"Invalid Hermes URI (expected hermes://<profile>/<session_id>): {uri}")
    profile, session_id = rest.split("/", 1)
    for prof_name, db_path in discover_hermes_dbs():
        if prof_name == profile:
            return profile, session_id, db_path
    raise FileNotFoundError(f"Hermes profile database not found for profile: {profile}")


def _safe_filename(profile: str, session_id: str) -> str:
    sp = "".join(ch if (ch.isalnum() or ch in {"_", "-"}) else "_" for ch in profile)
    ss = "".join(ch if (ch.isalnum() or ch in {"_", "-"}) else "_" for ch in session_id)
    return f"hermes_{sp}__{ss}.jsonl"


def discover_hermes_sessions(limit: int = 25) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for profile, db_path in discover_hermes_dbs():
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
            try:
                rows = con.execute(
                    "SELECT id, title, model, started_at, last_activity_at, message_count, hidden "
                    "FROM sessions WHERE COALESCE(hidden, 0) = 0 "
                    "ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT ?",
                    (limit,),
                ).fetchall()
                for sid, title, model, started_at, last_act, msg_count, _hidden in rows:
                    m_row = con.execute(
                        "SELECT content FROM messages WHERE session_id = ? AND role = 'user' "
                        "AND COALESCE(active, 1) = 1 AND content IS NOT NULL AND length(trim(content)) > 0 "
                        "ORDER BY COALESCE(display_order, id) DESC, id DESC LIMIT 1",
                        (sid,),
                    ).fetchone()
                    last_msg = " ".join(str(m_row[0]).split())[:140] if (m_row and m_row[0]) else ""
                    if not msg_count and not last_msg:
                        continue
                    ts = float(last_act or started_at or 0.0)
                    items.append(
                        {
                            "vendor": "hermes",
                            "title": (title or f"Hermes {sid}")[:100],
                            "last_message": last_msg,
                            "file_name": f"{sid} ({msg_count or 0} msgs)",
                            "folder": f"hermes/{profile}",
                            "path": f"hermes://{profile}/{sid}",
                            "size_bytes": max(1024, int((msg_count or 1) * 512)),
                            "modified_ts": ts,
                            "modified_str": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts > 0 else "",
                        }
                    )
            finally:
                con.close()
        except Exception:
            continue
    items.sort(key=lambda x: x["modified_ts"], reverse=True)
    return items[:limit]


def backup_hermes_db(db_path: Path) -> Path:
    """Create a WAL-safe snapshot backup of Hermes state.db using SQLite's online backup API."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Hermes database not found: {db_path}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    bak_path = db_path.with_name(f"{db_path.name}.bak.{stamp}-{uuid.uuid4().hex[:4]}")
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10.0)
    dst = sqlite3.connect(str(bak_path), timeout=10.0)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return bak_path


def undo_hermes_db(db_path: Path) -> dict[str, Any]:
    """Restore the most recent state.db.bak.* snapshot atomically via SQLite's backup API."""
    backups = sorted(db_path.parent.glob(f"{db_path.name}.bak.*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not backups:
        raise FileNotFoundError("No Hermes SQLite backups (.bak) available to undo")
    latest = backups[0]
    src = sqlite3.connect(f"file:{latest}?mode=ro", uri=True, timeout=10.0)
    dst = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    try:
        latest.unlink()
    except OSError:
        pass
    return {
        "restored_from": str(latest),
        "remaining_undos": max(0, len(backups) - 1),
    }


def materialize_hermes_session(
    profile: str,
    session_id: str,
    out_dir: Path,
    db_path: Path | None = None,
) -> Path:
    db = db_path or resolve_hermes_uri(f"hermes://{profile}/{session_id}")[2]
    if not db.is_file():
        raise FileNotFoundError(f"Hermes database not found: {db}")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10.0)
    try:
        sess_row = con.execute("SELECT model FROM sessions WHERE id = ?", (session_id,)).fetchone()
        session_model = sess_row[0] if sess_row else None
        rows = con.execute(
            "SELECT id, role, content, tool_call_id, tool_calls, tool_name, timestamp, token_count, "
            "finish_reason, reasoning, reasoning_content, display_order, message_uid "
            "FROM messages WHERE session_id = ? AND COALESCE(active, 1) = 1 "
            "ORDER BY COALESCE(display_order, id) ASC, id ASC",
            (session_id,),
        ).fetchall()
    finally:
        con.close()
    if not rows:
        raise FileNotFoundError(f"No messages found for Hermes session: {profile}/{session_id}")

    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / _safe_filename(profile, session_id)
    out_lines: list[str] = []
    for (
        mid,
        role,
        content,
        tool_call_id,
        tool_calls_raw,
        tool_name,
        ts,
        tok_cnt,
        finish_reason,
        reasoning,
        reasoning_content,
        display_order,
        msg_uid,
    ) in rows:
        parsed_tcs: list[dict[str, Any]] = []
        if isinstance(tool_calls_raw, str) and tool_calls_raw.strip():
            try:
                raw_list = json.loads(tool_calls_raw)
                if isinstance(raw_list, list):
                    for tc in raw_list:
                        if isinstance(tc, dict):
                            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                            parsed_tcs.append(
                                {
                                    "name": str(tc.get("name") or fn.get("name") or "tool"),
                                    "args": tc.get("arguments") or fn.get("arguments") or tc.get("input"),
                                }
                            )
            except Exception:
                pass

        norm_role = str(role or "event").lower()
        rec: dict[str, Any] = {
            "id": mid,
            "message_uid": msg_uid,
            "display_order": display_order,
            "role": norm_role,
            "type": "tool_result" if norm_role == "tool" else norm_role,
            "timestamp": ts,
            "content": content or "",
            "thinking": (reasoning or reasoning_content) or None,
            "tool_name": tool_name,
            "tool_call_id": tool_call_id,
            "tool_calls": parsed_tcs,
            "model": session_model if norm_role == "assistant" else None,
            "output_tokens": tok_cnt if norm_role == "assistant" else None,
            "finish_reason": finish_reason,
            "hermes_meta": {"profile": profile, "session_id": session_id},
        }
        out_lines.append(json.dumps(rec, ensure_ascii=False))

    dest.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return dest


def inject_hermes_turns(
    profile: str,
    session_id: str,
    turns: list[tuple[str, str]],
    position: str = "end",
    line_no: int | None = None,
    apply_in_place: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    if not turns:
        raise ValueError("No turns provided to inject")
    if position not in {"end", "before", "after"}:
        raise ValueError(f"Invalid position: {position}. Use 'end', 'before', or 'after'.")

    db = db_path or resolve_hermes_uri(f"hermes://{profile}/{session_id}")[2]
    if not db.is_file():
        raise FileNotFoundError(f"Hermes database not found: {db}")

    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10.0)
    try:
        sess_exists = ro.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not sess_exists:
            raise FileNotFoundError(f"Hermes session not found: {session_id}")
        order_rows = ro.execute(
            "SELECT id, COALESCE(display_order, id) FROM messages "
            "WHERE session_id = ? AND COALESCE(active, 1) = 1 "
            "ORDER BY COALESCE(display_order, id) ASC, id ASC",
            (session_id,),
        ).fetchall()
        existing_orders = [int(r[1]) for r in order_rows]
    finally:
        ro.close()

    if position in {"before", "after"}:
        if line_no is None or line_no < 1 or line_no > max(1, len(existing_orders)):
            raise ValueError(f"line_no must be between 1 and {max(1, len(existing_orders))}")

    if not existing_orders:
        insert_order = 1
    elif position == "end":
        insert_order = max(existing_orders) + 1
    elif position == "before":
        insert_order = existing_orders[line_no - 1]  # type: ignore[index]
    else:
        insert_order = existing_orders[line_no - 1] + 1  # type: ignore[index]

    now_sec = time.time()
    preview_objs: list[dict[str, Any]] = []
    rows_to_insert: list[tuple[str, str, str, float, int, int, int, str]] = []
    for idx_off, (role, text) in enumerate(turns):
        norm_role = role if role in {"user", "assistant", "system"} else "user"
        ts = now_sec + (idx_off * 0.001)
        uid = uuid.uuid4().hex
        ord_val = insert_order + idx_off
        rows_to_insert.append((session_id, norm_role, text, ts, 1, 0, ord_val, uid))
        preview_objs.append(
            {
                "session_id": session_id,
                "role": norm_role,
                "content": text,
                "timestamp": ts,
                "display_order": ord_val,
                "message_uid": uid,
            }
        )

    backup_path: str | None = None
    if apply_in_place:
        bak = backup_hermes_db(db)
        backup_path = str(bak)
        con = sqlite3.connect(str(db), timeout=10.0, isolation_level=None)
        try:
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("BEGIN IMMEDIATE")
            if position in {"before", "after"} and existing_orders:
                shift = len(rows_to_insert)
                con.execute(
                    "UPDATE messages SET display_order = COALESCE(display_order, id) + ? "
                    "WHERE session_id = ? AND COALESCE(display_order, id) >= ?",
                    (shift, session_id, insert_order),
                )
            con.executemany(
                "INSERT INTO messages (session_id, role, content, timestamp, active, compacted, display_order, message_uid) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows_to_insert,
            )
            con.execute(
                "UPDATE sessions SET message_count = COALESCE(message_count, 0) + ?, last_activity_at = ? WHERE id = ?",
                (len(rows_to_insert), now_sec + len(rows_to_insert) * 0.001, session_id),
            )
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            con.close()

    return {
        "format": "hermes_sqlite",
        "profile": profile,
        "session_id": session_id,
        "records_count": len(rows_to_insert),
        "position": position,
        "line_no": line_no,
        "applied_in_place": apply_in_place,
        "backup_path": backup_path,
        "preview_jsonl": "\n".join(json.dumps(o, ensure_ascii=False) for o in preview_objs) + "\n",
    }


def splice_into_hermes(
    source_index: JsonlIndex,
    profile: str,
    target_session_id: str,
    source_line_nos: list[int],
    position: str = "end",
    target_line_no: int | None = None,
    db_path: Path | None = None,
    include_text: bool = True,
    include_thinking: bool = True,
    include_tool_calls: bool = True,
) -> dict[str, Any]:
    if not source_line_nos:
        raise ValueError("source_line_nos must not be empty")
    turns: list[tuple[str, str]] = []
    for ln in source_line_nos:
        if ln < 1 or ln > source_index.summary.line_count:
            raise ValueError(f"Source line #{ln} out of range (1..{source_index.summary.line_count})")
        row = source_index.get_row(ln - 1)
        trace = row.get("trace") or {}
        kind = trace.get("kind", "user")
        if kind in {"tool_call", "tool_result"} and not include_tool_calls:
            continue
        if kind == "thinking" and not include_thinking:
            continue
        role = kind if kind in {"user", "assistant", "system"} else ("assistant" if kind == "thinking" else "user")
        parts: list[str] = []
        if include_text and trace.get("text") and kind not in {"tool_call", "tool_result", "thinking"}:
            parts.append(str(trace["text"]))
        if include_thinking and trace.get("thinking"):
            parts.append(f"[Thinking]\n{trace['thinking']}")
        elif include_thinking and kind == "thinking" and trace.get("text"):
            parts.append(str(trace["text"]))
        if include_tool_calls:
            if kind in {"tool_call", "tool_result"} and trace.get("text"):
                parts.append(str(trace["text"]))
            elif trace.get("tool_calls"):
                parts.append(json.dumps(trace["tool_calls"], ensure_ascii=False))
        text = "\n\n".join(p for p in parts if p).strip()
        if not text:
            continue
        turns.append((role, text))
    if not turns:
        raise ValueError("All selected turns were empty after applying content strip filters")

    res = inject_hermes_turns(
        profile=profile,
        session_id=target_session_id,
        turns=turns,
        position=position,
        line_no=target_line_no,
        apply_in_place=True,
        db_path=db_path,
    )
    return {
        "spliced_count": res["records_count"],
        "source_format": source_index.summary.detected_format,
        "target_format": "hermes_sqlite",
        "converted": True,
        "position": position,
        "target_line_no": target_line_no,
        "backup_path": res["backup_path"],
    }


def delete_hermes_lines(
    profile: str,
    session_id: str,
    line_nos: list[int],
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Delete 1-based message rows from Hermes state.db with WAL-safe .bak backup."""
    db = db_path or resolve_hermes_uri(f"hermes://{profile}/{session_id}")[2]
    if not db.is_file():
        raise FileNotFoundError(f"Hermes database not found: {db}")

    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10.0)
    try:
        rows = ro.execute(
            "SELECT id FROM messages WHERE session_id = ? AND COALESCE(active, 1) = 1 "
            "ORDER BY COALESCE(display_order, id) ASC, id ASC",
            (session_id,),
        ).fetchall()
    finally:
        ro.close()

    total = len(rows)
    valid = sorted({ln for ln in line_nos if 1 <= ln <= total})
    if not valid:
        raise ValueError(f"No valid line numbers to delete (session has {total} messages)")
    ids_to_delete = [int(rows[ln - 1][0]) for ln in valid]

    bak = backup_hermes_db(db)
    now_sec = time.time()
    con = sqlite3.connect(str(db), timeout=10.0, isolation_level=None)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("BEGIN IMMEDIATE")
        con.executemany("DELETE FROM messages WHERE id = ? AND session_id = ?", [(mid, session_id) for mid in ids_to_delete])
        con.execute(
            "UPDATE sessions SET message_count = MAX(0, COALESCE(message_count, 0) - ?), last_activity_at = ? WHERE id = ?",
            (len(ids_to_delete), now_sec, session_id),
        )
        con.execute("COMMIT")
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        con.close()

    return {
        "format": "hermes_sqlite",
        "profile": profile,
        "session_id": session_id,
        "deleted_count": len(ids_to_delete),
        "deleted_lines": valid,
        "backup_path": str(bak),
        "new_line_count": max(0, total - len(ids_to_delete)),
    }
