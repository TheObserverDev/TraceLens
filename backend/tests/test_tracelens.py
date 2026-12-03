from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.diff_engine import diff_jsonl
from app.filter_engine import FilterQuery, run_filter
from app.indexer import JsonlIndex
from app.main import app
from app.redactor import export_rows, redact_text


def _write_jsonl(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_indexer_handles_crlf_utf8_and_malformed(tmp_path: Path) -> None:
    p = tmp_path / "mixed.jsonl"
    p.write_bytes(
        b'{"id": 1, "msg": "hello \xe2\x9c\x93"}\r\n'
        b"\r\n"
        b"{broken json here\r\n"
        b'{"id": 2, "msg": "world", "status": 500}\r\n'
    )
    idx = JsonlIndex(p)
    assert idx.summary.line_count == 3
    assert idx.summary.malformed_count == 1

    r0 = idx.get_row(0)
    assert not r0["malformed"]
    assert r0["data"]["msg"] == "hello ✓"

    r1 = idx.get_row(1, include_raw=True)
    assert r1["malformed"] is True
    assert r1["raw"] == "{broken json here"

    r2 = idx.get_row(2)
    assert r2["data"]["status"] == 500
    assert r2["trace"]["is_error"] is True


def test_format_autodetection_claude_code(tmp_path: Path) -> None:
    p = _write_jsonl(
        tmp_path / "claude.jsonl",
        [
            json.dumps(
                {
                    "uuid": "u1",
                    "parentUuid": None,
                    "sessionId": "s1",
                    "type": "user",
                    "message": {"role": "user", "content": "Fix the bug"},
                }
            ),
            json.dumps(
                {
                    "uuid": "u2",
                    "parentUuid": "u1",
                    "sessionId": "s1",
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "name": "Bash", "input": {"cmd": "pytest"}}],
                        "usage": {"input_tokens": 120, "output_tokens": 45},
                    },
                }
            ),
        ],
    )
    idx = JsonlIndex(p)
    assert idx.summary.detected_format == "claude_code"
    row1 = idx.get_row(1)
    assert row1["trace"]["kind"] == "tool_call"
    assert row1["trace"]["tool_name"] == "Bash"
    assert row1["trace"]["tokens_in"] == 120
    assert row1["trace"]["tokens_out"] == 45


def test_format_autodetection_antigravity_transcript(tmp_path: Path) -> None:
    p = _write_jsonl(
        tmp_path / "transcript.jsonl",
        [
            json.dumps(
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "created_at": "2026-11-28T17:14:47Z",
                    "content": "<USER_REQUEST>\nHey Eni!\n</USER_REQUEST>\n<ADDITIONAL_METADATA>meta</ADDITIONAL_METADATA>",
                }
            ),
            json.dumps(
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 1200,
                    "output_tokens": 250,
                    "thinking": "Checking desk files.",
                    "content": "Ready to work, Alex!",
                    "tool_calls": [{"name": "read_file", "args": {"Path": "card.md"}}],
                }
            ),
            json.dumps(
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": "file contents here",
                }
            ),
        ],
    )
    idx = JsonlIndex(p)
    assert idx.summary.detected_format == "antigravity"
    r0 = idx.get_row(0)["trace"]
    assert r0["kind"] == "user"
    assert r0["text"] == "Hey Eni!"

    r1 = idx.get_row(1)["trace"]
    assert r1["kind"] == "assistant"
    assert r1["text"] == "Ready to work, Alex!"
    assert r1["thinking"] == "Checking desk files."
    assert r1["tokens_in"] == 1200
    assert r1["tool_calls"][0]["name"] == "read_file"

    r2 = idx.get_row(2)["trace"]
    assert r2["kind"] == "tool_result"


def test_format_autodetection_kimi_wire(tmp_path: Path) -> None:
    p = _write_jsonl(
        tmp_path / "wire.jsonl",
        [
            json.dumps({"type": "context.append_loop_event", "event": {"type": "step.begin", "step": 1}, "time": 1000}),
            json.dumps({"type": "context.append_loop_event", "event": {"type": "content.part", "part": {"type": "text", "text": "Hello back!"}}, "time": 1002}),
            json.dumps({"type": "agent.message.appended", "message": {"message": {"role": "assistant", "content": [{"type": "think", "think": "deep thought"}, {"type": "text", "text": "Hello back!"}]}}, "time": 1002}),
            json.dumps({"type": "agent.message.appended", "message": {"message": {"role": "user", "content": [{"type": "text", "text": "<system-reminder>stay read-only</system-reminder>"}]}}}),
            json.dumps({"type": "context.append_message", "message": {"role": "user", "content": [{"type": "text", "text": "mirror copy"}]}}),
            json.dumps({"type": "usage.record", "model": "kimi-code/kimi-for-coding", "usage": {"inputOther": 302, "output": 522, "inputCacheRead": 23808}}),
        ],
    )
    idx = JsonlIndex(p)
    assert idx.summary.detected_format == "kimi_code"
    assert idx.get_row(0)["trace"]["kind"] == "event"
    # Context mirror events stay as 'event' so Transcript view does not double turns
    assert idx.get_row(1)["trace"]["kind"] == "event"
    assert idx.get_row(4)["trace"]["kind"] == "event"
    # Canonical agent.message.appended carries both thinking and assistant text cleanly
    r2 = idx.get_row(2)["trace"]
    assert r2["kind"] == "assistant"
    assert r2["thinking"] == "deep thought"
    assert r2["text"] == "Hello back!"
    assert idx.get_row(3)["trace"]["kind"] == "system"
    st = idx.compute_stats()
    assert st["tokens_in"] == 302
    assert st["tokens_out"] == 522
    assert st["cache_read_tokens"] == 23808


def test_format_autodetection_codex_rollout(tmp_path: Path) -> None:
    p = _write_jsonl(
        tmp_path / "codex.jsonl",
        [
            json.dumps({"type": "turn_context", "payload": {"model": "gpt-5.6-sol"}}),
            json.dumps({"type": "response_item", "payload": {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Plan step"}]}}),
            json.dumps({"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "input": "pytest"}}),
            json.dumps({"type": "response_item", "payload": {"type": "custom_tool_call_output", "output": [{"type": "input_text", "text": "3 passed"}]}}),
            json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 1000, "output_tokens": 150, "cached_input_tokens": 700}}}}),
        ],
    )
    idx = JsonlIndex(p)
    assert idx.summary.detected_format == "codex"
    assert idx.get_row(1)["trace"]["kind"] == "thinking"
    assert idx.get_row(1)["trace"]["thinking"] == "Plan step"
    assert idx.get_row(2)["trace"]["kind"] == "tool_call"
    assert idx.get_row(2)["trace"]["tool_calls"][0]["name"] == "exec"
    assert idx.get_row(3)["trace"]["kind"] == "tool_result"
    assert idx.get_row(3)["trace"]["text"] == "3 passed"
    st = idx.compute_stats()
    assert st["tokens_in"] == 1000
    assert st["tokens_out"] == 150
    assert st["cache_read_tokens"] == 700
    assert "gpt-5.6-sol" in st["models"]


def test_filter_engine_queries(tmp_path: Path) -> None:
    p = _write_jsonl(
        tmp_path / "logs.jsonl",
        [
            json.dumps({"id": 1, "role": "user", "meta": {"latency": 12}, "msg": "start"}),
            json.dumps({"id": 2, "role": "assistant", "meta": {"latency": 450}, "status": 502, "msg": "upstream timeout"}),
            "{not valid json",
            json.dumps({"id": 3, "role": "assistant", "meta": {"latency": 80}, "status": 200, "msg": "ok"}),
        ],
    )
    idx = JsonlIndex(p)

    m, _ = run_filter(idx, FilterQuery(search="timeout"))
    assert m == [1]

    m, _ = run_filter(idx, FilterQuery(field_expr="meta.latency >= 100"))
    assert m == [1]

    m, _ = run_filter(idx, FilterQuery(field_expr="role == assistant"))
    assert m == [1, 3]

    m, _ = run_filter(idx, FilterQuery(malformed_only=True))
    assert m == [2]

    m, _ = run_filter(idx, FilterQuery(errors_only=True))
    assert m == [1, 2]

    m, _ = run_filter(idx, FilterQuery(kinds="user,assistant"))
    assert m == [0, 1, 3]

    with pytest.raises(ValueError):
        run_filter(idx, FilterQuery(search="[unclosed", regex=True))


