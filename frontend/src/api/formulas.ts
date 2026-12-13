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
  financial_fields?: string[];
}

export type DraftResult =
  | (ValidatedFormula & {
      kind: "draft";
      expression: string;
      direction: "higher" | "lower";
      windows: { operator: string; sessions: number }[];
    })
  | { kind: "clarification"; question: string };

export interface FormulaDiscovery {
  source: string;
  formula_id: string;
  expression: FormulaInput;
  training_source?: {
    model_id: string;
    training_model_id: string;
    selected_goal: string | null;
    selection_sha256: string;
    first_batch?: number | null;
  };
}

export function formulaOrigin(
  item: Pick<FormulaDiscovery, "source" | "training_source">,
) {
  if (item.training_source)
    return item.training_source.selected_goal ? "训练入选" : "探索候选";
  if (item.source === "model") return "模型草稿";
  if (item.source === "template") return "自动生成候选";
  return "手写";
}

export interface SavedFormula extends ValidatedFormula {
  discoveries?: FormulaDiscovery[];
  training_source?: FormulaDiscovery["training_source"];
  id: string;
  revision: number;
  name: string;
  source: string;
  expression: FormulaInput;
  removed: boolean;
  created_at: string;
  template_source?: SavedSearchSource;
}

export interface FormulaSource {
  training_source?: FormulaDiscovery["training_source"];
  id: string;
  revision: number;
  name: string;
  source: string;
  formula_id: string;
  expression: FormulaInput;
  template_source?: SavedSearchSource;
}

export interface CandidateValidationSource {
  kind: "candidate_validation";
  model_id: string;
  formula_id: string;
  task_id?: string;
}

export interface FormulaAccount {
  id: string;
  net: number | null;
  turnover: number | null;
  drawdown: number | null;
  filled: boolean;
}

export interface FormulaEvaluation {
  id: string;
  factor_key: string;
  factor_run_id: string;
  single: boolean;
  start: string;
  end: string;
  horizons: number[];
  scope: string;
  sample_size: number;
  filtered: boolean;
  data_version: string;
  financial_version: string | null;
  industry_version: string | null;
  neutralized: boolean;
  dataset_id: string | null;
  uses: Array<{
    task_id: string;
    name: string;
    candidate_id: string | null;
    sample: string | null;
    period: string | null;
    account: FormulaAccount | null;
  }>;
}

export interface FormulaResearch {
  id: string;
  revision: number;
  formula_id: string;
  fields: Array<{
    field: string;
    label: string;
    unit: string;
    source: "price" | "valuation" | "financial";
  }>;
  meaning: string;
  unavailable: number;
  evaluations: FormulaEvaluation[];
  tasks: Array<{
    id: string;
    name: string;
    status: string;
    created_at: string;
    experiment_id: string | null;
  }>;
  validations: Array<
    FormulaAccount & { model_id: string; task_id: string | null }
  >;
}

export type ArtifactFormulaSource = FormulaSource | CandidateValidationSource;

export interface FormulaPreview {
  formula_id: string;
  data_version: string;
  financial_version?: string;
  source?: SearchSource;
  rows: {
    date: string;
    instrument: string;
    value: number | null;
    reason: string | null;
    financial_inputs?: {
      report_period: string | null;
      available_at: string | null;
      values: Record<string, number | null>;
    };
  }[];
}

export interface FormulaSearchSelection {
  search_task_id: string;
  formula_id: string;
}

export interface FormulaSearchSample {
  sample_id: string;
  is_synthetic: boolean;
  start: string;
  end: string;
  codes: string[];
  sessions: number;
  benchmark: string;
  data_version: string;
  snapshot_sha256: string;
  plan_sha256: string;
  evidence_sha256: string;
}

export interface FormulaSearchBudget {
  version: number;
  rules_version: number;
  candidate_count: number;
  fold_count: number;
  trial_limit: number;
  wall_seconds: number;
}

export interface FormulaSearchInputs {
  sample: FormulaSearchSample;
  budget: FormulaSearchBudget;
}

interface SearchOptions {
  available: boolean;
  reason: string | null;
  samples: FormulaSearchSample[];
  budget: FormulaSearchBudget;
}

export interface SearchSource
  extends FormulaSearchInputs,
    FormulaSearchSelection {
  rolling_id: string;
  trials_sha256: string;
  selection_sha256: string;
  result_sha256: string;
}

