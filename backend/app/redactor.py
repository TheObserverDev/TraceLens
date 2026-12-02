from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from typing import Any

REDACTION_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("api_key", re.compile(r"\bsk-(?:proj-|ant-api\d+-)?[A-Za-z0-9_\-]{16,}\b"), "[REDACTED_API_KEY]"),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b"), "[REDACTED_GOOGLE_KEY]"),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    ("bearer_token", re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED_TOKEN]"),
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    ("windows_user_path", re.compile(r"(?i)([A-Z]:\\Users\\)[^\\/\s\"']+"), r"\1[USER]"),
    ("unix_user_path", re.compile(r"(/(?:Users|home)/)[^/\s\"']+"), r"\1[USER]"),
]


def redact_text(text: str, stats: Counter[str] | None = None) -> str:
    out = text
    for label, rx, repl in REDACTION_PATTERNS:
        out, n = rx.subn(repl, out)
        if n > 0 and stats is not None:
            stats[label] += n
    return out


def redact_obj(obj: Any, stats: Counter[str] | None = None) -> Any:
    if isinstance(obj, str):
        return redact_text(obj, stats)
    if isinstance(obj, list):
        return [redact_obj(item, stats) for item in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v, stats) for k, v in obj.items()}
    return obj


def export_rows(
    rows: list[dict[str, Any]],
    export_format: str = "jsonl",
    redact: bool = True,
    source_name: str = "trace.jsonl",
) -> tuple[str, str, dict[str, int]]:
    stats: Counter[str] = Counter()
    processed_rows: list[dict[str, Any]] = []

    for row in rows:
        if redact:
            new_row = dict(row)
            if new_row.get("data") is not None:
                new_row["data"] = redact_obj(new_row["data"], stats)
            if new_row.get("raw") is not None:
                new_row["raw"] = redact_text(new_row["raw"], stats)
            if new_row.get("trace") is not None:
                new_row["trace"] = redact_obj(new_row["trace"], stats)
            processed_rows.append(new_row)
        else:
            processed_rows.append(row)

    fmt = export_format.lower()
    if fmt == "jsonl":
        lines: list[str] = []
        for r in processed_rows:
            if r["malformed"]:
                lines.append(r.get("raw") or "")
            else:
                lines.append(json.dumps(r["data"], ensure_ascii=False))
        return "\n".join(lines) + ("\n" if lines else ""), "application/x-ndjson", dict(stats)

    if fmt == "csv":
        buf = io.StringIO()
        all_keys: list[str] = []
        seen: set[str] = {"line_no", "malformed"}
        for r in processed_rows:
            if isinstance(r["data"], dict):
                for k in r["data"].keys():
                    col = f"data_{k}" if k in {"line_no", "malformed"} else k
                    if col not in seen:
                        seen.add(col)
                        all_keys.append(col)
        fieldnames = ["line_no", "malformed", *all_keys]
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        for r in processed_rows:
            rec: dict[str, Any] = {"line_no": r["line_no"], "malformed": r["malformed"]}
            if isinstance(r["data"], dict):
                for col in all_keys:
                    src_key = col[5:] if (col in {"data_line_no", "data_malformed"} and col[5:] in r["data"]) else col
                    val = r["data"].get(src_key)
                    rec[col] = json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else val
            writer.writerow(rec)
        return buf.getvalue(), "text/csv", dict(stats)

    if fmt == "md":
        md_lines = [
            f"# TraceLens Export — `{source_name}`",
            "",
            f"- **Rows exported:** {len(processed_rows)}",
            f"- **Secret/PII redaction:** {'Enabled' if redact else 'Disabled'}",
        ]
        if redact and stats:
            summary_bits = ", ".join(f"{k}: {v}" for k, v in sorted(stats.items()))
            md_lines.append(f"- **Redactions applied:** {summary_bits}")
        md_lines.append("")
        for r in processed_rows:
            tr = r.get("trace") or {}
            badge = f"[{tr.get('kind', 'event').upper()}]"
            actor = tr.get("actor", "event")
            ts = f" · `{tr['timestamp']}`" if tr.get("timestamp") else ""
            md_lines.append(f"## Line {r['line_no']} {badge} `{actor}`{ts}")
            md_lines.append("")
            if r["malformed"]:
                md_lines.append(f"> Malformed JSON: `{r.get('error')}`")
                md_lines.append("```text")
                md_lines.append(r.get("raw") or "")
                md_lines.append("```")
            else:
                md_lines.append("```json")
                md_lines.append(json.dumps(r["data"], indent=2, ensure_ascii=False))
                md_lines.append("```")
            md_lines.append("")
        return "\n".join(md_lines), "text/markdown", dict(stats)

    raise ValueError(f"Unsupported export format: {export_format}")
