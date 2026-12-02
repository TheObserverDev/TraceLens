from __future__ import annotations

import json
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .indexer import JsonlIndex

MEDIA_BLOCK_TYPES = {"image", "image_url", "input_image", "media", "file_image"}


def _strip_media_recursive(obj: Any, stats: dict[str, int]) -> Any:
    if isinstance(obj, list):
        out = []
        for item in obj:
            if isinstance(item, dict) and str(item.get("type") or "").lower() in MEDIA_BLOCK_TYPES:
                ref = (
                    item.get("file_id")
                    or item.get("blob_id")
                    or (item.get("image_url", {}).get("url") if isinstance(item.get("image_url"), dict) else None)
                    or item.get("url")
                    or ""
                )
                ref_note = f" ({str(ref)[:60]})" if ref and not str(ref).startswith("data:") else ""
                stats["media_blocks_stripped"] += 1
                out.append({"type": "text", "text": f"[media removed by TraceLens repair{ref_note}]"})
            else:
                out.append(_strip_media_recursive(item, stats))
        return out
    if isinstance(obj, dict):
        # Also catch inline data:image/... base64 strings
        new_dict: dict[str, Any] = {}
        for k, v in obj.items():
            if isinstance(v, str) and v.startswith("data:image/") and len(v) > 128:
                stats["media_blocks_stripped"] += 1
                new_dict[k] = "[media base64 removed by TraceLens repair]"
            else:
                new_dict[k] = _strip_media_recursive(v, stats)
        return new_dict
    return obj


def _prune_large_strings(obj: Any, max_chars: int, stats: dict[str, int], in_tool_context: bool = False) -> Any:
    if isinstance(obj, dict):
        row_type = str(obj.get("type") or "").lower()
        is_tool = in_tool_context or row_type in {
            "tool_result",
            "function_call_output",
            "custom_tool_call_output",
            "generic",
        }
        out: dict[str, Any] = {}
        for k, v in obj.items():
            child_tool = is_tool or k in {"output", "tool_result", "toolUseResult"}
            out[k] = _prune_large_strings(v, max_chars, stats, in_tool_context=child_tool)
        return out
    if isinstance(obj, list):
        return [_prune_large_strings(x, max_chars, stats, in_tool_context=in_tool_context) for x in obj]
    if isinstance(obj, str) and in_tool_context and len(obj) > max_chars:
        stats["tool_outputs_pruned"] += 1
        head = obj[:max_chars]
        omitted = len(obj) - max_chars
        return f"{head}\n... [truncated {omitted:,} chars by TraceLens repair]"
    return obj


def build_continuity_records(fmt: str, role: str, text: str) -> list[dict[str, Any]]:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_ms = int(time.time() * 1000)
    uid = uuid.uuid4().hex

    if fmt == "kimi_code":
        msg_obj = {"role": role, "content": [{"type": "text", "text": text}]}
        return [
            {
                "type": "agent.message.appended",
                "time": now_ms,
                "kind": "continuity_inject",
                "message": {"message": msg_obj},
            },
            {
                "type": "context.append_message",
                "agentId": "main",
                "time": now_ms,
                "message": msg_obj,
            },
        ]
    if fmt == "claude_code":
        return [
            {
                "uuid": uid,
                "parentUuid": None,
                "sessionId": "tracelens-continuity",
                "type": role if role in {"user", "assistant"} else "user",
                "timestamp": now_iso,
                "message": {"role": role, "content": [{"type": "text", "text": text}]},
            }
        ]
    if fmt == "codex":
        return [
            {
                "timestamp": now_iso,
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": role,
                    "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}],
                },
            }
        ]
    if fmt == "antigravity":
        return [
            {
                "step_index": 0,
                "source": "USER_EXPLICIT" if role == "user" else "MODEL",
                "type": "USER_INPUT" if role == "user" else "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": now_iso,
                "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>" if role == "user" else text,
            }
        ]
    if fmt == "pi":
        pi_msg: dict[str, Any] = {
            "role": role,
            "content": [{"type": "text", "text": text}],
            "timestamp": now_ms,
        }
        if role == "assistant":
            pi_msg.update(
                {
                    "api": "openai-completions",
                    "provider": "tracelens",
                    "model": "tracelens-injected",
                    "usage": {
                        "input": 0,
                        "output": 0,
                        "cacheRead": 0,
                        "cacheWrite": 0,
                        "reasoning": 0,
                        "totalTokens": 0,
                        "cost": {
                            "input": 0,
                            "output": 0,
                            "cacheRead": 0,
                            "cacheWrite": 0,
                            "total": 0,
                            "totalFromProvider": False,
                        },
                    },
                    "stopReason": "stop",
                }
            )
        return [
            {
                "type": "message",
                "id": uid[:8],
                "parentId": None,
                "timestamp": now_iso,
                "message": pi_msg,
            }
        ]
    return [{"role": role, "content": text, "timestamp": now_iso}]