def test_diff_engine_by_index_and_key(tmp_path: Path) -> None:
    left = _write_jsonl(
        tmp_path / "run_a.jsonl",
        [
            json.dumps({"step": "s1", "tool": "read", "ok": True}),
            json.dumps({"step": "s2", "tool": "edit", "ok": True, "tokens": 100}),
            json.dumps({"step": "s3", "tool": "test", "ok": False}),
        ],
    )
    right = _write_jsonl(
        tmp_path / "run_b.jsonl",
        [
            json.dumps({"step": "s1", "tool": "read", "ok": True}),
            json.dumps({"step": "s2", "tool": "edit", "ok": True, "tokens": 140}),
            json.dumps({"step": "s4", "tool": "lint", "ok": True}),
        ],
    )
    res = diff_jsonl(JsonlIndex(left), JsonlIndex(right), key_field="step", only_changed=True)
    assert res["counts"] == {"same": 1, "modified": 1, "added": 1, "removed": 1}
    assert res["total_entries"] == 3
    mod = [e for e in res["entries"] if e["key"] == "s2"][0]
    assert mod["field_diffs"] == [{"path": "tokens", "change": "modified", "left": 100, "right": 140}]


def test_redactor_catches_secrets_and_paths() -> None:
    sample = (
        "key=sk-proj-abc1234567890XYZ987654 "
        "gh=ghp_1234567890abcdef1234567890 "
        "goog=AIzaSyD-1234567890abcdefghijklmnop1234 "
        "aws=AKIAIOSFODNN7EXAMPLE "
        "auth=Bearer supersecrettoken.123 "
        "mail=alex@example.com "
        r"win=C:\Users\alex\secret.txt "
        "nix=/home/alex/code.py"
    )
    cleaned = redact_text(sample)
    assert "sk-proj-" not in cleaned
    assert "ghp_" not in cleaned
    assert "AIza" not in cleaned
    assert "AKIAIOSFODNN7EXAMPLE" not in cleaned
    assert "supersecrettoken" not in cleaned
    assert "alex@example.com" not in cleaned
    assert "C:\\Users\\alex" not in cleaned
    assert "/home/alex" not in cleaned
    assert "[REDACTED_API_KEY]" in cleaned
    assert "[USER]" in cleaned


def test_api_end_to_end_and_export(tmp_path: Path) -> None:
    p = _write_jsonl(
        tmp_path / "api.jsonl",
        [
            json.dumps({"id": 1, "role": "user", "content": r"Check C:\Users\alex\app.py"}),
            json.dumps({"id": 2, "role": "assistant", "content": "Using key sk-proj-secretvalue1234567890"}),
        ],
    )
    client = TestClient(app)
    opened = client.post("/api/files/open", json={"path": str(p)})
    assert opened.status_code == 200
    fid = opened.json()["file_id"]

    rows = client.get(f"/api/files/{fid}/rows", params={"limit": 10})
    assert rows.status_code == 200
    assert rows.json()["matched_lines"] == 2

    exp = client.post(f"/api/files/{fid}/export", json={"format": "md", "redact": True})
    assert exp.status_code == 200
    assert "sk-proj-secretvalue" not in exp.text
    assert "C:\\Users\\alex" not in exp.text
    assert int(exp.headers["X-TraceLens-Redactions"]) >= 2

    # Deleting a local-path session removes it from memory without deleting the original file
    closed = client.delete(f"/api/files/{fid}")
    assert closed.status_code == 200
    assert p.is_file()
    assert client.get(f"/api/files/{fid}/meta").status_code == 404

    # Uploading then deleting cleans up the temp copy on disk
    up = client.post("/api/files/upload", files={"file": ("temp.jsonl", b'{"ok": true}\n', "application/x-ndjson")})
    assert up.status_code == 200
    up_meta = up.json()
    up_path = Path(up_meta["file_path"])
    assert up_path.is_file()
    assert client.delete(f"/api/files/{up_meta['file_id']}").status_code == 200
    assert not up_path.exists()


def test_live_tail_refresh_and_stats(tmp_path: Path) -> None:
    p = _write_jsonl(
        tmp_path / "live.jsonl",
        [
            json.dumps({"role": "user", "content": "hi"}),
            json.dumps(
                {
                    "role": "assistant",
                    "model": "test-model",
                    "input_tokens": 500,
                    "output_tokens": 120,
                    "duration_ms": 200,
                    "tool_calls": [{"name": "read_file", "args": {}}],
                }
            ),
        ],
    )
    client = TestClient(app)
    fid = client.post("/api/files/open", json={"path": str(p)}).json()["file_id"]

    st1 = client.get(f"/api/files/{fid}/stats").json()
    assert st1["total_lines"] == 2
    assert st1["tokens_in"] == 500
    assert st1["tokens_out"] == 120
    assert st1["avg_duration_ms"] == 200.0
    assert st1["top_tools"][0]["name"] == "read_file"

    # Append a new error line and call /refresh (Live Tail)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"role": "assistant", "status": 500, "output_tokens": 30, "duration_ms": 400}) + "\n")

    ref = client.post(f"/api/files/{fid}/refresh").json()
    assert ref["added_lines"] == 1
    assert ref["line_count"] == 3

    st2 = client.get(f"/api/files/{fid}/stats").json()
    assert st2["total_lines"] == 3
    assert st2["error_count"] == 1
    assert st2["tokens_out"] == 150
    assert st2["max_duration_ms"] == 400.0

    st_tu = client.get(f"/api/files/{fid}/stats?tail_usage=5").json()
    assert "turn_usage" in st_tu and len(st_tu["turn_usage"]) == 2
    assert st_tu["turn_usage"][0]["tokens_in"] == 500
    assert st_tu["turn_usage"][1]["tokens_out"] == 30
    client.delete(f"/api/files/{fid}")


def test_session_manifest_persists_across_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.main as main_mod

    manifest = tmp_path / "sessions.json"
    monkeypatch.setattr(main_mod, "_MANIFEST_PATH", manifest)
    monkeypatch.setattr(main_mod, "_SESSIONS", {})

    p = _write_jsonl(tmp_path / "persist.jsonl", [json.dumps({"role": "user", "content": "still here"})])
    client = TestClient(app)
    fid = client.post("/api/files/open", json={"path": str(p)}).json()["file_id"]
    assert manifest.is_file()

    # Simulate server restart by clearing in-memory sessions and restoring from manifest
    main_mod._SESSIONS.clear()
    main_mod._restore_manifest()
    assert fid in main_mod._SESSIONS
    assert main_mod._SESSIONS[fid].summary.line_count == 1


