from __future__ import annotations

import bisect
import re
import time
from pathlib import Path
from typing import Any, Callable

from .filter_engine import FilterQuery, run_filter
from .indexer import JsonlIndex

_CJK_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")
_CODE_PUNCT_RE = re.compile(r"[{}\[\]();=<>]")
_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/][^\s\"'`<>|*?,\])]{3,160}|(?<![A-Za-z0-9_])/(?:Users|home|var|etc|opt|srv|tmp|mnt|workspace|app|src|backend|frontend)/[^\s\"'`<>|*?,\])]{2,160})"
)
_ARTIFACT_EXTS = {".md", ".html", ".htm", ".json", ".txt", ".png", ".jpg", ".jpeg", ".webp", ".pdf"}


def estimate_tokens(text: str) -> int:
    """Fast zero-dependency ~cl100k_base token estimator (matches frontend tokenEstimator.ts)."""
    if not text:
        return 0
    cjk_count = len(_CJK_RE.findall(text))
    other_len = max(0, len(text) - cjk_count)
    code_punct = len(_CODE_PUNCT_RE.findall(text))
    chars_per_tok = 3.3 if (other_len > 0 and (code_punct / other_len) > 0.05) else 4.0
    est = int(round(cjk_count * 1.5 + other_len / chars_per_tok))
    return max(1, est)


def _compact_row(row: dict[str, Any], max_chars: int) -> dict[str, Any]:
    trace = row["trace"]
    text = (trace["text"] or trace["summary"] or "")[:max_chars]
    return {
        "line_no": row["line_no"],
        "kind": trace["kind"],
        "actor": trace["actor"],
        "timestamp": trace["timestamp"],
        "text": text,
    }


def resolve_asymmetric_bounds(
    before: int | None,
    after: int | None,
    window: int,
    window_explicit: bool,
) -> tuple[int, int]:
    """Resolve (before, after) bounds with 100% backward-compatible window semantics."""
    w = min(50, max(0, int(window)))
    if before is None and after is None:
        return w, w
    fallback = w if window_explicit else 0
    b = min(50, max(0, int(before))) if before is not None else fallback
    a = min(50, max(0, int(after))) if after is not None else fallback
    return b, a


def expand_context_around_hits(
    idx: JsonlIndex,
    kind_indices: list[int],
    hit_indices: list[int],
    *,
    before: int = 0,
    after: int = 0,
    max_chars: int = 2000,
    max_rows: int = 200,
    tail_tokens: int | None = None,
) -> tuple[list[dict[str, Any]], int, bool]:
    """Expand search hits by [before, after] over kinds-filtered indices, merging overlaps cleanly."""
    max_c = min(10000, max(100, int(max_chars)))
    if not hit_indices or not kind_indices:
        return [], 0, False

    b = min(50, max(0, int(before)))
    a = min(50, max(0, int(after)))
    n_pool = len(kind_indices)

    ranges: list[tuple[int, int]] = []
    for h in hit_indices:
        pos = bisect.bisect_left(kind_indices, h)
        if pos >= n_pool or kind_indices[pos] != h:
            continue
        lo = max(0, pos - b)
        hi = min(n_pool - 1, pos + a)
        ranges.append((lo, hi))

    if not ranges:
        return [], 0, False

    ranges.sort()
    merged: list[list[int]] = [[ranges[0][0], ranges[0][1]]]
    for lo, hi in ranges[1:]:
        if lo <= merged[-1][1] + 1:
            if hi > merged[-1][1]:
                merged[-1][1] = hi
        else:
            merged.append([lo, hi])

    expanded_indices: list[int] = []
    for lo, hi in merged:
        expanded_indices.extend(kind_indices[lo : hi + 1])

    truncated = False
    cap = max(1, int(max_rows))
    if len(expanded_indices) > cap:
        expanded_indices = expanded_indices[:cap]
        truncated = True

    hit_set = set(hit_indices)
    rows = idx.get_rows_by_indices(expanded_indices)
    compact: list[dict[str, Any]] = []
    for r in rows:
        c = _compact_row(r, max_c)
        c["is_match"] = (r["line_no"] - 1) in hit_set
        compact.append(c)

    if tail_tokens is not None and int(tail_tokens) > 0:
        budget = min(128000, max(200, int(tail_tokens)))
        picked_rev: list[dict[str, Any]] = []
        used = 0
        for c in reversed(compact):
            cost = estimate_tokens(c["text"]) + 12
            if picked_rev and (used + cost) > budget:
                truncated = True
                break
            picked_rev.append(c)
            used += cost
        picked_rev.reverse()
        return picked_rev, used, truncated

    est_tok = sum(estimate_tokens(c["text"]) + 12 for c in compact)
    return compact, est_tok, truncated


