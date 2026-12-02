from __future__ import annotations

import json
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .indexer import JsonlIndex


def default_opencode_db_path() -> Path:
    import os

    candidates: list[Path] = []
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        candidates.append(Path(xdg) / "opencode" / "opencode.db")
    candidates.append(Path.home() / ".local" / "share" / "opencode" / "opencode.db")
    candidates.append(Path.home() / "Library" / "Application Support" / "opencode" / "opencode.db")
    for cand in candidates:
        if cand.is_file():
            return cand
    return candidates[0]


def _safe_session_filename(session_id: str) -> str:
    safe = "".join(ch if (ch.isalnum() or ch in {"_", "-"}) else "_" for ch in session_id)
    return f"opencode_{safe}.jsonl"


def backup_opencode_db(db_path: Path) -> Path:
    """Create a WAL-safe, consistent snapshot backup of opencode.db using SQLite's online backup API."""
    if not db_path.is_file():
        raise FileNotFoundError(f"OpenCode database not found: {db_path}")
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


def undo_opencode_db(db_path: Path) -> dict[str, Any]:
    """Restore the most recent opencode.db.bak.* snapshot atomically via SQLite's backup API."""
    backups = sorted(db_path.parent.glob(f"{db_path.name}.bak.*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not backups:
        raise FileNotFoundError("No OpenCode SQLite backups (.bak) available to undo")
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


def materialize_opencode_session(
    session_id: str,
    out_dir: Path,
    db_path: Path | None = None,
) -> Path:
    db = db_path or default_opencode_db_path()
    if not db.is_file():
        raise FileNotFoundError(f"OpenCode database not found: {db}")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10.0)
    try:
        rows = con.execute(
            "SELECT id, type, seq, time_created, data FROM session_message "
            "WHERE session_id = ? ORDER BY seq ASC, time_created ASC",
            (session_id,),
        ).fetchall()
    finally:
        con.close()
    if not rows:
        raise FileNotFoundError(f"No messages found for OpenCode session: {session_id}")

    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / _safe_session_filename(session_id)
    out_lines: list[str] = []
    for msg_id, mtype, seq, ts_created, raw_data in rows:
        try:
            data_obj = json.loads(raw_data) if isinstance(raw_data, str) else {}
        except Exception:
            data_obj = {"raw": raw_data}
        if not isinstance(data_obj, dict):
            data_obj = {"value": data_obj}

        text_parts: list[str] = []
        think_parts: list[str] = []
        tool_calls_list: list[dict[str, Any]] = []

        if isinstance(data_obj.get("text"), str):
            text_parts.append(data_obj["text"])
        elif isinstance(data_obj.get("content"), str):
            text_parts.append(data_obj["content"])
        elif isinstance(data_obj.get("content"), list):
            for pt in data_obj["content"]:
                if not isinstance(pt, dict):
                    continue
                ptype = str(pt.get("type") or "").lower()
                if ptype in {"reasoning", "thinking", "think"}:
                    t = pt.get("text") or pt.get("reasoning") or pt.get("think")
                    if isinstance(t, str) and t.strip():
                        think_parts.append(t.strip())
                elif "tool" in ptype and "result" not in ptype:
                    tool_calls_list.append(
                        {
                            "name": str(pt.get("toolName") or pt.get("name") or "tool"),
                            "args": pt.get("input") or pt.get("args"),
                        }
                    )
                elif isinstance(pt.get("text"), str) and pt["text"]:
                    text_parts.append(pt["text"])
        elif isinstance(data_obj.get("parts"), list):
            for pt in data_obj["parts"]:
                if isinstance(pt, dict) and isinstance(pt.get("text"), str):
                    text_parts.append(pt["text"])

        if (
            not text_parts
            and isinstance(data_obj.get("metadata"), dict)
            and isinstance(data_obj["metadata"].get("displayText"), str)
        ):
            text_parts.append(data_obj["metadata"]["displayText"])

        model_id = None
        if isinstance(data_obj.get("model"), dict):
            model_id = data_obj["model"].get("id")
        elif isinstance(data_obj.get("model"), str):
            model_id = data_obj["model"]

        toks = data_obj.get("tokens") if isinstance(data_obj.get("tokens"), dict) else {}
        cache_obj = toks.get("cache") if isinstance(toks.get("cache"), dict) else {}
        t_obj = data_obj.get("time") if isinstance(data_obj.get("time"), dict) else {}
        dur_ms = (
            (t_obj["completed"] - t_obj["created"])
            if isinstance(t_obj.get("completed"), (int, float)) and isinstance(t_obj.get("created"), (int, float))
            else None
        )

        rec: dict[str, Any] = {
            "id": msg_id,
            "seq": seq,
            "type": mtype,
            "role": mtype if mtype in {"user", "assistant", "system"} else "event",
            "timestamp": ts_created,
            "content": "\n\n".join(text_parts),
            "thinking": "\n\n".join(think_parts) if think_parts else None,
            "tool_calls": tool_calls_list,
            "model": model_id,
            "input_tokens": toks.get("input"),
            "output_tokens": toks.get("output"),
            "cache_read_tokens": cache_obj.get("read"),
            "duration_ms": dur_ms,
            "opencode_data": data_obj,
        }
        out_lines.append(json.dumps(rec, ensure_ascii=False))

    dest.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return dest


def _build_opencode_message_data(
    role: str,
    text: str,
    now_ms: int,
    model_obj: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    norm = role if role in {"user", "assistant", "system"} else "user"
    if norm == "user":
        return (
            "user",
            {
                "metadata": {
                    "displayText": text,
                    "comments": [],
                    "attachments": [],
                    "agent": "build",
                },
                "time": {"created": now_ms},
                "text": text,
                "files": [],
                "agents": [],
            },
        )
    if norm == "assistant":
        model_payload = model_obj or {
            "id": "tracelens-injected",
            "providerID": "tracelens",
            "variant": "default",
        }
        return (
            "assistant",
            {
                "time": {"created": now_ms, "completed": now_ms},
                "agent": "build",
                "model": model_payload,
                "content": [{"type": "text", "text": text}],
                "finish": "stop",
            },
        )
    return (
        "system",
        {
            "metadata": {
                "notice": "instructions",
                "instructionSources": ["tracelens/continuity"],
            },
            "time": {"created": now_ms},
            "text": text,
            "description": "Injected by TraceLens",
        },
    )


def _detect_session_model(con: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT data FROM session_message WHERE session_id = ? AND type = 'assistant' ORDER BY seq DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    if row and isinstance(row[0], str):
        try:
            obj = json.loads(row[0])
            if isinstance(obj, dict) and isinstance(obj.get("model"), dict):
                return obj["model"]
        except Exception:
            pass
    return None


def inject_opencode_turns(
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

    db = db_path or default_opencode_db_path()
    if not db.is_file():
        raise FileNotFoundError(f"OpenCode database not found: {db}")

    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10.0)
    try:
        sess_exists = ro.execute("SELECT 1 FROM session_v2 WHERE id = ?", (session_id,)).fetchone()
        if not sess_exists:
            raise FileNotFoundError(f"OpenCode session not found in session_v2: {session_id}")
        seq_rows = ro.execute(
            "SELECT seq FROM session_message WHERE session_id = ? ORDER BY seq ASC, time_created ASC",
            (session_id,),
        ).fetchall()
        existing_seqs = [int(r[0]) for r in seq_rows]
        model_obj = _detect_session_model(ro, session_id)
    finally:
        ro.close()

    if position in {"before", "after"}:
        if line_no is None or line_no < 1 or line_no > max(1, len(existing_seqs)):
            raise ValueError(f"line_no must be between 1 and {max(1, len(existing_seqs))}")

    if not existing_seqs:
        insert_seq = 1
    elif position == "end":
        insert_seq = max(existing_seqs) + 1
    elif position == "before":
        insert_seq = existing_seqs[line_no - 1]  # type: ignore[index]
    else:
        insert_seq = existing_seqs[line_no - 1] + 1  # type: ignore[index]

    now_ms = int(time.time() * 1000)
    rows_to_insert: list[tuple[str, str, str, int, int, int, str]] = []
    preview_objs: list[dict[str, Any]] = []
    for offset_idx, (role, text) in enumerate(turns):
        ts = now_ms + offset_idx
        msg_id = f"msg_{ts:x}{uuid.uuid4().hex[:14]}"
        mtype, data_obj = _build_opencode_message_data(role, text, ts, model_obj=model_obj)
        seq_val = insert_seq + offset_idx
        data_json = json.dumps(data_obj, ensure_ascii=False)
        rows_to_insert.append((msg_id, session_id, mtype, seq_val, ts, ts, data_json))
        preview_objs.append(
            {
                "id": msg_id,
                "session_id": session_id,
                "type": mtype,
                "seq": seq_val,
                "time_created": ts,
                "data": data_obj,
            }
        )

    backup_path: str | None = None
    if apply_in_place:
        bak = backup_opencode_db(db)
        backup_path = str(bak)
        con = sqlite3.connect(str(db), timeout=10.0, isolation_level=None)
        try:
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("BEGIN IMMEDIATE")
            if position in {"before", "after"} and existing_seqs:
                shift = len(rows_to_insert)
                # Two-phase negative shift avoids UNIQUE(session_id, seq) collisions
                con.execute(
                    "UPDATE session_message SET seq = -(seq + ?) WHERE session_id = ? AND seq >= ?",
                    (shift, session_id, insert_seq),
                )
                con.execute(
                    "UPDATE session_message SET seq = -seq WHERE session_id = ? AND seq < 0",
                    (session_id,),
                )
            con.executemany(
                "INSERT INTO session_message (id, session_id, type, seq, time_created, time_updated, data) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows_to_insert,
            )
            con.execute(
                "UPDATE session_v2 SET time_updated = ? WHERE id = ?",
                (now_ms + len(rows_to_insert), session_id),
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
        "format": "opencode_sqlite",
        "session_id": session_id,
        "records_count": len(rows_to_insert),
        "position": position,
        "line_no": line_no,
        "applied_in_place": apply_in_place,
        "backup_path": backup_path,
        "preview_jsonl": "\n".join(json.dumps(o, ensure_ascii=False) for o in preview_objs) + "\n",
    }


def splice_into_opencode(
    source_index: JsonlIndex,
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

    res = inject_opencode_turns(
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
        "target_format": "opencode_sqlite",
        "converted": True,
        "position": position,
        "target_line_no": target_line_no,
        "backup_path": res["backup_path"],
    }


def delete_opencode_lines(
    session_id: str,
    line_nos: list[int],
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Delete 1-based message rows from OpenCode's session_message table with WAL-safe .bak backup."""
    db = db_path or default_opencode_db_path()
    if not db.is_file():
        raise FileNotFoundError(f"OpenCode database not found: {db}")

    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10.0)
    try:
        rows = ro.execute(
            "SELECT id FROM session_message WHERE session_id = ? ORDER BY seq ASC, time_created ASC",
            (session_id,),
        ).fetchall()
    finally:
        ro.close()

    total = len(rows)
    valid = sorted({ln for ln in line_nos if 1 <= ln <= total})
    if not valid:
        raise ValueError(f"No valid line numbers to delete (session has {total} messages)")
    ids_to_delete = [rows[ln - 1][0] for ln in valid]

    bak = backup_opencode_db(db)
    now_ms = int(time.time() * 1000)
    con = sqlite3.connect(str(db), timeout=10.0, isolation_level=None)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("BEGIN IMMEDIATE")
        con.executemany("DELETE FROM session_message WHERE id = ? AND session_id = ?", [(mid, session_id) for mid in ids_to_delete])
        con.execute("UPDATE session_v2 SET time_updated = ? WHERE id = ?", (now_ms, session_id))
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
        "format": "opencode_sqlite",
        "session_id": session_id,
        "deleted_count": len(ids_to_delete),
        "deleted_lines": valid,
        "backup_path": str(bak),
        "new_line_count": max(0, total - len(ids_to_delete)),
    }