def repair_jsonl(
    index: JsonlIndex,
    strip_media: bool = True,
    drop_malformed: bool = True,
    prune_tool_outputs_kb: int = 0,
    apply_in_place: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    stats = {
        "lines_in": index.summary.line_count,
        "lines_out": 0,
        "media_blocks_stripped": 0,
        "malformed_lines_dropped": 0,
        "tool_outputs_pruned": 0,
    }
    max_chars = prune_tool_outputs_kb * 1024 if prune_tool_outputs_kb > 0 else 0
    out_lines: list[str] = []

    for _idx, raw, parsed in index.iter_parsed():
        if parsed["malformed"]:
            if drop_malformed:
                stats["malformed_lines_dropped"] += 1
                continue
            out_lines.append(raw.decode("utf-8", errors="replace"))
            continue

        obj = parsed["data"]
        if strip_media:
            obj = _strip_media_recursive(obj, stats)
        if max_chars > 0:
            obj = _prune_large_strings(obj, max_chars, stats)

        out_lines.append(json.dumps(obj, ensure_ascii=False))

    stats["lines_out"] = len(out_lines)
    output_text = "\n".join(out_lines) + ("\n" if out_lines else "")
    bytes_before = index.summary.file_size_bytes
    bytes_after = len(output_text.encode("utf-8"))

    backup_path: str | None = None
    if apply_in_place:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        bak = index.path.with_name(f"{index.path.name}.bak.{stamp}-{uuid.uuid4().hex[:4]}")
        shutil.copy2(index.path, bak)
        backup_path = str(bak)
        tmp_out = index.path.with_name(f"{index.path.name}.tmp.{uuid.uuid4().hex[:8]}")
        tmp_out.write_text(output_text, encoding="utf-8")
        tmp_out.replace(index.path)
        index.rebuild()

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "file_name": index.summary.file_name,
        "bytes_before": bytes_before,
        "bytes_after": bytes_after,
        "bytes_saved": max(0, bytes_before - bytes_after),
        "applied_in_place": apply_in_place,
        "backup_path": backup_path,
        "elapsed_ms": elapsed_ms,
        "stats": stats,
        "repaired_content": None if apply_in_place else output_text,
    }


def _parse_raw_jsonl_block(text: str) -> list[dict[str, Any]] | None:
    """If every non-empty line is a valid JSON object, return them for verbatim splice."""
    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        return None
    parsed: list[dict[str, Any]] = []
    for ln in raw_lines:
        if not ln.startswith("{"):
            return None
        try:
            obj = json.loads(ln)
        except Exception:
            return None
        if not isinstance(obj, dict):
            return None
        parsed.append(obj)
    return parsed


