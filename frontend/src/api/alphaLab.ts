import { newIdempotencyKey, query, request } from "./http";

export type LabGoal = "sharpe" | "volatility" | "drawdown";
export type Frequency = "fixed" | "monthly" | "weekly";
export type LabLayer = {
  heads: number;
  neurons: number;
  loops: number;
  dropout: number;
};
export type LabDates = [string, string];
export type LabBacktest = {
  initial_cash: number;
  topk: number;
  n_drop: number;
  risk_degree: number;
  open_cost: number;
  close_cost: number;
  min_cost: number;
  rebalance_frequency: "daily" | "weekly" | "monthly";
  cost_mode: "legacy" | "itemized";
  commission_rate: number;
  tax_mode: "historical" | "fixed";
  stamp_tax_rate: number;
  transfer_fee_rate: number;
  impact_cost: number;
  benchmark?: string | null;
};
export type LabPlan = {
  name: string;
  data: {
    snapshot_id: string;
    financial_version?: string | null;
    codes: string[];
    fields: string[];
  };
  periods: { train: LabDates; validation: LabDates; holdout: LabDates };
  architecture: { width: number; outputs: number; layers: LabLayer[] };
  training: {
    vocabulary?: "legacy" | "constants-v1";
    device: "cpu" | "cuda";
    batch_size: number;
    updates: number;
    microbatch: number;
    seed: number;
    learning_rate: number;
    weight_decay: number;
    lord_rate: number;
    lord_iterations: number;
    temperature: number;
    max_tokens: number;
    lookback: number;
    context_tokens: number;
    anchors: number;
    episode_sessions: number;
  };
  reward: {
    weights: Record<string, number>;
    complexity: number;
    turnover_penalty?: number;
    entropy: number;
    risk_free_rate: number;
  };
  selection: {
    picks: Record<LabGoal, number>;
    coverage: number;
    valid_days: number;
    max_correlation: number;
    minimum_invested: number;
    minimum_net?: number | null;
  };
  backtest: LabBacktest;
  seeds: string[];
  parent?: string | null;
};
export type LabModel = {
  id: string;
  name: string;
  source: "imported" | "trained" | "reselected";
  status: string;
  profile: string;
  upstream: string;
  runtime: {
    parameters: number;
    gpu?: string;
    device: string;
    updates: number;
    training_seconds: number;
  };
  plan: LabPlan;
  candidate_count: number;
  checkpoint_sha256?: string | null;
  selected_ids: string[];
  validation_runs?: Record<string, string>;
  validation_failures?: Record<string, string>;
  selection_policy?: "train-only-v1";
  selection_sha256?: string | null;
  selection_source?: string;
  portfolio_years: string[];
  weight_start?: string;
};
export type LabTask = {
  training_summary?: import("./research").ResearchTask["training_summary"];
  expressions?: Record<string, string>;
  id: string;
  status: string;
  message: string;
  error?: string | null;
  request: {
    name?: string;
    formula_action?: string;
    candidate_ids?: string[];
    model_id?: string;
  };
  result?: {
    alpha_lab_model?: string;
    alpha_lab_portfolio?: string;
    validation_runs?: Record<string, string>;
    validation_failures?: Record<string, string>;
  };
};
export type LabCandidate = {
  formula_id: string;
  expression: string;
  first_batch: number | null;
  sample_count: number;
  training_net: number | null;
  training_rank_ic: number | null;
  validation_net: number | null;
  validation_rank_ic: number | null;
  turnover: number | null;
  sharpe: number | null;
  volatility: number | null;
  drawdown: number | null;
  average_invested: number | null;
  selected_goal: LabGoal | null;
  selection_net?: number | null;
  selection_sharpe?: number | null;
  selection_volatility?: number | null;
  selection_drawdown?: number | null;
};
export type LabOptions = {
  snapshots: {
    id: string;
    codes: string[];
    start: string;
    end: string;
    benchmark: string;
    is_synthetic: boolean;
  }[];
  fields: string[];
  numeric_constants?: number[];
  financial_version: string | null;
  devices: Record<"cpu" | "cuda", boolean>;
  defaults: LabPlan;
};
export type LabProgress = {
  updates: number;
  target?: number;
  stage: string;
  candidate_count?: number;
  batches: {
    updates?: number;
    loss?: number;
    entropy?: number;
    mean_formula_entropy?: number;
    unique_token_rows?: number;
  }[];
};
export type LabAccount = {
  metrics: Record<string, number | null>;
  equity: {
    date: string;
    equity: number;
    benchmark: number;
    drawdown: number;
    turnover?: number;
  }[];
  weights: {
    first_execution: string;
    last_execution: string;
    weights: Record<string, number>;
  }[];
  trade_count: number;
  trades: {
    date?: string;
    instrument?: string;
    side?: string;
    cost?: number;
    value?: number;
  }[];
  run_id?: string;
};
export type LabPortfolio = {
  id: string;
  source: "imported" | "qlib";
  dates: LabDates;
  year?: string;
  backtest: LabBacktest;
  rules: Record<string, number>;
  candidate_ids: string[];
  accounts: Partial<Record<Frequency, LabAccount>>;
};
export type PortfolioRequest = {
  model_id: string;
  candidate_ids: string[];
  backtest: LabBacktest;
  dates: LabDates;
  weight_start?: string;
  variants: Frequency[];
  rules: Record<string, number>;
  weights: Record<string, number>;
};