def test_repair_media_strip_prune_and_continuity_inject(tmp_path: Path) -> None:
    p = _write_jsonl(
        tmp_path / "broken_session.jsonl",
        [
            json.dumps(
                {
                    "type": "agent.message.appended",
                    "message": {
                        "message": {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "Look at this screenshot"},
                                {"type": "image_url", "image_url": {"url": "blob://k3.deadblob123"}},
                            ],
                        }
                    },
                }
            ),
            "{truncated crash line",
            json.dumps({"type": "tool_result", "output": "X" * 20_000}),
        ],
    )
    client = TestClient(app)
    fid = client.post("/api/files/open", json={"path": str(p)}).json()["file_id"]

    # Dry-run preview does not alter file
    dry = client.post(
        f"/api/files/{fid}/repair",
        json={"strip_media": True, "drop_malformed": True, "prune_tool_outputs_kb": 4, "apply_in_place": False},
    )
    assert dry.status_code == 200
    d = dry.json()
    assert d["stats"]["media_blocks_stripped"] == 1
    assert d["stats"]["malformed_lines_dropped"] == 1
    assert d["stats"]["tool_outputs_pruned"] == 1
    assert d["backup_path"] is None

    # Apply in-place creates a byte-exact .bak and cleans the file
    applied = client.post(
        f"/api/files/{fid}/repair",
        json={"strip_media": True, "drop_malformed": True, "prune_tool_outputs_kb": 4, "apply_in_place": True},
    ).json()
    assert applied["applied_in_place"] is True
    assert Path(applied["backup_path"]).is_file()
    repaired_text = p.read_text(encoding="utf-8")
    assert "k3.deadblob123" in repaired_text or "[media removed by TraceLens repair" in repaired_text
    assert '"image_url"' not in repaired_text
    assert "{truncated crash line" not in repaired_text

    # Inject continuity turn into Kimi session at end
    inj = client.post(
        f"/api/files/{fid}/inject",
        json={"role": "user", "text": "Resuming after repair with full context.", "apply_in_place": True},
    )
    assert inj.status_code == 200
    assert inj.json()["format"] == "kimi_code"
    assert inj.json()["records_count"] == 2
    assert "Resuming after repair" in p.read_text(encoding="utf-8")

    # Inject mid-file before line 1 and verify exact placement + rebuilt index offsets
    mid = client.post(
        f"/api/files/{fid}/inject",
        json={"role": "system", "text": "Injected at very top", "position": "before", "line_no": 1, "apply_in_place": True},
    )
    assert mid.status_code == 200
    first_row = client.get(f"/api/files/{fid}/row/1").json()
    assert "Injected at very top" in (first_row["trace"]["text"] or "")

    # Paste raw multi-line JSONL -> auto-detected as raw_jsonl and spliced verbatim without re-wrapping
    raw_block = '{"role": "user", "content": "raw turn 1"}\n{"role": "assistant", "content": "raw turn 2"}'
    raw_res = client.post(
        f"/api/files/{fid}/inject",
        json={"role": "user", "text": raw_block, "position": "after", "line_no": 1, "apply_in_place": True},
    )
    assert raw_res.status_code == 200
    assert raw_res.json()["format"] == "raw_jsonl"
    assert raw_res.json()["records_count"] == 2
    assert client.get(f"/api/files/{fid}/row/2").json()["data"] == {"role": "user", "content": "raw turn 1"}
    assert client.get(f"/api/files/{fid}/row/3").json()["data"] == {"role": "assistant", "content": "raw turn 2"}
    client.delete(f"/api/files/{fid}")