def select_rows_window(
    idx: JsonlIndex,
    matched: list[int],
    *,
    offset: int = 0,
    limit: int = 25,
    tail: int | None = None,
    tail_tokens: int | None = None,
    around_line: int | None = None,
    window: int = 5,
    before: int | None = None,
    after: int | None = None,
    window_explicit: bool = False,
    max_chars: int = 2000,
) -> tuple[list[dict[str, Any]], int, str]:
    """Select compact rows using around_line, tail_tokens, tail, or offset/limit."""
    max_c = min(10000, max(100, int(max_chars)))
    if not matched:
        return [], 0, "empty"

    # Mode 1: around_line + symmetric window or asymmetric before/after (1-based line_no)
    if around_line is not None and int(around_line) >= 1:
        target_zero = int(around_line) - 1
        pos = bisect.bisect_left(matched, target_zero)
        if pos >= len(matched):
            pos = len(matched) - 1
        elif pos > 0 and abs(matched[pos - 1] - target_zero) < abs(matched[pos] - target_zero):
            pos = pos - 1
        b, a = resolve_asymmetric_bounds(before, after, window, window_explicit)
        lo = max(0, pos - b)
        hi = min(len(matched), pos + a + 1)
        rows = idx.get_rows_by_indices(matched[lo:hi])
        compact = [_compact_row(r, max_c) for r in rows]
        est_tok = sum(estimate_tokens(c["text"]) + 12 for c in compact)
        return compact, est_tok, "around_line"

    # Mode 2: tail_tokens (pack backwards up to token budget)
    if tail_tokens is not None and int(tail_tokens) > 0:
        budget = min(128000, max(200, int(tail_tokens)))
        # Inspect at most the last 400 matched rows to stay sub-50ms even on massive logs
        candidates = matched[-400:]
        rows = idx.get_rows_by_indices(candidates)
        picked_rev: list[dict[str, Any]] = []
        used = 0
        for r in reversed(rows):
            c = _compact_row(r, max_c)
            cost = estimate_tokens(c["text"]) + 12
            if picked_rev and (used + cost) > budget:
                break
            picked_rev.append(c)
            used += cost
        picked_rev.reverse()
        return picked_rev, used, "tail_tokens"

    # Mode 3: tail N
    if tail is not None and int(tail) > 0:
        t_n = min(100, max(1, int(tail)))
        rows = idx.get_rows_by_indices(matched[-t_n:])
        compact = [_compact_row(r, max_c) for r in rows]
        est_tok = sum(estimate_tokens(c["text"]) + 12 for c in compact)
        return compact, est_tok, "tail"

    # Mode 4: standard offset/limit
    off = max(0, int(offset))
    lim = min(100, max(1, int(limit)))
    rows = idx.get_rows_by_indices(matched[off : off + lim])
    compact = [_compact_row(r, max_c) for r in rows]
    est_tok = sum(estimate_tokens(c["text"]) + 12 for c in compact)
    return compact, est_tok, "page"