export type FactorAnalysis = {
  model: string;
  explanation: string;
  feasibility: string;
  risks: string[];
  checks: string[];
};

export type CandidateFeasibility = {
  status: "checked" | "pending" | "blocked";
  score: number | null;
  checked_points: number;
  checked_maximum: number;
  dimensions: {
    id: "data" | "signal" | "execution" | "robustness";
    points: number | null;
    maximum: number;
    evidence: string[];
  }[];
  blockers: string[];
  effect_evidence: string;
};

const base = "/alpha-lab";
const modelBase = (id: string) => `${base}/models/${encodeURIComponent(id)}`;
function post<T>(
  path: string,
  body: unknown,
  key = newIdempotencyKey("alpha-lab"),
) {
  return request<T>(path, {
    method: "POST",
    body,
    headers: { "Idempotency-Key": key },
  });
}
export const lab = {
  analysisStatus: (signal?: AbortSignal) =>
    request<{ available: boolean }>(`${base}/analysis/status`, { signal }),
  feasibility: (modelId: string, formulaId: string, signal?: AbortSignal) =>
    request<CandidateFeasibility>(
      `${modelBase(modelId)}/candidates/${encodeURIComponent(formulaId)}/feasibility`,
      { signal },
    ),
  analyzeCandidate: (
    modelId: string,
    formulaId: string,
    signal?: AbortSignal,
  ) =>
    request<FactorAnalysis>(
      `${modelBase(modelId)}/candidates/${encodeURIComponent(formulaId)}/analysis`,
      {
        method: "POST",
        body: {},
        signal,
      },
    ),
  options: (signal?: AbortSignal) =>
    request<LabOptions>(`${base}/options`, { signal }),
  models: (signal?: AbortSignal) =>
    request<{ items: LabModel[]; tasks: LabTask[] }>(`${base}/models`, {
      signal,
    }),
  model: (id: string, signal?: AbortSignal) =>
    request<LabModel>(modelBase(id), { signal }),
  progress: (id: string, signal?: AbortSignal) =>
    request<LabProgress>(`${modelBase(id)}/progress`, { signal }),
  candidates: (
    id: string,
    params: {
      goal: LabGoal | "net";
      selected: boolean;
      offset: number;
      limit: number;
      search: string;
    },
    signal?: AbortSignal,
  ) =>
    request<{ items: LabCandidate[]; total: number }>(
      `${modelBase(id)}/candidates${query(params)}`,
      { signal },
    ),
  candidate: (id: string, formulaId: string, signal?: AbortSignal) =>
    request<LabCandidate>(
      `${modelBase(id)}/candidates/${encodeURIComponent(formulaId)}`,
      { signal },
    ),
  archive: (id: string, year: string, signal?: AbortSignal) =>
    request<LabPortfolio>(
      `${modelBase(id)}/portfolios/${encodeURIComponent(year)}`,
      { signal },
    ),
  portfolio: (id: string, signal?: AbortSignal) =>
    request<LabPortfolio>(`${base}/portfolios/${encodeURIComponent(id)}`, {
      signal,
    }),
  task: (id: string, signal?: AbortSignal) =>
    request<LabTask>(`${base}/tasks/${encodeURIComponent(id)}`, { signal }),
  plan: (id: string, signal?: AbortSignal) =>
    request<LabPlan>(`${base}/tasks/${encodeURIComponent(id)}/plan`, {
      signal,
    }),
  validationTasks: (id: string, signal?: AbortSignal) =>
    request<{ items: LabTask[] }>(`${modelBase(id)}/validation-tasks`, {
      signal,
    }),
  validateCandidates: (id: string, candidateIds: string[], key: string) =>
    post<LabTask>(
      `${modelBase(id)}/validation-tasks`,
      { candidate_ids: candidateIds },
      key,
    ),
  start: (plan: LabPlan, key: string) =>
    post<LabTask>(`${base}/train`, plan, key),
  pause: (id: string) =>
    post<LabTask>(`${base}/tasks/${encodeURIComponent(id)}/pause`, {}),
  run: (plan: PortfolioRequest, key: string) =>
    post<LabTask>(`${base}/portfolios`, plan, key),
};