def _link_pi_tree(existing_lines: list[str], insert_at: int, records: list[dict[str, Any]]) -> list[str]:
    """Chain parentId across injected Pi v3 tree entries, inherit provider/model, and re-link the following entry."""
    prev_id: str | None = None
    last_api: str | None = None
    last_provider: str | None = None
    last_model: str | None = None
    for i in range(insert_at - 1, -1, -1):
        try:
            obj = json.loads(existing_lines[i])
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if prev_id is None and obj.get("type") != "session" and isinstance(obj.get("id"), str):
            prev_id = obj["id"]
        if last_model is None:
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else None
            if msg and msg.get("role") == "assistant" and isinstance(msg.get("model"), str):
                last_model = msg["model"]
                last_provider = msg.get("provider") if isinstance(msg.get("provider"), str) else None
                last_api = msg.get("api") if isinstance(msg.get("api"), str) else None
            elif obj.get("type") == "model_change" and isinstance(obj.get("modelId"), str):
                last_model = obj["modelId"]
                last_provider = obj.get("provider") if isinstance(obj.get("provider"), str) else None
        if prev_id is not None and last_model is not None:
            break

    cur_parent = prev_id
    for rec in records:
        rec["parentId"] = cur_parent
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else None
        if msg and msg.get("role") == "assistant" and last_model:
            msg["model"] = last_model
            if last_provider:
                msg["provider"] = last_provider
            if last_api:
                msg["api"] = last_api
        if isinstance(rec.get("id"), str):
            cur_parent = rec["id"]

    updated_existing = list(existing_lines)
    if insert_at < len(updated_existing) and cur_parent is not None:
        try:
            nxt = json.loads(updated_existing[insert_at])
            if isinstance(nxt, dict) and nxt.get("type") != "session" and nxt.get("parentId") == prev_id:
                nxt["parentId"] = cur_parent
                updated_existing[insert_at] = json.dumps(nxt, ensure_ascii=False)
        except Exception:
            pass
    return updated_existing


def _link_claude_tree(existing_lines: list[str], insert_at: int, records: list[dict[str, Any]]) -> list[str]:
    """Chain parentUuid + inherit real sessionId across injected Claude Code entries and re-link the following entry."""
    prev_uuid: str | None = None
    session_id: str | None = None
    for i in range(insert_at - 1, -1, -1):
        try:
            obj = json.loads(existing_lines[i])
        except Exception:
            continue
        if isinstance(obj, dict):
            if session_id is None and isinstance(obj.get("sessionId"), str) and obj["sessionId"]:
                session_id = obj["sessionId"]
            if prev_uuid is None and isinstance(obj.get("uuid"), str) and obj["uuid"]:
                prev_uuid = obj["uuid"]
            if prev_uuid is not None and session_id is not None:
                break

    cur_parent = prev_uuid
    for rec in records:
        if session_id:
            rec["sessionId"] = session_id
        rec["parentUuid"] = cur_parent
        if isinstance(rec.get("uuid"), str):
            cur_parent = rec["uuid"]

    updated_existing = list(existing_lines)
    if insert_at < len(updated_existing) and cur_parent is not None:
        try:
            nxt = json.loads(updated_existing[insert_at])
            if isinstance(nxt, dict) and nxt.get("parentUuid") == prev_uuid:
                nxt["parentUuid"] = cur_parent
                updated_existing[insert_at] = json.dumps(nxt, ensure_ascii=False)
        except Exception:
            pass
    return updated_existing


def inject_continuity(
    index: JsonlIndex,
    role: str,
    text: str,
    target_format: str | None = None,
    position: str = "end",
    line_no: int | None = None,
    apply_in_place: bool = False,
) -> dict[str, Any]:
    if position not in {"end", "before", "after"}:
        raise ValueError(f"Invalid position: {position}. Use 'end', 'before', or 'after'.")
    if position in {"before", "after"}:
        if line_no is None or line_no < 1 or line_no > max(1, index.summary.line_count):
            raise ValueError(f"line_no must be between 1 and {max(1, index.summary.line_count)}")

    raw_records = _parse_raw_jsonl_block(text)
    if raw_records is not None:
        fmt = "raw_jsonl"
        records = raw_records
    else:
        fmt = target_format or index.summary.detected_format
        records = build_continuity_records(fmt, role, text)

    existing_lines_for_tree: list[str] | None = None
    if fmt in {"pi", "claude_code"}:
        raw_existing = index.path.read_text(encoding="utf-8", errors="replace").splitlines()
        if position == "end":
            tree_insert_at = len(raw_existing)
        else:
            assert line_no is not None
            tree_insert_at = max(0, min(len(raw_existing), (line_no - 1) if position == "before" else line_no))
        if fmt == "pi":
            existing_lines_for_tree = _link_pi_tree(raw_existing, tree_insert_at, records)
        else:
            existing_lines_for_tree = _link_claude_tree(raw_existing, tree_insert_at, records)

    injected_lines = [json.dumps(r, ensure_ascii=False) for r in records]
    injected_blob = "\n".join(injected_lines) + "\n"

    backup_path: str | None = None
    if apply_in_place:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        bak = index.path.with_name(f"{index.path.name}.bak.{stamp}-{uuid.uuid4().hex[:4]}")
        shutil.copy2(index.path, bak)
        backup_path = str(bak)

        if position == "end" and existing_lines_for_tree is None:
            needs_nl = False
            if index.path.stat().st_size > 0:
                with index.path.open("rb") as fh:
                    fh.seek(-1, 2)
                    needs_nl = fh.read(1) != b"\n"
            with index.path.open("a", encoding="utf-8") as fh:
                if needs_nl:
                    fh.write("\n")
                fh.write(injected_blob)
            index.refresh()
        else:
            existing_lines = (
                existing_lines_for_tree
                if existing_lines_for_tree is not None
                else index.path.read_text(encoding="utf-8", errors="replace").splitlines()
            )
            if position == "end":
                insert_at = len(existing_lines)
            else:
                assert line_no is not None
                insert_at = (line_no - 1) if position == "before" else line_no
                insert_at = max(0, min(len(existing_lines), insert_at))
            merged = existing_lines[:insert_at] + injected_lines + existing_lines[insert_at:]
            tmp_out = index.path.with_name(f"{index.path.name}.tmp.{uuid.uuid4().hex[:8]}")
            tmp_out.write_text("\n".join(merged) + "\n", encoding="utf-8")
            tmp_out.replace(index.path)
            index.rebuild()

    return {
        "format": fmt,
        "position": position,
        "line_no": line_no,
        "records_count": len(records),
        "applied_in_place": apply_in_place,
        "backup_path": backup_path,
        "preview_jsonl": injected_blob,
        "new_line_count": index.summary.line_count,
    }


