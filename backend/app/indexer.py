from __future__ import annotations

import array
import json
import os
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import orjson

    def _loads(raw: bytes) -> Any:
        return orjson.loads(raw)

    def _dumps_str(obj: Any) -> str:
        return orjson.dumps(obj).decode("utf-8")
except ImportError:  # pragma: no cover
    def _loads(raw: bytes) -> Any:
        return json.loads(raw.decode("utf-8"))

    def _dumps_str(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False)


CHUNK_SIZE = 1024 * 1024  # 1 MiB binary scan chunks


@dataclass
class IndexSummary:
    file_path: str
    file_name: str
    file_size_bytes: int
    line_count: int
    malformed_count: int
    detected_format: str
    columns: list[str]
    index_time_ms: float
    sample_stats: dict[str, Any] = field(default_factory=dict)


class JsonlIndex:
    """Byte-offset indexed streaming reader for arbitrarily large JSONL/NDJSON files."""

    def __init__(self, file_path: str | Path) -> None:
        self.path = Path(file_path).resolve()
        if not self.path.is_file():
            raise FileNotFoundError(f"File not found: {self.path}")

        self._offsets = array.array("Q")
        self._lengths = array.array("I")
        self.malformed_lines: set[int] = set()
        self._scanned_bytes: int = 0
        self._stats_cache: tuple[int, dict[str, Any]] | None = None
        self._kind_cache: tuple[int, list[str], list[bool]] | None = None
        self.summary: IndexSummary = self._build_index()

    def _scan_from(self, start_pos: int, file_size: int) -> int:
        offsets = self._offsets
        lengths = self._lengths
        before_count = len(offsets)

        with self.path.open("rb") as fh:
            fh.seek(start_pos)
            pos = start_pos
            line_start = start_pos
            prev_byte = b""
            while True:
                chunk = fh.read(CHUNK_SIZE)
                if not chunk:
                    break
                search_start = 0
                while True:
                    nl = chunk.find(b"\n", search_start)
                    if nl == -1:
                        break
                    line_end = pos + nl
                    raw_len = line_end - line_start
                    last_before_nl = chunk[nl - 1 : nl] if nl > 0 else prev_byte
                    effective_len = raw_len - 1 if (raw_len > 0 and last_before_nl == b"\r") else raw_len
                    if effective_len > 0:
                        offsets.append(line_start)
                        lengths.append(effective_len)
                    line_start = line_end + 1
                    search_start = nl + 1
                prev_byte = chunk[-1:]
                pos += len(chunk)

            if line_start < file_size:
                raw_len = file_size - line_start
                effective_len = raw_len - 1 if (raw_len > 0 and prev_byte == b"\r") else raw_len
                if effective_len > 0:
                    offsets.append(line_start)
                    lengths.append(effective_len)

        self._scanned_bytes = file_size
        return len(offsets) - before_count

    def rebuild(self) -> int:
        """Full index rebuild (used after mid-file edits or in-place repairs)."""
        self._offsets = array.array("Q")
        self._lengths = array.array("I")
        self.malformed_lines.clear()
        self._stats_cache = None
        self._kind_cache = None
        self.summary = self._build_index()
        return self.summary.line_count

    def refresh(self) -> int:
        """Incrementally index newly appended lines (or rebuild if truncated)."""
        file_size = self.path.stat().st_size
        if file_size == self._scanned_bytes:
            return 0
        if file_size < self._scanned_bytes:
            return self.rebuild()

        # Handle case where previous last line lacked trailing newline
        start_pos = self._scanned_bytes
        if len(self._offsets) > 0:
            last_end = self._offsets[-1] + self._lengths[-1]
            if last_end == self._scanned_bytes:
                start_pos = self._offsets.pop()
                self._lengths.pop()

        added = self._scan_from(start_pos, file_size)
        self.summary.file_size_bytes = file_size
        self.summary.line_count = len(self._offsets)
        self._stats_cache = None
        self._kind_cache = None
        return added

    def get_kind_cache(self) -> tuple[list[str], list[bool]]:
        """Return cached per-line (kind, is_error) arrays for O(N) in-memory toggle filtering."""
        if self._kind_cache and self._kind_cache[0] == self._scanned_bytes:
            return self._kind_cache[1], self._kind_cache[2]
        self.compute_stats()
        assert self._kind_cache is not None
        return self._kind_cache[1], self._kind_cache[2]

    def compute_stats(self) -> dict[str, Any]:
        if self._stats_cache and self._stats_cache[0] == self._scanned_bytes:
            return self._stats_cache[1]

        t0 = time.perf_counter()
        fmt = self.summary.detected_format
        tokens_in = 0
        tokens_out = 0
        cache_read = 0
        error_count = 0
        malformed_count = 0
        durations: list[float] = []
        kind_counts: Counter[str] = Counter()
        tool_counts: Counter[str] = Counter()
        models: Counter[str] = Counter()
        kinds_arr: list[str] = []
        errors_arr: list[bool] = []

        with self.path.open("rb") as fh:
            for idx in range(len(self._offsets)):
                raw = self._read_raw_with_handle(fh, idx)
                parsed = self.parse_raw(raw, idx)
                if parsed["malformed"]:
                    malformed_count += 1
                    error_count += 1
                    kind_counts["error"] += 1
                    kinds_arr.append("error")
                    errors_arr.append(True)
                    continue
                tr = normalize_trace_row(parsed["data"], idx + 1, fmt, False)
                kinds_arr.append(tr["kind"])
                errors_arr.append(bool(tr["is_error"]))
                kind_counts[tr["kind"]] += 1
                if tr["is_error"]:
                    error_count += 1
                if isinstance(tr["tokens_in"], (int, float)):
                    tokens_in += int(tr["tokens_in"])
                if isinstance(tr["tokens_out"], (int, float)):
                    tokens_out += int(tr["tokens_out"])
                if isinstance(tr["cache_read_tokens"], (int, float)):
                    cache_read += int(tr["cache_read_tokens"])
                if isinstance(tr["duration_ms"], (int, float)):
                    durations.append(float(tr["duration_ms"]))
                if tr["model"]:
                    models[tr["model"]] += 1
                for tc in tr["tool_calls"]:
                    tool_counts[tc["name"]] += 1
                if not tr["tool_calls"] and tr["tool_name"]:
                    tool_counts[tr["tool_name"]] += 1

        stats = {
            "total_lines": len(self._offsets),
            "malformed_count": malformed_count,
            "error_count": error_count,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cache_read_tokens": cache_read,
            "avg_duration_ms": round(sum(durations) / len(durations), 1) if durations else None,
            "max_duration_ms": round(max(durations), 1) if durations else None,
            "kind_counts": dict(kind_counts),
            "top_tools": [{"name": k, "count": v} for k, v in tool_counts.most_common(6)],
            "models": [k for k, _ in models.most_common(4)],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        self._kind_cache = (self._scanned_bytes, kinds_arr, errors_arr)
        self._stats_cache = (self._scanned_bytes, stats)
        return stats

    def compute_turn_usage(self, tail: int = 20) -> list[dict[str, Any]]:
        """Return per-turn metered token usage and input-token deltas for the last `tail` metered turns."""
        fmt = self.summary.detected_format
        metered: list[dict[str, Any]] = []
        prev_in: int | None = None
        with self.path.open("rb") as fh:
            for idx in range(len(self._offsets)):
                raw = self._read_raw_with_handle(fh, idx)
                parsed = self.parse_raw(raw, idx)
                if parsed["malformed"]:
                    continue
                tr = normalize_trace_row(parsed["data"], idx + 1, fmt, False)
                t_in = int(tr["tokens_in"]) if isinstance(tr["tokens_in"], (int, float)) else None
                t_out = int(tr["tokens_out"]) if isinstance(tr["tokens_out"], (int, float)) else None
                t_cache = int(tr["cache_read_tokens"]) if isinstance(tr["cache_read_tokens"], (int, float)) else None
                if t_in is None and t_out is None:
                    continue
                delta_in = (t_in - prev_in) if (t_in is not None and prev_in is not None) else None
                if t_in is not None:
                    prev_in = t_in
                metered.append(
                    {
                        "line_no": idx + 1,
                        "timestamp": tr["timestamp"],
                        "kind": tr["kind"],
                        "model": tr["model"],
                        "tokens_in": t_in,
                        "delta_in": delta_in,
                        "tokens_out": t_out,
                        "cache_read_tokens": t_cache,
                        "duration_ms": tr["duration_ms"],
                        "summary": (tr["summary"] or "")[:100],
                    }
                )
        cap = min(200, max(1, int(tail)))
        return metered[-cap:]

    def _build_index(self) -> IndexSummary:
        t0 = time.perf_counter()
        file_size = self.path.stat().st_size
        self._scan_from(0, file_size)
        line_count = len(self._offsets)
        key_counts: Counter[str] = Counter()
        format_votes: Counter[str] = Counter()
        sample_limit = min(line_count, 500)
        malformed_in_sample = 0

        with self.path.open("rb") as fh:
            for idx in range(sample_limit):
                raw = self._read_raw_with_handle(fh, idx)
                if not raw:
                    continue
                try:
                    obj = _loads(raw)
                except Exception:
                    self.malformed_lines.add(idx)
                    malformed_in_sample += 1
                    continue

                if isinstance(obj, dict):
                    for k in obj.keys():
                        key_counts[str(k)] += 1
                    format_votes[detect_row_format(obj)] += 1

        detected_format = "generic"
        if format_votes:
            top_fmt, top_votes = format_votes.most_common(1)[0]
            if top_fmt != "generic" and top_votes >= max(1, sample_limit // 10):
                detected_format = top_fmt
            else:
                # Check if any specialized format had strong presence
                for fmt_name, count in format_votes.most_common():
                    if fmt_name != "generic" and count >= max(1, sample_limit // 5):
                        detected_format = fmt_name
                        break

        columns = [k for k, _ in key_counts.most_common(24)]
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        return IndexSummary(
            file_path=str(self.path),
            file_name=self.path.name,
            file_size_bytes=file_size,
            line_count=line_count,
            malformed_count=malformed_in_sample,
            detected_format=detected_format,
            columns=columns,
            index_time_ms=elapsed_ms,
            sample_stats={"sampled_lines": sample_limit},
        )

    def _read_raw_with_handle(self, fh: Any, index: int) -> bytes:
        fh.seek(self._offsets[index])
        raw = fh.read(self._lengths[index])
        if index == 0 and raw.startswith(b"\xef\xbb\xbf"):
            raw = raw[3:]
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        return raw.strip()

    def read_raw(self, index: int) -> bytes:
        if index < 0 or index >= len(self._offsets):
            raise IndexError(f"Line index out of range: {index}")
        with self.path.open("rb") as fh:
            return self._read_raw_with_handle(fh, index)

    def parse_raw(self, raw: bytes, index: int) -> dict[str, Any]:
        if not raw:
            return {
                "line_no": index + 1,
                "malformed": True,
                "error": "Empty line",
                "data": None,
                "raw": "",
            }
        try:
            parsed = _loads(raw)
            return {
                "line_no": index + 1,
                "malformed": False,
                "error": None,
                "data": parsed,
                "raw": None,
            }
        except Exception as exc:
            self.malformed_lines.add(index)
            return {
                "line_no": index + 1,
                "malformed": True,
                "error": str(exc),
                "data": None,
                "raw": raw.decode("utf-8", errors="replace"),
            }

    def get_row(self, index: int, include_raw: bool = False) -> dict[str, Any]:
        raw = self.read_raw(index)
        row = self.parse_raw(raw, index)
        if include_raw and row["raw"] is None:
            row["raw"] = raw.decode("utf-8", errors="replace")
        row["trace"] = normalize_trace_row(row["data"], index + 1, self.summary.detected_format, row["malformed"])
        return row

    def get_rows_by_indices(self, indices: list[int], include_raw: bool = False) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        with self.path.open("rb") as fh:
            for idx in indices:
                if idx < 0 or idx >= len(self._offsets):
                    continue
                raw = self._read_raw_with_handle(fh, idx)
                row = self.parse_raw(raw, idx)
                if include_raw and row["raw"] is None:
                    row["raw"] = raw.decode("utf-8", errors="replace")
                row["trace"] = normalize_trace_row(
                    row["data"], idx + 1, self.summary.detected_format, row["malformed"]
                )
                results.append(row)
        return results

    def iter_parsed(self):
        with self.path.open("rb") as fh:
            for idx in range(len(self._offsets)):
                raw = self._read_raw_with_handle(fh, idx)
                yield idx, raw, self.parse_raw(raw, idx)


def detect_row_format(obj: dict[str, Any]) -> str:
    keys = set(obj.keys())
    row_type = obj.get("type")
    if "opencode_data" in keys:
        return "opencode"
    if "hermes_meta" in keys:
        return "hermes"
    if (row_type == "session" and "version" in keys) or ("parentId" in keys and "id" in keys and row_type in {"message", "compaction", "branch_summary", "model_change"}):
        return "pi"
    if row_type in {
        "context.append_message",
        "context.append_loop_event",
        "agent.message.appended",
        "usage.record",
        "turn.prompt",
        "llm.request",
    }:
        return "kimi_code"
    if {"step_index", "type"} <= keys and row_type in {
        "USER_INPUT",
        "PLANNER_RESPONSE",
        "GENERIC",
        "SYSTEM_MESSAGE",
    }:
        return "antigravity"
    if {"parentUuid", "sessionId"} <= keys or ("type" in keys and "message" in keys and "uuid" in keys):
        return "claude_code"
    if "payload" in keys and row_type in {"response_item", "event_msg", "session_meta", "turn_context"}:
        return "codex"
    if {"conversationId"} <= keys or ("role" in keys and ("thought" in keys or "toolCalls" in keys or "tool_calls" in keys)):
        return "antigravity"
    if "role" in keys and ("content" in keys or "parts" in keys):
        return "openai_chat"
    if "messages" in keys and isinstance(obj.get("messages"), list):
        return "openai_chat"
    return "generic"


def _truncate(text: str, max_len: int = 180) -> str:
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1] + "…"


def _extract_content_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if "text" in item and isinstance(item["text"], str):
                    parts.append(item["text"])
                elif "content" in item and item["content"] is not None:
                    nested = _extract_content_text(item["content"])
                    if nested:
                        parts.append(nested)
                elif "name" in item:
                    parts.append(f"[tool:{item['name']}]")
        return "\n".join(parts)
    if isinstance(value, dict):
        for k in ("text", "message", "content", "summary", "error", "msg"):
            if k in value and isinstance(value[k], str):
                return value[k]
        return _dumps_str(value)
    return str(value)


def _strip_user_request_tags(text: str) -> str:
    start_tag = "<USER_REQUEST>"
    end_tag = "</USER_REQUEST>"
    s = text.find(start_tag)
    e = text.find(end_tag)
    if s != -1 and e != -1 and e > s:
        return text[s + len(start_tag) : e].strip()
    return text


def _format_timestamp(ts: Any) -> str | None:
    if ts is None or isinstance(ts, bool):
        return None
    if isinstance(ts, (int, float)):
        sec = float(ts) / 1000.0 if ts > 1e11 else float(ts)
        if 1e8 < sec < 4e10:
            try:
                return datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M:%S")
            except (OSError, OverflowError, ValueError):
                return str(ts)
        return str(ts)
    s = str(ts).strip()
    if not s:
        return None
    if s.isdigit() and len(s) in (10, 13):
        sec = float(int(s)) / 1000.0 if len(s) == 13 else float(int(s))
        try:
            return datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, OverflowError, ValueError):
            return s
    return s


def normalize_trace_row(data: Any, line_no: int, fmt: str, malformed: bool) -> dict[str, Any]:
    if malformed or not isinstance(data, dict):
        return {
            "line_no": line_no,
            "timestamp": None,
            "actor": "malformed" if malformed else "value",
            "kind": "error" if malformed else "event",
            "tool_name": None,
            "summary": "Malformed JSON line" if malformed else _truncate(str(data)),
            "text": "" if malformed else str(data),
            "thinking": None,
            "tool_calls": [],
            "model": None,
            "tokens_in": None,
            "tokens_out": None,
            "cache_read_tokens": None,
            "duration_ms": None,
            "is_error": malformed,
        }

    timestamp = _format_timestamp(
        data.get("timestamp")
        or data.get("ts")
        or data.get("created_at")
        or data.get("time")
        or (data.get("payload", {}).get("timestamp") if isinstance(data.get("payload"), dict) else None)
    )

    # Extract nested message for Claude Code / Codex / Kimi Code formats
    raw_msg = data.get("message") if isinstance(data.get("message"), dict) else None
    msg = raw_msg.get("message") if (raw_msg and isinstance(raw_msg.get("message"), dict)) else raw_msg
    payload = data.get("payload") if isinstance(data.get("payload"), dict) else None
    loop_event = data.get("event") if isinstance(data.get("event"), dict) else None

    row_type = str(data.get("type") or "")
    source = str(data.get("source") or "")

    actor = str(
        data.get("role")
        or (msg.get("role") if msg else None)
        or (payload.get("role") if payload else None)
        or data.get("sender")
        or data.get("level")
        or (loop_event.get("type") if loop_event else None)
        or data.get("type")
        or "event"
    ).lower()

    tool_name: str | None = (
        data.get("tool_name")
        or data.get("tool")
        or (payload.get("name") if payload else None)
        or (loop_event.get("name") if loop_event else None)
    )

    # Normalize tool_calls list
    raw_tool_calls = data.get("tool_calls") or data.get("toolCalls") or (msg.get("tool_calls") if msg else None)
    norm_tool_calls: list[dict[str, Any]] = []
    if isinstance(raw_tool_calls, list):
        for tc in raw_tool_calls:
            if isinstance(tc, dict):
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                tc_name = tc.get("name") or fn.get("name") or "tool"
                tc_args = tc.get("args") or tc.get("input") or fn.get("arguments")
                norm_tool_calls.append({"name": str(tc_name), "args": tc_args})

    thinking_text: str | None = None
    if isinstance(data.get("thinking"), str) and data["thinking"].strip():
        thinking_text = data["thinking"].strip()
    elif isinstance(data.get("thought"), str) and data["thought"].strip():
        thinking_text = data["thought"].strip()

    kind = "event"
    loop_text = ""

    # OpenAI Codex rollout events (response_item / event_msg / turn_context)
    if payload is not None:
        ptype = str(payload.get("type") or "")
        if row_type == "response_item":
            if ptype == "reasoning":
                kind = "thinking"
                actor = "thinking"
                summary_text = _extract_content_text(payload.get("summary"))
                thinking_text = summary_text.strip() if summary_text.strip() else (
                    "[encrypted reasoning]" if payload.get("encrypted_content") else None
                )
            elif ptype in {"custom_tool_call", "function_call"}:
                kind = "tool_call"
                actor = "tool_call"
                tc_name = str(payload.get("name") or "tool")
                tool_name = tool_name or tc_name
                tc_args = payload.get("input") if "input" in payload else payload.get("arguments")
                norm_tool_calls.append({"name": tc_name, "args": tc_args})
            elif ptype in {"custom_tool_call_output", "function_call_output"}:
                kind = "tool_result"
                actor = "tool_result"
                loop_text = _extract_content_text(payload.get("output"))

    # Kimi Code wire.jsonl writes canonical turns as `agent.message.appended` and mirrors them
    # into `context.append_message` / `context.append_loop_event` (`content.part`). Keep the
    # canonical record as user/assistant and classify the internal context mirrors as `event`
    # so Transcript view never doubles turns (all raw rows stay intact in Inspect JSON / Show Events).
    if row_type == "context.append_message":
        kind = "event"
        actor = "context.append_message"
    elif loop_event is not None:
        ev_type = str(loop_event.get("type") or "")
        if "tool" in ev_type and "result" in ev_type:
            kind = "tool_result"
            actor = "tool_result"
            loop_text = _extract_content_text(loop_event.get("result") or loop_event.get("output") or loop_event.get("content"))
        elif "tool" in ev_type:
            kind = "tool_call"
            actor = "tool_call"
            if loop_event.get("name"):
                norm_tool_calls.append({"name": str(loop_event["name"]), "args": loop_event.get("args") or loop_event.get("input")})
        else:
            kind = "event"
            actor = f"loop:{ev_type}" if ev_type else "context.append_loop_event"

    if kind == "event" and row_type not in {"context.append_message", "context.append_loop_event"}:
        if row_type == "USER_INPUT" or actor in {"user", "human"}:
            kind = "user"
            actor = "user"
        elif row_type == "SYSTEM_MESSAGE" or source == "SYSTEM" or actor in {"system", "developer"}:
            kind = "system"
            actor = "system"
        elif row_type == "GENERIC" and source == "MODEL":
            kind = "tool_result"
            actor = "tool_result"
        elif row_type == "PLANNER_RESPONSE" or actor in {"assistant", "model"}:
            kind = "assistant"
            actor = "assistant"
        elif actor in {"tool", "tool_result", "toolresult", "function"}:
            kind = "tool_result"

    if norm_tool_calls:
        tool_name = tool_name or norm_tool_calls[0]["name"]
        # If there is no visible assistant reply text, classify primarily as tool_call
        if not (isinstance(data.get("content"), str) and data["content"].strip()) and not loop_text:
            kind = "tool_call"

    if msg and isinstance(msg.get("content"), list):
        has_msg_text = any(
            isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str) and b["text"].strip()
            for b in msg["content"]
        )
        for block in msg["content"]:
            if isinstance(block, dict):
                btype = block.get("type")
                if btype in {"tool_use", "toolCall", "tool_call"}:
                    if not has_msg_text:
                        kind = "tool_call"
                    tool_name = tool_name or block.get("name")
                    norm_tool_calls.append({"name": str(block.get("name") or "tool"), "args": block.get("input") or block.get("args")})
                elif btype in {"tool_result", "toolResult"}:
                    kind = "tool_result"
                elif btype in {"thinking", "think"}:
                    tval = block.get("thinking") or block.get("think")
                    if isinstance(tval, str) and tval.strip():
                        thinking_text = tval.strip()
                        if kind == "event":
                            kind = "thinking"

    if row_type in {"tool_use", "function_call"}:
        kind = "tool_call"
    elif row_type in {"tool_result", "function_call_output"}:
        kind = "tool_result"

    # Error detection
    level = str(data.get("level") or data.get("severity") or "").lower()
    status = data.get("status") or data.get("status_code") or data.get("exit_code")
    is_error = bool(
        data.get("is_error")
        or data.get("error")
        or level in {"error", "fatal", "critical", "err"}
        or (isinstance(status, int) and ((status >= 400 and "exit_code" not in data) or (status != 0 and "exit_code" in data)))
    )
    if is_error and kind == "event":
        kind = "error"

    # Token usage & model extraction
    codex_last_usage = (
        payload.get("info", {}).get("last_token_usage")
        if (
            payload is not None
            and row_type == "event_msg"
            and payload.get("type") == "token_count"
            and isinstance(payload.get("info"), dict)
            and isinstance(payload["info"].get("last_token_usage"), dict)
        )
        else None
    )
    usage = (
        codex_last_usage
        or data.get("usage")
        or (loop_event.get("usage") if loop_event else None)
        or (msg.get("usage") if msg else None)
        or {}
    )
    tokens_in = (
        data.get("input_tokens")
        or (
            usage.get("input_tokens")
            or usage.get("prompt_tokens")
            or usage.get("inputOther")
            if isinstance(usage, dict)
            else None
        )
    )
    tokens_out = (
        data.get("output_tokens")
        or (
            usage.get("output_tokens")
            or usage.get("completion_tokens")
            or usage.get("output")
            if isinstance(usage, dict)
            else None
        )
    )
    cache_read_tokens = (
        data.get("cache_read_tokens")
        or (
            usage.get("cache_read_input_tokens")
            or usage.get("cached_input_tokens")
            or usage.get("inputCacheRead")
            if isinstance(usage, dict)
            else None
        )
    )
    model_name = (
        data.get("model")
        or (msg.get("model") if msg else None)
        or (payload.get("model") if payload else None)
    )
    duration_ms = (
        data.get("duration_ms")
        or data.get("durationMs")
        or data.get("latency_ms")
        or data.get("elapsed_ms")
        or (loop_event.get("llmStreamDurationMs") if loop_event else None)
    )

    # Full readable text extraction
    full_text = (
        loop_text
        or _extract_content_text(data.get("content"))
        or (_extract_content_text(msg.get("content")) if msg else "")
        or (_extract_content_text(payload.get("content") if payload else None))
        or _extract_content_text(data.get("message") if not msg else None)
        or _extract_content_text(data.get("msg"))
        or _extract_content_text(data.get("error"))
        or ""
    )
    if kind == "user" and "<USER_REQUEST>" in full_text:
        raw_user_block = full_text
        full_text = _strip_user_request_tags(raw_user_block)
        uploaded_names: list[str] = []
        for ln in raw_user_block.splitlines():
            s = ln.strip()
            if ".user_uploaded/" in s or ".user_uploaded\\" in s:
                fname = s.replace("\\", "/").rsplit("/", 1)[-1].strip(" )\"'")
                if fname and fname not in uploaded_names:
                    uploaded_names.append(fname)
        if uploaded_names:
            att_tag = f"[attachment: {', '.join(uploaded_names)}]"
            full_text = f"{full_text}\n{att_tag}" if full_text else att_tag
        elif not full_text:
            full_text = "[attachment]"
    if kind == "user" and full_text.strip().startswith("<system-reminder>") and full_text.strip().endswith("</system-reminder>"):
        kind = "system"
        actor = "system-reminder"

    summary_source = full_text or (thinking_text or "") or _dumps_str(data)
    if tool_name and kind == "tool_call":
        names = ", ".join(tc["name"] for tc in norm_tool_calls[:4]) or str(tool_name)
        summary = f"{names} — {_truncate(summary_source, 140)}" if full_text else f"Called: {names}"
    else:
        summary = _truncate(summary_source, 180)

    return {
        "line_no": line_no,
        "timestamp": str(timestamp) if timestamp is not None else None,
        "actor": actor,
        "kind": kind,
        "tool_name": str(tool_name) if tool_name else None,
        "summary": summary,
        "text": full_text,
        "thinking": thinking_text,
        "tool_calls": norm_tool_calls,
        "model": str(model_name) if model_name else None,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cache_read_tokens": cache_read_tokens,
        "duration_ms": duration_ms,
        "is_error": is_error,
    }