def search_all_sessions(
    query: str,
    *,
    sessions: list[dict[str, Any]],
    resolve_path: Callable[[str], str | Path],
    vendor: str = "",
    kinds: str = "user,assistant,error",
    regex: bool = False,
    max_per_session: int = 5,
    max_total: int = 40,
    max_chars: int = 400,
) -> dict[str, Any]:
    """Search across multiple discovered sessions in one fast local pass."""
    t0 = time.perf_counter()
    q_text = (query or "").strip()
    if not q_text:
        raise ValueError("query/search must be a non-empty string for cross-session search")

    per_sess = min(20, max(1, int(max_per_session)))
    cap_total = min(100, max(1, int(max_total)))
    max_c = min(4000, max(80, int(max_chars)))

    fq = FilterQuery(search=q_text, regex=bool(regex), kinds=kinds)
    hits: list[dict[str, Any]] = []
    sessions_scanned = 0
    sessions_matched = 0

    for s in sessions:
        raw_path = str(s.get("path") or "")
        if not raw_path:
            continue
        if vendor and str(s.get("vendor") or "") != vendor:
            continue
        try:
            resolved = resolve_path(raw_path)
            idx = JsonlIndex(resolved)
        except Exception:
            continue
        sessions_scanned += 1
        try:
            matched, _ms = run_filter(idx, fq)
        except ValueError:
            raise
        except Exception:
            continue
        if not matched:
            continue
        sessions_matched += 1
        take = matched[-per_sess:]
        rows = idx.get_rows_by_indices(take)
        for r in reversed(rows):
            c = _compact_row(r, max_c)
            hits.append(
                {
                    "vendor": s.get("vendor", idx.summary.detected_format),
                    "title": s.get("title", ""),
                    "path": raw_path,
                    "line_no": c["line_no"],
                    "kind": c["kind"],
                    "actor": c["actor"],
                    "timestamp": c["timestamp"],
                    "text": c["text"],
                }
            )
            if len(hits) >= cap_total:
                break
        if len(hits) >= cap_total:
            break

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "query": q_text,
        "vendor": vendor,
        "sessions_scanned": sessions_scanned,
        "sessions_matched": sessions_matched,
        "total_hits": len(hits),
        "elapsed_ms": elapsed_ms,
        "hits": hits,
    }


def _extract_touched_files(idx: JsonlIndex, max_scan: int = 160, cap: int = 25) -> list[str]:
    total = idx.summary.line_count
    if total <= 0:
        return []
    start = max(0, total - max_scan)
    rows = idx.get_rows_by_indices(list(range(start, total)))
    seen: set[str] = set()
    found: list[str] = []

    def _add(candidate: str) -> None:
        cleaned = candidate.strip().rstrip(".,;:)'\"]")
        if len(cleaned) < 4 or cleaned.startswith("http://") or cleaned.startswith("https://"):
            return
        # Skip internal Antigravity step/transcript logs to keep handoff focused on project files
        low = cleaned.lower().replace("\\", "/")
        if "/.system_generated/" in low or "/.user_uploaded/" in low:
            return
        if low not in seen:
            seen.add(low)
            found.append(cleaned)

    for r in reversed(rows):
        data = r.get("data")
        if isinstance(data, dict):
            # Walk shallow/nested dicts for explicit path keys in tool calls
            stack: list[Any] = [data]
            depth = 0
            while stack and depth < 64:
                depth += 1
                cur = stack.pop()
                if isinstance(cur, dict):
                    for k, v in cur.items():
                        kl = str(k).lower()
                        if kl in {"path", "file_path", "filepath", "targetfile", "target_file", "absolute_path", "scriptpath"} and isinstance(v, str):
                            _add(v)
                        elif isinstance(v, (dict, list)):
                            stack.append(v)
                elif isinstance(cur, list):
                    for item in cur[:12]:
                        if isinstance(item, (dict, list)):
                            stack.append(item)
        txt = r["trace"].get("text") or ""
        if txt:
            for m in _PATH_RE.findall(txt[:4000]):
                _add(m)
        if len(found) >= cap:
            break
    return found[:cap]


