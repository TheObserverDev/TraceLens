from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

from .indexer import JsonlIndex, normalize_trace_row

FIELD_EXPR_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*(==|!=|>=|<=|>|<|~=|contains)\s*(.+?)\s*$")


@dataclass
class FilterQuery:
    search: str = ""
    regex: bool = False
    case_sensitive: bool = False
    field_expr: str = ""
    malformed_only: bool = False
    errors_only: bool = False
    kind: str = ""
    kinds: str = ""


def _resolve_path(obj: Any, path: str) -> tuple[bool, Any]:
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return False, None
        else:
            return False, None
    return True, cur


def _parse_literal(raw_val: str) -> Any:
    val = raw_val.strip()
    if (len(val) >= 2) and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
        return val[1:-1]
    low = val.lower()
    if low == "null" or low == "none":
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        if "." in val:
            return float(val)
        return int(val)
    except ValueError:
        return val


def compile_field_predicate(expr: str):
    if not expr or not expr.strip():
        return None
    m = FIELD_EXPR_RE.match(expr)
    if not m:
        raise ValueError(
            "Invalid field filter syntax. Use e.g. role==assistant, status>=400, tool_name~=bash, or msg contains timeout"
        )
    path, op, raw_val = m.group(1), m.group(2), m.group(3)
    target = _parse_literal(raw_val)
    rx = re.compile(str(target), re.IGNORECASE) if op == "~=" else None

    def _pred(data: Any) -> bool:
        found, val = _resolve_path(data, path)
        if op == "!=":
            if not found:
                return target is not None
            return val != target
        if not found:
            return False
        if op == "==":
            if isinstance(val, str) and isinstance(target, str):
                return val.lower() == target.lower()
            return val == target
        if op == "contains":
            return str(target).lower() in str(val).lower()
        if op == "~=" and rx is not None:
            return bool(rx.search(str(val)))
        if op in {">", ">=", "<", "<="}:
            try:
                num_v = float(val)
                num_t = float(target)
            except (TypeError, ValueError):
                return False
            if op == ">":
                return num_v > num_t
            if op == ">=":
                return num_v >= num_t
            if op == "<":
                return num_v < num_t
            return num_v <= num_t
        return False

    return _pred


def run_filter(index: JsonlIndex, query: FilterQuery) -> tuple[list[int], float]:
    t0 = time.perf_counter()
    allowed_kinds = {k.strip() for k in query.kinds.split(",") if k.strip()} if query.kinds else set()

    # Fast path 1: no filters at all -> return all indices directly
    if (
        not query.search
        and not query.field_expr
        and not query.malformed_only
        and not query.errors_only
        and not query.kind
        and not allowed_kinds
    ):
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        return list(range(index.summary.line_count)), elapsed

    # Fast path 2: pure kind / errors_only / malformed_only toggle -> O(N) in-memory cache scan (<5ms on 800MB logs!)
    if not query.search and not query.field_expr and not query.malformed_only:
        kinds_arr, errors_arr = index.get_kind_cache()
        matched_fast: list[int] = []
        for idx in range(len(kinds_arr)):
            if query.errors_only and not errors_arr[idx]:
                continue
            if query.kind and kinds_arr[idx] != query.kind:
                continue
            if allowed_kinds and kinds_arr[idx] not in allowed_kinds:
                continue
            matched_fast.append(idx)
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        return matched_fast, elapsed

    text_rx = None
    needle_bytes: bytes | None = None
    needle_unicode_folded: str | None = None
    if query.search:
        if query.regex:
            flags = 0 if query.case_sensitive else re.IGNORECASE
            try:
                text_rx = re.compile(query.search, flags)
            except re.error as exc:
                raise ValueError(f"Invalid regex: {exc}") from exc
        elif query.case_sensitive or query.search.isascii():
            needle = query.search if query.case_sensitive else query.search.lower()
            needle_bytes = needle.encode("utf-8")
        else:
            needle_unicode_folded = query.search.casefold()

    field_pred = compile_field_predicate(query.field_expr)
    fmt = index.summary.detected_format
    matched: list[int] = []

    with index.path.open("rb") as fh:
        for idx in range(index.summary.line_count):
            raw = index._read_raw_with_handle(fh, idx)

            # Fast binary pre-check before JSON parsing
            if needle_bytes is not None:
                hay = raw if query.case_sensitive else raw.lower()
                if needle_bytes not in hay:
                    continue
            elif needle_unicode_folded is not None:
                if needle_unicode_folded not in raw.decode("utf-8", errors="replace").casefold():
                    continue
            elif text_rx is not None:
                if not text_rx.search(raw.decode("utf-8", errors="replace")):
                    continue

            # If we only needed text/regex search, skip JSON parse!
            if not (query.malformed_only or query.errors_only or query.kind or allowed_kinds or field_pred):
                matched.append(idx)
                continue

            parsed = index.parse_raw(raw, idx)
            if query.malformed_only and not parsed["malformed"]:
                continue

            if field_pred is not None:
                if parsed["malformed"] or not field_pred(parsed["data"]):
                    continue

            if query.errors_only or query.kind or allowed_kinds:
                trace = normalize_trace_row(parsed["data"], idx + 1, fmt, parsed["malformed"])
                if query.errors_only and not trace["is_error"]:
                    continue
                if query.kind and trace["kind"] != query.kind:
                    continue
                if allowed_kinds and trace["kind"] not in allowed_kinds:
                    continue

            matched.append(idx)

    elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
    return matched, elapsed