def test_splice_multiple_blocks_between_files(tmp_path: Path) -> None:
    src = _write_jsonl(
        tmp_path / "source.jsonl",
        [
            json.dumps({"role": "user", "content": "src 1"}),
            json.dumps({"role": "assistant", "content": "src 2"}),
            json.dumps({"role": "user", "content": "src 3"}),
        ],
    )
    dst = _write_jsonl(
        tmp_path / "target.jsonl",
        [
            json.dumps({"role": "user", "content": "dst 1"}),
            json.dumps({"role": "assistant", "content": "dst 2"}),
        ],
    )
    client = TestClient(app)
    src_id = client.post("/api/files/open", json={"path": str(src)}).json()["file_id"]
    dst_id = client.post("/api/files/open", json={"path": str(dst)}).json()["file_id"]

    res = client.post(
        "/api/splice",
        json={
            "source_file_id": src_id,
            "target_file_id": dst_id,
            "source_line_nos": [1, 3],
            "position": "after",
            "target_line_no": 1,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["spliced_count"] == 2
    assert body["new_line_count"] == 4
    assert Path(body["backup_path"]).is_file()

    rows = client.get(f"/api/files/{dst_id}/rows").json()["rows"]
    assert [r["data"]["content"] for r in rows] == ["dst 1", "src 1", "src 3", "dst 2"]

    # Undo restores the target file byte-exact from the latest .bak
    undo = client.post(f"/api/files/{dst_id}/undo")
    assert undo.status_code == 200
    assert undo.json()["new_line_count"] == 2
    rows_after = client.get(f"/api/files/{dst_id}/rows").json()["rows"]
    assert [r["data"]["content"] for r in rows_after] == ["dst 1", "dst 2"]

    client.delete(f"/api/files/{src_id}")
    client.delete(f"/api/files/{dst_id}")


def test_cross_vendor_splice_converts_schema_and_kind_cache_fast(tmp_path: Path) -> None:
    claude_src = _write_jsonl(
        tmp_path / "claude_src.jsonl",
        [
            json.dumps({
                "uuid": "u1",
                "parentUuid": None,
                "sessionId": "s1",
                "type": "user",
                "message": {"role": "user", "content": "Migrate this context"},
            }),
        ],
    )
    kimi_dst = _write_jsonl(
        tmp_path / "kimi_dst.jsonl",
        [
            json.dumps({"type": "metadata", "protocol_version": "1.0"}),
            json.dumps({
                "type": "agent.message.appended",
                "message": {"message": {"role": "assistant", "content": [{"type": "text", "text": "Existing reply"}]}},
            }),
        ],
    )
    client = TestClient(app)
    s_id = client.post("/api/files/open", json={"path": str(claude_src)}).json()["file_id"]
    d_id = client.post("/api/files/open", json={"path": str(kimi_dst)}).json()["file_id"]

    res = client.post(
        "/api/splice",
        json={
            "source_file_id": s_id,
            "target_file_id": d_id,
            "source_line_nos": [1],
            "position": "end",
            "convert_schema": True,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["converted"] is True
    assert body["target_format"] == "kimi_code"
    assert body["spliced_count"] == 2  # canonical + context mirror for Kimi

    # Verify cached kind filter returns the converted turn cleanly
    rows = client.get(f"/api/files/{d_id}/rows", params={"kinds": "user,assistant"}).json()
    texts = [r["trace"]["text"] for r in rows["rows"]]
    assert "Existing reply" in texts
    assert "Migrate this context" in texts

    # Verify /api/discover responds cleanly
    disc = client.get("/api/discover", params={"limit": 5})
    assert disc.status_code == 200
    assert isinstance(disc.json(), list)

    # Verify /api/artifacts responds cleanly
    arts = client.get("/api/artifacts", params={"limit": 5})
    assert arts.status_code == 200
    assert isinstance(arts.json(), list)

    client.delete(f"/api/files/{s_id}")
    client.delete(f"/api/files/{d_id}")


def test_custom_artifact_folders_and_html_kind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.main as main_mod

    folders_manifest = tmp_path / "artifact_folders.json"
    monkeypatch.setattr(main_mod, "_ARTIFACT_FOLDERS_PATH", folders_manifest)

    proj = tmp_path / "NAS Rack"
    proj.mkdir()
    (proj / "rack-design.html").write_text("<html><body><h1>Rack</h1></body></html>", encoding="utf-8")
    (proj / "HANDOFF.md").write_text("# Handoff\nDetails", encoding="utf-8")
    snap_dir = proj / "records" / "controlled-diff" / "before"
    snap_dir.mkdir(parents=True)
    (snap_dir / "rack-design.html").write_text("<html><body><h1>Old Snapshot</h1></body></html>", encoding="utf-8")

    client = TestClient(app)
    added = client.post("/api/artifacts/folders", json={"path": str(proj)})
    assert added.status_code == 200
    assert str(proj.resolve()) in added.json()

    items = client.get("/api/artifacts", params={"vendor": "custom", "query": "rack-design.html"}).json()
    assert len(items) == 2
    # Canonical root file must rank ahead of nested controlled-diff/before snapshot
    assert Path(items[0]["path"]).resolve() == (proj / "rack-design.html").resolve()
    assert items[0]["kind"] == "html"

    all_custom = client.get("/api/artifacts", params={"vendor": "custom"}).json()
    by_name = {i["name"]: i for i in all_custom}
    assert by_name["HANDOFF.md"]["kind"] == "markdown"

    removed = client.request("DELETE", "/api/artifacts/folders", json={"path": str(proj)})
    assert removed.status_code == 200
    assert removed.json() == []


def test_pi_format_and_mcp_server_rpc(tmp_path: Path) -> None:
    from app.mcp_server import handle_rpc_request

    p = _write_jsonl(
        tmp_path / "pi_session.jsonl",
        [
            json.dumps({"type": "session", "version": 3, "id": "pi-1"}),
            json.dumps({"type": "message", "id": "m1", "parentId": "pi-1", "message": {"role": "user", "content": [{"type": "text", "text": "Inspect build"}]}}),
            json.dumps({"type": "message", "id": "m2", "parentId": "m1", "message": {"role": "assistant", "content": [{"type": "text", "text": "Build green"}]}}),
        ],
    )
    idx = JsonlIndex(p)
    assert idx.summary.detected_format == "pi"

    init = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None and init["result"]["serverInfo"]["name"] == "tracelens-mcp"

    listed = handle_rpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert listed is not None and len(listed["result"]["tools"]) == 12

    call = handle_rpc_request({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "tracelens_search_transcript", "arguments": {"path": str(p), "search": "green"}},
    })
    assert call is not None and call["result"]["isError"] is False
    payload = json.loads(call["result"]["content"][0]["text"])
    assert payload["format"] == "pi"
    assert payload["matched_lines"] == 1
    assert payload["rows"][0]["text"] == "Build green"

    tail_call = handle_rpc_request({
        "jsonrpc": "2.0",
        "id": 31,
        "method": "tools/call",
        "params": {"name": "tracelens_search_transcript", "arguments": {"path": str(p), "kinds": "user,assistant", "tail": 1}},
    })
    assert tail_call is not None and tail_call["result"]["isError"] is False
    tail_payload = json.loads(tail_call["result"]["content"][0]["text"])
    assert len(tail_payload["rows"]) == 1 and tail_payload["rows"][0]["text"] == "Build green"

    # Alias check: LLMs sometimes pass `query=` instead of `search=`
    alias_call = handle_rpc_request({
        "jsonrpc": "2.0",
        "id": 32,
        "method": "tools/call",
        "params": {"name": "tracelens_search_transcript", "arguments": {"path": str(p), "query": "green"}},
    })
    assert alias_call is not None and alias_call["result"]["isError"] is False
    assert json.loads(alias_call["result"]["content"][0]["text"])["matched_lines"] == 1

    html_art = tmp_path / "demo.html"
    html_art.write_text("<html><style>body{color:red}</style><body><h1>Hello Rack</h1></body></html>", encoding="utf-8")
    read_call = handle_rpc_request({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "tracelens_read_artifact", "arguments": {"path": str(html_art), "strip_html": True}},
    })
    assert read_call is not None and read_call["result"]["isError"] is False
    read_payload = json.loads(read_call["result"]["content"][0]["text"])
    assert "Hello Rack" in read_payload["content"]
    assert "color:red" not in read_payload["content"]


def test_fuzzer_regressions_bom_duplicate_keys_and_rapid_backups(tmp_path: Path) -> None:
    # 1. UTF-8 BOM on line 1 must parse cleanly (Windows PowerShell/Notepad)
    bom = tmp_path / "bom.jsonl"
    bom.write_bytes(b'\xef\xbb\xbf{"role":"user","content":"hello bom"}\n')
    idx_bom = JsonlIndex(bom)
    assert idx_bom.summary.malformed_count == 0
    assert idx_bom.get_row(0)["data"]["content"] == "hello bom"

    # 2. Rapid consecutive edits in the same second must create distinct .bak files
    from app.repair import inject_continuity

    dbl = tmp_path / "rapid.jsonl"
    dbl.write_text('{"role":"user","content":"orig"}\n', encoding="utf-8")
    idx_dbl = JsonlIndex(dbl)
    r1 = inject_continuity(idx_dbl, "user", "second", apply_in_place=True)
    r2 = inject_continuity(idx_dbl, "user", "third", apply_in_place=True)
    assert r1["backup_path"] != r2["backup_path"]
    assert Path(r1["backup_path"]).is_file() and Path(r2["backup_path"]).is_file()

    # 3. Duplicate key fields in diff_jsonl must never silently drop rows
    da = _write_jsonl(tmp_path / "da.jsonl", ['{"id":"x","v":1}', '{"id":"x","v":2}'])
    db = _write_jsonl(tmp_path / "db.jsonl", ['{"id":"x","v":1}', '{"id":"x","v":3}'])
    diff_res = diff_jsonl(JsonlIndex(da), JsonlIndex(db), key_field="id")
    assert diff_res["counts"] == {"same": 1, "modified": 1, "added": 0, "removed": 0}


def test_large_file_indexing_benchmark(tmp_path: Path) -> None:
    p = tmp_path / "bench_50k.jsonl"
    line = '{"id": 12345, "role": "assistant", "status": 200, "msg": "benchmark payload for streaming index"}\n'
    p.write_text(line * 50_000, encoding="utf-8")

    t0 = time.perf_counter()
    idx = JsonlIndex(p)
    elapsed_s = time.perf_counter() - t0
    assert idx.summary.line_count == 50_000
    assert elapsed_s < 2.0, f"Indexing 50k lines took too long: {elapsed_s:.2f}s"

    t1 = time.perf_counter()
    page = idx.get_rows_by_indices(list(range(49_900, 50_000)))
    page_ms = (time.perf_counter() - t1) * 1000.0
    assert len(page) == 100
    assert page_ms < 100.0, f"O(1) tail page read took too long: {page_ms:.1f}ms"


def test_unicode_casefold_and_cjk_search(tmp_path: Path) -> None:
    p = _write_jsonl(
        tmp_path / "unicode.jsonl",
        [
            json.dumps({"role": "user", "content": "CAFÉ ÜBER STRASSE 中文测试 日本語テスト 🔥"}, ensure_ascii=False),
            json.dumps({"role": "assistant", "content": "Plain ASCII response"}),
        ],
    )
    idx = JsonlIndex(p)
    for needle in ["café", "über", "straße", "中文测试", "日本語", "🔥"]:
        matched, _ = run_filter(idx, FilterQuery(search=needle))
        assert matched == [0], f"Expected match for {needle!r}, got {matched}"
    rx_matched, _ = run_filter(idx, FilterQuery(search="café", regex=True))
    assert rx_matched == [0]


def test_round2_api_and_mcp_fuzz_hardening(tmp_path: Path) -> None:
    from app.mcp_server import handle_rpc_request

    p = _write_jsonl(tmp_path / "fuzz.jsonl", [json.dumps({"role": "user", "content": "hello"})])
    client = TestClient(app, raise_server_exceptions=False)
    fid = client.post("/api/files/open", json={"path": str(p)}).json()["file_id"]
    try:
        assert client.get(f"/api/files/{fid}/row/0").status_code == 404
        assert client.get(f"/api/files/{fid}/row/999").status_code == 404
        assert client.get(f"/api/files/{fid}/rows?search=[unclosed&regex=true").status_code == 400
        assert client.post(f"/api/files/{fid}/undo").status_code == 404
        assert client.post(f"/api/files/{fid}/export", json={"format": "xml"}).status_code == 400
        assert client.post("/api/files/open", json={"path": "opencode://nonexistent_id"}).status_code == 404
        assert client.post("/api/artifacts/folders", json={"path": str(p)}).status_code == 404
    finally:
        client.delete(f"/api/files/{fid}")

    # Malformed MCP JSON-RPC requests must never crash with unhandled exceptions
    r_list = handle_rpc_request(["not", "a", "dict"])
    assert r_list is not None and r_list["error"]["code"] == -32600

    r_params = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": "bad"})
    assert r_params is not None and r_params["error"]["code"] == -32602

    r_args = handle_rpc_request(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "tracelens_get_stats", "arguments": "bad"}}
    )
    assert r_args is not None and r_args["result"]["isError"] is True

    r_method = handle_rpc_request({"jsonrpc": "2.0", "id": 3, "method": "unknown/method"})
    assert r_method is not None and r_method["error"]["code"] == -32601

    r_opencode = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "tracelens_get_stats", "arguments": {"path": "opencode://nonexistent_id"}},
        }
    )
    assert r_opencode is not None and r_opencode["result"]["isError"] is True
    assert "OpenCode" in r_opencode["result"]["content"][0]["text"] or "not found" in r_opencode["result"]["content"][0]["text"].lower()