def _discover_sibling_artifacts(session_path: Path, cap: int = 15) -> list[str]:
    try:
        p = session_path.resolve()
        # Antigravity layout: .../brain/<conv-id>/.system_generated/logs/transcript.jsonl
        if p.parent.name == "logs" and p.parent.parent.name == ".system_generated":
            brain_dir = p.parent.parent.parent
            if brain_dir.is_dir():
                items: list[tuple[float, str]] = []
                for child in brain_dir.iterdir():
                    if child.is_file() and child.suffix.lower() in _ARTIFACT_EXTS:
                        try:
                            items.append((child.stat().st_mtime, str(child)))
                        except OSError:
                            pass
                items.sort(key=lambda x: x[0], reverse=True)
                return [x[1] for x in items[:cap]]
    except Exception:
        pass
    return []


def export_handoff_packet(
    idx: JsonlIndex,
    *,
    max_tokens: int = 8000,
    max_chars_per_turn: int = 2400,
    include_artifacts: bool = True,
    source_label: str = "",
) -> dict[str, Any]:
    """Generate a deterministic, token-budgeted Markdown handoff packet with zero LLM summarization."""
    budget = min(64000, max(600, int(max_tokens)))
    max_c = min(10000, max(200, int(max_chars_per_turn)))

    touched = _extract_touched_files(idx)
    artifacts = _discover_sibling_artifacts(idx.path) if include_artifacts else []

    header_lines = [
        "# Session Handoff Packet",
        f"- **Source:** `{source_label or str(idx.path)}`",
        f"- **Format:** `{idx.summary.detected_format}` | **Total lines:** `{idx.summary.line_count}`",
    ]
    meta_block = "\n".join(header_lines)
    if touched:
        meta_block += "\n\n## Touched / Referenced Files\n" + "\n".join(f"- `{p}`" for p in touched)
    if artifacts:
        meta_block += "\n\n## Session Artifacts\n" + "\n".join(f"- `{a}`" for a in artifacts)

    meta_tokens = estimate_tokens(meta_block) + 40
    turn_budget = max(300, budget - meta_tokens)

    matched, _ms = run_filter(idx, FilterQuery(kinds="user,assistant"))
    turns, turn_tokens, _mode = select_rows_window(
        idx,
        matched,
        tail_tokens=turn_budget,
        max_chars=max_c,
    )

    ts_first = next((t["timestamp"] for t in turns if t.get("timestamp")), "")
    ts_last = next((t["timestamp"] for t in reversed(turns) if t.get("timestamp")), "")
    span = f"{ts_first} -> {ts_last}" if (ts_first and ts_last and ts_first != ts_last) else (ts_last or ts_first or "n/a")

    out_parts = [
        "# Session Handoff Packet",
        f"- **Source:** `{source_label or str(idx.path)}`",
        f"- **Format:** `{idx.summary.detected_format}` | **Total lines:** `{idx.summary.line_count}` | **Included turns:** `{len(turns)}`",
        f"- **Time span:** `{span}`",
    ]
    if touched:
        out_parts.append("\n## Touched / Referenced Files\n" + "\n".join(f"- `{p}`" for p in touched))
    if artifacts:
        out_parts.append("\n## Session Artifacts\n" + "\n".join(f"- `{a}`" for a in artifacts))

    out_parts.append("\n## Recent Conversation (Clean, Tool-Noise Stripped)")
    for t in turns:
        role = str(t["kind"]).upper()
        ts = f" · {t['timestamp']}" if t.get("timestamp") else ""
        out_parts.append(f"\n**[{role} · #{t['line_no']}{ts}]**\n{t['text']}")

    markdown = "\n".join(out_parts).strip() + "\n"
    est_total = estimate_tokens(markdown)

    return {
        "format": idx.summary.detected_format,
        "total_lines": idx.summary.line_count,
        "turns_included": len(turns),
        "est_tokens": est_total,
        "touched_files": touched,
        "artifacts": artifacts,
        "markdown": markdown,
    }
