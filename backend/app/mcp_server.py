from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .agent_qol import (
    expand_context_around_hits,
    export_handoff_packet,
    resolve_asymmetric_bounds,
    search_all_sessions,
    select_rows_window,
)
from .diff_engine import diff_jsonl
from .filter_engine import FilterQuery, run_filter
from .hermes_db import resolve_hermes_uri
from .indexer import JsonlIndex
from .main import _materialize_hermes_session, _materialize_opencode_session, discover_local_sessions, list_artifacts

try:
    from . import pro_ops as _pro

    PRO_ENABLED = True
except ImportError:
    _pro = None  # type: ignore[assignment]
    PRO_ENABLED = False


def _resolve_session_path(raw_path: Any) -> str | Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("path must be a non-empty string")
    if raw_path.startswith("opencode://"):
        return _materialize_opencode_session(raw_path.removeprefix("opencode://"))
    if raw_path.startswith("hermes://"):
        prof, hsid, _db = resolve_hermes_uri(raw_path)
        return _materialize_hermes_session(prof, hsid)
    return raw_path

SERVER_INFO = {"name": "tracelens-mcp", "version": "1.1.0"}
PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "tracelens_discover_sessions",
        "description": "Discover local AI coding agent JSONL sessions across Antigravity, Claude Code, Codex, Kimi Code, Pi, OpenCode, and Hermes with chat titles and latest user turn previews.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "vendor": {"type": "string", "description": "Optional vendor filter: antigravity, claude_code, codex, kimi_code, pi, opencode, hermes"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "tracelens_search_transcript",
        "description": "Search and read clean conversation turns from a large JSONL/NDJSON file without loading the full file into context.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to the .jsonl file"},
                "search": {"type": "string", "default": "", "description": "Substring or regex search query"},
                "regex": {"type": "boolean", "default": False},
                "kinds": {"type": "string", "default": "user,assistant,error", "description": "Comma-separated kinds: user,assistant,error,thinking,tool_call,tool_result,system,event"},
                "offset": {"type": "integer", "default": 0},
                "limit": {"type": "integer", "default": 25},
                "tail": {"type": "integer", "description": "Optional: return the last N matching turns in chronological order (1-100), ignoring offset/limit. Ideal for one-shot post-compaction recovery."},
                "tail_tokens": {"type": "integer", "description": "Optional: token-budgeted tail (200-128000). Walks backwards from the latest matching turn and packs as many clean turns as fit inside the budget."},
                "around_line": {"type": "integer", "description": "Optional: 1-based line_no to center on; returns the surrounding matching turns within +-window (or asymmetric before/after)."},
                "window": {"type": "integer", "default": 5, "description": "Optional: symmetric number of kinds-filtered turns before and after around_line or search hits (0-50, default 5 for around_line)."},
                "before": {"type": "integer", "description": "Optional: number of kinds-filtered turns to include immediately before each search hit or around_line (0-50, grep -B semantics)."},
                "after": {"type": "integer", "description": "Optional: number of kinds-filtered turns to include immediately after each search hit or around_line (0-50, grep -A semantics)."},
                "max_chars": {"type": "integer", "default": 2000, "description": "Optional: max characters per turn text (100-10000, default 2000). Lower values keep large tail pulls inline."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "tracelens_get_stats",
        "description": "Compute token usage, model names, top tools, latency, error counts, and optional per-turn token deltas for a JSONL/SQLite agent transcript.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "tail_usage": {"type": "integer", "default": 0, "description": "Optional: include per-turn token usage & delta_in for the last N metered turns (1-200)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "tracelens_diff_runs",
        "description": "Compare two JSONL files by line index or key field and return field-level diffs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "left_path": {"type": "string"},
                "right_path": {"type": "string"},
                "key_field": {"type": "string"},
                "only_changed": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 50},
            },
            "required": ["left_path", "right_path"],
        },
    },
    {
        "name": "tracelens_repair_session",
        "description": "Dry-run or repair a JSONL session by stripping dead image/media blobs, dropping malformed lines, and pruning oversized tool outputs (creates a byte-exact .bak backup when apply_in_place=true).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "strip_media": {"type": "boolean", "default": True},
                "drop_malformed": {"type": "boolean", "default": True},
                "prune_tool_outputs_kb": {"type": "integer", "default": 0},
                "apply_in_place": {"type": "boolean", "default": False},
            },
            "required": ["path"],
        },
    },
    {
        "name": "tracelens_splice_turns",
        "description": "Splice selected line numbers from a source JSONL file into a target JSONL file (optionally converting schema across vendors, always creating a .bak backup).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_path": {"type": "string"},
                "target_path": {"type": "string"},
                "source_line_nos": {"type": "array", "items": {"type": "integer"}},
                "position": {"type": "string", "enum": ["end", "before", "after"], "default": "end"},
                "target_line_no": {"type": "integer"},
                "convert_schema": {"type": "boolean", "default": True},
                "include_text": {"type": "boolean", "default": True, "description": "Include response text blocks (default true)"},
                "include_thinking": {"type": "boolean", "default": True, "description": "Include thinking/reasoning blocks (set false to strip noisy thoughts)"},
                "include_tool_calls": {"type": "boolean", "default": True, "description": "Include tool calls & tool outputs (set false to strip bulky dumps)"},
            },
            "required": ["source_path", "target_path", "source_line_nos"],
        },
    },
    {
        "name": "tracelens_inject_turn",
        "description": "Inject a continuity turn (plain text or raw JSONL) at end, before #line, or after #line with automatic .bak backup.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "role": {"type": "string", "enum": ["user", "assistant", "system"], "default": "user"},
                "text": {"type": "string"},
                "position": {"type": "string", "enum": ["end", "before", "after"], "default": "end"},
                "line_no": {"type": "integer"},
                "apply_in_place": {"type": "boolean", "default": False},
            },
            "required": ["path", "text"],
        },
    },
    {
        "name": "tracelens_list_artifacts",
        "description": "List or search local artifacts (Markdown plans, HTML design docs, memory files, images) across Antigravity, Claude Code, Codex, Kimi Code, and custom workspace folders.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "vendor": {"type": "string", "default": "", "description": "Optional: antigravity, claude_code, codex, kimi_code, custom"},
                "query": {"type": "string", "default": "", "description": "Optional filename/title substring filter (e.g. nas-rack.html)"},
                "limit": {"type": "integer", "default": 40},
            },
        },
    },
    {
        "name": "tracelens_read_artifact",
        "description": "Read a local Markdown, HTML, JSON, or text artifact by path (optionally stripping HTML/CSS/SVG boilerplate for clean readable text).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to the artifact file"},
                "strip_html": {"type": "boolean", "default": False, "description": "If true on HTML files, strip style/script/svg tags and return readable plain text"},
                "max_chars": {"type": "integer", "default": 24000},
            },
            "required": ["path"],
        },
    },
    {
        "name": "tracelens_delete_turns",
        "description": "Delete 1-based line numbers from a JSONL transcript, OpenCode SQLite session (opencode://...), or Hermes SQLite session (hermes://...) with automatic .bak backup and Pi/Claude tree re-linking.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path, opencode://<id>, or hermes://<profile>/<id>"},
                "line_nos": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["path", "line_nos"],
        },
    },
    {
        "name": "tracelens_search_all_sessions",
        "description": "Search across the most recent local agent sessions (Antigravity, Claude Code, Codex, Kimi Code, Pi, OpenCode, Hermes) in a single fast call and return matching snippets with session paths and line numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Substring or regex search query (alias: search)"},
                "vendor": {"type": "string", "default": "", "description": "Optional vendor filter: antigravity, claude_code, codex, kimi_code, pi, opencode, hermes"},
                "kinds": {"type": "string", "default": "user,assistant,error", "description": "Comma-separated kinds to search"},
                "regex": {"type": "boolean", "default": False},
                "limit_sessions": {"type": "integer", "default": 20, "description": "Max recent sessions to scan (1-100, default 20)"},
                "max_per_session": {"type": "integer", "default": 5, "description": "Max matching turns returned per session (1-20, default 5)"},
                "max_total": {"type": "integer", "default": 40, "description": "Max total hits returned across all sessions (1-100, default 40)"},
                "max_chars": {"type": "integer", "default": 400, "description": "Max snippet characters per hit (80-4000, default 400)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "tracelens_export_handoff",
        "description": "Generate a deterministic, token-budgeted Markdown handoff packet (recent clean turns, touched file paths, and session artifacts with tool noise stripped) ready to paste into a new chat or another harness.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to .jsonl, opencode://<id>, or hermes://<profile>/<id>"},
                "max_tokens": {"type": "integer", "default": 8000, "description": "Target token budget for the handoff packet (600-64000, default 8000)"},
                "max_chars_per_turn": {"type": "integer", "default": 2400, "description": "Max characters per conversation turn (200-10000, default 2400)"},
                "include_artifacts": {"type": "boolean", "default": True, "description": "Include sibling Antigravity session artifacts if present"},
            },
            "required": ["path"],
        },
    },
]


