export type Lang = "en" | "zh" | "ja" | "es" | "de";

export const LANG_LABELS: Record<Lang, string> = {
  en: "EN",
  zh: "中文",
  ja: "日本語",
  es: "ES",
  de: "DE"
};

export interface Dict {
  openPathPlaceholder: string;
  openPath: string;
  discoverSessions: string;
  uploadFile: string;
  liveTail: string;
  liveTailOn: string;
  tabTranscript: string;
  tabInspect: string;
  tabDiff: string;
  tabRepair: string;
  tabArtifacts: string;
  tabExport: string;
  searchTranscript: string;
  showThinking: string;
  showTools: string;
  showSystem: string;
  showEvents: string;
  markdown: string;
  search: string;
  dragSplice: string;
  hideDragSplice: string;
  undo: string;
  collapseAll: string;
  expandAll: string;
  copyText: string;
  copied: string;
  copy: string;
  apply: string;
  savePreset: string;
  clearFilters: string;
  errorsOnly: string;
  malformedOnly: string;
  compareRuns: string;
  dryRunPreview: string;
  downloadRepaired: string;
  applyInPlace: string;
  previewExport: string;
  downloadFile: string;
  localAgentSessions: string;
  close: string;
  addFolder: string;
  refresh: string;
  noFilesLoaded: string;
}

const EN: Dict = {
  openPathPlaceholder: "Paste local .jsonl / .ndjson path (instant byte-offset open)...",
  openPath: "Open Path",
  discoverSessions: "Discover Sessions",
  uploadFile: "Upload File",
  liveTail: "Live Tail",
  liveTailOn: "Live Tail ON",
  tabTranscript: "Transcript",
  tabInspect: "Inspect JSON",
  tabDiff: "Diff Runs",
  tabRepair: "Repair & Splice",
  tabArtifacts: "Artifacts",
  tabExport: "Export & Redact",
  searchTranscript: "Search transcript...",
  showThinking: "Show Thinking",
  showTools: "Show Tool Calls & Outputs",
  showSystem: "Show System",
  showEvents: "Show Events",
  markdown: "Markdown",
  search: "Search",
  dragSplice: "+ Drag-Splice Turn",
  hideDragSplice: "Hide Drag-Splice",
  undo: "↶ Undo",
  collapseAll: "Collapse All",
  expandAll: "Expand All",
  copyText: "Copy Text",
  copied: "Copied!",
  copy: "Copy",
  apply: "Apply",
  savePreset: "Save Preset",
  clearFilters: "Clear Filters",
  errorsOnly: "Errors only",
  malformedOnly: "Malformed only",
  compareRuns: "Compare Runs",
  dryRunPreview: "Dry-Run Preview",
  downloadRepaired: "Download Repaired .jsonl",
  applyInPlace: "Apply In-Place (with .bak)",
  previewExport: "Preview Export",
  downloadFile: "Download File",
  localAgentSessions: "Local Agent Sessions",
  close: "Close",
  addFolder: "Add Folder",
  refresh: "Refresh",
  noFilesLoaded: "No files loaded yet. Drag & drop a .jsonl file anywhere, paste a local path above, or click Upload File."
};

const ZH: Dict = {
  openPathPlaceholder: "粘贴本地 .jsonl / .ndjson 路径（即时字节偏移打开）...",
  openPath: "打开路径",
  discoverSessions: "发现会话",
  uploadFile: "上传文件",
  liveTail: "实时追踪",
  liveTailOn: "实时追踪中",
  tabTranscript: "对话记录",
  tabInspect: "JSON 检查",
  tabDiff: "运行对比",
  tabRepair: "修复与拼接",
  tabArtifacts: "产物文档",
  tabExport: "脱敏导出",
  searchTranscript: "搜索对话...",
  showThinking: "显示思考",
  showTools: "显示工具调用与输出",
  showSystem: "显示系统消息",
  showEvents: "显示事件",
  markdown: "Markdown",
  search: "搜索",
  dragSplice: "+ 拖拽拼接",
  hideDragSplice: "隐藏拼接",
  undo: "↶ 撤销",
  collapseAll: "全部折叠",
  expandAll: "全部展开",
  copyText: "复制文本",
  copied: "已复制!",
  copy: "复制",
  apply: "应用",
  savePreset: "保存预设",
  clearFilters: "清除筛选",
  errorsOnly: "仅错误",
  malformedOnly: "仅损坏行",
  compareRuns: "开始对比",
  dryRunPreview: "预览修复",
  downloadRepaired: "下载修复版 .jsonl",
  applyInPlace: "原地应用（自动 .bak 备份）",
  previewExport: "预览导出",
  downloadFile: "下载文件",
  localAgentSessions: "本地 Agent 会话",
  close: "关闭",
  addFolder: "添加目录",
  refresh: "刷新",
  noFilesLoaded: "尚未加载文件。将 .jsonl 拖放到窗口任意位置、粘贴路径或点击上传文件。"
};