_THINKING_BLOCK_TYPES = {"thinking", "reasoning", "thought", "think", "redacted_thinking"}
_TOOL_BLOCK_TYPES = {"tool_use", "tool_call", "toolcall", "tool_result", "toolresult", "function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output"}


def _strip_content_blocks(
    blocks: list[Any],
    include_text: bool,
    include_thinking: bool,
    include_tool_calls: bool,
) -> list[Any]:
    out: list[Any] = []
    for item in blocks:
        if isinstance(item, dict):
            btype = str(item.get("type") or "").lower()
            if not include_thinking and btype in _THINKING_BLOCK_TYPES:
                continue
            if not include_tool_calls and btype in _TOOL_BLOCK_TYPES:
                continue
            if not include_text and btype in {"text", "input_text", "output_text"}:
                continue
        out.append(item)
    return out


def _strip_record_parts(
    obj: Any,
    include_text: bool = True,
    include_thinking: bool = True,
    include_tool_calls: bool = True,
) -> Any | None:
    """Selectively strip response text, thinking/reasoning, or tool calls/outputs from a raw JSONL record.
    Returns None if the entire record is purely a stripped kind (e.g. standalone tool_result or thinking event).
    """
    if not isinstance(obj, dict):
        return obj
    if include_text and include_thinking and include_tool_calls:
        return obj

    rec = json.loads(json.dumps(obj))
    rtype = str(rec.get("type") or "").lower()
    role = str(rec.get("role") or "").lower()

    # Drop standalone tool-only or thinking-only rows when unchecked
    if not include_tool_calls and (rtype in _TOOL_BLOCK_TYPES or role in {"tool", "toolresult"}):
        return None
    if not include_thinking and rtype in _THINKING_BLOCK_TYPES:
        return None

    # Handle nested payload (Codex) or message (Claude Code / Pi / Kimi)
    targets: list[dict[str, Any]] = [rec]
    if isinstance(rec.get("payload"), dict):
        ptype = str(rec["payload"].get("type") or "").lower()
        if not include_tool_calls and ptype in _TOOL_BLOCK_TYPES:
            return None
        if not include_thinking and ptype in _THINKING_BLOCK_TYPES:
            return None
        targets.append(rec["payload"])
    if isinstance(rec.get("message"), dict):
        m = rec["message"]
        m_role = str(m.get("role") or "").lower()
        if not include_tool_calls and m_role in {"tool", "toolresult"}:
            return None
        if isinstance(m.get("message"), dict):
            mm = m["message"]
            mm_role = str(mm.get("role") or "").lower()
            if not include_tool_calls and mm_role in {"tool", "toolresult"}:
                return None
            targets.append(mm)
        targets.append(m)

    for tgt in targets:
        if not include_thinking:
            for k in ("thinking", "reasoning", "reasoning_content", "thought"):
                tgt.pop(k, None)
        if not include_tool_calls:
            for k in ("tool_calls", "toolCalls", "tool_use", "tool_result", "toolUseResult"):
                tgt.pop(k, None)
        if not include_text:
            for k in ("text",):
                if isinstance(tgt.get(k), str):
                    tgt[k] = ""
            if isinstance(tgt.get("content"), str):
                tgt["content"] = ""
        if isinstance(tgt.get("content"), list):
            tgt["content"] = _strip_content_blocks(
                tgt["content"],
                include_text=include_text,
                include_thinking=include_thinking,
                include_tool_calls=include_tool_calls,
            )

    return rec


