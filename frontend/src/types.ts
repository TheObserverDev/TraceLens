export interface FileMeta {
  file_id: string;
  file_path: string;
  file_name: string;
  file_size_bytes: number;
  line_count: number;
  malformed_count: number;
  detected_format: string;
  columns: string[];
  index_time_ms: number;
}

export interface TraceToolCall {
  name: string;
  args: unknown;
}

export interface TraceInfo {
  line_no: number;
  timestamp: string | null;
  actor: string;
  kind: string;
  tool_name: string | null;
  summary: string;
  text: string;
  thinking: string | null;
  tool_calls: TraceToolCall[];
  model: string | null;
  tokens_in: number | null;
  tokens_out: number | null;
  cache_read_tokens: number | null;
  duration_ms: number | null;
  is_error: boolean;
}

export interface JsonlRow {
  line_no: number;
  malformed: boolean;
  error: string | null;
  data: unknown;
  raw: string | null;
  trace: TraceInfo;
}

export interface RowsResponse {
  file_id: string;
  total_lines: number;
  matched_lines: number;
  offset: number;
  limit: number;
  filter_ms: number;
  rows: JsonlRow[];
}

export interface FieldDiff {
  path: string;
  change: "added" | "removed" | "modified";
  left: unknown;
  right: unknown;
}

export interface DiffEntry {
  key: string;
  left_line: number | null;
  right_line: number | null;
  status: "same" | "modified" | "added" | "removed";
  field_diffs: FieldDiff[];
  left: unknown;
  right: unknown;
}

export interface FileStats {
  file_id: string;
  total_lines: number;
  malformed_count: number;
  error_count: number;
  tokens_in: number;
  tokens_out: number;
  cache_read_tokens: number;
  avg_duration_ms: number | null;
  max_duration_ms: number | null;
  kind_counts: Record<string, number>;
  top_tools: Array<{ name: string; count: number }>;
  models: string[];
  elapsed_ms: number;
}

export interface DiffResponse {
  left_file: string;
  right_file: string;
  key_field: string | null;
  counts: { same: number; modified: number; added: number; removed: number };
  total_entries: number;
  offset: number;
  limit: number;
  elapsed_ms: number;
  entries: DiffEntry[];
}