const JA: Dict = {
  openPathPlaceholder: "ローカルの .jsonl / .ndjson パスを貼り付け（高速オープン）...",
  openPath: "パスを開く",
  discoverSessions: "セッション検出",
  uploadFile: "アップロード",
  liveTail: "ライブ監視",
  liveTailOn: "ライブ監視中",
  tabTranscript: "トランスクリプト",
  tabInspect: "JSON 検査",
  tabDiff: "差分比較",
  tabRepair: "修復・スプライス",
  tabArtifacts: "アーティファクト",
  tabExport: "エクスポート",
  searchTranscript: "トランスクリプトを検索...",
  showThinking: "思考を表示",
  showTools: "ツール呼び出しを表示",
  showSystem: "システムを表示",
  showEvents: "イベントを表示",
  markdown: "Markdown",
  search: "検索",
  dragSplice: "+ ドラッグ挿入",
  hideDragSplice: "挿入を隠す",
  undo: "↶ 元に戻す",
  collapseAll: "すべて折りたたむ",
  expandAll: "すべて展開",
  copyText: "テキストコピー",
  copied: "コピー済!",
  copy: "コピー",
  apply: "適用",
  savePreset: "プリセット保存",
  clearFilters: "フィルタ解除",
  errorsOnly: "エラーのみ",
  malformedOnly: "破損行のみ",
  compareRuns: "比較を実行",
  dryRunPreview: "ドライラン確認",
  downloadRepaired: "修復済 .jsonl を保存",
  applyInPlace: "上書き適用（.bak 作成）",
  previewExport: "プレビュー",
  downloadFile: "ダウンロード",
  localAgentSessions: "ローカル Agent セッション",
  close: "閉じる",
  addFolder: "フォルダ追加",
  refresh: "更新",
  noFilesLoaded: "ファイルがありません。.jsonl をドラッグ＆ドロップ、パス貼り付け、またはアップロードしてください。"
};

const ES: Dict = {
  openPathPlaceholder: "Pega la ruta local .jsonl / .ndjson (apertura instantánea)...",
  openPath: "Abrir ruta",
  discoverSessions: "Detectar sesiones",
  uploadFile: "Subir archivo",
  liveTail: "En vivo",
  liveTailOn: "En vivo ON",
  tabTranscript: "Transcripción",
  tabInspect: "Inspeccionar JSON",
  tabDiff: "Comparar",
  tabRepair: "Reparar y unir",
  tabArtifacts: "Artefactos",
  tabExport: "Exportar y redactar",
  searchTranscript: "Buscar en transcripción...",
  showThinking: "Pensamiento",
  showTools: "Herramientas y salidas",
  showSystem: "Sistema",
  showEvents: "Eventos",
  markdown: "Markdown",
  search: "Buscar",
  dragSplice: "+ Arrastrar turno",
  hideDragSplice: "Ocultar panel",
  undo: "↶ Deshacer",
  collapseAll: "Contraer todo",
  expandAll: "Expandir todo",
  copyText: "Copiar texto",
  copied: "¡Copiado!",
  copy: "Copiar",
  apply: "Aplicar",
  savePreset: "Guardar filtro",
  clearFilters: "Limpiar filtros",
  errorsOnly: "Solo errores",
  malformedOnly: "Solo dañados",
  compareRuns: "Comparar",
  dryRunPreview: "Vista previa",
  downloadRepaired: "Descargar .jsonl reparado",
  applyInPlace: "Aplicar en archivo (con .bak)",
  previewExport: "Vista previa",
  downloadFile: "Descargar",
  localAgentSessions: "Sesiones locales de agentes",
  close: "Cerrar",
  addFolder: "Añadir carpeta",
  refresh: "Actualizar",
  noFilesLoaded: "Sin archivos cargados. Arrastra un .jsonl aquí, pega una ruta arriba o haz clic en Subir archivo."
};

const DE: Dict = {
  openPathPlaceholder: "Lokalen .jsonl / .ndjson-Pfad einfügen (sofortiges Öffnen)...",
  openPath: "Pfad öffnen",
  discoverSessions: "Sitzungen finden",
  uploadFile: "Datei hochladen",
  liveTail: "Live-Tail",
  liveTailOn: "Live-Tail AN",
  tabTranscript: "Transkript",
  tabInspect: "JSON prüfen",
  tabDiff: "Vergleichen",
  tabRepair: "Reparatur & Splice",
  tabArtifacts: "Artefakte",
  tabExport: "Export & Schwärzung",
  searchTranscript: "Transkript durchsuchen...",
  showThinking: "Denken anzeigen",
  showTools: "Tools & Ausgaben",
  showSystem: "System anzeigen",
  showEvents: "Events anzeigen",
  markdown: "Markdown",
  search: "Suchen",
  dragSplice: "+ Drag-Splice",
  hideDragSplice: "Splice ausblenden",
  undo: "↶ Rückgängig",
  collapseAll: "Alle einklappen",
  expandAll: "Alle ausklappen",
  copyText: "Text kopieren",
  copied: "Kopiert!",
  copy: "Kopieren",
  apply: "Anwenden",
  savePreset: "Filter speichern",
  clearFilters: "Filter leeren",
  errorsOnly: "Nur Fehler",
  malformedOnly: "Nur defekte Zeilen",
  compareRuns: "Vergleichen",
  dryRunPreview: "Testlauf-Vorschau",
  downloadRepaired: "Reparierte .jsonl laden",
  applyInPlace: "Direkt anwenden (mit .bak)",
  previewExport: "Export-Vorschau",
  downloadFile: "Herunterladen",
  localAgentSessions: "Lokale Agent-Sitzungen",
  close: "Schließen",
  addFolder: "Ordner hinzufügen",
  refresh: "Aktualisieren",
  noFilesLoaded: "Keine Dateien geladen. .jsonl hierher ziehen, Pfad einfügen oder Datei hochladen."
};

export const DICTS: Record<Lang, Dict> = { en: EN, zh: ZH, ja: JA, es: ES, de: DE };