def splice_from_source(
    source_index: JsonlIndex,
    target_index: JsonlIndex,
    source_line_nos: list[int],
    position: str = "end",
    target_line_no: int | None = None,
    convert_schema: bool = False,
    include_text: bool = True,
    include_thinking: bool = True,
    include_tool_calls: bool = True,
) -> dict[str, Any]:
    if position not in {"end", "before", "after"}:
        raise ValueError(f"Invalid position: {position}. Use 'end', 'before', or 'after'.")
    if position in {"before", "after"}:
        if target_line_no is None or target_line_no < 1 or target_line_no > max(1, target_index.summary.line_count):
            raise ValueError(f"target_line_no must be between 1 and {max(1, target_index.summary.line_count)}")

    # Preserve requested order, deduplicate, and read raw or schema-converted lines from source
    seen: set[int] = set()
    ordered_lines: list[int] = []
    for ln in source_line_nos:
        if ln not in seen and 1 <= ln <= source_index.summary.line_count:
            seen.add(ln)
            ordered_lines.append(ln)
    if not ordered_lines:
        raise ValueError("No valid source line numbers provided")

    spliced_lines: list[str] = []
    converted_records: list[dict[str, Any]] = []
    target_fmt = target_index.summary.detected_format
    converted = False
    strip_active = not (include_text and include_thinking and include_tool_calls)

    for ln in ordered_lines:
        if convert_schema and source_index.summary.detected_format != target_fmt:
            row = source_index.get_row(ln - 1)
            tr = row["trace"]
            kind = tr["kind"]
            if kind in {"tool_call", "tool_result"} and not include_tool_calls:
                continue
            if kind == "thinking" and not include_thinking:
                continue
            parts: list[str] = []
            if include_text and tr.get("text") and kind not in {"tool_call", "tool_result", "thinking"}:
                parts.append(tr["text"])
            if include_thinking and tr.get("thinking"):
                parts.append(f"[Thinking]\n{tr['thinking']}")
            elif include_thinking and kind == "thinking" and tr.get("text"):
                parts.append(tr["text"])
            if include_tool_calls:
                if kind in {"tool_call", "tool_result"} and tr.get("text"):
                    parts.append(tr["text"])
                elif tr.get("tool_calls"):
                    parts.append(json.dumps(tr["tool_calls"], ensure_ascii=False))
            body = "\n\n".join(p for p in parts if p).strip()
            if not body:
                continue
            role = kind if kind in {"user", "assistant", "system"} else "user"
            recs = build_continuity_records(target_fmt, role, body)
            converted_records.extend(recs)
            converted = True
        else:
            raw = source_index.read_raw(ln - 1)
            if strip_active:
                try:
                    parsed_obj = json.loads(raw.decode("utf-8", errors="replace"))
                    cleaned = _strip_record_parts(
                        parsed_obj,
                        include_text=include_text,
                        include_thinking=include_thinking,
                        include_tool_calls=include_tool_calls,
                    )
                    if cleaned is None:
                        continue
                    if target_fmt in {"pi", "claude_code"}:
                        converted_records.append(cleaned)
                        converted = True
                    else:
                        spliced_lines.append(json.dumps(cleaned, ensure_ascii=False))
                except Exception:
                    spliced_lines.append(raw.decode("utf-8", errors="replace"))
            else:
                spliced_lines.append(raw.decode("utf-8", errors="replace"))

    if not spliced_lines and not converted_records:
        raise ValueError("All selected turns were empty after applying content strip filters")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    bak = target_index.path.with_name(f"{target_index.path.name}.bak.{stamp}-{uuid.uuid4().hex[:4]}")
    shutil.copy2(target_index.path, bak)

    existing_lines = target_index.path.read_text(encoding="utf-8", errors="replace").splitlines()
    if position == "end":
        insert_at = len(existing_lines)
    else:
        assert target_line_no is not None
        insert_at = (target_line_no - 1) if position == "before" else target_line_no
        insert_at = max(0, min(len(existing_lines), insert_at))

    if converted and converted_records:
        if target_fmt == "pi":
            existing_lines = _link_pi_tree(existing_lines, insert_at, converted_records)
        elif target_fmt == "claude_code":
            existing_lines = _link_claude_tree(existing_lines, insert_at, converted_records)
        spliced_lines = [json.dumps(rec, ensure_ascii=False) for rec in converted_records]

    merged = existing_lines[:insert_at] + spliced_lines + existing_lines[insert_at:]

    tmp_out = target_index.path.with_name(f"{target_index.path.name}.tmp.{uuid.uuid4().hex[:8]}")
    tmp_out.write_text("\n".join(merged) + "\n", encoding="utf-8")
    tmp_out.replace(target_index.path)
    target_index.rebuild()

    return {
        "spliced_count": len(spliced_lines),
        "converted": converted,
        "target_format": target_fmt,
        "position": position,
        "target_line_no": target_line_no,
        "backup_path": str(bak),
        "new_line_count": target_index.summary.line_count,
    }