PRO_TOOL_NAMES = {
    "tracelens_repair_session",
    "tracelens_splice_turns",
    "tracelens_inject_turn",
    "tracelens_delete_turns",
}

ACTIVE_TOOLS: list[dict[str, Any]] = (
    TOOLS if PRO_ENABLED else [t for t in TOOLS if t["name"] not in PRO_TOOL_NAMES]
)


def handle_tool_call(name: str, args: dict[str, Any]) -> Any:
    if name == "tracelens_discover_sessions":
        return discover_local_sessions(limit=int(args.get("limit", 20)), vendor=str(args.get("vendor", "")))

    if name == "tracelens_search_transcript":
        idx = JsonlIndex(_resolve_session_path(args.get("path")))
        search_str = str(args.get("search") or args.get("query") or "")
        kinds_str = str(args.get("kinds", "user,assistant,error"))
        q = FilterQuery(
            search=search_str,
            regex=bool(args.get("regex", False)),
            kinds=kinds_str,
        )
        matched, ms = run_filter(idx, q)
        raw_before = args.get("before")
        raw_after = args.get("after")
        window_explicit = args.get("window") is not None
        win_val = int(args.get("window", 5))
        around_val = args.get("around_line")
        max_c = int(args.get("max_chars", 2000))

        # One-shot search + asymmetric/symmetric context over kinds-filtered turns (grep -B/-A)
        if search_str and not (around_val is not None and int(around_val) >= 1) and (
            raw_before is not None or raw_after is not None or window_explicit
        ):
            b, a = resolve_asymmetric_bounds(raw_before, raw_after, win_val, window_explicit)
            if b > 0 or a > 0:
                raw_tail = args.get("tail")
                if raw_tail is not None and int(raw_tail) > 0:
                    t_n = min(100, max(1, int(raw_tail)))
                    selected_hits = matched[-t_n:]
                else:
                    off = max(0, int(args.get("offset", 0)))
                    lim = min(100, max(1, int(args.get("limit", 25))))
                    selected_hits = matched[off : off + lim]
                kind_indices, _ms_k = run_filter(idx, FilterQuery(kinds=kinds_str))
                compact, est_tokens, truncated = expand_context_around_hits(
                    idx,
                    kind_indices,
                    selected_hits,
                    before=b,
                    after=a,
                    max_chars=max_c,
                    tail_tokens=args.get("tail_tokens"),
                )
                out: dict[str, Any] = {
                    "format": idx.summary.detected_format,
                    "total_lines": idx.summary.line_count,
                    "matched_lines": len(matched),
                    "mode": "search_context",
                    "est_tokens": est_tokens,
                    "filter_ms": ms,
                    "rows": compact,
                }
                if truncated:
                    out["truncated"] = True
                return out

        compact, est_tokens, mode = select_rows_window(
            idx,
            matched,
            offset=int(args.get("offset", 0)),
            limit=int(args.get("limit", 25)),
            tail=args.get("tail"),
            tail_tokens=args.get("tail_tokens"),
            around_line=around_val,
            window=win_val,
            before=raw_before,
            after=raw_after,
            window_explicit=window_explicit,
            max_chars=max_c,
        )
        return {
            "format": idx.summary.detected_format,
            "total_lines": idx.summary.line_count,
            "matched_lines": len(matched),
            "mode": mode,
            "est_tokens": est_tokens,
            "filter_ms": ms,
            "rows": compact,
        }

    if name == "tracelens_get_stats":
        idx = JsonlIndex(_resolve_session_path(args.get("path")))
        out = {"format": idx.summary.detected_format, **idx.compute_stats()}
        tu = int(args.get("tail_usage") or 0)
        if tu > 0:
            out["turn_usage"] = idx.compute_turn_usage(tail=tu)
        return out

    if name == "tracelens_diff_runs":
        return diff_jsonl(
            JsonlIndex(_resolve_session_path(args.get("left_path"))),
            JsonlIndex(_resolve_session_path(args.get("right_path"))),
            key_field=args.get("key_field"),
            only_changed=bool(args.get("only_changed", True)),
            limit=int(args.get("limit", 50)),
        )

    if name == "tracelens_repair_session":
        if not PRO_ENABLED or _pro is None:
            raise ValueError("tracelens_repair_session is available in TraceLens Pro")
        res = _pro.repair_jsonl(
            JsonlIndex(_resolve_session_path(args.get("path"))),
            strip_media=bool(args.get("strip_media", True)),
            drop_malformed=bool(args.get("drop_malformed", True)),
            prune_tool_outputs_kb=int(args.get("prune_tool_outputs_kb", 0)),
            apply_in_place=bool(args.get("apply_in_place", False)),
        )
        res.pop("repaired_content", None)
        return res

    if name == "tracelens_splice_turns":
        if not PRO_ENABLED or _pro is None:
            raise ValueError("tracelens_splice_turns is available in TraceLens Pro")
        inc_text = bool(args.get("include_text", True))
        inc_think = bool(args.get("include_thinking", True))
        inc_tools = bool(args.get("include_tool_calls", True))
        tgt_raw = args.get("target_path")
        if isinstance(tgt_raw, str) and tgt_raw.startswith("opencode://"):
            return _pro.splice_into_opencode(
                JsonlIndex(_resolve_session_path(args.get("source_path"))),
                target_session_id=tgt_raw.removeprefix("opencode://"),
                source_line_nos=[int(x) for x in args["source_line_nos"]],
                position=str(args.get("position", "end")),
                target_line_no=args.get("target_line_no"),
                include_text=inc_text,
                include_thinking=inc_think,
                include_tool_calls=inc_tools,
            )
        if isinstance(tgt_raw, str) and tgt_raw.startswith("hermes://"):
            prof, hsid, _db = resolve_hermes_uri(tgt_raw)
            return _pro.splice_into_hermes(
                JsonlIndex(_resolve_session_path(args.get("source_path"))),
                profile=prof,
                target_session_id=hsid,
                source_line_nos=[int(x) for x in args["source_line_nos"]],
                position=str(args.get("position", "end")),
                target_line_no=args.get("target_line_no"),
                include_text=inc_text,
                include_thinking=inc_think,
                include_tool_calls=inc_tools,
            )
        return _pro.splice_from_source(
            JsonlIndex(_resolve_session_path(args.get("source_path"))),
            JsonlIndex(_resolve_session_path(tgt_raw)),
            source_line_nos=[int(x) for x in args["source_line_nos"]],
            position=str(args.get("position", "end")),
            target_line_no=args.get("target_line_no"),
            convert_schema=bool(args.get("convert_schema", True)),
            include_text=inc_text,
            include_thinking=inc_think,
            include_tool_calls=inc_tools,
        )

    if name == "tracelens_inject_turn":
        if not PRO_ENABLED or _pro is None:
            raise ValueError("tracelens_inject_turn is available in TraceLens Pro")
        path_raw = args.get("path")
        if isinstance(path_raw, str) and path_raw.startswith("opencode://"):
            return _pro.inject_opencode_turns(
                session_id=path_raw.removeprefix("opencode://"),
                turns=[(str(args.get("role", "user")), str(args["text"]))],
                position=str(args.get("position", "end")),
                line_no=args.get("line_no"),
                apply_in_place=bool(args.get("apply_in_place", False)),
            )
        if isinstance(path_raw, str) and path_raw.startswith("hermes://"):
            prof, hsid, _db = resolve_hermes_uri(path_raw)
            return _pro.inject_hermes_turns(
                profile=prof,
                session_id=hsid,
                turns=[(str(args.get("role", "user")), str(args["text"]))],
                position=str(args.get("position", "end")),
                line_no=args.get("line_no"),
                apply_in_place=bool(args.get("apply_in_place", False)),
            )
        return _pro.inject_continuity(
            JsonlIndex(_resolve_session_path(path_raw)),
            role=str(args.get("role", "user")),
            text=str(args["text"]),
            position=str(args.get("position", "end")),
            line_no=args.get("line_no"),
            apply_in_place=bool(args.get("apply_in_place", False)),
        )

    if name == "tracelens_delete_turns":
        if not PRO_ENABLED or _pro is None:
            raise ValueError("tracelens_delete_turns is available in TraceLens Pro")
        path_raw = args.get("path")
        line_nos = [int(x) for x in args["line_nos"]]
        if isinstance(path_raw, str) and path_raw.startswith("opencode://"):
            return _pro.delete_opencode_lines(path_raw.removeprefix("opencode://"), line_nos)
        if isinstance(path_raw, str) and path_raw.startswith("hermes://"):
            prof, hsid, _db = resolve_hermes_uri(path_raw)
            return _pro.delete_hermes_lines(prof, hsid, line_nos)
        return _pro.delete_lines(JsonlIndex(_resolve_session_path(path_raw)), line_nos)

    if name == "tracelens_list_artifacts":
        return list_artifacts(
            limit=int(args.get("limit", 40)),
            vendor=str(args.get("vendor", "")),
            query=str(args.get("query", "")),
        )

    if name == "tracelens_read_artifact":
        import re

        p = Path(args["path"]).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Artifact not found: {p}")
        max_chars = min(200_000, max(500, int(args.get("max_chars", 24000))))
        text = p.read_bytes()[: 2 * 1024 * 1024].decode("utf-8", errors="replace")
        if bool(args.get("strip_html", False)) and p.suffix.lower() in {".html", ".htm"}:
            text = re.sub(r"(?is)<(style|script|svg)[^>]*>.*?</\1>", " ", text)
            text = re.sub(r"(?s)<[^>]+>", "\n", text)
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
        truncated = len(text) > max_chars
        return {
            "path": str(p),
            "name": p.name,
            "size_bytes": p.stat().st_size,
            "truncated": truncated,
            "content": text[:max_chars],
        }

    if name == "tracelens_search_all_sessions":
        q_str = str(args.get("query") or args.get("search") or "")
        vendor = str(args.get("vendor") or "")
        lim_sess = min(100, max(1, int(args.get("limit_sessions", 20))))
        disc = discover_local_sessions(limit=lim_sess, vendor=vendor)
        sess_list = disc if isinstance(disc, list) else disc.get("sessions", [])
        return search_all_sessions(
            q_str,
            sessions=sess_list,
            resolve_path=_resolve_session_path,
            vendor=vendor,
            kinds=str(args.get("kinds", "user,assistant,error")),
            regex=bool(args.get("regex", False)),
            max_per_session=int(args.get("max_per_session", 5)),
            max_total=int(args.get("max_total", 40)),
            max_chars=int(args.get("max_chars", 400)),
        )

    if name == "tracelens_export_handoff":
        raw_p = str(args.get("path") or "")
        idx = JsonlIndex(_resolve_session_path(raw_p))
        return export_handoff_packet(
            idx,
            max_tokens=int(args.get("max_tokens", 8000)),
            max_chars_per_turn=int(args.get("max_chars_per_turn", 2400)),
            include_artifacts=bool(args.get("include_artifacts", True)),
            source_label=raw_p,
        )

    raise ValueError(f"Unknown tool: {name}")


def handle_rpc_request(req: Any) -> dict[str, Any] | None:
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = req.get("method")
    req_id = req.get("id")
    raw_params = req.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: expected object"}}
    params = raw_params or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": ACTIVE_TOOLS}}

    if method == "tools/call":
        tname = params.get("name", "")
        targs = params.get("arguments")
        if targs is None:
            targs = {}
        if not isinstance(targs, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": "Error: tool arguments must be a JSON object"}],
                    "isError": True,
                },
            }
        try:
            data = handle_tool_call(tname, targs)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, indent=2, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:  # pragma: no cover
    if hasattr(sys.stdin, "reconfigure"):
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    for raw_line in sys.stdin:
        line = raw_line.lstrip("\ufeff").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        resp = handle_rpc_request(req)
        if resp is not None:
            payload = json.dumps(resp, ensure_ascii=False) + "\n"
            if hasattr(sys.stdout, "buffer"):
                sys.stdout.buffer.write(payload.encode("utf-8"))
                sys.stdout.buffer.flush()
            else:
                sys.stdout.write(json.dumps(resp, ensure_ascii=True) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":  # pragma: no cover
    main()