def test_opencode_sqlite_inject_splice_and_undo(tmp_path: Path) -> None:
    import sqlite3

    from app.opencode_db import (
        inject_opencode_turns,
        materialize_opencode_session,
        splice_into_opencode,
        undo_opencode_db,
    )

    db = tmp_path / "opencode.db"
    con = sqlite3.connect(str(db))
    con.executescript(
        """
        CREATE TABLE session_v2 (
            id text PRIMARY KEY,
            title text,
            time_created integer NOT NULL,
            time_updated integer NOT NULL
        );
        CREATE TABLE session_message (
            id text PRIMARY KEY,
            session_id text NOT NULL,
            type text NOT NULL,
            seq integer NOT NULL,
            time_created integer NOT NULL,
            time_updated integer NOT NULL,
            data text NOT NULL
        );
        CREATE UNIQUE INDEX session_message_session_seq_idx ON session_message (session_id, seq);
        """
    )
    sid = "ses_test_writeback_001"
    con.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?)", (sid, "Test Session", 1000, 1000))
    con.execute(
        "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("msg_1", sid, "user", 1, 1001, 1001, json.dumps({"text": "first prompt", "metadata": {"displayText": "first prompt"}})),
    )
    con.execute(
        "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "msg_2",
            sid,
            "assistant",
            2,
            1002,
            1002,
            json.dumps({"model": {"id": "gemma-4", "providerID": "lmstudio"}, "content": [{"type": "text", "text": "first reply"}]}),
        ),
    )
    con.commit()
    con.close()

    # 1. Dry-run preview must not modify DB or create backup
    dry = inject_opencode_turns(sid, [("user", "dry run turn")], apply_in_place=False, db_path=db)
    assert dry["applied_in_place"] is False
    assert dry["backup_path"] is None

    # 2. End-append in-place creates WAL-safe .bak and updates session_v2.time_updated
    app_res = inject_opencode_turns(sid, [("user", "appended continuity turn")], position="end", apply_in_place=True, db_path=db)
    assert app_res["applied_in_place"] is True
    assert Path(app_res["backup_path"]).is_file()

    # 3. Mid-session insert BEFORE line 2 must shift seq cleanly without UNIQUE(session_id, seq) collision
    mid_res = inject_opencode_turns(
        sid,
        [("assistant", "inserted mid-session")],
        position="before",
        line_no=2,
        apply_in_place=True,
        db_path=db,
    )
    assert mid_res["records_count"] == 1
    assert Path(mid_res["backup_path"]).is_file()

    con = sqlite3.connect(str(db))
    rows = con.execute("SELECT type, seq, data FROM session_message WHERE session_id=? ORDER BY seq ASC", (sid,)).fetchall()
    updated_ts = con.execute("SELECT time_updated FROM session_v2 WHERE id=?", (sid,)).fetchone()[0]
    con.close()
    assert [r[1] for r in rows] == [1, 2, 3, 4]
    assert updated_ts > 1000
    assert json.loads(rows[1][2])["content"][0]["text"] == "inserted mid-session"
    assert json.loads(rows[1][2])["model"]["id"] == "gemma-4"

    # 4. Cross-vendor splice from a Claude Code JSONL into OpenCode SQLite
    claude_src = _write_jsonl(
        tmp_path / "claude.jsonl",
        [
            json.dumps({"type": "user", "message": {"role": "user", "content": "spliced from claude"}}),
            json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "claude answer"}]}}),
        ],
    )
    sp = splice_into_opencode(JsonlIndex(claude_src), sid, [1, 2], position="end", db_path=db)
    assert sp["spliced_count"] == 2
    assert sp["target_format"] == "opencode_sqlite"

    mat = materialize_opencode_session(sid, tmp_path / "out", db_path=db)
    mat_idx = JsonlIndex(mat)
    assert mat_idx.summary.line_count == 6
    assert mat_idx.get_row(4)["trace"]["text"] == "spliced from claude"
    assert mat_idx.get_row(5)["trace"]["text"] == "claude answer"

    # 5. Undo restores the pre-splice SQLite state cleanly (back to 4 rows)
    undone = undo_opencode_db(db)
    assert undone["remaining_undos"] == 2
    con = sqlite3.connect(str(db))
    count_after_undo = con.execute("SELECT count(*) FROM session_message WHERE session_id=?", (sid,)).fetchone()[0]
    con.close()
    assert count_after_undo == 4


def test_round3_epoch_timestamps_csv_headers_and_self_splice(tmp_path: Path) -> None:
    from app.repair import splice_from_source

    # 1. Numeric ms/sec epoch timestamps format to readable YYYY-MM-DD HH:MM:SS
    p = _write_jsonl(
        tmp_path / "epochs.jsonl",
        [
            json.dumps({"role": "user", "timestamp": 1795901345447, "content": "ms epoch"}),
            json.dumps({"role": "assistant", "timestamp": 1795901345, "content": "sec epoch"}),
        ],
    )
    idx = JsonlIndex(p)
    ts0 = idx.get_row(0)["trace"]["timestamp"]
    ts1 = idx.get_row(1)["trace"]["timestamp"]
    assert ts0 is not None and len(ts0) == 19 and ts0[4] == "-" and ts0[13] == ":"
    assert ts1 == ts0

    # 2. CSV export never creates duplicate headers when JSON contains line_no/malformed keys
    csv_f = _write_jsonl(tmp_path / "csv_col.jsonl", [json.dumps({"line_no": 999, "malformed": "yes", "msg": "ok"})])
    csv_idx = JsonlIndex(csv_f)
    csv_text, _, _ = export_rows([csv_idx.get_row(0)], "csv", redact=False)
    header = csv_text.splitlines()[0].split(",")
    assert len(header) == len(set(header))
    assert "data_line_no" in header and "data_malformed" in header

    # 3. Self-splice on a file without trailing newline preserves all lines cleanly
    nonl = tmp_path / "nonl.jsonl"
    nonl.write_bytes(b'{"role":"user","content":"a"}\n{"role":"assistant","content":"b"}')
    idx_n = JsonlIndex(nonl)
    splice_from_source(idx_n, idx_n, [1, 2], position="before", target_line_no=2)
    assert idx_n.summary.line_count == 4


