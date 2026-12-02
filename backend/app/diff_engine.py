from __future__ import annotations

import time
from typing import Any

from .indexer import JsonlIndex


def _resolve_key(data: Any, key_path: str) -> str | None:
    if not isinstance(data, dict):
        return None
    cur: Any = data
    for part in key_path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    if cur is None:
        return None
    return str(cur)


def compute_json_diff(left: Any, right: Any, prefix: str = "", max_diffs: int = 100) -> list[dict[str, Any]]:
    diffs: list[dict[str, Any]] = []

    def _walk(a: Any, b: Any, path: str) -> None:
        if len(diffs) >= max_diffs:
            return
        if type(a) is not type(b):
            diffs.append({"path": path or "$", "change": "modified", "left": a, "right": b})
            return
        if isinstance(a, dict):
            all_keys = sorted(set(a.keys()) | set(b.keys()))
            for k in all_keys:
                child_path = f"{path}.{k}" if path else str(k)
                if k not in a:
                    diffs.append({"path": child_path, "change": "added", "left": None, "right": b[k]})
                elif k not in b:
                    diffs.append({"path": child_path, "change": "removed", "left": a[k], "right": None})
                else:
                    _walk(a[k], b[k], child_path)
                if len(diffs) >= max_diffs:
                    return
            return
        if isinstance(a, list):
            max_len = max(len(a), len(b))
            for i in range(max_len):
                child_path = f"{path}[{i}]"
                if i >= len(a):
                    diffs.append({"path": child_path, "change": "added", "left": None, "right": b[i]})
                elif i >= len(b):
                    diffs.append({"path": child_path, "change": "removed", "left": a[i], "right": None})
                else:
                    _walk(a[i], b[i], child_path)
                if len(diffs) >= max_diffs:
                    return
            return
        if a != b:
            diffs.append({"path": path or "$", "change": "modified", "left": a, "right": b})

    _walk(left, right, prefix)
    return diffs


def diff_jsonl(
    left_index: JsonlIndex,
    right_index: JsonlIndex,
    key_field: str | None = None,
    only_changed: bool = False,
    limit: int = 500,
    offset: int = 0,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    entries: list[dict[str, Any]] = []
    counts = {"same": 0, "modified": 0, "added": 0, "removed": 0}

    if key_field and key_field.strip():
        key_field = key_field.strip()
        left_map: dict[str, dict[str, Any]] = {}
        left_order: list[str] = []
        left_seen: dict[str, int] = {}
        for idx, _raw, parsed in left_index.iter_parsed():
            base_k = _resolve_key(parsed["data"], key_field) or f"__line_{idx + 1}"
            cnt = left_seen.get(base_k, 0) + 1
            left_seen[base_k] = cnt
            k = base_k if cnt == 1 else f"{base_k}#{cnt}"
            left_map[k] = parsed
            left_order.append(k)

        right_map: dict[str, dict[str, Any]] = {}
        right_order: list[str] = []
        right_seen: dict[str, int] = {}
        for idx, _raw, parsed in right_index.iter_parsed():
            base_k = _resolve_key(parsed["data"], key_field) or f"__line_{idx + 1}"
            cnt = right_seen.get(base_k, 0) + 1
            right_seen[base_k] = cnt
            k = base_k if cnt == 1 else f"{base_k}#{cnt}"
            right_map[k] = parsed
            right_order.append(k)

        seen: set[str] = set()
        ordered_keys: list[str] = []
        for k in left_order + right_order:
            if k not in seen:
                seen.add(k)
                ordered_keys.append(k)

        for k in ordered_keys:
            l_row = left_map.get(k)
            r_row = right_map.get(k)
            if l_row is None and r_row is not None:
                status = "added"
                field_diffs = []
            elif r_row is None and l_row is not None:
                status = "removed"
                field_diffs = []
            else:
                assert l_row is not None and r_row is not None
                field_diffs = compute_json_diff(l_row["data"], r_row["data"])
                status = "modified" if field_diffs else "same"
            counts[status] += 1
            if only_changed and status == "same":
                continue
            entries.append(
                {
                    "key": k,
                    "left_line": l_row["line_no"] if l_row else None,
                    "right_line": r_row["line_no"] if r_row else None,
                    "status": status,
                    "field_diffs": field_diffs,
                    "left": l_row["data"] if l_row else None,
                    "right": r_row["data"] if r_row else None,
                }
            )
    else:
        max_rows = max(left_index.summary.line_count, right_index.summary.line_count)
        with left_index.path.open("rb") as lfh, right_index.path.open("rb") as rfh:
            for idx in range(max_rows):
                l_row = (
                    left_index.parse_raw(left_index._read_raw_with_handle(lfh, idx), idx)
                    if idx < left_index.summary.line_count
                    else None
                )
                r_row = (
                    right_index.parse_raw(right_index._read_raw_with_handle(rfh, idx), idx)
                    if idx < right_index.summary.line_count
                    else None
                )
                if l_row is None and r_row is not None:
                    status = "added"
                    field_diffs = []
                elif r_row is None and l_row is not None:
                    status = "removed"
                    field_diffs = []
                else:
                    assert l_row is not None and r_row is not None
                    field_diffs = compute_json_diff(l_row["data"], r_row["data"])
                    status = "modified" if field_diffs else "same"
                counts[status] += 1
                if only_changed and status == "same":
                    continue
                entries.append(
                    {
                        "key": f"Line {idx + 1}",
                        "left_line": l_row["line_no"] if l_row else None,
                        "right_line": r_row["line_no"] if r_row else None,
                        "status": status,
                        "field_diffs": field_diffs,
                        "left": l_row["data"] if l_row else None,
                        "right": r_row["data"] if r_row else None,
                    }
                )

    total_entries = len(entries)
    sliced = entries[offset : offset + limit]
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "left_file": left_index.summary.file_name,
        "right_file": right_index.summary.file_name,
        "key_field": key_field or None,
        "counts": counts,
        "total_entries": total_entries,
        "offset": offset,
        "limit": limit,
        "elapsed_ms": elapsed_ms,
        "entries": sliced,
    }
