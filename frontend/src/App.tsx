import React, { useEffect, useState } from "react";
import { DICTS, LANG_LABELS, type Lang } from "./i18n";
import { JsonTree } from "./JsonTree";
import { MarkdownView } from "./MarkdownView";
import { estimateRowTokens, estimateTokens, formatEstTokens, getContextWarning } from "./tokenEstimator";
import type { DiffResponse, FileMeta, FileStats, JsonlRow, RowsResponse } from "./types";

interface DiscoveredSession {
  vendor: string;
  title: string;
  last_message: string;
  file_name: string;
  folder: string;
  path: string;
  size_bytes: number;
  modified_ts: number;
  modified_str: string;
}

interface ArtifactItem {
  id: string;
  vendor: string;
  name: string;
  ext: string;
  kind: "markdown" | "html" | "text" | "image";
  chat_title: string;
  linked_jsonl: string | null;
  path: string;
  size_bytes: number;
  modified_str: string;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export const App: React.FC = () => {
  const [lang, setLang] = useState<Lang>(() => {
    try {
      const saved = localStorage.getItem("tracelens_lang_v1") as Lang | null;
      return saved && saved in DICTS ? saved : "en";
    } catch {
      return "en";
    }
  });
  const t = DICTS[lang];

  function changeLang(next: Lang) {
    setLang(next);
    try {
      localStorage.setItem("tracelens_lang_v1", next);
    } catch {
      // ignore storage errors
    }
  }

  const [isPro, setIsPro] = useState(true);
  const [files, setFiles] = useState<FileMeta[]>([]);
  const [activeFileId, setActiveFileId] = useState<string>("");
  const [mode, setMode] = useState<"transcript" | "inspect" | "diff" | "repair" | "artifacts" | "export">("transcript");
  const [artifacts, setArtifacts] = useState<ArtifactItem[]>([]);
  const [artifactsLoading, setArtifactsLoading] = useState(false);
  const [artifactVendor, setArtifactVendor] = useState("");
  const [artifactQuery, setArtifactQuery] = useState("");
  const [selectedArtifact, setSelectedArtifact] = useState<ArtifactItem | null>(null);
  const [artifactContent, setArtifactContent] = useState<string>("");
  const [artifactRawView, setArtifactRawView] = useState(false);
  const [customFolders, setCustomFolders] = useState<string[]>([]);
  const [folderInput, setFolderInput] = useState("");
  const [stripMedia, setStripMedia] = useState(true);
  const [dropMalformed, setDropMalformed] = useState(true);
  const [pruneKb, setPruneKb] = useState(0);
  const [repairReport, setRepairReport] = useState<{
    bytes_before: number;
    bytes_after: number;
    bytes_saved: number;
    applied_in_place: boolean;
    backup_path: string | null;
    stats: { lines_in: number; lines_out: number; media_blocks_stripped: number; malformed_lines_dropped: number; tool_outputs_pruned: number };
  } | null>(null);
  const [injectRole, setInjectRole] = useState<"user" | "assistant" | "system">("user");
  const [injectPos, setInjectPos] = useState<"end" | "before" | "after">("end");
  const [injectLineNo, setInjectLineNo] = useState("1");
  const [injectText, setInjectText] = useState("");
  const [spliceOpen, setSpliceOpen] = useState(false);
  const [spliceTab, setSpliceTab] = useState<"file" | "text">("file");
  const [sourceFileId, setSourceFileId] = useState("");
  const [sourcePathInput, setSourcePathInput] = useState("");
  const [sourceRowsResp, setSourceRowsResp] = useState<RowsResponse | null>(null);
  const [sourceOffset, setSourceOffset] = useState(0);
  const [selectedSourceLines, setSelectedSourceLines] = useState<number[]>([]);
  const [lastSelectedSourceLine, setLastSelectedSourceLine] = useState<number | null>(null);
  const [dropTarget, setDropTarget] = useState<{ lineNo: number; side: "before" | "after" } | null>(null);
  const [spliceStatus, setSpliceStatus] = useState("");
  const [collapsedLines, setCollapsedLines] = useState<Record<number, boolean>>({});
  const [renderMarkdown, setRenderMarkdown] = useState(true);
  const [convertSchema, setConvertSchema] = useState(true);
  const [spliceIncludeText, setSpliceIncludeText] = useState(true);
  const [spliceIncludeThinking, setSpliceIncludeThinking] = useState(true);
  const [spliceIncludeTools, setSpliceIncludeTools] = useState(true);
  const [discoverOpen, setDiscoverOpen] = useState(false);
  const [discovered, setDiscovered] = useState<DiscoveredSession[]>([]);
  const [discoverLoading, setDiscoverLoading] = useState(false);
  const [discoverVendor, setDiscoverVendor] = useState("");
  const [discoverQuery, setDiscoverQuery] = useState("");

  async function fetchDiscovered(vendorFilter = discoverVendor) {
    setDiscoverLoading(true);
    try {
      const qs = new URLSearchParams({ limit: "60" });
      if (vendorFilter) qs.set("vendor", vendorFilter);
      const res = await fetch(`/api/discover?${qs}`);
      if (res.ok) setDiscovered(await res.json());
    } finally {
      setDiscoverLoading(false);
    }
  }

  async function openDiscover() {
    setDiscoverOpen(true);
    await fetchDiscovered(discoverVendor);
  }

  async function loadArtifacts(vFilter = artifactVendor) {
    setArtifactsLoading(true);
    try {
      const qs = new URLSearchParams({ limit: "80" });
      if (vFilter) qs.set("vendor", vFilter);
      const res = await fetch(`/api/artifacts?${qs}`);
      if (res.ok) {
        const list: ArtifactItem[] = await res.json();
        setArtifacts(list);
        if (list.length > 0 && (!selectedArtifact || !list.some((a) => a.id === selectedArtifact.id))) {
          selectArtifact(list[0]);
        }
      }
    } finally {
      setArtifactsLoading(false);
    }
  }

  async function selectArtifact(item: ArtifactItem) {
    setSelectedArtifact(item);
    setArtifactContent("");
    if (item.kind === "image") return;
    const res = await fetch(`/api/artifacts/${item.id}/content`);
    if (res.ok) {
      const data = await res.json();
      setArtifactContent(data.content || "");
    }
  }

  async function loadCustomFolders() {
    const res = await fetch("/api/artifacts/folders");
    if (res.ok) setCustomFolders(await res.json());
  }

  async function addCustomFolder(e: React.FormEvent) {
    e.preventDefault();
    if (!folderInput.trim()) return;
    setErrorMsg("");
    const res = await fetch("/api/artifacts/folders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: folderInput.trim().replace(/^"|"$/g, "") })
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Failed to add folder");
      return;
    }
    setCustomFolders(await res.json());
    setFolderInput("");
    await loadArtifacts(artifactVendor);
  }

  async function removeCustomFolder(folderPath: string) {
    const res = await fetch("/api/artifacts/folders", {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: folderPath })
    });
    if (res.ok) {
      setCustomFolders(await res.json());
      await loadArtifacts(artifactVendor);
    }
  }

  useEffect(() => {
    if (mode === "artifacts") {
      loadCustomFolders();
      loadArtifacts(artifactVendor);
    }
  }, [mode, artifactVendor]);

  async function openDiscoveredPath(path: string, asSource: boolean) {
    setErrorMsg("");
    const res = await fetch("/api/files/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path })
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Failed to open session");
      return;
    }
    const meta: FileMeta = await res.json();
    setFiles((prev) => [...prev, meta]);
    if (asSource) {
      setSourceFileId(meta.file_id);
      setSourceOffset(0);
      setSelectedSourceLines([]);
      setSpliceOpen(true);
      setSpliceTab("file");
      setMode("transcript");
    } else {
      setActiveFileId(meta.file_id);
      setOffset(0);
    }
    setDiscoverOpen(false);
  }

  function toggleCollapseLine(lineNo: number) {
    setCollapsedLines((prev) => ({ ...prev, [lineNo]: !prev[lineNo] }));
  }

  const detectedRawJsonlCount = React.useMemo(() => {
    const lines = injectText.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    if (lines.length === 0) return 0;
    for (const ln of lines) {
      if (!ln.startsWith("{")) return 0;
      try {
        const obj = JSON.parse(ln);
        if (!obj || typeof obj !== "object" || Array.isArray(obj)) return 0;
      } catch {
        return 0;
      }
    }
    return lines.length;
  }, [injectText]);
  const [injectResult, setInjectResult] = useState<{ format: string; records_count: number; applied_in_place: boolean; backup_path: string | null; preview_jsonl: string } | null>(null);
  const [showThinking, setShowThinking] = useState(false);
  const [showTools, setShowTools] = useState(false);
  const [showSystem, setShowSystem] = useState(false);
  const [showEvents, setShowEvents] = useState(false);
  const [pathInput, setPathInput] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [isDragging, setIsDragging] = useState(false);
  const dragDepthRef = React.useRef(0);
  const [copiedKey, setCopiedKey] = useState<string>("");
  const [jumpLine, setJumpLine] = useState("");
  const [liveTail, setLiveTail] = useState(false);
  const [stats, setStats] = useState<FileStats | null>(null);
  const [presets, setPresets] = useState<Array<{ name: string; search: string; regex: boolean; fieldExpr: string; errorsOnly: boolean; malformedOnly: boolean; kind: string }>>(() => {
    try {
      const raw = localStorage.getItem("tracelens_presets_v1");
      return raw ? JSON.parse(raw) : [];
    } catch {
      return [];
    }
  });

  function copyWithFeedback(key: string, text: string) {
    navigator.clipboard.writeText(text);
    setCopiedKey(key);
    window.setTimeout(() => {
      setCopiedKey((cur) => (cur === key ? "" : cur));
    }, 1200);
  }

  function saveCurrentPreset() {
    const name = window.prompt("Name for this filter preset (e.g. Slow calls, 5xx errors):");
    if (!name || !name.trim()) return;
    const next = [
      ...presets.filter((p) => p.name !== name.trim()),
      { name: name.trim(), search, regex, fieldExpr, errorsOnly, malformedOnly, kind }
    ];
    setPresets(next);
    try {
      localStorage.setItem("tracelens_presets_v1", JSON.stringify(next));
    } catch {
      // ignore storage quota errors
    }
  }

  function applyPreset(name: string) {
    const p = presets.find((x) => x.name === name);
    if (!p) return;
    setSearch(p.search);
    setRegex(p.regex);
    setFieldExpr(p.fieldExpr);
    setErrorsOnly(p.errorsOnly);
    setMalformedOnly(p.malformedOnly);
    setKind(p.kind);
    setOffset(0);
  }

  async function handleJumpToLine(e: React.FormEvent) {
    e.preventDefault();
    const target = parseInt(jumpLine.trim(), 10);
    if (!activeFileId || Number.isNaN(target) || target < 1) return;
    const res = await fetch(`/api/files/${activeFileId}/row/${target}`);
    if (!res.ok) {
      setErrorMsg(`Line #${target} out of range`);
      return;
    }
    const row: JsonlRow = await res.json();
    const pageOffset = Math.floor((target - 1) / limit) * limit;
    setSearch("");
    setFieldExpr("");
    setErrorsOnly(false);
    setMalformedOnly(false);
    setKind("");
    setOffset(pageOffset);
    setSelectedRow(row);
    setJumpLine("");
  }

  // Inspect state
  const [search, setSearch] = useState("");
  const [regex, setRegex] = useState(false);
  const [fieldExpr, setFieldExpr] = useState("");
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [malformedOnly, setMalformedOnly] = useState(false);
  const [kind, setKind] = useState("");
  const [offset, setOffset] = useState(0);
  const [limit] = useState(100);
  const [rowsResp, setRowsResp] = useState<RowsResponse | null>(null);
  const [transcriptRows, setTranscriptRows] = useState<JsonlRow[]>([]);
  const [transcriptMatched, setTranscriptMatched] = useState(0);
  const [transcriptLoadingMore, setTranscriptLoadingMore] = useState(false);
  const [selectedRow, setSelectedRow] = useState<JsonlRow | null>(null);
  const [rawView, setRawView] = useState(false);

  // Diff state
  const [leftId, setLeftId] = useState("");
  const [rightId, setRightId] = useState("");
  const [keyField, setKeyField] = useState("");
  const [onlyChanged, setOnlyChanged] = useState(true);
  const [diffResp, setDiffResp] = useState<DiffResponse | null>(null);

  // Export state
  const [exportFormat, setExportFormat] = useState<"jsonl" | "csv" | "md">("md");
  const [redact, setRedact] = useState(true);
  const [exportPreview, setExportPreview] = useState("");
  const [exportMeta, setExportMeta] = useState<{ rows: string; redactions: string } | null>(null);
  const [handoffStatus, setHandoffStatus] = useState("");

  const activeFile = files.find((f) => f.file_id === activeFileId) || null;

  const targetBaselineTokens = React.useMemo(() => {
    if (stats && (stats.tokens_in > 0 || stats.tokens_out > 0)) {
      return stats.tokens_in + stats.tokens_out;
    }
    if (activeFile && activeFile.file_size_bytes > 0) {
      return Math.round(activeFile.file_size_bytes / 4);
    }
    return 0;
  }, [stats, activeFile]);

  const injectDeltaTokens = React.useMemo(() => estimateTokens(injectText), [injectText]);
  const injectProjectedTokens = targetBaselineTokens + injectDeltaTokens;
  const injectCtxWarning = getContextWarning(injectProjectedTokens);

  const selectedSpliceDeltaTokens = React.useMemo(() => {
    if (!sourceRowsResp || selectedSourceLines.length === 0) return 0;
    const selSet = new Set(selectedSourceLines);
    const opts = {
      includeText: spliceIncludeText,
      includeThinking: spliceIncludeThinking,
      includeTools: spliceIncludeTools
    };
    let sum = 0;
    for (const r of sourceRowsResp.rows) {
      if (selSet.has(r.line_no)) {
        sum += estimateRowTokens(r, opts);
      }
    }
    return sum;
  }, [sourceRowsResp, selectedSourceLines, spliceIncludeText, spliceIncludeThinking, spliceIncludeTools]);

  const spliceProjectedTokens = targetBaselineTokens + selectedSpliceDeltaTokens;
  const spliceCtxWarning = getContextWarning(spliceProjectedTokens);

  const artifactEstTokens = React.useMemo(
    () => (artifactContent ? estimateTokens(artifactContent) : 0),
    [artifactContent]
  );

  async function refreshFiles() {
    const res = await fetch("/api/files");
    if (res.ok) {
      const list: FileMeta[] = await res.json();
      setFiles(list);
      if (list.length > 0) {
        setActiveFileId((prev) => (prev && list.some((f) => f.file_id === prev) ? prev : list[0].file_id));
        setLeftId((prev) => (prev && list.some((f) => f.file_id === prev) ? prev : list[0].file_id));
        if (list.length > 1) {
          setRightId((prev) => (prev && list.some((f) => f.file_id === prev) ? prev : list[1].file_id));
        }
      }
    }
  }

  useEffect(() => {
    fetch("/api/health")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && typeof d.pro === "boolean") setIsPro(d.pro);
      })
      .catch(() => {});
    refreshFiles();
  }, []);

  async function reloadActiveView() {
    setErrorMsg("");
    await refreshFiles();
    if (activeFileId) {
      await fetch(`/api/files/${activeFileId}/refresh`, { method: "POST" }).catch(() => {});
      await refreshFiles();
      if (mode === "transcript") await loadTranscriptBatch(0, false);
      else if (mode === "inspect") await loadRows(offset);
      await loadStats(activeFileId);
    } else if (mode === "artifacts") {
      await loadArtifacts(artifactVendor);
    }
  }

  useEffect(() => {
    function onRefreshKey(e: KeyboardEvent) {
      if (e.key === "F5" || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "r")) {
        e.preventDefault();
        reloadActiveView();
      }
    }
    window.addEventListener("keydown", onRefreshKey);
    return () => window.removeEventListener("keydown", onRefreshKey);
  }, [activeFileId, mode, offset, artifactVendor, search, regex, showThinking, showTools, showSystem, showEvents]);

  async function openPath(e: React.FormEvent) {
    e.preventDefault();
    if (!pathInput.trim()) return;
    setErrorMsg("");
    const res = await fetch("/api/files/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: pathInput.trim().replace(/^"|"$/g, "") })
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Failed to open file");
      return;
    }
    const meta: FileMeta = await res.json();
    setFiles((prev) => [...prev, meta]);
    setActiveFileId(meta.file_id);
    if (!leftId) setLeftId(meta.file_id);
    else if (!rightId) setRightId(meta.file_id);
    setOffset(0);
    setPathInput("");
  }

  async function uploadSingleFile(f: File) {
    setErrorMsg("");
    const fd = new FormData();
    fd.append("file", f);
    const res = await fetch("/api/files/upload", { method: "POST", body: fd });
    if (!res.ok) {
      setErrorMsg(`Upload failed for ${f.name}`);
      return;
    }
    const meta: FileMeta = await res.json();
    setFiles((prev) => [...prev, meta]);
    setActiveFileId(meta.file_id);
    setLeftId((prev) => prev || meta.file_id);
    setRightId((prev) => (prev ? prev : leftId ? meta.file_id : ""));
    setOffset(0);
  }

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const fileList = e.target.files;
    if (!fileList || fileList.length === 0) return;
    for (const f of Array.from(fileList)) {
      await uploadSingleFile(f);
    }
    e.target.value = "";
  }

  async function closeFile(fileId: string, e: React.MouseEvent) {
    e.stopPropagation();
    setErrorMsg("");
    const res = await fetch(`/api/files/${fileId}`, { method: "DELETE" });
    if (!res.ok) {
      setErrorMsg("Failed to close file");
      return;
    }
    const remaining = files.filter((f) => f.file_id !== fileId);
    setFiles(remaining);
    if (activeFileId === fileId) {
      const nextId = remaining[0]?.file_id || "";
      setActiveFileId(nextId);
      setOffset(0);
      if (!nextId) {
        setRowsResp(null);
        setSelectedRow(null);
        setExportPreview("");
        setExportMeta(null);
      }
    }
    if (leftId === fileId) {
      setLeftId(remaining[0]?.file_id || "");
      setDiffResp(null);
    }
    if (rightId === fileId) {
      setRightId(remaining[1]?.file_id || "");
      setDiffResp(null);
    }
  }

  function handleDragEnter(e: React.DragEvent) {
    e.preventDefault();
    dragDepthRef.current += 1;
    if (e.dataTransfer.types.includes("Files")) {
      setIsDragging(true);
    }
  }

  function handleDragOver(e: React.DragEvent) {
    e.preventDefault();
  }

  function handleDragLeave(e: React.DragEvent) {
    e.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) {
      setIsDragging(false);
    }
  }

  async function handleDrop(e: React.DragEvent) {
    if (
      e.dataTransfer.types.includes("application/x-tracelens-turn") ||
      e.dataTransfer.types.includes("application/x-tracelens-splice")
    ) {
      return;
    }
    e.preventDefault();
    dragDepthRef.current = 0;
    setIsDragging(false);
    const dropped = Array.from(e.dataTransfer.files || []);
    if (dropped.length === 0) return;
    for (const f of dropped) {
      await uploadSingleFile(f);
    }
  }

  function transcriptKindsParam(): string {
    const allowed = ["user", "assistant", "error"];
    if (showThinking) allowed.push("thinking");
    if (showTools) allowed.push("tool_call", "tool_result");
    if (showSystem) allowed.push("system");
    if (showEvents) allowed.push("event");
    return allowed.join(",");
  }

  async function loadTranscriptBatch(startOffset: number, append: boolean) {
    if (!activeFileId) return;
    if (append) setTranscriptLoadingMore(true);
    setErrorMsg("");
    const params = new URLSearchParams({
      offset: String(startOffset),
      limit: "50",
      search,
      regex: String(regex),
      kinds: transcriptKindsParam()
    });
    try {
      const res = await fetch(`/api/files/${activeFileId}/rows?${params}`);
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        setErrorMsg(err.detail || "Failed to load transcript");
        return;
      }
      const data: RowsResponse = await res.json();
      setTranscriptMatched(data.matched_lines);
      setRowsResp(data);
      setTranscriptRows((prev) => {
        if (!append) return data.rows;
        const seen = new Set(prev.map((r) => r.line_no));
        const merged = [...prev];
        for (const r of data.rows) {
          if (!seen.has(r.line_no)) merged.push(r);
        }
        return merged;
      });
    } finally {
      if (append) setTranscriptLoadingMore(false);
    }
  }

  async function loadSourceRows(fid: string, targetOffset = sourceOffset) {
    if (!fid) {
      setSourceRowsResp(null);
      return;
    }
    const params = new URLSearchParams({
      offset: String(targetOffset),
      limit: "50",
      kinds: transcriptKindsParam()
    });
    const res = await fetch(`/api/files/${fid}/rows?${params}`);
    if (res.ok) {
      setSourceRowsResp(await res.json());
    }
  }

  useEffect(() => {
    if (spliceOpen && spliceTab === "file" && sourceFileId) {
      loadSourceRows(sourceFileId, sourceOffset);
    }
  }, [spliceOpen, spliceTab, sourceFileId, sourceOffset, showThinking, showTools, showSystem, showEvents]);

  async function openSourcePath(e: React.FormEvent) {
    e.preventDefault();
    if (!sourcePathInput.trim()) return;
    setErrorMsg("");
    const res = await fetch("/api/files/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: sourcePathInput.trim().replace(/^"|"$/g, "") })
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Failed to open source file");
      return;
    }
    const meta: FileMeta = await res.json();
    setFiles((prev) => [...prev, meta]);
    setSourceFileId(meta.file_id);
    setSourceOffset(0);
    setSelectedSourceLines([]);
    setSourcePathInput("");
  }

  function toggleSourceLine(lineNo: number, visibleLineNos: number[], shiftKey: boolean) {
    if (shiftKey && lastSelectedSourceLine !== null) {
      const a = visibleLineNos.indexOf(lastSelectedSourceLine);
      const b = visibleLineNos.indexOf(lineNo);
      if (a !== -1 && b !== -1) {
        const [lo, hi] = a < b ? [a, b] : [b, a];
        const range = visibleLineNos.slice(lo, hi + 1);
        setSelectedSourceLines((prev) => Array.from(new Set([...prev, ...range])).sort((x, y) => x - y));
        setLastSelectedSourceLine(lineNo);
        return;
      }
    }
    setSelectedSourceLines((prev) =>
      prev.includes(lineNo) ? prev.filter((x) => x !== lineNo) : [...prev, lineNo].sort((x, y) => x - y)
    );
    setLastSelectedSourceLine(lineNo);
  }

  async function dropSpliceFromSource(lineNos: number[], position: "before" | "after" | "end", targetLineNo: number | null) {
    if (!sourceFileId || !activeFileId || lineNos.length === 0) return;
    setErrorMsg("");
    setSpliceStatus("");
    const res = await fetch("/api/splice", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_file_id: sourceFileId,
        target_file_id: activeFileId,
        source_line_nos: lineNos,
        position,
        target_line_no: targetLineNo,
        convert_schema: convertSchema,
        include_text: spliceIncludeText,
        include_thinking: spliceIncludeThinking,
        include_tool_calls: spliceIncludeTools
      })
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Splice failed");
      return;
    }
    const data = await res.json();
    setSelectedSourceLines([]);
    setDropTarget(null);
    setSpliceStatus(
      `Spliced ${data.spliced_count} block(s)${data.converted ? ` (converted → ${data.target_format})` : ""} ${position === "end" ? "at end" : `${position} #${targetLineNo}`} (backup saved).`
    );
    await refreshFiles();
    if (mode === "transcript") await loadTranscriptBatch(0, false);
    else await loadRows(offset);
    await loadStats(activeFileId);
  }

  async function dropInjectTurn(position: "before" | "after" | "end", lineNo: number | null) {
    if (!activeFileId || !injectText.trim()) return;
    setErrorMsg("");
    setSpliceStatus("");
    const res = await fetch(`/api/files/${activeFileId}/inject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        role: injectRole,
        text: injectText,
        position,
        line_no: lineNo,
        apply_in_place: true
      })
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Turn injection failed");
      return;
    }
    const data = await res.json();
    setInjectText("");
    setDropTarget(null);
    setSpliceStatus(
      `Inserted ${data.records_count} record(s) ${position === "end" ? "at end" : `${position} #${lineNo}`} (backup saved).`
    );
    await refreshFiles();
    if (mode === "transcript") await loadTranscriptBatch(0, false);
    else await loadRows(offset);
    await loadStats(activeFileId);
  }

  async function undoLastEdit() {
    if (!activeFileId) return;
    setErrorMsg("");
    const res = await fetch(`/api/files/${activeFileId}/undo`, { method: "POST" });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Nothing to undo");
      return;
    }
    const data = await res.json();
    setSpliceStatus(`Undid last change (restored ${data.new_line_count} lines · ${data.remaining_undos} undo left).`);
    await refreshFiles();
    if (mode === "transcript") await loadTranscriptBatch(0, false);
    else await loadRows(offset);
    await loadStats(activeFileId);
  }

  async function deleteTurn(lineNo: number, summary: string) {
    if (!activeFileId) return;
    const snippet = summary ? `\n\n"${summary.slice(0, 120)}"` : "";
    if (!window.confirm(`Delete turn #${lineNo} from this session?${snippet}\n\nAn automatic .bak backup will be created so you can click Undo anytime.`)) {
      return;
    }
    setErrorMsg("");
    const res = await fetch(`/api/files/${activeFileId}/delete-lines`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ line_nos: [lineNo] })
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Failed to delete turn");
      return;
    }
    setSpliceStatus(`Deleted #${lineNo} (backup saved — click Undo to restore).`);
    await refreshFiles();
    if (mode === "transcript") await loadTranscriptBatch(0, false);
    else await loadRows(offset);
    await loadStats(activeFileId);
  }

  async function loadRows(targetOffset = offset) {
    if (!activeFileId) return;
    setErrorMsg("");
    const params = new URLSearchParams({
      offset: String(targetOffset),
      limit: String(limit),
      search,
      regex: String(regex),
      field_expr: fieldExpr,
      errors_only: String(errorsOnly),
      malformed_only: String(malformedOnly),
      kind
    });
    const res = await fetch(`/api/files/${activeFileId}/rows?${params}`);
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Filter failed");
      return;
    }
    const data: RowsResponse = await res.json();
    setRowsResp(data);
    setSelectedRow(data.rows[0] || null);
  }

  async function loadStats(fid: string) {
    if (!fid) {
      setStats(null);
      return;
    }
    const res = await fetch(`/api/files/${fid}/stats`);
    if (res.ok) {
      setStats(await res.json());
    }
  }

  useEffect(() => {
    if (activeFileId) {
      loadStats(activeFileId);
    } else {
      setStats(null);
    }
  }, [activeFileId]);

  useEffect(() => {
    if (!liveTail || !activeFileId) return;
    const timer = window.setInterval(async () => {
      const res = await fetch(`/api/files/${activeFileId}/refresh`, { method: "POST" });
      if (!res.ok) return;
      const updated = await res.json();
      if (updated.added_lines > 0) {
        setFiles((prev) =>
          prev.map((f) =>
            f.file_id === activeFileId
              ? { ...f, line_count: updated.line_count, file_size_bytes: updated.file_size_bytes }
              : f
          )
        );
        if (mode === "transcript") {
          const tailOffset = Math.max(0, transcriptRows.length - 2);
          const params = new URLSearchParams({
            offset: String(tailOffset),
            limit: "50",
            search,
            regex: String(regex),
            kinds: transcriptKindsParam()
          });
          const tRes = await fetch(`/api/files/${activeFileId}/rows?${params}`);
          if (tRes.ok) {
            const tData: RowsResponse = await tRes.json();
            setTranscriptMatched(tData.matched_lines);
            setRowsResp(tData);
            if (tData.rows.length > 0) {
              setTranscriptRows((prev) => {
                const byLine = new Map(prev.map((r) => [r.line_no, r]));
                for (const r of tData.rows) {
                  byLine.set(r.line_no, r);
                }
                return Array.from(byLine.values()).sort((a, b) => a.line_no - b.line_no);
              });
            }
          }
        } else {
          const lastPageOffset = Math.floor(Math.max(0, updated.line_count - 1) / limit) * limit;
          setOffset(lastPageOffset);
          loadRows(lastPageOffset);
        }
        loadStats(activeFileId);
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [liveTail, activeFileId, limit, mode, transcriptRows.length, search, regex, showThinking, showTools, showSystem, showEvents]);

  useEffect(() => {
    if (!activeFileId) {
      setTranscriptRows([]);
      setTranscriptMatched(0);
      return;
    }
    if (mode === "transcript") {
      loadTranscriptBatch(0, false);
    } else if (mode === "inspect") {
      loadRows(offset);
    }
  }, [activeFileId, offset, errorsOnly, malformedOnly, kind, mode, showThinking, showTools, showSystem, showEvents]);

  useEffect(() => {
    if (mode !== "inspect" || !rowsResp || rowsResp.rows.length === 0) return;
    function onKeyDown(e: KeyboardEvent) {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      const rows = rowsResp!.rows;
      const curIdx = selectedRow ? rows.findIndex((r) => r.line_no === selectedRow.line_no) : -1;
      if (e.key === "ArrowRight") {
        const next = curIdx < rows.length - 1 ? rows[curIdx + 1] : rows[rows.length - 1];
        if (next) setSelectedRow(next);
      } else {
        const prev = curIdx > 0 ? rows[curIdx - 1] : rows[0];
        if (prev) setSelectedRow(prev);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mode, rowsResp, selectedRow]);

  async function runDiff() {
    if (!leftId || !rightId) return;
    setErrorMsg("");
    const res = await fetch("/api/diff", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        left_file_id: leftId,
        right_file_id: rightId,
        key_field: keyField || null,
        only_changed: onlyChanged,
        limit: 200
      })
    });
    if (!res.ok) {
      setErrorMsg("Diff failed");
      return;
    }
    setDiffResp(await res.json());
  }

  async function runExport(download: boolean) {
    if (!activeFileId) return;
    setErrorMsg("");
    const res = await fetch(`/api/files/${activeFileId}/export`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        format: exportFormat,
        redact,
        search,
        regex,
        field_expr: fieldExpr,
        errors_only: errorsOnly,
        malformed_only: malformedOnly,
        kind
      })
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      setErrorMsg(err.detail || "Export failed");
      return;
    }
    const text = await res.text();
    setExportPreview(text.slice(0, 12000));
    setExportMeta({
      rows: res.headers.get("X-TraceLens-Exported-Rows") || "?",
      redactions: res.headers.get("X-TraceLens-Redactions") || "0"
    });
    if (download) {
      const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${activeFile?.file_name || "export"}.${exportFormat}`;
      a.click();
      URL.revokeObjectURL(url);
    }
  }

  async function copyHandoffPacket() {
    if (!activeFileId) return;
    setErrorMsg("");
    setHandoffStatus("Building...");
    try {
      const res = await fetch(`/api/files/${activeFileId}/handoff`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ max_tokens: 8000, max_chars_per_turn: 2400, include_artifacts: true })
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        setErrorMsg(err.detail || "Handoff export failed");
        setHandoffStatus("");
        return;
      }
      const data = await res.json();
      const md: string = data.markdown || "";
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(md);
        setHandoffStatus(`Copied (~${Number(data.est_tokens || 0).toLocaleString()} tok)`);
      } else {
        const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `${activeFile?.file_name || "session"}.handoff.md`;
        a.click();
        URL.revokeObjectURL(url);
        setHandoffStatus(`Saved (~${Number(data.est_tokens || 0).toLocaleString()} tok)`);
      }
      window.setTimeout(() => setHandoffStatus(""), 3500);
    } catch (err) {
      setErrorMsg(String(err));
      setHandoffStatus("");
    }
  }

  return (
    <div
      className="app"
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      {isDragging && (
        <div className="drop-overlay">
          <div className="drop-box">
            <strong>Drop JSONL / NDJSON file(s) to open</strong>
            <span>Supports single files or dropping two runs at once for side-by-side diffing</span>
          </div>
        </div>
      )}
      <header className="topbar">
        <span className="brand" style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
          <img src="/favicon.svg" alt="TraceLens logo" width={24} height={24} style={{ borderRadius: 6 }} />
          <span>TraceLens</span>
        </span>
        <form className="path-form" onSubmit={openPath}>
          <input
            value={pathInput}
            onChange={(e) => setPathInput(e.target.value)}
            placeholder={t.openPathPlaceholder}
            style={{ flex: 1 }}
          />
          <button type="submit" className="btn-primary">
            {t.openPath}
          </button>
        </form>
        <button type="button" onClick={openDiscover} title="Auto-discover local Claude Code, Codex, Kimi, and Antigravity sessions">
          {t.discoverSessions}
        </button>
        <label style={{ cursor: "pointer" }}>
          <input type="file" multiple accept=".jsonl,.ndjson,.log,.txt" onChange={handleUpload} style={{ display: "none" }} />
          <span style={{ padding: "6px 10px", border: "1px solid var(--border)", borderRadius: 6, background: "var(--surface-2)", fontSize: 12 }}>
            {t.uploadFile}
          </span>
        </label>
        <select
          value={lang}
          onChange={(e) => changeLang(e.target.value as Lang)}
          title="UI Language"
          style={{ width: 68, minWidth: 68 }}
        >
          {(Object.keys(LANG_LABELS) as Lang[]).map((code) => (
            <option key={code} value={code}>
              {LANG_LABELS[code]}
            </option>
          ))}
        </select>
        <div className="tabs">
          <button
            type="button"
            onClick={reloadActiveView}
            title="Reload active session from disk / SQLite (F5 or Ctrl+R)"
          >
            ↻
          </button>
          <button
            type="button"
            className={`live-btn ${liveTail ? "active" : ""}`}
            disabled={!activeFileId}
            onClick={() => setLiveTail(!liveTail)}
            title="Auto-stream newly appended lines every 1.5s"
          >
            <span className="live-dot" />
            {liveTail ? t.liveTailOn : t.liveTail}
          </button>
          <button className={`tab ${mode === "transcript" ? "active" : ""}`} onClick={() => setMode("transcript")}>
            {t.tabTranscript}
          </button>
          <button className={`tab ${mode === "inspect" ? "active" : ""}`} onClick={() => setMode("inspect")}>
            {t.tabInspect}
          </button>
          <button className={`tab ${mode === "diff" ? "active" : ""}`} onClick={() => setMode("diff")}>
            {t.tabDiff}
          </button>
          {isPro && (
            <button className={`tab ${mode === "repair" ? "active" : ""}`} onClick={() => setMode("repair")}>
              {t.tabRepair}
            </button>
          )}
          <button className={`tab ${mode === "artifacts" ? "active" : ""}`} onClick={() => setMode("artifacts")}>
            {t.tabArtifacts}
          </button>
          <button className={`tab ${mode === "export" ? "active" : ""}`} onClick={() => setMode("export")}>
            {t.tabExport}
          </button>
        </div>
      </header>

      {errorMsg && <div className="err-banner">{errorMsg}</div>}

      <div className="file-strip">
        {files.length === 0 ? (
          <span style={{ color: "var(--muted)" }}>{t.noFilesLoaded}</span>
        ) : (
          files.map((f) => (
            <div
              key={f.file_id}
              className={`file-pill ${f.file_id === activeFileId ? "active" : ""}`}
              onClick={() => {
                setActiveFileId(f.file_id);
                setOffset(0);
              }}
            >
              <strong>{f.file_name}</strong>
              <span className="badge">{f.detected_format}</span>
              <span className="badge">{f.line_count.toLocaleString()} lines</span>
              <span className="badge">{formatBytes(f.file_size_bytes)}</span>
              <span className="badge">{f.index_time_ms}ms</span>
              <button
                type="button"
                className="file-close"
                title={`Remove ${f.file_name}`}
                aria-label={`Remove ${f.file_name}`}
                onClick={(e) => closeFile(f.file_id, e)}
              >
                ×
              </button>
            </div>
          ))
        )}
      </div>

      {stats && (
        <div className="stats-strip">
          <span className="stat-item">
            Lines: <strong>{stats.total_lines.toLocaleString()}</strong>
          </span>
          {(stats.tokens_in > 0 || stats.tokens_out > 0) && (
            <span className="stat-item">
              Tokens: <strong>{stats.tokens_in.toLocaleString()}</strong> in /{" "}
              <strong>{stats.tokens_out.toLocaleString()}</strong> out
              {stats.cache_read_tokens > 0 && (
                <> · <strong>{stats.cache_read_tokens.toLocaleString()}</strong> cache</>
              )}
            </span>
          )}
          {stats.avg_duration_ms != null && (
            <span className="stat-item">
              Latency: <strong>{stats.avg_duration_ms}ms</strong> avg /{" "}
              <strong>{stats.max_duration_ms}ms</strong> max
            </span>
          )}
          <span
            className="stat-item"
            style={{ cursor: stats.error_count > 0 ? "pointer" : "default" }}
            onClick={() => {
              if (stats.error_count > 0) {
                setMode("inspect");
                setErrorsOnly(true);
                setOffset(0);
              }
            }}
            title={stats.error_count > 0 ? "Click to filter errors" : undefined}
          >
            Errors: <strong style={{ color: stats.error_count > 0 ? "var(--red)" : "var(--green)" }}>{stats.error_count}</strong>
          </span>
          {stats.top_tools.length > 0 && (
            <span className="stat-item">
              Tools:{" "}
              {stats.top_tools.map((t) => (
                <span key={t.name} className="badge" style={{ marginRight: 4 }}>
                  {t.name}×{t.count}
                </span>
              ))}
            </span>
          )}
          {stats.models.length > 0 && (
            <span className="stat-item" style={{ marginLeft: "auto" }}>
              Models: <strong>{stats.models.join(", ")}</strong>
            </span>
          )}
        </div>
      )}

      {mode === "transcript" && (() => {
        const visibleRows = transcriptRows.filter((r) => {
          const k = r.trace.kind;
          if (k === "assistant" && !r.trace.text && !showTools && !(showThinking && r.trace.thinking)) return false;
          return true;
        });
        const hasMore = transcriptRows.length < transcriptMatched;

        return (
        <>
          <form
            className="filterbar"
            onSubmit={(e) => {
              e.preventDefault();
              loadTranscriptBatch(0, false);
            }}
          >
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder={t.searchTranscript} />
            <label className="toggle-label">
              <input type="checkbox" checked={showThinking} onChange={(e) => setShowThinking(e.target.checked)} /> {t.showThinking}
            </label>
            <label className="toggle-label">
              <input type="checkbox" checked={showTools} onChange={(e) => setShowTools(e.target.checked)} /> {t.showTools}
            </label>
            <label className="toggle-label">
              <input type="checkbox" checked={showSystem} onChange={(e) => setShowSystem(e.target.checked)} /> {t.showSystem}
            </label>
            <label className="toggle-label">
              <input type="checkbox" checked={showEvents} onChange={(e) => setShowEvents(e.target.checked)} /> {t.showEvents}
            </label>
            <label className="toggle-label">
              <input type="checkbox" checked={renderMarkdown} onChange={(e) => setRenderMarkdown(e.target.checked)} /> {t.markdown}
            </label>
            <button type="submit" className="btn-primary">{t.search}</button>
            {isPro && (
              <>
                <button
                  type="button"
                  className={spliceOpen ? "btn-primary" : ""}
                  disabled={!activeFileId}
                  onClick={() => setSpliceOpen(!spliceOpen)}
                >
                  {spliceOpen ? t.hideDragSplice : t.dragSplice}
                </button>
                <button
                  type="button"
                  disabled={!activeFileId}
                  onClick={undoLastEdit}
                  title="Restore target JSONL from the latest automatic .bak backup"
                >
                  {t.undo}
                </button>
              </>
            )}
            <button
              type="button"
              disabled={!activeFileId}
              onClick={copyHandoffPacket}
              title="Copy a deterministic, token-budgeted (~8K tok) Markdown handoff packet with clean turns, touched files, and artifacts"
            >
              {handoffStatus || "Copy Handoff"}
            </button>
            {visibleRows.length > 0 && (
              <>
                <button
                  type="button"
                  onClick={() => {
                    const next: Record<number, boolean> = {};
                    const allCollapsed = visibleRows.every((r) => collapsedLines[r.line_no]);
                    for (const r of visibleRows) next[r.line_no] = !allCollapsed;
                    setCollapsedLines(next);
                  }}
                >
                  {visibleRows.every((r) => collapsedLines[r.line_no]) ? t.expandAll : t.collapseAll}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    const plain = visibleRows
                      .map((r) => `[#${r.line_no} ${r.trace.actor.toUpperCase()}]\n${r.trace.text || r.trace.thinking || r.trace.summary}`)
                      .join("\n\n---\n\n");
                    copyWithFeedback("transcript-all", plain);
                  }}
                >
                  {copiedKey === "transcript-all" ? t.copied : t.copyText}
                </button>
              </>
            )}
            {activeFileId && (
              <span className="badge" style={{ marginLeft: "auto" }}>
                Loaded {visibleRows.length.toLocaleString()} / {transcriptMatched.toLocaleString()} matching turns
              </span>
            )}
          </form>

          <div className={spliceOpen && activeFileId ? "splice-split" : "panel-body"} style={spliceOpen && activeFileId ? undefined : { display: "flex", flexDirection: "column" }}>
            {spliceOpen && activeFileId && (() => {
              const srcVisible = sourceRowsResp
                ? sourceRowsResp.rows.filter((r) => {
                    const k = r.trace.kind;
                    if (k === "thinking" && !showThinking) return false;
                    if (k === "system" && !showSystem) return false;
                    if (k === "event" && !showEvents) return false;
                    if ((k === "tool_call" || k === "tool_result") && !showTools) return false;
                    if (k === "assistant" && !r.trace.text && !showTools && !(showThinking && r.trace.thinking)) return false;
                    return true;
                  })
                : [];
              const srcVisibleIds = srcVisible.map((r) => r.line_no);

              return (
                <div className="splice-source-pane">
                  <div className="splice-source-head">
                    <div style={{ display: "flex", gap: 6, alignItems: "center", justifyContent: "space-between", flexWrap: "wrap" }}>
                      <div className="tabs">
                        <button type="button" className={`tab ${spliceTab === "file" ? "active" : ""}`} onClick={() => setSpliceTab("file")}>
                          From JSONL File
                        </button>
                        <button type="button" className={`tab ${spliceTab === "text" ? "active" : ""}`} onClick={() => setSpliceTab("text")}>
                          Paste Text / Raw
                        </button>
                      </div>
                      {spliceStatus && <span style={{ color: "var(--green)", fontSize: 11 }}>{spliceStatus}</span>}
                    </div>
                    {activeFile?.detected_format === "antigravity" ? (
                      <div style={{ fontSize: 11, color: "var(--yellow)", background: "rgba(210, 153, 34, 0.1)", border: "1px solid rgba(210, 153, 34, 0.35)", borderRadius: 6, padding: "6px 8px" }}>
                        Antigravity <code>transcript.jsonl</code> is an exported log mirror — edits update the archive file only, not Antigravity's live chat context.
                      </div>
                    ) : (
                      <div style={{ fontSize: 11, color: "var(--muted)" }}>
                        Live write-back &amp; delete confirmed in OpenCode, Hermes &amp; Pi (UI + context) and Kimi (context memory); Claude Code &amp; Codex write native schema with automatic <code>.bak</code> backups.
                      </div>
                    )}

                    {spliceTab === "file" ? (
                      <>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          <select
                            style={{ flex: 1, minWidth: 160 }}
                            value={sourceFileId}
                            onChange={(e) => {
                              setSourceFileId(e.target.value);
                              setSourceOffset(0);
                              setSelectedSourceLines([]);
                            }}
                          >
                            <option value="">Select source JSONL...</option>
                            {files.map((f) => (
                              <option key={f.file_id} value={f.file_id}>
                                {f.file_name} ({f.line_count} lines)
                              </option>
                            ))}
                          </select>
                        </div>
                        <form onSubmit={openSourcePath} style={{ display: "flex", gap: 6 }}>
                          <input
                            value={sourcePathInput}
                            onChange={(e) => setSourcePathInput(e.target.value)}
                            placeholder="Or paste another .jsonl path to open side-by-side..."
                            style={{ flex: 1, minWidth: 120 }}
                          />
                          <button type="submit">Open Source</button>
                        </form>
                        {srcVisible.length > 0 && (
                          <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                            <button
                              type="button"
                              onClick={() => setSelectedSourceLines(srcVisibleIds)}
                            >
                              Select All ({srcVisibleIds.length})
                            </button>
                            <button
                              type="button"
                              disabled={selectedSourceLines.length === 0}
                              onClick={() => setSelectedSourceLines([])}
                            >
                              Clear
                            </button>
                            <label
                              className="toggle-label"
                              title="When source and target vendors differ, convert spliced turns into the target file's native schema"
                            >
                              <input
                                type="checkbox"
                                checked={convertSchema}
                                onChange={(e) => setConvertSchema(e.target.checked)}
                              />
                              Convert schema
                            </label>
                            <div style={{ width: "100%", display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", paddingTop: 4, borderTop: "1px solid var(--border)" }}>
                              <label className="toggle-label" title="Include main user/assistant response text">
                                <input type="checkbox" checked={spliceIncludeText} onChange={(e) => setSpliceIncludeText(e.target.checked)} />
                                Include response text
                              </label>
                              <label className="toggle-label" title="Uncheck to strip vendor thinking / reasoning blocks when splicing">
                                <input type="checkbox" checked={spliceIncludeThinking} onChange={(e) => setSpliceIncludeThinking(e.target.checked)} />
                                Include thinking / reasoning
                              </label>
                              <label className="toggle-label" title="Uncheck to strip bulky tool calls and tool output dumps">
                                <input type="checkbox" checked={spliceIncludeTools} onChange={(e) => setSpliceIncludeTools(e.target.checked)} />
                                Include tool calls &amp; tool outputs
                              </label>
                            </div>
                            {selectedSourceLines.length > 0 && (
                              <>
                                <div style={{ width: "100%", display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", fontSize: 11.5 }}>
                                  <span className="badge user">+{formatEstTokens(selectedSpliceDeltaTokens)} est. tok</span>
                                  <span style={{ color: "var(--muted)" }}>
                                    Projected: ~{formatEstTokens(targetBaselineTokens)} → <strong>~{formatEstTokens(spliceProjectedTokens)} est. tok</strong>
                                  </span>
                                  {spliceCtxWarning && (
                                    <span
                                      className="badge"
                                      style={{
                                        color: spliceCtxWarning.level === "danger" ? "var(--red)" : "var(--yellow)",
                                        borderColor: spliceCtxWarning.level === "danger" ? "var(--red)" : "var(--yellow)"
                                      }}
                                    >
                                      ⚠ {spliceCtxWarning.label}
                                    </span>
                                  )}
                                </div>
                                <div
                                  className="drag-turn-chip"
                                  draggable
                                  onDragStart={(e) => {
                                    e.dataTransfer.setData("application/x-tracelens-splice", JSON.stringify(selectedSourceLines));
                                    e.dataTransfer.effectAllowed = "copy";
                                  }}
                                  onDragEnd={() => setDropTarget(null)}
                                >
                                  ⋮⋮ Drag {selectedSourceLines.length} selected →
                                </div>
                                <button
                                  type="button"
                                  className="btn-primary"
                                  onClick={() => dropSpliceFromSource(selectedSourceLines, "end", null)}
                                >
                                  Append {selectedSourceLines.length}
                                </button>
                              </>
                            )}
                          </div>
                        )}
                      </>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                          {detectedRawJsonlCount > 0 ? (
                            <span className="badge tool_result">
                              Raw JSONL ({detectedRawJsonlCount} line{detectedRawJsonlCount > 1 ? "s" : ""} · verbatim)
                            </span>
                          ) : (
                            <>
                              <select value={injectRole} onChange={(e) => setInjectRole(e.target.value as "user" | "assistant" | "system")}>
                                <option value="user">user</option>
                                <option value="assistant">assistant</option>
                                <option value="system">system</option>
                              </select>
                              <span className="badge">{activeFile?.detected_format || "generic"}</span>
                            </>
                          )}
                          {injectText.trim() && (
                            <div
                              className="drag-turn-chip"
                              draggable
                              onDragStart={(e) => {
                                e.dataTransfer.setData("application/x-tracelens-turn", "1");
                                e.dataTransfer.effectAllowed = "copyMove";
                              }}
                              onDragEnd={() => setDropTarget(null)}
                            >
                              ⋮⋮ Drag onto target →
                            </div>
                          )}
                          <button
                            type="button"
                            style={{ marginLeft: "auto" }}
                            disabled={!injectText.trim()}
                            onClick={() => dropInjectTurn("end", null)}
                          >
                            Append
                          </button>
                        </div>
                        <textarea
                          value={injectText}
                          onChange={(e) => setInjectText(e.target.value)}
                          rows={4}
                          placeholder="Paste plain text OR raw JSONL lines here, then drag onto any target card..."
                          style={{
                            width: "100%",
                            background: "#0d1117",
                            color: "var(--text)",
                            border: "1px solid var(--border)",
                            borderRadius: 6,
                            padding: 8,
                            fontFamily: "var(--mono)",
                            fontSize: 12
                          }}
                        />
                        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", fontSize: 11.5 }}>
                          <span className="badge user">+{formatEstTokens(injectDeltaTokens)} est. tok</span>
                          <span style={{ color: "var(--muted)" }}>
                            Projected: ~{formatEstTokens(targetBaselineTokens)} → <strong>~{formatEstTokens(injectProjectedTokens)} est. tok</strong>
                          </span>
                          {injectCtxWarning && (
                            <span
                              className="badge"
                              style={{
                                color: injectCtxWarning.level === "danger" ? "var(--red)" : "var(--yellow)",
                                borderColor: injectCtxWarning.level === "danger" ? "var(--red)" : "var(--yellow)"
                              }}
                            >
                              ⚠ {injectCtxWarning.label}
                            </span>
                          )}
                        </div>
                      </div>
                    )}
                  </div>

                  {spliceTab === "file" && (
                    <>
                      <div className="splice-source-list">
                        {!sourceRowsResp ? (
                          <div className="empty-state">
                            Select an open file or paste a <code>.jsonl</code> path above. Check multiple cards (Shift-click for ranges) and drag them onto the main transcript on the right.
                          </div>
                        ) : (
                          srcVisible.map((r) => {
                            const isSel = selectedSourceLines.includes(r.line_no);
                            return (
                              <div
                                key={r.line_no}
                                className={`msg-card ${r.trace.kind} src-draggable ${isSel ? "src-selected" : ""}`}
                                draggable
                                onClick={(e) => toggleSourceLine(r.line_no, srcVisibleIds, e.shiftKey)}
                                onDragStart={(e) => {
                                  const payload = isSel ? selectedSourceLines : [r.line_no];
                                  e.dataTransfer.setData("application/x-tracelens-splice", JSON.stringify(payload));
                                  e.dataTransfer.effectAllowed = "copy";
                                }}
                                onDragEnd={() => setDropTarget(null)}
                              >
                                <div className="msg-head">
                                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                                    <input
                                      type="checkbox"
                                      checked={isSel}
                                      onChange={() => {}}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        toggleSourceLine(r.line_no, srcVisibleIds, e.shiftKey);
                                      }}
                                    />
                                    <span className={`badge ${r.trace.kind}`}>{r.trace.kind.toUpperCase()}</span>
                                    <strong>#{r.line_no}</strong>
                                  </div>
                                  <span style={{ color: "var(--muted)", fontSize: 11 }}>⋮⋮ drag</span>
                                </div>
                                <div className="msg-body" style={{ fontSize: 12.5 }}>
                                  {(r.trace.text || r.trace.thinking || r.trace.summary).slice(0, 320)}
                                  {(r.trace.text || r.trace.thinking || "").length > 320 ? "…" : ""}
                                </div>
                              </div>
                            );
                          })
                        )}
                      </div>
                      {sourceRowsResp && (
                        <div className="pager">
                          <span>
                            Source {sourceRowsResp.matched_lines === 0 ? 0 : sourceOffset + 1}–{Math.min(sourceOffset + 50, sourceRowsResp.matched_lines)} / {sourceRowsResp.matched_lines}
                          </span>
                          <div style={{ display: "flex", gap: 6 }}>
                            <button disabled={sourceOffset === 0} onClick={() => setSourceOffset(Math.max(0, sourceOffset - 50))}>
                              Prev
                            </button>
                            <button
                              disabled={sourceOffset + 50 >= sourceRowsResp.matched_lines}
                              onClick={() => setSourceOffset(sourceOffset + 50)}
                            >
                              Next
                            </button>
                          </div>
                        </div>
                      )}
                    </>
                  )}
                </div>
              );
            })()}
            <div
              className={spliceOpen && activeFileId ? "panel-body" : ""}
              style={{ flex: 1, overflow: "auto" }}
              onScroll={(e) => {
                if (!hasMore || transcriptLoadingMore) return;
                const el = e.currentTarget;
                if (el.scrollHeight - el.scrollTop - el.clientHeight < 400) {
                  loadTranscriptBatch(transcriptRows.length, true);
                }
              }}
            >
            {!activeFileId ? (
              <div className="empty-state">
                Drag & drop a <code>.jsonl</code> transcript anywhere, paste a local path above, or click Upload File.
              </div>
            ) : visibleRows.length === 0 ? (
              <div className="empty-state">
                <div style={{ marginBottom: 10 }}>
                  No matching turns with the current toggles/search.
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setShowThinking(true);
                    setShowTools(true);
                    setShowSystem(true);
                    setShowEvents(true);
                  }}
                >
                  Show All Types
                </button>
              </div>
            ) : (
              <div className="transcript-feed">
                {visibleRows.map((r) => (
                    <div
                      key={r.line_no}
                      className={`msg-card ${r.trace.kind}${
                        dropTarget?.lineNo === r.line_no ? ` drop-${dropTarget.side}` : ""
                      }`}
                      onDragOver={(e) => {
                        if (
                          !e.dataTransfer.types.includes("application/x-tracelens-turn") &&
                          !e.dataTransfer.types.includes("application/x-tracelens-splice")
                        ) {
                          return;
                        }
                        e.preventDefault();
                        const rect = e.currentTarget.getBoundingClientRect();
                        const side = e.clientY - rect.top < rect.height / 2 ? "before" : "after";
                        setDropTarget({ lineNo: r.line_no, side });
                      }}
                      onDragLeave={() => {
                        setDropTarget((cur) => (cur?.lineNo === r.line_no ? null : cur));
                      }}
                      onDrop={(e) => {
                        const isSplice = e.dataTransfer.types.includes("application/x-tracelens-splice");
                        const isTurn = e.dataTransfer.types.includes("application/x-tracelens-turn");
                        if (!isSplice && !isTurn) return;
                        e.preventDefault();
                        e.stopPropagation();
                        const rect = e.currentTarget.getBoundingClientRect();
                        const side = e.clientY - rect.top < rect.height / 2 ? "before" : "after";
                        if (isSplice) {
                          try {
                            const lines: number[] = JSON.parse(e.dataTransfer.getData("application/x-tracelens-splice") || "[]");
                            dropSpliceFromSource(lines, side, r.line_no);
                          } catch {
                            setErrorMsg("Failed to parse dragged block selection");
                          }
                        } else {
                          dropInjectTurn(side, r.line_no);
                        }
                      }}
                    >
                      <div className="msg-head">
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          <button
                            type="button"
                            className="row-copy-btn"
                            onClick={() => toggleCollapseLine(r.line_no)}
                            title={collapsedLines[r.line_no] ? "Expand card" : "Collapse card"}
                          >
                            {collapsedLines[r.line_no] ? "▸" : "▾"}
                          </button>
                          <span className={`badge ${r.trace.kind}`}>{r.trace.kind.toUpperCase()}</span>
                          <strong>{r.trace.tool_name || r.trace.actor}</strong>
                          {r.trace.model && <span className="badge">{r.trace.model}</span>}
                          {r.trace.tokens_in != null && (
                            <span className="badge">
                              in:{r.trace.tokens_in.toLocaleString()} / out:{(r.trace.tokens_out ?? 0).toLocaleString()}
                            </span>
                          )}
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          {r.trace.timestamp && <span className="badge">{r.trace.timestamp}</span>}
                          <button
                            type="button"
                            onClick={() => {
                              const payload =
                                r.trace.text ||
                                r.trace.thinking ||
                                (r.trace.tool_calls && r.trace.tool_calls.length > 0
                                  ? JSON.stringify(r.trace.tool_calls, null, 2)
                                  : JSON.stringify(r.data, null, 2));
                              copyWithFeedback(`msg-${r.line_no}`, payload);
                            }}
                          >
                            {copiedKey === `msg-${r.line_no}` ? "Copied!" : "Copy"}
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedRow(r);
                              setMode("inspect");
                            }}
                          >
                            #{r.line_no} JSON
                          </button>
                          {isPro && (
                            <button
                              type="button"
                              style={{ color: "var(--red)" }}
                              title={`Delete #${r.line_no} (creates automatic .bak backup)`}
                              onClick={() => deleteTurn(r.line_no, r.trace.text || r.trace.summary)}
                            >
                              Delete
                            </button>
                          )}
                        </div>
                      </div>

                      {collapsedLines[r.line_no] ? (
                        <div
                          style={{
                            color: "var(--muted)",
                            fontSize: 12,
                            whiteSpace: "nowrap",
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            cursor: "pointer"
                          }}
                          onClick={() => toggleCollapseLine(r.line_no)}
                        >
                          {r.trace.summary}
                        </div>
                      ) : (
                        <>
                          {r.trace.text && r.trace.kind !== "tool_result" && (
                            renderMarkdown ? (
                              <MarkdownView text={r.trace.text} />
                            ) : (
                              <div className="msg-body">{r.trace.text}</div>
                            )
                          )}

                          {r.trace.kind === "tool_result" && (
                            <details className="msg-details">
                              <summary>Tool Output ({r.trace.text.length.toLocaleString()} chars) — {r.trace.summary}</summary>
                              <pre>{r.trace.text}</pre>
                            </details>
                          )}

                          {showThinking && r.trace.thinking && (
                            <details className="msg-details" open>
                              <summary>Thinking ({r.trace.thinking.length.toLocaleString()} chars)</summary>
                              <pre>{r.trace.thinking}</pre>
                            </details>
                          )}

                          {showTools && r.trace.tool_calls && r.trace.tool_calls.length > 0 && (
                            <details className="msg-details">
                              <summary>
                                Tool Calls ({r.trace.tool_calls.length}): {r.trace.tool_calls.map((t) => t.name).join(", ")}
                              </summary>
                              <pre>{JSON.stringify(r.trace.tool_calls, null, 2)}</pre>
                            </details>
                          )}

                          {r.trace.kind === "event" && !r.trace.text && (
                            <details className="msg-details">
                              <summary>Event payload — {r.trace.summary}</summary>
                              <pre>{JSON.stringify(r.data, null, 2)}</pre>
                            </details>
                          )}
                        </>
                      )}
                    </div>
                  ))}
                {hasMore && (
                  <div style={{ textAlign: "center", padding: "12px 0 24px" }}>
                    <button
                      type="button"
                      disabled={transcriptLoadingMore}
                      onClick={() => loadTranscriptBatch(transcriptRows.length, true)}
                    >
                      {transcriptLoadingMore
                        ? "Loading more turns..."
                        : `Load more (${(transcriptMatched - transcriptRows.length).toLocaleString()} remaining)`}
                    </button>
                  </div>
                )}
              </div>
            )}
            </div>
          </div>
        </>
        );
      })()}

      {mode === "inspect" && (
        <>
          <form
            className="filterbar"
            onSubmit={(e) => {
              e.preventDefault();
              setOffset(0);
              loadRows(0);
            }}
          >
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search text or regex..." />
            <label className="toggle-label">
              <input type="checkbox" checked={regex} onChange={(e) => setRegex(e.target.checked)} /> Regex
            </label>
            <input
              value={fieldExpr}
              onChange={(e) => setFieldExpr(e.target.value)}
              placeholder="Field filter (e.g. role==assistant, status>=400)"
              style={{ minWidth: 260 }}
            />
            <select value={kind} onChange={(e) => { setKind(e.target.value); setOffset(0); }}>
              <option value="">All kinds</option>
              <option value="user">user</option>
              <option value="assistant">assistant</option>
              <option value="tool_call">tool_call</option>
              <option value="tool_result">tool_result</option>
              <option value="thinking">thinking</option>
              <option value="error">error</option>
              <option value="event">event</option>
            </select>
            <label className="toggle-label">
              <input type="checkbox" checked={errorsOnly} onChange={(e) => { setErrorsOnly(e.target.checked); setOffset(0); }} /> {t.errorsOnly}
            </label>
            <label className="toggle-label">
              <input type="checkbox" checked={malformedOnly} onChange={(e) => { setMalformedOnly(e.target.checked); setOffset(0); }} /> {t.malformedOnly}
            </label>
            <button type="submit" className="btn-primary">{t.apply}</button>
            <button type="button" onClick={saveCurrentPreset} title="Save current filter as preset">
              {t.savePreset}
            </button>
            {presets.length > 0 && (
              <select
                defaultValue=""
                onChange={(e) => {
                  if (e.target.value) applyPreset(e.target.value);
                  e.target.value = "";
                }}
              >
                <option value="">Presets ({presets.length})</option>
                {presets.map((p) => (
                  <option key={p.name} value={p.name}>
                    {p.name}
                  </option>
                ))}
              </select>
            )}
            <div style={{ display: "inline-flex", gap: 4, marginLeft: "auto" }}>
              <input
                value={jumpLine}
                onChange={(e) => setJumpLine(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    handleJumpToLine(e as unknown as React.FormEvent);
                  }
                }}
                placeholder="Jump #line"
                style={{ width: 92, minWidth: 92 }}
              />
              <button type="button" onClick={(e) => handleJumpToLine(e as unknown as React.FormEvent)} disabled={!activeFileId || !jumpLine.trim()}>
                Go
              </button>
            </div>
          </form>

          <div className="split">
            <div className="pane">
              {!rowsResp ? (
                <div className="empty-state">
                  Open a <code>.jsonl</code> or <code>.ndjson</code> file to inspect lines instantaneously.
                </div>
              ) : rowsResp.rows.length === 0 ? (
                <div className="empty-state">
                  <div style={{ marginBottom: 10 }}>No rows match the current filter.</div>
                  <button
                    onClick={() => {
                      setSearch("");
                      setRegex(false);
                      setFieldExpr("");
                      setErrorsOnly(false);
                      setMalformedOnly(false);
                      setKind("");
                      setOffset(0);
                    }}
                  >
                    Clear Filters
                  </button>
                </div>
              ) : (
                <table className="row-table">
                  <thead>
                    <tr>
                      <th style={{ width: 64 }}>Line</th>
                      <th style={{ width: 96 }}>Kind</th>
                      <th style={{ width: 130 }}>Actor / Tool</th>
                      <th>Summary</th>
                      <th style={{ width: 68 }}></th>
                    </tr>
                  </thead>
                  <tbody>
                    {rowsResp.rows.map((r) => (
                      <tr
                        key={r.line_no}
                        className={`${selectedRow?.line_no === r.line_no ? "selected" : ""} ${r.trace.is_error || r.malformed ? "row-err" : ""}`}
                        onClick={() => setSelectedRow(r)}
                      >
                        <td>#{r.line_no}</td>
                        <td>
                          <span className={`badge ${r.trace.kind}`}>{r.trace.kind}</span>
                        </td>
                        <td>{r.trace.tool_name || r.trace.actor}</td>
                        <td className="summary-cell">{r.trace.summary}</td>
                        <td style={{ textAlign: "right" }}>
                          <button
                            type="button"
                            className="row-copy-btn"
                            onClick={(e) => {
                              e.stopPropagation();
                              const payload = r.malformed
                                ? r.raw || ""
                                : JSON.stringify(r.data, null, 2);
                              copyWithFeedback(`row-${r.line_no}`, payload);
                            }}
                          >
                            {copiedKey === `row-${r.line_no}` ? "✓" : "Copy"}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>

            <div className="pane inspector">
              {!selectedRow ? (
                <div className="empty-state">Select a row to inspect its structured JSON tree.</div>
              ) : (
                <>
                  <div className="inspector-head">
                    <div>
                      <strong>Line #{selectedRow.line_no}</strong>{" "}
                      <span className={`badge ${selectedRow.trace.kind}`}>{selectedRow.trace.kind}</span>
                      {selectedRow.trace.tokens_in != null && (
                        <span className="badge" style={{ marginLeft: 6 }}>
                          in:{selectedRow.trace.tokens_in} / out:{selectedRow.trace.tokens_out ?? "?"}
                        </span>
                      )}
                    </div>
                    <div style={{ display: "flex", gap: 6 }}>
                      <button onClick={() => setRawView(!rawView)}>{rawView ? "Tree View" : "Raw JSON"}</button>
                      <button
                        onClick={() =>
                          copyWithFeedback(
                            "inspector",
                            selectedRow.malformed
                              ? selectedRow.raw || ""
                              : JSON.stringify(selectedRow.data, null, 2)
                          )
                        }
                      >
                        {copiedKey === "inspector" ? "Copied!" : "Copy"}
                      </button>
                    </div>
                  </div>

                  {selectedRow.malformed ? (
                    <>
                      <div style={{ color: "var(--red)", marginBottom: 8 }}>Malformed JSON: {selectedRow.error}</div>
                      <pre className="raw-pre">{selectedRow.raw}</pre>
                    </>
                  ) : rawView ? (
                    <pre className="raw-pre">{JSON.stringify(selectedRow.data, null, 2)}</pre>
                  ) : (
                    <JsonTree data={selectedRow.data} />
                  )}
                </>
              )}
            </div>
          </div>

          {rowsResp && (
            <div className="pager">
              <span>
                Showing {rowsResp.matched_lines === 0 ? 0 : offset + 1}–{Math.min(offset + limit, rowsResp.matched_lines)} of{" "}
                <strong>{rowsResp.matched_lines.toLocaleString()}</strong> matched ({rowsResp.total_lines.toLocaleString()} total · {rowsResp.filter_ms}ms)
              </span>
              <div style={{ display: "flex", gap: 6 }}>
                <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>
                  Prev
                </button>
                <button disabled={offset + limit >= rowsResp.matched_lines} onClick={() => setOffset(offset + limit)}>
                  Next
                </button>
              </div>
            </div>
          )}
        </>
      )}

      {mode === "diff" && (
        <div className="panel-body">
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 14 }}>
            <select value={leftId} onChange={(e) => setLeftId(e.target.value)}>
              <option value="">Left file...</option>
              {files.map((f) => <option key={f.file_id} value={f.file_id}>{f.file_name}</option>)}
            </select>
            <span>vs</span>
            <select value={rightId} onChange={(e) => setRightId(e.target.value)}>
              <option value="">Right file...</option>
              {files.map((f) => <option key={f.file_id} value={f.file_id}>{f.file_name}</option>)}
            </select>
            <input value={keyField} onChange={(e) => setKeyField(e.target.value)} placeholder="Optional key field (e.g. id, step, uuid)" />
            <label className="toggle-label">
              <input type="checkbox" checked={onlyChanged} onChange={(e) => setOnlyChanged(e.target.checked)} /> Only changed
            </label>
            <button className="btn-primary" onClick={runDiff} disabled={!leftId || !rightId}>
              {t.compareRuns}
            </button>
          </div>

          {diffResp && (
            <>
              <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
                <span className="badge">Modified: {diffResp.counts.modified}</span>
                <span className="badge">Added: {diffResp.counts.added}</span>
                <span className="badge">Removed: {diffResp.counts.removed}</span>
                <span className="badge">Same: {diffResp.counts.same}</span>
                <span className="badge">{diffResp.elapsed_ms}ms</span>
              </div>
              {diffResp.entries.map((entry, i) => (
                <div key={`${entry.key}-${i}`} className={`diff-card ${entry.status}`}>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <strong>{entry.key}</strong>
                    <span className="badge">{entry.status.toUpperCase()}</span>
                  </div>
                  {entry.field_diffs.map((fd, j) => (
                    <div key={j} className="diff-field">
                      <div><strong>{fd.path}</strong> ({fd.change})</div>
                      <div style={{ color: "#ff7b72" }}>- {JSON.stringify(fd.left)}</div>
                      <div style={{ color: "#56d364" }}>+ {JSON.stringify(fd.right)}</div>
                    </div>
                  ))}
                </div>
              ))}
            </>
          )}
        </div>
      )}

      {mode === "repair" && (
        <div className="panel-body">
          <div style={{ maxWidth: 920, margin: "0 auto", display: "flex", flexDirection: "column", gap: 18 }}>
            <div className="msg-card">
              <div className="msg-head">
                <strong>Session Repair & Bloat Pruning</strong>
                <span className="badge">Auto .bak backup on in-place apply</span>
              </div>
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center", marginBottom: 12 }}>
                <label className="toggle-label">
                  <input type="checkbox" checked={stripMedia} onChange={(e) => setStripMedia(e.target.checked)} />
                  Strip dead/bloated image & media blocks
                </label>
                <label className="toggle-label">
                  <input type="checkbox" checked={dropMalformed} onChange={(e) => setDropMalformed(e.target.checked)} />
                  Drop malformed/truncated JSON lines
                </label>
                <label className="toggle-label">
                  Prune tool outputs over (KB, 0 = off):
                  <input
                    type="number"
                    min={0}
                    max={512}
                    value={pruneKb}
                    onChange={(e) => setPruneKb(Math.max(0, Number(e.target.value) || 0))}
                    style={{ width: 72, minWidth: 72 }}
                  />
                </label>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <button
                  type="button"
                  disabled={!activeFileId}
                  onClick={async () => {
                    setErrorMsg("");
                    const res = await fetch(`/api/files/${activeFileId}/repair`, {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ strip_media: stripMedia, drop_malformed: dropMalformed, prune_tool_outputs_kb: pruneKb, apply_in_place: false })
                    });
                    if (res.ok) setRepairReport(await res.json());
                    else setErrorMsg("Dry-run repair failed");
                  }}
                >
                  {t.dryRunPreview}
                </button>
                <button
                  type="button"
                  disabled={!activeFileId}
                  onClick={async () => {
                    setErrorMsg("");
                    const res = await fetch(`/api/files/${activeFileId}/repair/download`, {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ strip_media: stripMedia, drop_malformed: dropMalformed, prune_tool_outputs_kb: pruneKb, apply_in_place: false })
                    });
                    if (!res.ok) {
                      setErrorMsg("Download repaired file failed");
                      return;
                    }
                    const text = await res.text();
                    const blob = new Blob([text], { type: "application/x-ndjson;charset=utf-8" });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement("a");
                    a.href = url;
                    a.download = `${(activeFile?.file_name || "session").replace(/\.jsonl$/i, "")}.repaired.jsonl`;
                    a.click();
                    URL.revokeObjectURL(url);
                  }}
                >
                  {t.downloadRepaired}
                </button>
                <button
                  type="button"
                  className="btn-primary"
                  disabled={!activeFileId}
                  onClick={async () => {
                    if (!window.confirm("Apply repair in-place? A byte-exact .bak backup will be created automatically.")) return;
                    setErrorMsg("");
                    const res = await fetch(`/api/files/${activeFileId}/repair`, {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ strip_media: stripMedia, drop_malformed: dropMalformed, prune_tool_outputs_kb: pruneKb, apply_in_place: true })
                    });
                    if (res.ok) {
                      setRepairReport(await res.json());
                      await refreshFiles();
                      await loadStats(activeFileId);
                    } else {
                      setErrorMsg("In-place repair failed");
                    }
                  }}
                >
                  {t.applyInPlace}
                </button>
              </div>
              {repairReport && (
                <div className="msg-details" style={{ marginTop: 12 }}>
                  <div>
                    <strong>{repairReport.applied_in_place ? "Applied In-Place" : "Dry-Run Preview"}:</strong>{" "}
                    Media stripped: <strong>{repairReport.stats.media_blocks_stripped}</strong> · Malformed dropped:{" "}
                    <strong>{repairReport.stats.malformed_lines_dropped}</strong> · Tool outputs pruned:{" "}
                    <strong>{repairReport.stats.tool_outputs_pruned}</strong> · Size:{" "}
                    <strong>{formatBytes(repairReport.bytes_before)}</strong> → <strong>{formatBytes(repairReport.bytes_after)}</strong> (saved{" "}
                    <strong>{formatBytes(repairReport.bytes_saved)}</strong>)
                  </div>
                  {repairReport.backup_path && (
                    <div style={{ marginTop: 4, color: "var(--green)" }}>Backup saved: {repairReport.backup_path}</div>
                  )}
                </div>
              )}
            </div>

            <div className="msg-card">
              <div className="msg-head">
                <strong>Continuity Turn Injection</strong>
                <span className="badge">Target format: {activeFile?.detected_format || "none"}</span>
              </div>
              {activeFile?.detected_format === "antigravity" ? (
                <div style={{ fontSize: 12, color: "var(--yellow)", background: "rgba(210, 153, 34, 0.1)", border: "1px solid rgba(210, 153, 34, 0.35)", borderRadius: 6, padding: "8px 10px", marginBottom: 10 }}>
                  <strong>Log mirror notice:</strong> Antigravity's <code>transcript.jsonl</code> is an exported log mirror, not its live trajectory store. Injecting here updates the JSONL archive only.
                </div>
              ) : (
                <div style={{ fontSize: 11.5, color: "var(--muted)", marginBottom: 10 }}>
                  <strong>Write-back note:</strong> Live write-back &amp; deletion are confirmed in <strong>OpenCode</strong>, <strong>Hermes</strong>, and <strong>Pi</strong> (UI + model context) and <strong>Kimi Code</strong> (context memory; UI may not re-render injected lines). Claude Code &amp; Codex write native schema with automatic <code>.bak</code> backups.
                </div>
              )}
              <div style={{ display: "flex", gap: 8, marginBottom: 8, alignItems: "center", flexWrap: "wrap" }}>
                {detectedRawJsonlCount > 0 ? (
                  <span className="badge tool_result">
                    Raw JSONL ({detectedRawJsonlCount} line{detectedRawJsonlCount > 1 ? "s" : ""} · verbatim)
                  </span>
                ) : (
                  <select value={injectRole} onChange={(e) => setInjectRole(e.target.value as "user" | "assistant" | "system")}>
                    <option value="user">Role: user</option>
                    <option value="assistant">Role: assistant</option>
                    <option value="system">Role: system</option>
                  </select>
                )}
                <select value={injectPos} onChange={(e) => setInjectPos(e.target.value as "end" | "before" | "after")}>
                  <option value="end">Position: Append to end</option>
                  <option value="before">Position: Insert before #line</option>
                  <option value="after">Position: Insert after #line</option>
                </select>
                {injectPos !== "end" && (
                  <input
                    type="number"
                    min={1}
                    max={activeFile?.line_count || 1}
                    value={injectLineNo}
                    onChange={(e) => setInjectLineNo(e.target.value)}
                    placeholder="#line"
                    style={{ width: 88, minWidth: 88 }}
                  />
                )}
                <span style={{ color: "var(--muted)", fontSize: 12 }}>
                  Wrapped in native schema ({activeFile?.detected_format || "generic"}).
                </span>
              </div>
              <textarea
                value={injectText}
                onChange={(e) => setInjectText(e.target.value)}
                rows={5}
                placeholder="Paste a continuity summary, handoff note, or recovered turn to append to this JSONL session..."
                style={{
                  width: "100%",
                  background: "#0d1117",
                  color: "var(--text)",
                  border: "1px solid var(--border)",
                  borderRadius: 6,
                  padding: 10,
                  fontFamily: "var(--mono)",
                  fontSize: 12,
                  marginBottom: 8
                }}
              />
              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", fontSize: 12, marginBottom: 10 }}>
                <span className="badge user">Turn delta: +{formatEstTokens(injectDeltaTokens)} est. tok</span>
                <span style={{ color: "var(--muted)" }}>
                  Projected session total: ~{formatEstTokens(targetBaselineTokens)} → <strong>~{formatEstTokens(injectProjectedTokens)} est. tok</strong>
                </span>
                {injectCtxWarning && (
                  <span
                    className="badge"
                    style={{
                      color: injectCtxWarning.level === "danger" ? "var(--red)" : "var(--yellow)",
                      borderColor: injectCtxWarning.level === "danger" ? "var(--red)" : "var(--yellow)"
                    }}
                  >
                    ⚠ {injectCtxWarning.label}
                  </span>
                )}
              </div>
              <div style={{ display: "flex", gap: 8 }}>
                <button
                  type="button"
                  disabled={!activeFileId || !injectText.trim()}
                  onClick={async () => {
                    setErrorMsg("");
                    const res = await fetch(`/api/files/${activeFileId}/inject`, {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({
                        role: injectRole,
                        text: injectText,
                        position: injectPos,
                        line_no: injectPos === "end" ? null : Math.max(1, Number(injectLineNo) || 1),
                        apply_in_place: false
                      })
                    });
                    if (res.ok) setInjectResult(await res.json());
                    else setErrorMsg("Preview inject failed");
                  }}
                >
                  Preview JSONL
                </button>
                <button
                  type="button"
                  className="btn-primary"
                  disabled={!activeFileId || !injectText.trim()}
                  onClick={async () => {
                    if (!window.confirm("Append this continuity turn in-place? A byte-exact .bak backup will be created first.")) return;
                    setErrorMsg("");
                    const res = await fetch(`/api/files/${activeFileId}/inject`, {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({
                        role: injectRole,
                        text: injectText,
                        position: injectPos,
                        line_no: injectPos === "end" ? null : Math.max(1, Number(injectLineNo) || 1),
                        apply_in_place: true
                      })
                    });
                    if (res.ok) {
                      setInjectResult(await res.json());
                      setInjectText("");
                      await refreshFiles();
                      await loadStats(activeFileId);
                    } else {
                      setErrorMsg("In-place inject failed");
                    }
                  }}
                >
                  Append In-Place (with .bak)
                </button>
              </div>
              {injectResult && (
                <div className="msg-details" style={{ marginTop: 10 }}>
                  <div>
                    <strong>{injectResult.applied_in_place ? "Appended" : "Preview"}</strong> ({injectResult.records_count} record(s) for{" "}
                    <code>{injectResult.format}</code>)
                    {injectResult.backup_path && <span style={{ color: "var(--green)", marginLeft: 8 }}>Backup: {injectResult.backup_path}</span>}
                  </div>
                  <pre>{injectResult.preview_jsonl}</pre>
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {mode === "artifacts" && (
        <>
          <div className="filterbar">
            {[
              ["", "All"],
              ["antigravity", "Antigravity"],
              ["claude_code", "Claude Code"],
              ["codex", "Codex"],
              ["kimi_code", "Kimi Code"],
              ["custom", "Custom Folders"]
            ].map(([val, label]) => (
              <button
                key={val || "all"}
                type="button"
                className={`tab ${artifactVendor === val ? "active" : ""}`}
                onClick={() => setArtifactVendor(val)}
              >
                {label}
              </button>
            ))}
            <input
              value={artifactQuery}
              onChange={(e) => setArtifactQuery(e.target.value)}
              placeholder="Search artifacts by filename or chat title..."
              style={{ flex: 1, minWidth: 200 }}
            />
            <button type="button" onClick={() => loadArtifacts(artifactVendor)}>
              {t.refresh}
            </button>
          </div>

          <div className="file-strip" style={{ gap: 8 }}>
            <form onSubmit={addCustomFolder} style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
              <input
                value={folderInput}
                onChange={(e) => setFolderInput(e.target.value)}
                placeholder="Add custom workspace folder (e.g. T:\AI\LLM\Claude\NAS Rack)..."
                style={{ width: 340, minWidth: 220 }}
              />
              <button type="submit" className="btn-primary">{t.addFolder}</button>
            </form>
            {customFolders.map((fp) => {
              const short = fp.split(/[\\/]/).filter(Boolean).pop() || fp;
              return (
                <div key={fp} className="file-pill" title={fp}>
                  <strong>{short}</strong>
                  <button
                    type="button"
                    className="file-close"
                    title={`Remove ${fp}`}
                    onClick={() => removeCustomFolder(fp)}
                  >
                    ×
                  </button>
                </div>
              );
            })}
          </div>

          <div className="split" style={{ gridTemplateColumns: "0.9fr 1.4fr" }}>
            <div className="pane" style={{ padding: 12 }}>
              {artifactsLoading ? (
                <div className="empty-state">Scanning local artifacts...</div>
              ) : artifacts.length === 0 ? (
                <div className="empty-state">No artifacts found in local Antigravity, Claude, or Kimi folders.</div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {artifacts
                    .filter((a) => {
                      if (!artifactQuery.trim()) return true;
                      const q = artifactQuery.toLowerCase();
                      return (
                        a.name.toLowerCase().includes(q) ||
                        a.chat_title.toLowerCase().includes(q) ||
                        a.vendor.toLowerCase().includes(q)
                      );
                    })
                    .map((a) => (
                      <div
                        key={a.id}
                        className={`discover-row ${selectedArtifact?.id === a.id ? "src-selected" : ""}`}
                        style={{ cursor: "pointer" }}
                        onClick={() => selectArtifact(a)}
                      >
                        <div style={{ minWidth: 0, flex: 1 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 3 }}>
                            <span className="badge user">{a.vendor}</span>
                            <span className="badge tool_call">{a.ext}</span>
                            <strong style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                              {a.name}
                            </strong>
                          </div>
                          <div style={{ color: "var(--muted)", fontSize: 11, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {a.chat_title} · {formatBytes(a.size_bytes)} · {a.modified_str}
                          </div>
                        </div>
                      </div>
                    ))}
                </div>
              )}
            </div>

            <div className="pane inspector" style={{ fontFamily: "inherit" }}>
              {!selectedArtifact ? (
                <div className="empty-state">Select an artifact on the left to preview it.</div>
              ) : (
                <>
                  <div className="inspector-head">
                    <div style={{ minWidth: 0 }}>
                      <strong>{selectedArtifact.name}</strong>{" "}
                      <span className="badge user">{selectedArtifact.vendor}</span>{" "}
                      <span className="badge">{selectedArtifact.chat_title}</span>{" "}
                      {selectedArtifact.kind !== "image" && artifactEstTokens > 0 && (
                        <span className="badge" title="Client-side estimated token cost (~cl100k_base)">
                          ~{formatEstTokens(artifactEstTokens)} est. tok
                        </span>
                      )}
                    </div>
                    <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
                      {selectedArtifact.linked_jsonl && (
                        <button
                          type="button"
                          className="btn-primary"
                          onClick={() => openDiscoveredPath(selectedArtifact.linked_jsonl!, false).then(() => setMode("transcript"))}
                        >
                          Open Linked Chat
                        </button>
                      )}
                      {(selectedArtifact.kind === "markdown" || selectedArtifact.kind === "html") && (
                        <button type="button" onClick={() => setArtifactRawView(!artifactRawView)}>
                          {artifactRawView ? "Rendered" : selectedArtifact.kind === "html" ? "Raw HTML" : "Raw MD"}
                        </button>
                      )}
                      {selectedArtifact.kind === "html" && (
                        <a
                          href={`/api/artifacts/${selectedArtifact.id}/raw`}
                          target="_blank"
                          rel="noreferrer"
                          style={{
                            padding: "6px 10px",
                            border: "1px solid var(--border)",
                            borderRadius: 6,
                            background: "var(--surface-2)",
                            color: "var(--text)",
                            textDecoration: "none",
                            fontSize: 12
                          }}
                        >
                          Open Tab
                        </a>
                      )}
                      {selectedArtifact.kind !== "image" && (
                        <button
                          type="button"
                          onClick={() => copyWithFeedback(`art-${selectedArtifact.id}`, artifactContent)}
                        >
                          {copiedKey === `art-${selectedArtifact.id}` ? "Copied!" : "Copy"}
                        </button>
                      )}
                      <a
                        href={`/api/artifacts/${selectedArtifact.id}/raw?download=1`}
                        download={selectedArtifact.name}
                        style={{
                          padding: "6px 10px",
                          border: "1px solid var(--border)",
                          borderRadius: 6,
                          background: "var(--surface-2)",
                          color: "var(--text)",
                          textDecoration: "none",
                          fontSize: 12
                        }}
                      >
                        Download
                      </a>
                    </div>
                  </div>

                  {selectedArtifact.kind === "image" ? (
                    <div style={{ textAlign: "center", padding: 12 }}>
                      <img
                        src={`/api/artifacts/${selectedArtifact.id}/raw`}
                        alt={selectedArtifact.name}
                        style={{ maxWidth: "100%", maxHeight: "74vh", borderRadius: 8, border: "1px solid var(--border)" }}
                      />
                    </div>
                  ) : selectedArtifact.kind === "html" && !artifactRawView ? (
                    <iframe
                      src={`/api/artifacts/${selectedArtifact.id}/raw`}
                      title={selectedArtifact.name}
                      sandbox="allow-scripts allow-same-origin"
                      style={{
                        width: "100%",
                        height: "74vh",
                        border: "1px solid var(--border)",
                        borderRadius: 8,
                        background: "#ffffff"
                      }}
                    />
                  ) : selectedArtifact.kind === "markdown" && !artifactRawView ? (
                    <MarkdownView text={artifactContent} />
                  ) : (
                    <pre className="raw-pre">{artifactContent}</pre>
                  )}
                </>
              )}
            </div>
          </div>
        </>
      )}

      {mode === "export" && (
        <div className="panel-body">
          <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", marginBottom: 14 }}>
            <select value={exportFormat} onChange={(e) => setExportFormat(e.target.value as "jsonl" | "csv" | "md")}>
              <option value="md">Markdown Repro Report (.md)</option>
              <option value="jsonl">Filtered JSONL (.jsonl)</option>
              <option value="csv">CSV Table (.csv)</option>
            </select>
            <label className="toggle-label">
              <input type="checkbox" checked={redact} onChange={(e) => setRedact(e.target.checked)} />
              Auto-redact API keys, tokens, emails & local user paths
            </label>
            <button onClick={() => runExport(false)} disabled={!activeFileId}>{t.previewExport}</button>
            <button className="btn-primary" onClick={() => runExport(true)} disabled={!activeFileId}>{t.downloadFile}</button>
            {exportPreview && (
              <button onClick={() => navigator.clipboard.writeText(exportPreview)}>Copy Preview</button>
            )}
          </div>
          {exportMeta && (
            <div style={{ marginBottom: 10, color: "var(--muted)" }}>
              Exported <strong>{exportMeta.rows}</strong> filtered rows · <strong>{exportMeta.redactions}</strong> secrets/paths redacted.
            </div>
          )}
          {exportPreview && <pre className="raw-pre">{exportPreview}</pre>}
        </div>
      )}
      {discoverOpen && (
        <div className="discover-backdrop" onClick={() => setDiscoverOpen(false)}>
          <div className="discover-modal" onClick={(e) => e.stopPropagation()}>
            <div className="inspector-head" style={{ padding: "12px 16px", marginBottom: 0 }}>
              <div>
                <strong>{t.localAgentSessions}</strong>
              </div>
              <button type="button" onClick={() => setDiscoverOpen(false)}>{t.close}</button>
            </div>
            <div style={{ display: "flex", gap: 6, padding: "8px 14px", borderBottom: "1px solid var(--border)", flexWrap: "wrap", alignItems: "center" }}>
              {[
                ["", "All"],
                ["antigravity", "Antigravity"],
                ["claude_code", "Claude Code"],
                ["codex", "Codex"],
                ["kimi_code", "Kimi Code"],
                ["pi", "Pi"],
                ["opencode", "OpenCode"],
                ["hermes", "Hermes"]
              ].map(([val, label]) => (
                <button
                  key={val || "all"}
                  type="button"
                  className={`tab ${discoverVendor === val ? "active" : ""}`}
                  onClick={() => {
                    setDiscoverVendor(val);
                    fetchDiscovered(val);
                  }}
                >
                  {label}
                </button>
              ))}
              <input
                value={discoverQuery}
                onChange={(e) => setDiscoverQuery(e.target.value)}
                placeholder="Filter by title, last message, or folder..."
                style={{ flex: 1, minWidth: 180 }}
              />
            </div>
            <div className="discover-list">
              {discoverLoading ? (
                <div className="empty-state">Scanning local session folders...</div>
              ) : discovered.length === 0 ? (
                <div className="empty-state">No local JSONL sessions found for this vendor.</div>
              ) : (
                discovered
                  .filter((s) => {
                    if (!discoverQuery.trim()) return true;
                    const q = discoverQuery.toLowerCase();
                    return (
                      s.title.toLowerCase().includes(q) ||
                      (s.last_message || "").toLowerCase().includes(q) ||
                      s.folder.toLowerCase().includes(q) ||
                      s.file_name.toLowerCase().includes(q)
                    );
                  })
                  .map((s) => (
                  <div key={s.path} className="discover-row">
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 3 }}>
                        <span className="badge user">{s.vendor}</span>
                        <strong style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {s.title || s.file_name}
                        </strong>
                        <span className="badge">{formatBytes(s.size_bytes)}</span>
                        {s.modified_str && <span className="badge">{s.modified_str}</span>}
                      </div>
                      {s.last_message && (
                        <div style={{ color: "#c9d1d9", fontSize: 12, marginBottom: 2, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          Latest: {s.last_message}
                        </div>
                      )}
                      <div style={{ color: "var(--muted)", fontSize: 11, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {s.file_name}{s.folder ? ` · ${s.folder}` : ""}
                      </div>
                    </div>
                    <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
                      <button type="button" className="btn-primary" onClick={() => openDiscoveredPath(s.path, false)}>
                        Open
                      </button>
                      {isPro && (
                        <button type="button" onClick={() => openDiscoveredPath(s.path, true)}>
                          As Splice Source
                        </button>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