interface SavedSearchSource extends SearchSource {
  preview_task_id: string;
}

export interface SearchCandidate {
  formula_id: string;
  template: string;
  window: number;
  expression: string;
  can_preview: boolean;
  folds: {
    fold: number;
    common_valid_dates: number | null;
    mean_rank_ic: number | null;
    status: string;
    reason: string | null;
  }[];
}

export interface FormulaSearchResult extends FormulaSearchInputs {
  outcome: "complete" | "no_comparable_candidates" | "incomplete";
  rolling_id: string | null;
  trials_sha256: string | null;
  selection_sha256: string | null;
  result_sha256: string | null;
  elapsed_seconds: number | null;
  completed_trials: number;
  unexecuted_trials: number;
  interrupted_trials: number;
  candidates: SearchCandidate[];
  folds: {
    fold: number;
    train: [string, string];
    validation: [string, string];
    validation_result: {
      winner: string | null;
      reason?: string;
      metrics?: { total_return?: number | null; max_drawdown?: number | null };
    } | null;
  }[];
  enumeration: {
    status: string;
    template: string;
    window: number;
    reason?: string | null;
  }[];
}

export interface FormulaSyntax {
  operation_version: string;
  fields: string[];
  functions: {
    name: string;
    min_window?: number;
    max_window?: number;
    domain?: string | null;
  }[];
  field_details?: Record<
    string,
    { label: string; unit: string; source: "price" | "valuation" | "financial" }
  >;
  templates?: {
    id: string;
    label: string;
    expression: string;
    direction: string;
    lookback: number;
  }[];
  examples: string[];
  financial_example?: { expression: string; fields: string[] };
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
  syntax: (signal: AbortSignal) =>
    request<FormulaSyntax>("/formulas/syntax", { signal }),
  research: (id: string, revision: number, signal: AbortSignal) =>
    request<FormulaResearch>(`${entry(id)}/revisions/${revision}/research`, {
      signal,
    }),
  history: (id: string, signal: AbortSignal) =>
    request<{ versions: SavedFormula[] }>(entry(id), { signal }),
  health: (signal: AbortSignal) =>
    request<{ read_only: boolean }>("/health", { signal }),
  draftStatus: (signal: AbortSignal) =>
    request<{ available: boolean }>("/formulas/draft/status", { signal }),
  searchOptions: (signal: AbortSignal) =>
    request<SearchOptions>("/formulas/search/options", { signal }),
  startSearch: (sampleId: string, key: string) =>
    write<ResearchTask>("/formulas/search", { sample_id: sampleId }, key),
  generateDraft: (
    description: string,
    signal: AbortSignal,
    fields?: string[],
  ) =>
    request<DraftResult>("/formulas/draft", {
      method: "POST",
      body: { description, ...(fields ? { fields } : {}) },
      signal,
    }),
  validate: (expression: FormulaInput) =>
    request<ValidatedFormula>("/formulas/validate", {
      method: "POST",
      body: { expression },
    }),
  fromTraining: (
    modelId: string,
    ids: string[],
    key: string,
    allowExploratory = false,
  ) =>
    write<{ items: SavedFormula[] }>(
      "/formulas/from-training",
      {
        model_id: modelId,
        candidate_ids: ids,
        ...(allowExploratory ? { allow_exploratory: true } : {}),
      },
      key,
    ),
  save: (
    body:
      | FormulaMutation
      | (FormulaSearchSelection & {
          name: string;
          preview_task_id: string;
        }),
    key: string,
  ) => write<SavedFormula>("/formulas", body, key),
  edit: (
    id: string,
    body: FormulaMutation & { revision: number },
    key: string,
  ) => write<SavedFormula>(`${entry(id)}/edit`, body, key),
  remove: (id: string, revision: number, key: string) =>
    write<SavedFormula>(`${entry(id)}/remove`, { revision }, key),
  preview: (
    body:
      | {
          expression: FormulaInput;
          snapshot_id: string;
          financial_version?: string | null;
        }
      | FormulaSearchSelection,
    key: string,
  ) => write<ResearchTask>("/formulas/preview", body, key),
  run: (
    id: string,
    body: {
      revision: number;
      snapshot_id: string;
      financial_version?: string | null;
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
  if (right === undefined) return `${op}(${expressionText(left)})`;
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
