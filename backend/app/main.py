from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .agent_qol import export_handoff_packet, search_all_sessions
from .diff_engine import diff_jsonl
from .filter_engine import FilterQuery, run_filter
from .hermes_db import (
    discover_hermes_sessions,
    materialize_hermes_session,
    resolve_hermes_uri,
)
from .indexer import JsonlIndex
from .opencode_db import (
    default_opencode_db_path,
    materialize_opencode_session,
)
from .redactor import export_rows

try:
    from . import pro_ops as _pro

    PRO_ENABLED = True
except ImportError:
    _pro = None  # type: ignore[assignment]
    PRO_ENABLED = False


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _restore_manifest()
    yield


app = FastAPI(title="TraceLens", version="0.9.0", lifespan=_lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_SESSIONS: dict[str, JsonlIndex] = {}
_OPENCODE_SESSIONS: dict[str, str] = {}
_OPENCODE_LAST_UPDATED: dict[str, int] = {}
_HERMES_SESSIONS: dict[str, tuple[str, str]] = {}
_HERMES_LAST_UPDATED: dict[str, float] = {}
_ARTIFACT_PATHS: dict[str, Path] = {}
_UPLOAD_DIR = Path(tempfile.gettempdir()) / "tracelens_uploads"
_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
_MANIFEST_PATH = _UPLOAD_DIR / "sessions.json"
_ARTIFACT_FOLDERS_PATH = _UPLOAD_DIR / "artifact_folders.json"


def _load_artifact_folders() -> list[str]:
    if not _ARTIFACT_FOLDERS_PATH.is_file():
        return []
    try:
        raw = json.loads(_ARTIFACT_FOLDERS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [str(p) for p in raw if isinstance(p, str) and Path(p).is_dir()]
    except Exception:
        pass
    return []


def _save_artifact_folders(folders: list[str]) -> None:
    try:
        _ARTIFACT_FOLDERS_PATH.write_text(json.dumps(folders, indent=2), encoding="utf-8")
    except OSError:
        pass


def _save_manifest() -> None:
    payload = {fid: str(idx.path) for fid, idx in _SESSIONS.items()}
    try:
        _MANIFEST_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        pass


def _restore_manifest() -> None:
    if not _MANIFEST_PATH.is_file():
        return
    try:
        raw = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(raw, dict):
        return
    changed = False
    for fid, path_str in raw.items():
        if not isinstance(fid, str) or not isinstance(path_str, str):
            changed = True
            continue
        p = Path(path_str)
        if not p.is_file():
            changed = True
            continue
        try:
            _SESSIONS[fid] = JsonlIndex(p)
        except Exception:
            changed = True
    if changed:
        _save_manifest()


class OpenPathRequest(BaseModel):
    path: str


class DiffRequest(BaseModel):
    left_file_id: str
    right_file_id: str
    key_field: str | None = None
    only_changed: bool = False
    offset: int = 0
    limit: int = 200


class ExportRequest(BaseModel):
    format: str = "jsonl"
    redact: bool = True
    search: str = ""
    regex: bool = False
    case_sensitive: bool = False
    field_expr: str = ""
    malformed_only: bool = False
    errors_only: bool = False
    kind: str = ""
    max_rows: int = 5000


class RepairRequest(BaseModel):
    strip_media: bool = True
    drop_malformed: bool = True
    prune_tool_outputs_kb: int = 0
    apply_in_place: bool = False


class InjectRequest(BaseModel):
    role: str = "user"
    text: str
    target_format: str | None = None
    position: str = "end"
    line_no: int | None = None
    apply_in_place: bool = False


class SpliceRequest(BaseModel):
    source_file_id: str
    target_file_id: str
    source_line_nos: list[int]
    position: str = "end"
    target_line_no: int | None = None
    convert_schema: bool = False
    include_text: bool = True
    include_thinking: bool = True
    include_tool_calls: bool = True


class DeleteLinesRequest(BaseModel):
    line_nos: list[int]


def _get_index(file_id: str) -> JsonlIndex:
    idx = _SESSIONS.get(file_id)
    if idx is None:
        raise HTTPException(status_code=404, detail=f"File session not found: {file_id}")
    return idx


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": "1.0.0",
        "edition": "pro" if PRO_ENABLED else "free",
        "pro": PRO_ENABLED,
    }


@app.get("/api/files")
def list_files() -> list[dict[str, Any]]:
    return [{"file_id": fid, **asdict(idx.summary)} for fid, idx in _SESSIONS.items()]


def _materialize_opencode_session(session_id: str) -> Path:
    return materialize_opencode_session(session_id, _UPLOAD_DIR)


def _materialize_hermes_session(profile: str, session_id: str) -> Path:
    return materialize_hermes_session(profile, session_id, _UPLOAD_DIR)


def _get_opencode_session_id(file_id: str, idx: JsonlIndex) -> str | None:
    sid = _OPENCODE_SESSIONS.get(file_id)
    if sid:
        return sid
    try:
        if idx.path.parent.resolve() == _UPLOAD_DIR.resolve() and idx.path.name.startswith("opencode_") and idx.path.name.endswith(".jsonl"):
            return idx.path.name[len("opencode_") : -len(".jsonl")]
    except OSError:
        pass
    return None


def _get_hermes_session(file_id: str, idx: JsonlIndex) -> tuple[str, str] | None:
    pair = _HERMES_SESSIONS.get(file_id)
    if pair:
        return pair
    try:
        if idx.path.parent.resolve() == _UPLOAD_DIR.resolve() and idx.path.name.startswith("hermes_") and idx.path.name.endswith(".jsonl"):
            stem = idx.path.name[len("hermes_") : -len(".jsonl")]
            if "__" in stem:
                prof, sid = stem.split("__", 1)
                return prof, sid
    except OSError:
        pass
    return None


@app.post("/api/files/open")
def open_local_file(req: OpenPathRequest) -> dict[str, Any]:
    opencode_sid: str | None = None
    hermes_pair: tuple[str, str] | None = None
    try:
        target_path: str | Path = req.path
        if req.path.startswith("opencode://"):
            opencode_sid = req.path.removeprefix("opencode://")
            target_path = _materialize_opencode_session(opencode_sid)
        elif req.path.startswith("hermes://"):
            prof, hsid, _db = resolve_hermes_uri(req.path)
            hermes_pair = (prof, hsid)
            target_path = _materialize_hermes_session(prof, hsid)
        idx = JsonlIndex(target_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    file_id = uuid.uuid4().hex[:12]
    _SESSIONS[file_id] = idx
    if opencode_sid:
        _OPENCODE_SESSIONS[file_id] = opencode_sid
    if hermes_pair:
        _HERMES_SESSIONS[file_id] = hermes_pair
    _save_manifest()
    return {"file_id": file_id, **asdict(idx.summary)}


@app.post("/api/files/upload")
async def upload_file(file: UploadFile = File(...)) -> dict[str, Any]:
    safe_name = Path(file.filename or "upload.jsonl").name
    file_id = uuid.uuid4().hex[:12]
    dest = _UPLOAD_DIR / f"{file_id}_{safe_name}"
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    idx = JsonlIndex(dest)
    _SESSIONS[file_id] = idx
    _save_manifest()
    return {"file_id": file_id, **asdict(idx.summary)}


@app.delete("/api/files/{file_id}")
def close_file(file_id: str) -> dict[str, Any]:
    idx = _SESSIONS.pop(file_id, None)
    _OPENCODE_SESSIONS.pop(file_id, None)
    _OPENCODE_LAST_UPDATED.pop(file_id, None)
    _HERMES_SESSIONS.pop(file_id, None)
    _HERMES_LAST_UPDATED.pop(file_id, None)
    if idx is None:
        raise HTTPException(status_code=404, detail=f"File session not found: {file_id}")
    # Clean up temp copy only if it lives inside our upload temp directory
    try:
        if idx.path.parent.resolve() == _UPLOAD_DIR.resolve() and idx.path.is_file():
            idx.path.unlink()
    except OSError:
        pass
    _save_manifest()
    return {"closed": file_id, "remaining": len(_SESSIONS)}


@app.get("/api/files/{file_id}/meta")
def file_meta(file_id: str) -> dict[str, Any]:
    idx = _get_index(file_id)
    return {"file_id": file_id, **asdict(idx.summary)}


@app.post("/api/files/{file_id}/refresh")
def refresh_file(file_id: str) -> dict[str, Any]:
    idx = _get_index(file_id)
    opencode_sid = _get_opencode_session_id(file_id, idx)
    if opencode_sid:
        db = default_opencode_db_path()
        if db.is_file():
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5.0)
            try:
                row = con.execute(
                    "SELECT count(*), COALESCE(MAX(time_updated), 0) FROM session_message WHERE session_id = ?",
                    (opencode_sid,),
                ).fetchone()
            finally:
                con.close()
            db_count = int(row[0]) if row else 0
            db_updated = int(row[1]) if row else 0
            prev_lines = idx.summary.line_count
            prev_updated = _OPENCODE_LAST_UPDATED.get(file_id, -1)
            if db_count > 0 and (db_count != prev_lines or db_updated != prev_updated):
                _materialize_opencode_session(opencode_sid)
                idx.rebuild()
                _OPENCODE_LAST_UPDATED[file_id] = db_updated
                added = max(1, idx.summary.line_count - prev_lines)
                return {"file_id": file_id, "added_lines": added, **asdict(idx.summary)}
        return {"file_id": file_id, "added_lines": 0, **asdict(idx.summary)}
    hermes_pair = _get_hermes_session(file_id, idx)
    if hermes_pair:
        prof, hsid = hermes_pair
        try:
            _, _, hdb = resolve_hermes_uri(f"hermes://{prof}/{hsid}")
        except Exception:
            return {"file_id": file_id, "added_lines": 0, **asdict(idx.summary)}
        con = sqlite3.connect(f"file:{hdb}?mode=ro", uri=True, timeout=5.0)
        try:
            row = con.execute(
                "SELECT count(*), COALESCE(MAX(timestamp), 0) FROM messages WHERE session_id = ? AND COALESCE(active, 1) = 1",
                (hsid,),
            ).fetchone()
        finally:
            con.close()
        db_count = int(row[0]) if row else 0
        db_ts = float(row[1]) if row else 0.0
        prev_lines = idx.summary.line_count
        prev_ts = _HERMES_LAST_UPDATED.get(file_id, -1.0)
        if db_count > 0 and (db_count != prev_lines or db_ts != prev_ts):
            _materialize_hermes_session(prof, hsid)
            idx.rebuild()
            _HERMES_LAST_UPDATED[file_id] = db_ts
            added = max(1, idx.summary.line_count - prev_lines)
            return {"file_id": file_id, "added_lines": added, **asdict(idx.summary)}
        return {"file_id": file_id, "added_lines": 0, **asdict(idx.summary)}
    added = idx.refresh()
    return {"file_id": file_id, "added_lines": added, **asdict(idx.summary)}


@app.get("/api/files/{file_id}/stats")
def file_stats(file_id: str, tail_usage: int = Query(0, ge=0, le=200)) -> dict[str, Any]:
    idx = _get_index(file_id)
    out = {"file_id": file_id, **idx.compute_stats()}
    if tail_usage > 0:
        out["turn_usage"] = idx.compute_turn_usage(tail=tail_usage)
    return out


@app.get("/api/files/{file_id}/rows")
def get_rows(
    file_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    search: str = Query(""),
    regex: bool = Query(False),
    case_sensitive: bool = Query(False),
    field_expr: str = Query(""),
    malformed_only: bool = Query(False),
    errors_only: bool = Query(False),
    kind: str = Query(""),
    kinds: str = Query(""),
) -> dict[str, Any]:
    idx = _get_index(file_id)
    q = FilterQuery(
        search=search,
        regex=regex,
        case_sensitive=case_sensitive,
        field_expr=field_expr,
        malformed_only=malformed_only,
        errors_only=errors_only,
        kind=kind,
        kinds=kinds,
    )
    try:
        matched_indices, filter_ms = run_filter(idx, q)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    page_indices = matched_indices[offset : offset + limit]
    rows = idx.get_rows_by_indices(page_indices)
    return {
        "file_id": file_id,
        "total_lines": idx.summary.line_count,
        "matched_lines": len(matched_indices),
        "offset": offset,
        "limit": limit,
        "filter_ms": filter_ms,
        "rows": rows,
    }


@app.get("/api/files/{file_id}/row/{line_no}")
def get_single_row(file_id: str, line_no: int) -> dict[str, Any]:
    idx = _get_index(file_id)
    try:
        return idx.get_row(line_no - 1, include_raw=True)
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/diff")
def diff_files(req: DiffRequest) -> dict[str, Any]:
    left = _get_index(req.left_file_id)
    right = _get_index(req.right_file_id)
    return diff_jsonl(
        left,
        right,
        key_field=req.key_field,
        only_changed=req.only_changed,
        limit=req.limit,
        offset=req.offset,
    )


@app.post("/api/files/{file_id}/export")
def export_file(file_id: str, req: ExportRequest) -> PlainTextResponse:
    idx = _get_index(file_id)
    q = FilterQuery(
        search=req.search,
        regex=req.regex,
        case_sensitive=req.case_sensitive,
        field_expr=req.field_expr,
        malformed_only=req.malformed_only,
        errors_only=req.errors_only,
        kind=req.kind,
    )
    try:
        matched_indices, _ = run_filter(idx, q)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    rows = idx.get_rows_by_indices(matched_indices[: req.max_rows], include_raw=True)
    try:
        content, media_type, redaction_stats = export_rows(
            rows,
            export_format=req.format,
            redact=req.redact,
            source_name=idx.summary.file_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    headers = {
        "X-TraceLens-Exported-Rows": str(len(rows)),
        "X-TraceLens-Redactions": str(sum(redaction_stats.values())),
    }
    return PlainTextResponse(content=content, media_type=media_type, headers=headers)


def _require_pro():
    if not PRO_ENABLED or _pro is None:
        raise HTTPException(status_code=404, detail="Write/repair workbench is part of TraceLens Pro")
    return _pro


@app.post("/api/files/{file_id}/repair")
def repair_file(file_id: str, req: RepairRequest) -> dict[str, Any]:
    pro = _require_pro()
    idx = _get_index(file_id)
    res = pro.repair_jsonl(
        idx,
        strip_media=req.strip_media,
        drop_malformed=req.drop_malformed,
        prune_tool_outputs_kb=req.prune_tool_outputs_kb,
        apply_in_place=req.apply_in_place,
    )
    return {
        "file_id": file_id,
        "file_name": res["file_name"],
        "bytes_before": res["bytes_before"],
        "bytes_after": res["bytes_after"],
        "bytes_saved": res["bytes_saved"],
        "applied_in_place": res["applied_in_place"],
        "backup_path": res["backup_path"],
        "elapsed_ms": res["elapsed_ms"],
        "stats": res["stats"],
    }


@app.post("/api/files/{file_id}/repair/download")
def repair_download(file_id: str, req: RepairRequest) -> PlainTextResponse:
    pro = _require_pro()
    idx = _get_index(file_id)
    res = pro.repair_jsonl(
        idx,
        strip_media=req.strip_media,
        drop_malformed=req.drop_malformed,
        prune_tool_outputs_kb=req.prune_tool_outputs_kb,
        apply_in_place=False,
    )
    return PlainTextResponse(
        content=res["repaired_content"] or "",
        media_type="application/x-ndjson",
        headers={"X-TraceLens-Media-Stripped": str(res["stats"]["media_blocks_stripped"])},
    )


@app.post("/api/files/{file_id}/inject")
def inject_file(file_id: str, req: InjectRequest) -> dict[str, Any]:
    pro = _require_pro()
    idx = _get_index(file_id)
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Continuity text cannot be empty")
    opencode_sid = _get_opencode_session_id(file_id, idx)
    hermes_pair = _get_hermes_session(file_id, idx)
    try:
        if opencode_sid:
            res = pro.inject_opencode_turns(
                session_id=opencode_sid,
                turns=[(req.role, req.text)],
                position=req.position,
                line_no=req.line_no,
                apply_in_place=req.apply_in_place,
            )
            if req.apply_in_place:
                _materialize_opencode_session(opencode_sid)
                idx.rebuild()
            return res
        if hermes_pair:
            prof, hsid = hermes_pair
            res = pro.inject_hermes_turns(
                profile=prof,
                session_id=hsid,
                turns=[(req.role, req.text)],
                position=req.position,
                line_no=req.line_no,
                apply_in_place=req.apply_in_place,
            )
            if req.apply_in_place:
                _materialize_hermes_session(prof, hsid)
                idx.rebuild()
            return res
        return pro.inject_continuity(
            idx,
            role=req.role,
            text=req.text,
            target_format=req.target_format,
            position=req.position,
            line_no=req.line_no,
            apply_in_place=req.apply_in_place,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _extract_session_title(vendor: str, p: Path) -> str:
    # 1. Kimi Code stores human chat titles in session state.json
    if vendor == "kimi_code":
        for cand in (p.parent / "state.json", p.parents[1] / "state.json", p.parents[2] / "state.json"):
            if cand.is_file():
                try:
                    st = json.loads(cand.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(st, dict):
                        for k in ("title", "name", "sessionTitle", "summary"):
                            val = st.get(k)
                            if isinstance(val, str) and val.strip():
                                return " ".join(val.split())[:100]
                except Exception:
                    pass

    # 2. Claude Code appends custom-title / summary near the tail of the file
    if vendor == "claude_code":
        try:
            size = p.stat().st_size
            with p.open("rb") as fh:
                fh.seek(max(0, size - 32768))
                tail = fh.read().decode("utf-8", errors="replace").splitlines()
            for ln in reversed(tail):
                if '"custom-title"' in ln or '"customTitle"' in ln or '"summary"' in ln:
                    try:
                        obj = json.loads(ln)
                        if isinstance(obj, dict):
                            for k in ("customTitle", "title", "summary"):
                                val = obj.get(k)
                                if isinstance(val, str) and val.strip():
                                    return " ".join(val.split())[:100]
                    except Exception:
                        continue
        except OSError:
            pass

    # 3. Fallback for all vendors: scan first 48 KB for the first user message text
    try:
        with p.open("rb") as fh:
            head_lines = fh.read(49152).decode("utf-8", errors="replace").splitlines()
        for ln in head_lines[:60]:
            ln = ln.strip()
            if not ln.startswith("{"):
                continue
            try:
                obj = json.loads(ln)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            from .indexer import normalize_trace_row

            tr = normalize_trace_row(obj, 1, vendor, False)
            if tr["kind"] == "user" and tr.get("text"):
                txt = tr["text"].strip()
                # Skip pure XML instruction/reminder wrappers when looking for a human title
                if txt.startswith("<project_instructions>") or txt.startswith("<system-reminder>") or txt.startswith("# "):
                    continue
                first_line = " ".join(txt.splitlines()[0].split())
                if first_line:
                    return first_line[:100]
    except OSError:
        pass

    return p.stem


def _extract_last_user_preview(vendor: str, p: Path) -> str:
    try:
        size = p.stat().st_size
        with p.open("rb") as fh:
            fh.seek(max(0, size - 49152))
            tail_lines = fh.read().decode("utf-8", errors="replace").splitlines()
        from .indexer import normalize_trace_row

        for ln in reversed(tail_lines):
            ln = ln.strip()
            if not ln.startswith("{"):
                continue
            try:
                obj = json.loads(ln)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            tr = normalize_trace_row(obj, 1, vendor, False)
            if tr["kind"] == "user" and tr.get("text"):
                txt = tr["text"].strip()
                if txt.startswith("<project_instructions>") or txt.startswith("<system-reminder>") or txt.startswith("# "):
                    continue
                first_line = " ".join(txt.splitlines()[0].split())
                if first_line:
                    return first_line[:110]
    except OSError:
        pass
    return ""


@app.get("/api/discover")
def discover_local_sessions(
    limit: int = Query(40, ge=1, le=200),
    vendor: str = Query(""),
) -> list[dict[str, Any]]:
    from datetime import datetime

    home = Path.home()
    roots = [
        ("claude_code", home / ".claude" / "projects"),
        ("codex", home / ".codex" / "sessions"),
        ("kimi_code", home / ".kimi-code" / "sessions"),
        ("antigravity", home / ".gemini" / "antigravity" / "brain"),
        ("pi", home / ".pi" / "agent" / "sessions"),
        ("opencode", home / ".local" / "share" / "opencode"),
        ("hermes", home / ".hermes"),
    ]
    if vendor:
        roots = [(v, r) for v, r in roots if v == vendor]

    per_vendor_cap = limit if vendor else max(10, limit // max(1, len(roots)))
    selected: list[tuple[float, str, Path, str, int]] = []

    for vname, root in roots:
        if not root.is_dir():
            continue
        v_items: list[tuple[float, str, Path, str, int]] = []
        try:
            for p in root.rglob("*.jsonl"):
                if not p.is_file():
                    continue
                if (
                    p.name.endswith(".bak")
                    or ".bak." in p.name
                    or p.name == "transcript_full.jsonl"
                    or "chunks" in p.parts
                ):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size == 0:
                    continue
                rel_parent = str(p.parent.relative_to(root)) if p.parent != root else ""
                v_items.append((st.st_mtime, vname, p, rel_parent[:80], st.st_size))
        except OSError:
            continue
        v_items.sort(key=lambda item: item[0], reverse=True)
        selected.extend(v_items[:per_vendor_cap])

    # OpenCode SQLite sessions (~/.local/share/opencode/opencode.db)
    opencode_results: list[tuple[float, dict[str, Any]]] = []
    if not vendor or vendor == "opencode":
        oc_db = home / ".local" / "share" / "opencode" / "opencode.db"
        if oc_db.is_file():
            try:
                con = sqlite3.connect(f"file:{oc_db}?mode=ro", uri=True)
                try:
                    oc_rows = con.execute(
                        "SELECT id, title, directory, time_updated, tokens_input, tokens_output FROM session_v2 ORDER BY time_updated DESC LIMIT ?",
                        (per_vendor_cap,),
                    ).fetchall()
                finally:
                    con.close()
                for sid, title, directory, t_upd, t_in, t_out in oc_rows:
                    mtime_sec = (t_upd / 1000.0) if (isinstance(t_upd, (int, float)) and t_upd > 1e12) else float(t_upd or 0)
                    opencode_results.append(
                        (
                            mtime_sec,
                            {
                                "vendor": "opencode",
                                "title": (title or sid[:16]).strip()[:100],
                                "last_message": f"{(t_in or 0):,} in / {(t_out or 0):,} out tokens" if (t_in or t_out) else "",
                                "file_name": f"{sid[:12]}.jsonl",
                                "folder": str(directory or "")[:80],
                                "path": f"opencode://{sid}",
                                "size_bytes": 0,
                                "modified_ts": int(mtime_sec),
                                "modified_str": datetime.fromtimestamp(mtime_sec).strftime("%Y-%m-%d %H:%M") if mtime_sec > 0 else "",
                            },
                        )
                    )
            except Exception:
                pass

    # Hermes SQLite sessions (%LOCALAPPDATA%\hermes\state.db, ~/.hermes/state.db, and profiles/*/state.db)
    hermes_results: list[tuple[float, dict[str, Any]]] = []
    if not vendor or vendor == "hermes":
        for h_item in discover_hermes_sessions(limit=per_vendor_cap):
            hermes_results.append((float(h_item.get("modified_ts") or 0.0), h_item))

    selected.sort(key=lambda item: item[0], reverse=True)
    combined: list[tuple[float, dict[str, Any]]] = list(opencode_results) + list(hermes_results)
    for mtime, vname, p, rel_parent, size_bytes in selected[:limit]:
        title = _extract_session_title(vname, p)
        last_msg = _extract_last_user_preview(vname, p)
        if last_msg == title:
            last_msg = ""
        combined.append(
            (
                mtime,
                {
                    "vendor": vname,
                    "title": title,
                    "last_message": last_msg,
                    "file_name": p.name,
                    "folder": rel_parent,
                    "path": str(p),
                    "size_bytes": size_bytes,
                    "modified_ts": int(mtime),
                    "modified_str": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M"),
                },
            )
        )
    combined.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in combined[:limit]]


_ARTIFACT_TEXT_EXTS = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".py", ".ts", ".js", ".html"}
_ARTIFACT_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
_SKIP_DIR_NAMES = {"node_modules", ".git", ".venv", "__pycache__", ".thumbnails", ".pytest_cache", "dist", "build"}


class FolderRequest(BaseModel):
    path: str


@app.get("/api/artifacts/folders")
def get_artifact_folders() -> list[str]:
    return _load_artifact_folders()


@app.post("/api/artifacts/folders")
def add_artifact_folder(req: FolderRequest) -> list[str]:
    p = Path(req.path.strip().strip('"')).resolve()
    if not p.is_dir():
        raise HTTPException(status_code=404, detail=f"Folder not found: {p}")
    folders = _load_artifact_folders()
    s = str(p)
    if s not in folders:
        folders.append(s)
        _save_artifact_folders(folders)
    return folders


@app.delete("/api/artifacts/folders")
def remove_artifact_folder(req: FolderRequest) -> list[str]:
    target = str(Path(req.path.strip().strip('"')).resolve())
    folders = [f for f in _load_artifact_folders() if str(Path(f).resolve()) != target]
    _save_artifact_folders(folders)
    return folders


@app.get("/api/artifacts")
def list_artifacts(
    limit: int = Query(80, ge=1, le=200),
    vendor: str = Query(""),
    query: str = Query(""),
) -> list[dict[str, Any]]:
    import hashlib
    from datetime import datetime

    home = Path.home()
    q_low = query.strip().lower()
    candidates: list[tuple[float, str, Path, str, str | None]] = []  # mtime, vendor, path, chat_title, linked_jsonl
    per_vendor_cap = 5000 if q_low else (limit if vendor else max(20, limit // 3))

    # 1. Antigravity artifacts (~/.gemini/antigravity/brain/<conv_id>/*.md|scratch/*)
    if not vendor or vendor == "antigravity":
        ag_root = home / ".gemini" / "antigravity" / "brain"
        ag_items: list[tuple[float, str, Path, str, str | None]] = []
        if ag_root.is_dir():
            for conv_dir in ag_root.iterdir():
                if not conv_dir.is_dir():
                    continue
                transcript_p = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
                linked = str(transcript_p) if transcript_p.is_file() else None
                chat_title: str | None = None
                scan_dirs = [conv_dir, conv_dir / "scratch"]
                for sdir in scan_dirs:
                    if not sdir.is_dir():
                        continue
                    try:
                        for f in sdir.iterdir():
                            if not f.is_file() or f.name.startswith(".") or f.name.endswith(".metadata.json"):
                                continue
                            ext = f.suffix.lower()
                            if ext not in _ARTIFACT_TEXT_EXTS and ext not in _ARTIFACT_IMG_EXTS:
                                continue
                            try:
                                st = f.stat()
                            except OSError:
                                continue
                            if st.st_size == 0:
                                continue
                            if chat_title is None:
                                chat_title = _extract_session_title("antigravity", transcript_p) if linked else conv_dir.name[:12]
                            ag_items.append((st.st_mtime, "antigravity", f, chat_title, linked))
                    except OSError:
                        continue
        ag_items.sort(key=lambda x: x[0], reverse=True)
        candidates.extend(ag_items[:per_vendor_cap])

    # 2. Claude Code plans (~/.claude/plans/*.md) AND project memory (~/.claude/projects/*/memory/*)
    if not vendor or vendor == "claude_code":
        cl_items: list[tuple[float, str, Path, str, str | None]] = []
        cl_plans = home / ".claude" / "plans"
        if cl_plans.is_dir():
            try:
                for f in cl_plans.rglob("*"):
                    if not f.is_file():
                        continue
                    ext = f.suffix.lower()
                    if ext not in _ARTIFACT_TEXT_EXTS and ext not in _ARTIFACT_IMG_EXTS:
                        continue
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    if st.st_size == 0:
                        continue
                    cl_items.append((st.st_mtime, "claude_code", f, "Claude Plan", None))
            except OSError:
                pass
        cl_projects = home / ".claude" / "projects"
        if cl_projects.is_dir():
            try:
                for proj_dir in cl_projects.iterdir():
                    if not proj_dir.is_dir():
                        continue
                    mem_dir = proj_dir / "memory"
                    if not mem_dir.is_dir():
                        continue
                    # Link to the newest .jsonl session in this Claude project if present
                    proj_logs = sorted(
                        [j for j in proj_dir.glob("*.jsonl") if j.is_file() and j.stat().st_size > 0],
                        key=lambda j: j.stat().st_mtime,
                        reverse=True,
                    )
                    linked = str(proj_logs[0]) if proj_logs else None
                    proj_label = proj_dir.name.replace("--", ":\\", 1).replace("-", " ")[:60]
                    for f in mem_dir.rglob("*"):
                        if not f.is_file():
                            continue
                        ext = f.suffix.lower()
                        if ext not in _ARTIFACT_TEXT_EXTS and ext not in _ARTIFACT_IMG_EXTS:
                            continue
                        try:
                            st = f.stat()
                        except OSError:
                            continue
                        if st.st_size == 0:
                            continue
                        cl_items.append((st.st_mtime, "claude_code", f, proj_label, linked))
            except OSError:
                pass
        cl_items.sort(key=lambda x: x[0], reverse=True)
        candidates.extend(cl_items[:per_vendor_cap])

    # 2b. Codex generated images & attachments (~/.codex/generated_images, ~/.codex/attachments)
    if not vendor or vendor == "codex":
        cx_items: list[tuple[float, str, Path, str, str | None]] = []
        for sub in ("generated_images", "attachments"):
            cx_dir = home / ".codex" / sub
            if not cx_dir.is_dir():
                continue
            try:
                for f in cx_dir.rglob("*"):
                    if not f.is_file():
                        continue
                    ext = f.suffix.lower()
                    if ext not in _ARTIFACT_TEXT_EXTS and ext not in _ARTIFACT_IMG_EXTS:
                        continue
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    if st.st_size == 0:
                        continue
                    cx_items.append((st.st_mtime, "codex", f, f"Codex {sub}", None))
            except OSError:
                pass
        cx_items.sort(key=lambda x: x[0], reverse=True)
        candidates.extend(cx_items[:per_vendor_cap])

    # 3. Kimi Code plans & media (~/.kimi-code/sessions/**/plans/* and media/*)
    if not vendor or vendor == "kimi_code":
        km_root = home / ".kimi-code" / "sessions"
        km_items: list[tuple[float, str, Path, str, str | None]] = []
        if km_root.is_dir():
            try:
                for sub_name in ("plans", "media"):
                    for sdir in km_root.rglob(sub_name):
                        if not sdir.is_dir():
                            continue
                        # Locate sibling wire.jsonl if present
                        wire_p = sdir.parent / "wire.jsonl"
                        if not wire_p.is_file():
                            wire_p = sdir.parent / "agents" / "main" / "wire.jsonl"
                        linked = str(wire_p) if wire_p.is_file() else None
                        chat_title = _extract_session_title("kimi_code", wire_p) if linked else sdir.parent.name[:20]
                        for f in sdir.iterdir():
                            if not f.is_file():
                                continue
                            ext = f.suffix.lower()
                            if ext not in _ARTIFACT_TEXT_EXTS and ext not in _ARTIFACT_IMG_EXTS:
                                continue
                            try:
                                st = f.stat()
                            except OSError:
                                continue
                            if st.st_size == 0:
                                continue
                            km_items.append((st.st_mtime, "kimi_code", f, chat_title, linked))
            except OSError:
                pass
        km_items.sort(key=lambda x: x[0], reverse=True)
        candidates.extend(km_items[:per_vendor_cap])

    # 4. User-added custom workspace folders (rank root/shallow canonical docs ahead of nested snapshots)
    _ARCHIVE_HINTS = {"before", "after", "backup", "backups", "archive", "controlled-diff", "pre-correction-baseline"}
    if not vendor or vendor == "custom":
        cust_items: list[tuple[int, int, float, str, Path, str, str | None]] = []
        for folder_str in _load_artifact_folders():
            root_p = Path(folder_str)
            if not root_p.is_dir():
                continue
            try:
                for f in root_p.rglob("*"):
                    if not f.is_file():
                        continue
                    if any(part in _SKIP_DIR_NAMES for part in f.parts):
                        continue
                    ext = f.suffix.lower()
                    if ext not in _ARTIFACT_TEXT_EXTS and ext not in _ARTIFACT_IMG_EXTS:
                        continue
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    if st.st_size == 0:
                        continue
                    rel_parts = f.relative_to(root_p).parts
                    depth = len(rel_parts) - 1
                    is_archive = 1 if any(p.lower() in _ARCHIVE_HINTS for p in rel_parts[:-1]) else 0
                    cust_items.append((is_archive, depth, -st.st_mtime, "custom", f, root_p.name, None))
            except OSError:
                continue
        if q_low:
            cust_items = [
                c
                for c in cust_items
                if q_low in c[4].name.lower() or q_low in c[5].lower() or q_low in str(c[4]).lower()
            ]
        cust_items.sort(key=lambda x: (x[0], x[1], x[2]))
        for _is_arch, _depth, neg_mtime, vname, fpath, rname, linked in cust_items[:per_vendor_cap]:
            candidates.append((-neg_mtime, vname, fpath, rname, linked))

    if q_low:
        candidates = [
            c
            for c in candidates
            if q_low in c[2].name.lower() or q_low in c[3].lower() or q_low in str(c[2]).lower()
        ]
    # Keep custom-folder canonical priority when vendor=="custom" or query is active
    if vendor == "custom" or q_low:
        def _rank_key(item: tuple[float, str, Path, str, str | None]) -> tuple[int, int, int, float]:
            parts_low = [p.lower() for p in item[2].parts[:-1]]
            is_arch = 1 if any(p in _ARCHIVE_HINTS for p in parts_low) else 0
            exact = 0 if (q_low and item[2].name.lower() == q_low) else 1
            return (exact, is_arch, len(item[2].parts), -item[0])

        candidates.sort(key=_rank_key)
    else:
        candidates.sort(key=lambda x: x[0], reverse=True)
    out: list[dict[str, Any]] = []
    for mtime, vname, fpath, chat_title, linked in candidates[:limit]:
        art_id = hashlib.sha1(str(fpath).encode("utf-8")).hexdigest()[:14]
        _ARTIFACT_PATHS[art_id] = fpath
        ext = fpath.suffix.lower()
        is_img = ext in _ARTIFACT_IMG_EXTS
        art_kind = "image" if is_img else ("html" if ext == ".html" else ("markdown" if ext == ".md" else "text"))
        out.append(
            {
                "id": art_id,
                "vendor": vname,
                "name": fpath.name,
                "ext": ext.lstrip(".").upper() or "FILE",
                "kind": art_kind,
                "chat_title": chat_title,
                "linked_jsonl": linked,
                "path": str(fpath),
                "size_bytes": fpath.stat().st_size,
                "modified_str": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M"),
            }
        )
    return out


@app.get("/api/artifacts/{art_id}/content")
def get_artifact_content(art_id: str) -> dict[str, Any]:
    fpath = _ARTIFACT_PATHS.get(art_id)
    if fpath is None or not fpath.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    ext = fpath.suffix.lower()
    if ext in _ARTIFACT_IMG_EXTS:
        return {"id": art_id, "kind": "image", "name": fpath.name, "raw_url": f"/api/artifacts/{art_id}/raw"}
    raw = fpath.read_bytes()[: 2 * 1024 * 1024]
    return {
        "id": art_id,
        "kind": "markdown" if ext == ".md" else "text",
        "name": fpath.name,
        "content": raw.decode("utf-8", errors="replace"),
    }


@app.get("/api/artifacts/{art_id}/raw")
def get_artifact_raw(art_id: str, download: bool = Query(False)) -> FileResponse:
    fpath = _ARTIFACT_PATHS.get(art_id)
    if fpath is None or not fpath.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    if download:
        return FileResponse(fpath, filename=fpath.name)
    return FileResponse(fpath, content_disposition_type="inline")


@app.post("/api/splice")
def splice_files(req: SpliceRequest) -> dict[str, Any]:
    pro = _require_pro()
    src = _get_index(req.source_file_id)
    dst = _get_index(req.target_file_id)
    opencode_sid = _get_opencode_session_id(req.target_file_id, dst)
    hermes_pair = _get_hermes_session(req.target_file_id, dst)
    try:
        if opencode_sid:
            res = pro.splice_into_opencode(
                src,
                target_session_id=opencode_sid,
                source_line_nos=req.source_line_nos,
                position=req.position,
                target_line_no=req.target_line_no,
                include_text=req.include_text,
                include_thinking=req.include_thinking,
                include_tool_calls=req.include_tool_calls,
            )
            _materialize_opencode_session(opencode_sid)
            dst.rebuild()
            return res
        if hermes_pair:
            prof, hsid = hermes_pair
            res = pro.splice_into_hermes(
                src,
                profile=prof,
                target_session_id=hsid,
                source_line_nos=req.source_line_nos,
                position=req.position,
                target_line_no=req.target_line_no,
                include_text=req.include_text,
                include_thinking=req.include_thinking,
                include_tool_calls=req.include_tool_calls,
            )
            _materialize_hermes_session(prof, hsid)
            dst.rebuild()
            return res
        return pro.splice_from_source(
            src,
            dst,
            source_line_nos=req.source_line_nos,
            position=req.position,
            target_line_no=req.target_line_no,
            convert_schema=req.convert_schema,
            include_text=req.include_text,
            include_thinking=req.include_thinking,
            include_tool_calls=req.include_tool_calls,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/files/{file_id}/delete-lines")
def delete_file_lines(file_id: str, req: DeleteLinesRequest) -> dict[str, Any]:
    pro = _require_pro()
    idx = _get_index(file_id)
    if not req.line_nos:
        raise HTTPException(status_code=400, detail="line_nos cannot be empty")
    opencode_sid = _get_opencode_session_id(file_id, idx)
    hermes_pair = _get_hermes_session(file_id, idx)
    try:
        if opencode_sid:
            res = pro.delete_opencode_lines(opencode_sid, req.line_nos)
            if res["new_line_count"] > 0:
                _materialize_opencode_session(opencode_sid)
            else:
                idx.path.write_text("", encoding="utf-8")
            idx.rebuild()
            return res
        if hermes_pair:
            prof, hsid = hermes_pair
            res = pro.delete_hermes_lines(prof, hsid, req.line_nos)
            if res["new_line_count"] > 0:
                _materialize_hermes_session(prof, hsid)
            else:
                idx.path.write_text("", encoding="utf-8")
            idx.rebuild()
            return res
        return pro.delete_lines(idx, req.line_nos)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/files/{file_id}/undo")
def undo_file_change(file_id: str) -> dict[str, Any]:
    pro = _require_pro()
    idx = _get_index(file_id)
    opencode_sid = _get_opencode_session_id(file_id, idx)
    if opencode_sid:
        try:
            u = pro.undo_opencode_db(default_opencode_db_path())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _materialize_opencode_session(opencode_sid)
        idx.rebuild()
        return {
            "file_id": file_id,
            "restored_from": Path(u["restored_from"]).name,
            "new_line_count": idx.summary.line_count,
            "remaining_undos": u["remaining_undos"],
        }
    hermes_pair = _get_hermes_session(file_id, idx)
    if hermes_pair:
        prof, hsid = hermes_pair
        try:
            _, _, hdb = resolve_hermes_uri(f"hermes://{prof}/{hsid}")
            u = pro.undo_hermes_db(hdb)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _materialize_hermes_session(prof, hsid)
        idx.rebuild()
        return {
            "file_id": file_id,
            "restored_from": Path(u["restored_from"]).name,
            "new_line_count": idx.summary.line_count,
            "remaining_undos": u["remaining_undos"],
        }
    prefix = f"{idx.path.name}.bak."
    backups = sorted(
        [p for p in idx.path.parent.glob(f"{prefix}*") if p.is_file()],
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    if not backups:
        raise HTTPException(status_code=404, detail="No backup available to undo")
    latest = backups[0]
    tmp_restore = idx.path.with_name(f"{idx.path.name}.restore.{uuid.uuid4().hex[:8]}")
    shutil.copy2(latest, tmp_restore)
    tmp_restore.replace(idx.path)
    try:
        latest.unlink()
    except OSError:
        pass
    idx.rebuild()
    return {
        "file_id": file_id,
        "restored_from": latest.name,
        "new_line_count": idx.summary.line_count,
        "remaining_undos": max(0, len(backups) - 1),
    }


class SearchAllRequest(BaseModel):
    query: str
    vendor: str = ""
    kinds: str = "user,assistant,error"
    regex: bool = False
    limit_sessions: int = 20
    max_per_session: int = 5
    max_total: int = 40
    max_chars: int = 400


class HandoffRequest(BaseModel):
    max_tokens: int = 8000
    max_chars_per_turn: int = 2400
    include_artifacts: bool = True


@app.post("/api/search-all")
def api_search_all_sessions(req: SearchAllRequest) -> dict[str, Any]:
    def _resolve_uri(raw: str) -> str | Path:
        if raw.startswith("opencode://"):
            return _materialize_opencode_session(raw.removeprefix("opencode://"))
        if raw.startswith("hermes://"):
            prof, hsid, _db = resolve_hermes_uri(raw)
            return _materialize_hermes_session(prof, hsid)
        return raw

    lim_sess = min(100, max(1, int(req.limit_sessions)))
    disc = discover_local_sessions(limit=lim_sess, vendor=req.vendor)
    sess_list = disc if isinstance(disc, list) else disc.get("sessions", [])
    try:
        return search_all_sessions(
            req.query,
            sessions=sess_list,
            resolve_path=_resolve_uri,
            vendor=req.vendor,
            kinds=req.kinds,
            regex=req.regex,
            max_per_session=req.max_per_session,
            max_total=req.max_total,
            max_chars=req.max_chars,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/files/{file_id}/handoff")
def api_export_handoff(file_id: str, req: HandoffRequest) -> dict[str, Any]:
    idx = _get_index(file_id)
    opencode_sid = _get_opencode_session_id(file_id, idx)
    hermes_pair = _get_hermes_session(file_id, idx)
    if opencode_sid:
        label = f"opencode://{opencode_sid}"
    elif hermes_pair:
        label = f"hermes://{hermes_pair[0]}/{hermes_pair[1]}"
    else:
        label = str(idx.path)
    res = export_handoff_packet(
        idx,
        max_tokens=req.max_tokens,
        max_chars_per_turn=req.max_chars_per_turn,
        include_artifacts=req.include_artifacts,
        source_label=label,
    )
    return {"file_id": file_id, **res}


# Serve built frontend bundle if present (supports both source checkout and PyInstaller _MEIPASS)
import sys as _sys

if getattr(_sys, "frozen", False) and hasattr(_sys, "_MEIPASS"):
    _FRONTEND_DIST = Path(getattr(_sys, "_MEIPASS")) / "frontend" / "dist"
else:
    _FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIST), html=True), name="static")