def delete_lines(index: JsonlIndex, line_nos: list[int]) -> dict[str, Any]:
    """Delete 1-based line numbers in-place with automatic .bak backup and Pi/Claude tree re-linking."""
    total = index.summary.line_count
    to_delete = {ln for ln in line_nos if 1 <= ln <= total}
    if not to_delete:
        raise ValueError(f"No valid line numbers to delete (file has {total} lines)")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    bak = index.path.with_name(f"{index.path.name}.bak.{stamp}-{uuid.uuid4().hex[:4]}")
    shutil.copy2(index.path, bak)

    existing_lines = index.path.read_text(encoding="utf-8", errors="replace").splitlines()
    fmt = index.summary.detected_format

    # Build parent re-linking map for tree-structured formats (Pi: id/parentId, Claude Code: uuid/parentUuid)
    relink_map: dict[str, str | None] = {}
    id_key = "id" if fmt == "pi" else ("uuid" if fmt == "claude_code" else None)
    parent_key = "parentId" if fmt == "pi" else ("parentUuid" if fmt == "claude_code" else None)
    if id_key and parent_key:
        for ln in sorted(to_delete):
            if ln - 1 < len(existing_lines):
                try:
                    obj = json.loads(existing_lines[ln - 1])
                    if isinstance(obj, dict) and isinstance(obj.get(id_key), str):
                        p_val = obj.get(parent_key)
                        # Follow chain in case multiple consecutive ancestors are deleted together
                        while isinstance(p_val, str) and p_val in relink_map:
                            p_val = relink_map[p_val]
                        relink_map[obj[id_key]] = p_val
                except Exception:
                    pass

    kept_lines: list[str] = []
    for idx0, raw_line in enumerate(existing_lines):
        if (idx0 + 1) in to_delete:
            continue
        if relink_map and parent_key:
            try:
                obj = json.loads(raw_line)
                if isinstance(obj, dict):
                    p_val = obj.get(parent_key)
                    if isinstance(p_val, str) and p_val in relink_map:
                        obj[parent_key] = relink_map[p_val]
                        raw_line = json.dumps(obj, ensure_ascii=False)
            except Exception:
                pass
        kept_lines.append(raw_line)

    tmp_out = index.path.with_name(f"{index.path.name}.tmp.{uuid.uuid4().hex[:8]}")
    tmp_out.write_text(("\n".join(kept_lines) + "\n") if kept_lines else "", encoding="utf-8")
    tmp_out.replace(index.path)
    index.rebuild()

    return {
        "format": fmt,
        "deleted_count": len(to_delete),
        "deleted_lines": sorted(to_delete),
        "backup_path": str(bak),
        "new_line_count": index.summary.line_count,
    }
