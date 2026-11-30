import { request } from "./http";
import type { ResearchTask } from "./research";

export type FormulaInput = string | unknown[];
export type FormulaOrigin = "manual" | "model";

type FormulaMutation = {
  name: string;
  expression: FormulaInput;
  source?: FormulaOrigin;
};

export interface ValidatedFormula {
  formula_id: string;
  formula_version: {
    operation_version: string;
    expression: unknown[];
  };
  lookback: number;
  fields: string[];
}

export type DraftResult =
  | (ValidatedFormula & {
      kind: "draft";
      expression: string;
      direction: "higher" | "lower";
      windows: { operator: string; sessions: number }[];
    })
  | { kind: "clarification"; question: string };

export interface SavedFormula extends ValidatedFormula {
  id: string;
  revision: number;
  name: string;
  source: string;
  expression: FormulaInput;
  removed: boolean;
  created_at: string;
}

export interface FormulaSource {
  id: string;
  revision: number;
  name: string;
  source: string;
  formula_id: string;
  expression: FormulaInput;
}

export interface FormulaPreview {
  formula_id: string;
  data_version: string;
  rows: {
    date: string;
    instrument: string;
    value: number | null;
    reason: string | null;
  }[];
}

function write<T>(path: string, body: unknown, key: string) {
  return request<T>(path, {
    method: "POST",
    body,
    headers: { "Idempotency-Key": key },
  });
}

function entry(id: string) {
  return `/formulas/${encodeURIComponent(id)}`;
}

export const formulaApi = {
  list: (signal: AbortSignal) =>
    request<{ items: SavedFormula[] }>("/formulas", { signal }),
  history: (id: string, signal: AbortSignal) =>
    request<{ versions: SavedFormula[] }>(entry(id), { signal }),
  health: (signal: AbortSignal) =>
    request<{ read_only: boolean }>("/health", { signal }),
  draftStatus: (signal: AbortSignal) =>
    request<{ available: boolean }>("/formulas/draft/status", { signal }),
  generateDraft: (description: string, signal: AbortSignal) =>
    request<DraftResult>("/formulas/draft", {
      method: "POST",
      body: { description },
      signal,
    }),
  validate: (expression: FormulaInput) =>
    request<ValidatedFormula>("/formulas/validate", {
      method: "POST",
      body: { expression },
    }),
  save: (body: FormulaMutation, key: string) =>
    write<SavedFormula>("/formulas", body, key),
  edit: (
    id: string,
    body: FormulaMutation & { revision: number },
    key: string,
  ) => write<SavedFormula>(`${entry(id)}/edit`, body, key),
  remove: (id: string, revision: number, key: string) =>
    write<SavedFormula>(`${entry(id)}/remove`, { revision }, key),
  preview: (
    body: { expression: FormulaInput; snapshot_id: string },
    key: string,
  ) => write<ResearchTask>("/formulas/preview", body, key),
  run: (
    id: string,
    body: {
      revision: number;
      snapshot_id: string;
      backtest: { start: string; end: string; topk: number };
    },
    key: string,
  ) => write<ResearchTask>(`${entry(id)}/run`, body, key),
  replay: (evaluationId: string, key: string) =>
    write<ResearchTask>(
      "/formulas/replay",
      { evaluation_id: evaluationId },
      key,
    ),
};

export function expressionText(input: FormulaInput): string {
  if (typeof input === "string") return input;
  const [op, left, right] = input;
  if (op === "field" || op === "number") return String(left);
  if (!Array.isArray(left)) return JSON.stringify(input);
  const unary = op === "neg" ? "-" : op === "pos" ? "+" : null;
  if (unary) return `(${unary}${expressionText(left)})`;
  const symbols = { add: "+", sub: "-", mul: "*", div: "/" };
  if (
    Array.isArray(right) &&
    typeof op === "string" &&
    Object.hasOwn(symbols, op)
  ) {
    return `(${expressionText(left)} ${symbols[op as keyof typeof symbols]} ${expressionText(right)})`;
  }
  return `${op}(${expressionText(left)}, ${right})`;
}
