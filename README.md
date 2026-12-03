# TraceLens

**Deterministic pruning beats lossy LLM compaction.**

TraceLens is a 100% offline, local-first **native desktop workbench + 12-tool MCP server** for inspecting, searching, diffing, repairing, splicing, and handing off AI coding-agent transcripts across **Antigravity, Claude Code, Codex, Kimi Code, Pi Coding Agent, OpenCode, and Hermes Agent**.

No cloud, no telemetry, no API keys, no Electron bloat (~20 MB native WebView window with hide-to-tray).

---

## Real-World Benchmark

Measured cold end-to-end via TraceLens MCP on a live compacted agent session (`transcript_full.jsonl`: **`3.14 MB` / `1,476` lines / `~803,892` est. tokens**):

| MCP Operation | Cold Latency | Output Size | Est. Tokens | Reduction vs Raw |
|---|---:|---:|---:|---:|
| `search_transcript` (`tail=40`) | **`40.5 ms`** | `32.8 KB` | `~8,353` | **95.9× (99.0% cut)** |
| `search_transcript` (`tail_tokens=8000` → 42 turns) | **`44.2 ms`** | `33.1 KB` | `~7,707` | **95.0×** |
| `search_transcript` (`around_line` ± 5 → 11 turns) | **`34.9 ms`** | `9.7 KB` | `~2,468` | **324.4×** |
| `get_stats` (`tail_usage=15` per-turn `delta_in`) | **`61.6 ms`** | `4.9 KB` | `~1,246` | **644.3×** |
| `export_handoff` (`max_tokens=8000` → 37 turns + 25 files) | **`47.3 ms`** | `32.8 KB` | `~7,804` | **95.9×** |
| `search_all_sessions` (20 local sessions → 7 matched, 35 hits) | **`657.7 ms`** *(engine)* | — | — | 7 harnesses scanned |

Instead of burning context (or relying on lossy compaction summaries) after a long session, an agent calls one MCP tool and recovers its exact verbatim dialogue with tool noise, vendor thinking wrappers, and system boilerplate stripped out deterministically.

---

## Key Features

- **Instant Byte-Offset JSONL Engine:** Opens multi-hundred-MB `.jsonl` / `.ndjson` logs in milliseconds (`50,000` lines indexed in `< 0.5s`, O(1) tail paging) with full Unicode `casefold()`, regex, and structured dot-path queries (`role==assistant`, `status>=400`, `tool_name~=bash`).
- **Native Desktop GUI + System Tray:** Self-contained OS WebView window (Edge WebView2 on Windows, WKWebView on macOS, WebKitGTK on Linux with automatic browser fallback). Closing (`X`) hides TraceLens cleanly into the system tray while Live Tail stays active.
- **Surgical Write-Back, Selective Splice & Delete (with Automatic `.bak` Undo):**
  - Drag-and-drop turns across sessions — even across different vendors — with schema conversion.
  - **Selective stripping checkboxes:** strip noisy `thinking` blocks and bulky `tool_call`/`tool_result` dumps while keeping clean text, with live `~est. tok` delta and `32K` / `128K` context warnings.
  - **Per-turn Delete** with automatic tree re-linking for Pi (`id`/`parentId`) and Claude Code (`uuid`/`parentUuid`) and WAL-safe online `.backup()` snapshots for OpenCode & Hermes SQLite databases.
- **12-Tool Stdio MCP Server (`--mcp`):** Zero GUI imports in MCP mode, Windows UTF-8 (`cp1252`-safe) stdio, `opencode://` and `hermes://` URI resolution, and one-shot agent QoL tools (`tail`, `tail_tokens`, `around_line`, `tail_usage`, `tracelens_search_all_sessions`, `tracelens_export_handoff`).
- **Artifacts Browser & Deterministic Redaction:** Browse/render Markdown, HTML, and images across agent folders; export redacted `.jsonl`, `.csv`, `.md`, or one-click **Copy Handoff** Markdown packets.
- **5-Language UI:** English, 中文, 日本語, Español, Deutsch.

---

## Harness Compatibility Matrix

