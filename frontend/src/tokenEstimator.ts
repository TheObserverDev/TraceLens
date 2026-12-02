import type { JsonlRow } from "./types";

const CODE_CHAR_RE = /[{}[\]();:=<>\\/_"`]/g;
const CJK_RE = /[\u3000-\u9fff\uac00-\ud7af\uf900-\ufaff]/g;

/**
 * Lightweight, zero-dependency token estimator calibrated to ~cl100k_base.
 * Runs in <0.1ms per keystroke with zero bundled tokenizer tables:
 * - CJK ideographs average ~1.5 tokens/char
 * - Code / JSON averages ~chars / 3.3
 * - English prose averages ~chars / 4.0
 */
export function estimateTokens(text: string): number {
  if (!text) return 0;
  const cjkMatches = text.match(CJK_RE);
  const cjkCount = cjkMatches ? cjkMatches.length : 0;
  const nonCjkLen = Math.max(0, text.length - cjkCount);
  if (nonCjkLen === 0) {
    return Math.ceil(cjkCount * 1.5);
  }
  const codeMatches = text.match(CODE_CHAR_RE);
  const codeRatio = codeMatches ? Math.min(1, codeMatches.length / nonCjkLen) : 0;
  // Blend divisor from 4.0 (pure prose) down to 3.3 (dense code/JSON)
  const charsPerTok = 4.0 - Math.min(1, codeRatio * 5.0) * 0.7;
  return Math.max(1, Math.round(nonCjkLen / charsPerTok + cjkCount * 1.5));
}

export function formatEstTokens(tokens: number): string {
  const n = Math.max(0, Math.round(tokens));
  if (n < 1000) return `${n}`;
  if (n < 100_000) return `${(n / 1000).toFixed(1)}K`;
  return `${Math.round(n / 1000)}K`;
}

export interface SpliceIncludeOpts {
  includeText: boolean;
  includeThinking: boolean;
  includeTools: boolean;
}

export function estimateRowTokens(row: JsonlRow, opts: SpliceIncludeOpts): number {
  const tr = row.trace;
  let total = 0;

  if (tr.kind === "tool_result" || tr.kind === "tool_call") {
    if (!opts.includeTools) return 0;
    const body = tr.text || (tr.tool_calls?.length ? JSON.stringify(tr.tool_calls) : tr.summary || "");
    return estimateTokens(body);
  }

  if (tr.kind === "thinking") {
    if (!opts.includeThinking) return 0;
    return estimateTokens(tr.thinking || tr.text || "");
  }

  if (opts.includeText && tr.text) {
    total += estimateTokens(tr.text);
  }
  if (opts.includeThinking && tr.thinking) {
    total += estimateTokens(tr.thinking);
  }
  if (opts.includeTools && tr.tool_calls && tr.tool_calls.length > 0) {
    total += estimateTokens(JSON.stringify(tr.tool_calls));
  }
  return total;
}

export function getContextWarning(projectedTokens: number): { level: "warn" | "danger"; label: string } | null {
  if (projectedTokens >= 128_000) {
    return { level: "danger", label: ">128K ctx" };
  }
  if (projectedTokens >= 32_000) {
    return { level: "warn", label: ">32K local ctx" };
  }
  return null;
}