def test_hermes_sqlite_inject_splice_and_undo(tmp_path: Path) -> None:
    import sqlite3

    from app.hermes_db import (
        inject_hermes_turns,
        materialize_hermes_session,
        splice_into_hermes,
        undo_hermes_db,
    )

    db = tmp_path / "state.db"
    con = sqlite3.connect(str(db))
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            model TEXT,
            started_at REAL NOT NULL,
            last_activity_at REAL,
            message_count INTEGER DEFAULT 0,
            title TEXT,
            hidden INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL REFERENCES sessions(id),
            role TEXT NOT NULL,
            content TEXT,
            tool_call_id TEXT,
            tool_calls TEXT,
            tool_name TEXT,
            timestamp REAL NOT NULL,
            token_count INTEGER,
            finish_reason TEXT,
            reasoning TEXT,
            reasoning_content TEXT,
            active INTEGER NOT NULL DEFAULT 1,
            compacted INTEGER NOT NULL DEFAULT 0,
            display_order INTEGER,
            message_uid TEXT
        );
        """
    )
    sid = "20261128_155000_test01"
    con.execute(
        "INSERT INTO sessions (id, source, model, started_at, last_activity_at, message_count, title) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (sid, "desktop", "qwen/qwen3.8-27b", 1000.0, 1000.0, 2, "Hermes Test"),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, timestamp, active, compacted, display_order, message_uid) VALUES (?, ?, ?, ?, 1, 0, 1, 'u1')",
        (sid, "user", "hello hermes", 1001.0),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, timestamp, active, compacted, display_order, message_uid) VALUES (?, ?, ?, ?, 1, 0, 2, 'a1')",
        (sid, "assistant", "hello back", 1002.0),
    )
    con.commit()
    con.close()

    # 1. Dry-run leaves DB untouched
    dry = inject_hermes_turns("default", sid, [("user", "dry")], apply_in_place=False, db_path=db)
    assert dry["applied_in_place"] is False and dry["backup_path"] is None

    # 2. End-append + mid-session before #2
    app_r = inject_hermes_turns("default", sid, [("user", "end turn")], position="end", apply_in_place=True, db_path=db)
    assert Path(app_r["backup_path"]).is_file()
    mid_r = inject_hermes_turns("default", sid, [("assistant", "mid turn")], position="before", line_no=2, apply_in_place=True, db_path=db)
    assert Path(mid_r["backup_path"]).is_file()

    # 3. Cross-vendor splice from Claude Code into Hermes SQLite
    claude_src = _write_jsonl(tmp_path / "c.jsonl", [json.dumps({"type": "user", "message": {"role": "user", "content": "from claude"}})])
    sp = splice_into_hermes(JsonlIndex(claude_src), "default", sid, [1], position="end", db_path=db)
    assert sp["spliced_count"] == 1 and sp["target_format"] == "hermes_sqlite"

    mat = materialize_hermes_session("default", sid, tmp_path / "mat", db_path=db)
    mat_idx = JsonlIndex(mat)
    assert mat_idx.summary.detected_format == "hermes"
    assert mat_idx.summary.line_count == 5
    assert mat_idx.get_row(1)["trace"]["text"] == "mid turn"
    assert mat_idx.get_row(4)["trace"]["text"] == "from claude"

    # 4. Undo restores pre-splice state (4 messages)
    u = undo_hermes_db(db)
    assert u["remaining_undos"] == 2
    con2 = sqlite3.connect(str(db))
    cnt = con2.execute("SELECT count(*) FROM messages WHERE session_id=?", (sid,)).fetchone()[0]
    con2.close()
    assert cnt == 4


def test_pi_parent_id_tree_chaining(tmp_path: Path) -> None:
    from app.repair import inject_continuity

    pi_file = _write_jsonl(
        tmp_path / "pi_tree.jsonl",
        [
            json.dumps({"type": "session", "version": 3, "id": "sess-1", "timestamp": "2026-11-28T00:00:00Z", "cwd": "/repo"}),
            json.dumps({"type": "message", "id": "m1", "parentId": None, "timestamp": "2026-11-28T00:00:01Z", "message": {"role": "user", "content": [{"type": "text", "text": "first"}]}}),
            json.dumps({"type": "message", "id": "m2", "parentId": "m1", "timestamp": "2026-11-28T00:00:02Z", "message": {"role": "assistant", "content": [{"type": "text", "text": "second"}]}}),
        ],
    )
    idx = JsonlIndex(pi_file)
    assert idx.summary.detected_format == "pi"

    # End-append must chain parentId -> m2
    inject_continuity(idx, "user", "third", position="end", apply_in_place=True)
    r3 = idx.get_row(3)["data"]
    assert r3["parentId"] == "m2"
    m3_id = r3["id"]

    # Mid-file insert BEFORE line 3 (m2) must link m1 -> mid -> m2
    inject_continuity(idx, "assistant", "inserted mid", position="before", line_no=3, apply_in_place=True)
    r_mid = idx.get_row(2)["data"]
    r_m2 = idx.get_row(3)["data"]
    r_m3 = idx.get_row(4)["data"]
    assert r_mid["parentId"] == "m1"
    assert r_mid["message"]["usage"]["input"] == 0
    assert r_mid["message"]["usage"]["cost"]["total"] == 0
    assert r_mid["message"]["stopReason"] == "stop"
    assert r_m2["parentId"] == r_mid["id"]
    assert r_m3["id"] == m3_id and r_m3["parentId"] == "m2"


def test_delete_turns_tree_relink_and_sqlite_undo(tmp_path: Path) -> None:
    import sqlite3

    from app.hermes_db import delete_hermes_lines, undo_hermes_db
    from app.opencode_db import delete_opencode_lines, undo_opencode_db
    from app.repair import delete_lines

    # 1. Deleting middle node in Pi v3 tree re-links child parentId -> grandparent
    pi_f = _write_jsonl(
        tmp_path / "pi_del.jsonl",
        [
            json.dumps({"type": "session", "version": 3, "id": "s1", "timestamp": "2026-11-28T00:00:00Z", "cwd": "/r"}),
            json.dumps({"type": "message", "id": "m1", "parentId": None, "message": {"role": "user", "content": [{"type": "text", "text": "one"}]}}),
            json.dumps({"type": "message", "id": "m2", "parentId": "m1", "message": {"role": "assistant", "content": [{"type": "text", "text": "bad"}]}}),
            json.dumps({"type": "message", "id": "m3", "parentId": "m2", "message": {"role": "user", "content": [{"type": "text", "text": "three"}]}}),
        ],
    )
    idx_pi = JsonlIndex(pi_f)
    res_pi = delete_lines(idx_pi, [3])  # delete m2
    assert res_pi["deleted_count"] == 1
    assert idx_pi.summary.line_count == 3
    assert idx_pi.get_row(2)["data"]["id"] == "m3"
    assert idx_pi.get_row(2)["data"]["parentId"] == "m1"
    assert Path(res_pi["backup_path"]).is_file()

    # 2. HTTP /delete-lines + /undo round-trip
    client = TestClient(app)
    fid = client.post("/api/files/open", json={"path": str(pi_f)}).json()["file_id"]
    try:
        r_del = client.post(f"/api/files/{fid}/delete-lines", json={"line_nos": [3]})
        assert r_del.status_code == 200 and r_del.json()["new_line_count"] == 2
        r_undo = client.post(f"/api/files/{fid}/undo")
        assert r_undo.status_code == 200 and r_undo.json()["new_line_count"] == 3
    finally:
        client.delete(f"/api/files/{fid}")

    # 3. OpenCode SQLite delete + undo
    oc_db = tmp_path / "opencode.db"
    con = sqlite3.connect(str(oc_db))
    con.executescript(
        "CREATE TABLE session_v2 (id text PRIMARY KEY, time_updated integer);"
        "CREATE TABLE session_message (id text PRIMARY KEY, session_id text, type text, seq integer, time_created integer, time_updated integer, data text);"
        "INSERT INTO session_v2 VALUES ('s_oc', 100);"
        "INSERT INTO session_message VALUES ('m1','s_oc','user',1,101,101,'{\"text\":\"a\"}');"
        "INSERT INTO session_message VALUES ('m2','s_oc','assistant',2,102,102,'{\"content\":[{\"type\":\"text\",\"text\":\"b\"}]}');"
    )
    con.commit()
    con.close()
    oc_del = delete_opencode_lines("s_oc", [2], db_path=oc_db)
    assert oc_del["deleted_count"] == 1 and oc_del["new_line_count"] == 1
    undo_opencode_db(oc_db)
    con = sqlite3.connect(str(oc_db))
    assert con.execute("SELECT count(*) FROM session_message WHERE session_id='s_oc'").fetchone()[0] == 2
    con.close()

    # 4. Hermes SQLite delete + undo
    h_db = tmp_path / "state.db"
    con = sqlite3.connect(str(h_db))
    con.executescript(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, message_count INTEGER, last_activity_at REAL);"
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, timestamp REAL, active INTEGER DEFAULT 1, display_order INTEGER);"
        "INSERT INTO sessions VALUES ('s_h', 2, 100.0);"
        "INSERT INTO messages (session_id, role, content, timestamp, active, display_order) VALUES ('s_h','user','hi',101.0,1,1);"
        "INSERT INTO messages (session_id, role, content, timestamp, active, display_order) VALUES ('s_h','assistant','wrong',102.0,1,2);"
    )
    con.commit()
    con.close()
    h_del = delete_hermes_lines("default", "s_h", [2], db_path=h_db)
    assert h_del["deleted_count"] == 1 and h_del["new_line_count"] == 1
    undo_hermes_db(h_db)
    con = sqlite3.connect(str(h_db))
    assert con.execute("SELECT count(*) FROM messages WHERE session_id='s_h'").fetchone()[0] == 2
    con.close()


def test_free_edition_strips_pro_write_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.main as main_mod

    p = _write_jsonl(tmp_path / "free_test.jsonl", [json.dumps({"role": "user", "content": "read only"})])
    monkeypatch.setattr(main_mod, "PRO_ENABLED", False)
    monkeypatch.setattr(main_mod, "_pro", None)
    client = TestClient(app)

    h = client.get("/api/health").json()
    assert h["edition"] == "free" and h["pro"] is False

    fid = client.post("/api/files/open", json={"path": str(p)}).json()["file_id"]
    try:
        # Read/inspect/stats work in Free
        assert client.get(f"/api/files/{fid}/rows").status_code == 200
        assert client.get(f"/api/files/{fid}/stats").status_code == 200
        # Pro write endpoints return 404 in Free
        assert client.post(f"/api/files/{fid}/inject", json={"role": "user", "text": "x"}).status_code == 404
        assert client.post(f"/api/files/{fid}/repair", json={"apply_in_place": False}).status_code == 404
        assert client.post(f"/api/files/{fid}/delete-lines", json={"line_nos": [1]}).status_code == 404
        assert client.post(f"/api/files/{fid}/undo").status_code == 404
    finally:
        client.delete(f"/api/files/{fid}")


def test_mcp_stdio_survives_windows_cp1252_with_unicode_artifact(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    art = tmp_path / "rack_unicode.html"
    art.write_text("<html><body><h1>24 × 3.5″ bays · 中文 · 日本語 · 🔥</h1></body></html>", encoding="utf-8")

    env = os.environ.copy()
    env["PYTHONUTF8"] = "0"
    env["PYTHONIOENCODING"] = "cp1252"

    req = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "tracelens_read_artifact", "arguments": {"path": str(art), "strip_html": True}},
        }
    )
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp_server"],
        input=(req + "\n").encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(Path(__file__).resolve().parents[1]),
        env=env,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"MCP exited {proc.returncode}: {proc.stderr.decode('utf-8', errors='replace')}"
    resp = json.loads(proc.stdout.decode("utf-8").strip())
    assert resp["result"]["isError"] is False
    body = json.loads(resp["result"]["content"][0]["text"])["content"]
    assert "3.5″" in body and "中文" in body and "🔥" in body


def test_selective_splice_stripping_preserves_trees_and_sqlite(tmp_path: Path) -> None:
    import sqlite3

    from app.hermes_db import splice_into_hermes
    from app.mcp_server import handle_rpc_request
    from app.opencode_db import splice_into_opencode
    from app.repair import splice_from_source

    # Source with text + thinking + tool_calls + standalone tool_result
    src_pi = _write_jsonl(
        tmp_path / "src_pi.jsonl",
        [
            json.dumps({"type": "session", "version": 3, "id": "s-src", "timestamp": "2026-11-30T00:00:00Z", "cwd": "/r"}),
            json.dumps(
                {
                    "type": "message",
                    "id": "src1",
                    "parentId": None,
                    "timestamp": "2026-11-30T00:00:01Z",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "thinking", "thinking": "SECRET NOISY THOUGHT"},
                            {"type": "toolCall", "name": "read_file", "args": {"path": "/big"}},
                            {"type": "text", "text": "Clean final conclusion"},
                        ],
                    },
                }
            ),
            json.dumps(
                {
                    "type": "message",
                    "id": "src2",
                    "parentId": "src1",
                    "timestamp": "2026-11-30T00:00:02Z",
                    "message": {"role": "toolResult", "content": [{"type": "text", "text": "HUGE SHELL DUMP"}]},
                }
            ),
        ],
    )

    # 1. Pi -> Pi splice with include_thinking=False, include_tool_calls=False preserves parentId chain
    dst_pi = _write_jsonl(
        tmp_path / "dst_pi.jsonl",
        [
            json.dumps({"type": "session", "version": 3, "id": "s-dst", "timestamp": "2026-11-30T00:00:00Z", "cwd": "/r"}),
            json.dumps({"type": "message", "id": "d1", "parentId": None, "message": {"role": "user", "content": [{"type": "text", "text": "hi"}]}}),
        ],
    )
    idx_dst_pi = JsonlIndex(dst_pi)
    res_pi = splice_from_source(
        JsonlIndex(src_pi),
        idx_dst_pi,
        [2, 3],
        position="end",
        include_thinking=False,
        include_tool_calls=False,
    )
    assert res_pi["spliced_count"] == 1  # standalone toolResult dropped
    assert Path(res_pi["backup_path"]).is_file()
    spliced_row = idx_dst_pi.get_row(2)["data"]
    assert spliced_row["parentId"] == "d1"
    blocks = spliced_row["message"]["content"]
    assert len(blocks) == 1 and blocks[0]["type"] == "text" and blocks[0]["text"] == "Clean final conclusion"

    # 2. Pi -> Claude Code cross-vendor splice via MCP with include_thinking=False, include_tool_calls=False
    dst_claude = _write_jsonl(
        tmp_path / "dst_claude.jsonl",
        [
            json.dumps({"uuid": "u1", "parentUuid": None, "sessionId": "real-claude-sess", "type": "user", "message": {"role": "user", "content": "start"}}),
        ],
    )
    rpc = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "tracelens_splice_turns",
                "arguments": {
                    "source_path": str(src_pi),
                    "target_path": str(dst_claude),
                    "source_line_nos": [2, 3],
                    "convert_schema": True,
                    "include_thinking": False,
                    "include_tool_calls": False,
                },
            },
        }
    )
    assert rpc is not None and rpc["result"]["isError"] is False
    idx_c = JsonlIndex(dst_claude)
    assert idx_c.summary.line_count == 2
    c_row = idx_c.get_row(1)["data"]
    assert c_row["sessionId"] == "real-claude-sess" and c_row["parentUuid"] == "u1"
    assert "SECRET NOISY THOUGHT" not in json.dumps(c_row)
    assert "HUGE SHELL DUMP" not in json.dumps(c_row)
    assert "Clean final conclusion" in json.dumps(c_row)

    # 3. OpenCode SQLite selective strip
    oc_db = tmp_path / "oc_strip.db"
    con = sqlite3.connect(str(oc_db))
    con.executescript(
        "CREATE TABLE session_v2 (id text PRIMARY KEY, time_updated integer);"
        "CREATE TABLE session_message (id text PRIMARY KEY, session_id text, type text, seq integer, time_created integer, time_updated integer, data text);"
        "INSERT INTO session_v2 VALUES ('s_oc', 100);"
    )
    con.commit()
    con.close()
    sp_oc = splice_into_opencode(JsonlIndex(src_pi), "s_oc", [2, 3], db_path=oc_db, include_thinking=False, include_tool_calls=False)
    assert sp_oc["spliced_count"] == 1
    con = sqlite3.connect(str(oc_db))
    oc_data = con.execute("SELECT data FROM session_message WHERE session_id='s_oc'").fetchone()[0]
    con.close()
    assert "Clean final conclusion" in oc_data and "SECRET NOISY THOUGHT" not in oc_data and "HUGE SHELL DUMP" not in oc_data

    # 4. Hermes SQLite selective strip
    h_db = tmp_path / "h_strip.db"
    con = sqlite3.connect(str(h_db))
    con.executescript(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, message_count INTEGER, last_activity_at REAL);"
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, timestamp REAL, active INTEGER DEFAULT 1, compacted INTEGER DEFAULT 0, display_order INTEGER, message_uid TEXT);"
        "INSERT INTO sessions VALUES ('s_h', 0, 100.0);"
    )
    con.commit()
    con.close()
    sp_h = splice_into_hermes(JsonlIndex(src_pi), "default", "s_h", [2, 3], db_path=h_db, include_thinking=False, include_tool_calls=False)
    assert sp_h["spliced_count"] == 1
    con = sqlite3.connect(str(h_db))
    h_content = con.execute("SELECT content FROM messages WHERE session_id='s_h'").fetchone()[0]
    con.close()
    assert "Clean final conclusion" in h_content and "SECRET NOISY THOUGHT" not in h_content and "HUGE SHELL DUMP" not in h_content


def test_agent_qol_tail_tokens_around_line_search_all_and_handoff(tmp_path: Path) -> None:
    from app.agent_qol import search_all_sessions
    from app.mcp_server import handle_rpc_request

    # Create a mock Antigravity brain layout with a sibling artifact + touched file path
    brain_dir = tmp_path / "brain_sess"
    logs_dir = brain_dir / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    art_file = brain_dir / "design_plan.md"
    art_file.write_text("# Plan\nShip v1.0\n", encoding="utf-8")

    lines = []
    for i in range(1, 13):
        role = "user" if i % 2 == 1 else "assistant"
        body = f"Turn {i}: " + ("alpha beta gamma " * 18)
        if i == 7:
            body = "Turn 7: KEY_PIVOT_MARKER editing C:\\repo\\src\\engine.py right now"
        lines.append(json.dumps({"role": role, "timestamp": f"2026-12-02T10:{i:02d}:00Z", "content": body}))
    # Add a noisy tool line that handoff must strip
    lines.append(json.dumps({"type": "tool_result", "content": "HUGE_TOOL_NOISE_99999"}))
    sess_a = _write_jsonl(logs_dir / "transcript.jsonl", lines)

    sess_b = _write_jsonl(
        tmp_path / "sess_b.jsonl",
        [
            json.dumps({"role": "user", "content": "Checking Stripe webhook secret"}),
            json.dumps({"role": "assistant", "content": "KEY_PIVOT_MARKER confirmed in session B"}),
        ],
    )

    # 1. MCP tools/list exposes the 2 new QoL tools
    tools_resp = handle_rpc_request({"jsonrpc": "2.0", "id": 100, "method": "tools/list"})
    assert tools_resp is not None
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert "tracelens_search_all_sessions" in tool_names
    assert "tracelens_export_handoff" in tool_names

    # 2. tail_tokens packs backwards within token budget
    tt_resp = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {
                "name": "tracelens_search_transcript",
                "arguments": {"path": str(sess_a), "kinds": "user,assistant", "tail_tokens": 260},
            },
        }
    )
    assert tt_resp is not None and tt_resp["result"]["isError"] is False
    tt_data = json.loads(tt_resp["result"]["content"][0]["text"])
    assert tt_data["mode"] == "tail_tokens"
    assert 1 <= len(tt_data["rows"]) < 12
    assert tt_data["est_tokens"] <= 260
    assert tt_data["rows"][-1]["line_no"] == 12

    # 3. around_line + window returns exact local neighborhood in chronological order
    ar_resp = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 102,
            "method": "tools/call",
            "params": {
                "name": "tracelens_search_transcript",
                "arguments": {"path": str(sess_a), "kinds": "user,assistant", "around_line": 7, "window": 2},
            },
        }
    )
    assert ar_resp is not None and ar_resp["result"]["isError"] is False
    ar_data = json.loads(ar_resp["result"]["content"][0]["text"])
    assert ar_data["mode"] == "around_line"
    assert [r["line_no"] for r in ar_data["rows"]] == [5, 6, 7, 8, 9]

    # 4. Cross-session search scans both sessions and returns structured hits
    all_res = search_all_sessions(
        "KEY_PIVOT_MARKER",
        sessions=[
            {"vendor": "antigravity", "title": "Session A", "path": str(sess_a)},
            {"vendor": "openai_chat", "title": "Session B", "path": str(sess_b)},
        ],
        resolve_path=lambda p: p,
    )
    assert all_res["sessions_scanned"] == 2
    assert all_res["sessions_matched"] == 2
    assert all_res["total_hits"] == 2
    assert {h["title"] for h in all_res["hits"]} == {"Session A", "Session B"}

    # 4b. Verify MCP tracelens_search_all_sessions handler doesn't crash on discover_local_sessions() list shape
    rpc_all = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 1025,
            "method": "tools/call",
            "params": {
                "name": "tracelens_search_all_sessions",
                "arguments": {"query": "__unlikely_sentinel_xyz_987__", "limit_sessions": 2},
            },
        }
    )
    assert rpc_all is not None and rpc_all["result"]["isError"] is False
    assert "sessions_scanned" in json.loads(rpc_all["result"]["content"][0]["text"])

    # 5. Deterministic Handoff Packet via MCP & HTTP API
    hf_resp = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 103,
            "method": "tools/call",
            "params": {
                "name": "tracelens_export_handoff",
                "arguments": {"path": str(sess_a), "max_tokens": 2000},
            },
        }
    )
    assert hf_resp is not None and hf_resp["result"]["isError"] is False
    hf_data = json.loads(hf_resp["result"]["content"][0]["text"])
    assert hf_data["turns_included"] >= 1
    assert "HUGE_TOOL_NOISE_99999" not in hf_data["markdown"]
    assert any("engine.py" in f for f in hf_data["touched_files"])
    assert any("design_plan.md" in a for a in hf_data["artifacts"])

    client = TestClient(app)
    fid = client.post("/api/files/open", json={"path": str(sess_a)}).json()["file_id"]
    try:
        http_hf = client.post(f"/api/files/{fid}/handoff", json={"max_tokens": 2000})
        assert http_hf.status_code == 200
        body = http_hf.json()
        assert body["file_id"] == fid
        assert "# Session Handoff Packet" in body["markdown"]
    finally:
        client.delete(f"/api/files/{fid}")


def test_asymmetric_before_after_turn_context(tmp_path: Path) -> None:
    from app.mcp_server import handle_rpc_request

    # Build 20 clean user/assistant turns interleaved with noisy tool_result lines
    # Clean turns live on odd 1-based lines (1, 3, 5, ..., 39); tool noise on even lines (2, 4, ..., 40)
    raw_lines: list[str] = []
    for turn_idx in range(20):
        role = "user" if turn_idx % 2 == 0 else "assistant"
        text = f"Clean turn {turn_idx}"
        if turn_idx == 0:
            text = "EDGE_START turn 0"
        elif turn_idx == 6:
            text = "ANCHOR_HIT first hit at turn 6"
        elif turn_idx == 8:
            text = "ANCHOR_HIT second nearby hit at turn 8"
        elif turn_idx == 19:
            text = "EDGE_END turn 19"
        raw_lines.append(json.dumps({"role": role, "content": text}))
        raw_lines.append(json.dumps({"type": "tool_result", "content": f"TOOL_NOISE_{turn_idx}"}))
    p = _write_jsonl(tmp_path / "asym.jsonl", raw_lines)

    def _call(args: dict) -> dict:
        resp = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 500,
                "method": "tools/call",
                "params": {"name": "tracelens_search_transcript", "arguments": {"path": str(p), **args}},
            }
        )
        assert resp is not None and resp["result"]["isError"] is False
        return json.loads(resp["result"]["content"][0]["text"])

    # 1. search + before=0, after=5 returns hit (is_match=True) + next 5 kinds-filtered turns (no tool noise!)
    r1 = _call({"search": "first hit", "kinds": "user,assistant", "before": 0, "after": 5})
    assert r1["mode"] == "search_context"
    assert len(r1["rows"]) == 6
    assert [r["line_no"] for r in r1["rows"]] == [13, 15, 17, 19, 21, 23]
    assert [r["is_match"] for r in r1["rows"]] == [True, False, False, False, False, False]

    # 2. search + before=5, after=0 returns previous 5 filtered turns + hit
    r2 = _call({"search": "first hit", "kinds": "user,assistant", "before": 5, "after": 0})
    assert len(r2["rows"]) == 6
    assert [r["line_no"] for r in r2["rows"]] == [3, 5, 7, 9, 11, 13]
    assert [r["is_match"] for r in r2["rows"]] == [False, False, False, False, False, True]

    # 3. Two nearby hits (turn 6 -> line 13, turn 8 -> line 17) with overlapping windows merge with zero duplicates
    r3 = _call({"search": "ANCHOR_HIT", "kinds": "user,assistant", "before": 1, "after": 2})
    line_nos = [r["line_no"] for r in r3["rows"]]
    assert line_nos == sorted(set(line_nos))  # strictly chronological, zero duplicates
    assert line_nos == [11, 13, 15, 17, 19, 21]
    matches = [r["line_no"] for r in r3["rows"] if r["is_match"]]
    assert matches == [13, 17]

    # 4. Boundary clamping at index 0 and len - 1 (no out-of-bounds errors)
    r_start = _call({"search": "EDGE_START", "kinds": "user,assistant", "before": 10, "after": 2})
    assert [r["line_no"] for r in r_start["rows"]] == [1, 3, 5]
    assert r_start["rows"][0]["is_match"] is True

    r_end = _call({"search": "EDGE_END", "kinds": "user,assistant", "before": 2, "after": 10})
    assert [r["line_no"] for r in r_end["rows"]] == [35, 37, 39]
    assert r_end["rows"][-1]["is_match"] is True

    # 5. around_line + before=2, after=5 returns asymmetric context; around_line + window=2 stays symmetric
    r_asym = _call({"kinds": "user,assistant", "around_line": 13, "before": 2, "after": 5})
    assert r_asym["mode"] == "around_line"
    assert [r["line_no"] for r in r_asym["rows"]] == [9, 11, 13, 15, 17, 19, 21, 23]

    r_sym = _call({"kinds": "user,assistant", "around_line": 13, "window": 2})
    assert r_sym["mode"] == "around_line"
    assert [r["line_no"] for r in r_sym["rows"]] == [9, 11, 13, 15, 17]

    # 6. Plain search (no before/after/window) preserves exact existing behavior (no is_match key, only hits)
    r_plain = _call({"search": "ANCHOR_HIT", "kinds": "user,assistant"})
    assert r_plain["mode"] == "page"
    assert [r["line_no"] for r in r_plain["rows"]] == [13, 17]
    assert "is_match" not in r_plain["rows"][0]