| Harness | Storage Format | Discover / Search / Stats / Diff / Export | Live Write-Back (Inject / Splice / Delete / Undo) |
|---|---|---|---|
| **OpenCode** | SQLite (`opencode.db`, WAL) | Full + Live Tail | **Live-verified** (UI + model context + WAL `.bak` Undo) |
| **Hermes Agent** | SQLite (`state.db`, WAL) | Full + Live Tail | **Live-verified** (UI + model context + WAL `.bak` Undo) |
| **Pi Coding Agent** | v3 Tree JSONL | Full + Live Tail | **Live-verified** (TUI + model context + tree-relinking Delete) |
| **Kimi Code** | `wire.jsonl` | Full + Live Tail | **Live-verified** model context memory *(desktop UI may not re-render injected lines)* |
| **Claude Code** | Tree JSONL (`uuid`/`parentUuid`) | Full + Live Tail | Native schema + `sessionId`/`parentUuid` chaining + `.bak` Undo |
| **Codex** | JSONL | Full + Live Tail | Native schema + `.bak` Undo |
| **Antigravity** | Exported `transcript.jsonl` | Full + Artifacts + Splice Source | Read-only log mirror *(use as splice source, search, stats, handoff)* |

---

## Quick Start

### Option 1: Prebuilt Binaries (Recommended)
Download the latest release from [GitHub Releases](https://github.com/TheObserverDev/TraceLens/releases):
- **Windows:** Extract `TraceLens-v1.0.0-windows-x64.zip` and double-click `TraceLens.exe`.
- **Linux x64:** Extract `TraceLens-v1.0.0-linux-x64.tar.gz` and run `./tracelens`.
- **macOS / Portable:** Extract `TraceLens-v1.0.0-portable.tar.gz` and run `./run_tracelens.command` (macOS) or `./run_tracelens.sh` (Linux).

### CLI Modes
```bash
TraceLens                # Native desktop window + system tray (default)
TraceLens --tray         # Start minimized directly in the system tray
TraceLens --browser      # Open in your default web browser instead of WebView
TraceLens --no-browser   # Headless HTTP server only (default port 8765)
TraceLens --mcp          # Headless stdio JSON-RPC 2.0 MCP server (zero GUI imports)
```

### Option 2: Run From Source
```bash
git clone https://github.com/TheObserverDev/TraceLens.git
cd TraceLens

# 1. Build frontend
cd frontend && npm ci && npm run build && cd ..

# 2. Install backend dependencies & launch
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python launcher.py
```

---

## MCP Configuration (One-Line Setup)

Add TraceLens to your MCP client config (Antigravity `mcp_config.json`, Claude Code, Cursor, OpenCode, etc.):

```json
{
  "mcpServers": {
    "tracelens": {
      "command": "/absolute/path/to/TraceLens",
      "args": ["--mcp"]
    }
  }
}
```

Or running directly from a source venv:
```json
{
  "mcpServers": {
    "tracelens": {
      "command": "/path/to/TraceLens/backend/.venv/bin/python",
      "args": ["-m", "app.mcp_server"],
      "cwd": "/path/to/TraceLens/backend"
    }
  }
}
```

### Available MCP Tools (12)

| Tool | Purpose |
|---|---|
| `tracelens_discover_sessions` | Discover local sessions across all 7 harnesses with titles & latest turn previews |
| `tracelens_search_transcript` | Filter/search turns with `kinds`, `search`/`query`, `regex`, `tail`, **`tail_tokens`**, **`around_line`+`window`**, asymmetric **`before`/`after`** (`grep -B/-A` over filtered turns), and `max_chars` |
| `tracelens_search_all_sessions` | Search across the most recent `N` local sessions in one fast call |
| `tracelens_export_handoff` | Generate a token-budgeted Markdown handoff packet (clean turns, touched files, artifacts) |
| `tracelens_get_stats` | Token totals, models, top tools, latency, errors, and **`tail_usage`** per-turn `delta_in` spikes |
| `tracelens_diff_runs` | Line-aligned or key-aligned recursive JSON diff between two runs |
| `tracelens_repair_session` | Strip dead media blobs, drop malformed lines, prune oversized tool outputs (with `.bak`) |
| `tracelens_splice_turns` | Cross-vendor splice with selective `include_text` / `include_thinking` / `include_tool_calls` |
| `tracelens_inject_turn` | Inject a continuity turn (plain text or raw JSONL) at `end`, `before`, or `after` `#line` |
| `tracelens_delete_turns` | Delete 1-based line numbers with automatic `.bak` and Pi/Claude tree re-linking |
| `tracelens_list_artifacts` | List/search local Markdown, HTML, memory, and image artifacts |
| `tracelens_read_artifact` | Read local artifacts with optional `strip_html=true` boilerplate removal |

---

## Development & Tests

```bash
cd backend
pytest -q
```

Built and maintained by **The Observer**. Released under the [MIT License](LICENSE).
