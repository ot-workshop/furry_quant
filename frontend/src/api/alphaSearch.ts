import type { FormulaInput } from "./formulas";
import { request } from "./http";
import type { AlphaSearchResearchTask, ResearchTask } from "./research";

export type AlphaMode = "template" | "mutation" | "transformer";
export type AlphaDevice = "cpu" | "cuda";
export type AlphaReward = "rank_ic" | "net_return";
export const ALPHA_REWARD_LABELS: Record<AlphaReward, string> = {
  rank_ic: "Rank IC",
  net_return: "扣费净收益",
};
export interface AlphaTraining {
  batch_size: number;
  updates_per_fold: number;
  reward?: AlphaReward;
  validation_metric?: AlphaReward;
}
export type AlphaPeriod = [string, string];

export interface AlphaFold {
  train: AlphaPeriod;
  validation: AlphaPeriod;
  test: AlphaPeriod;
  observation_end: string;
}

export interface AlphaSearchRequest {
  mode: AlphaMode;
  snapshot_id: string;
  financial_version?: string | null;
  codes: string[];
  fields: string[];
  seeds: FormulaInput[];
  folds: AlphaFold[];
  horizon_ids: string[];
  candidate_count: number;
  fold_seconds: number;
  total_seconds: number;
  device?: AlphaDevice;
  training?: AlphaTraining;
  model_version?: string;
  model_seeds?: { model_id: string; segments: Record<string, number[]> };
}

interface AlphaModeOption {
  id: AlphaMode;
  available: boolean;
  reason?: string;
}

export interface AlphaSnapshot {
  id: string;
  label: string;
  source: string;
  is_synthetic: boolean;
  version: string;
  start: string;
  end: string;
  sessions: number;
  codes: string[];
  fields: string[];
  financial_version?: string;
  defaults: AlphaFold[];
}

interface AlphaSearchOptions {
  modes: AlphaModeOption[];
  snapshots: AlphaSnapshot[];
  horizons: { id: string; label: string; unit: string; count: number }[];
  transformer?: {
    devices: Record<AlphaDevice, boolean>;
    defaults: AlphaTraining;
    limits: Record<"batch_size" | "updates_per_fold", [number, number]>;
  };
  limits: {
    min_codes: number;
    max_codes: number;
    candidate_count: number;
    fold_seconds: number;
    total_seconds: number;
  };
}

export interface AlphaSelection {
  alpha_task_id: string;
  horizon_id: string;
  fold: number;
  formula_id: string;
}

interface AlphaStatistics {
  mean: number | null;
  ir: number | null;
  valid_dates: number;
}

export interface AlphaDiagnostics {
  ic: AlphaStatistics;
  rank_ic: AlphaStatistics;
  label_observations?: number;
}

export interface AlphaCandidate {
  slot: number;
  formula_id: string | null;
  expression?: FormulaInput;
  status: string;
  selection_status?: string;
  reason?: string | null;
  message?: string;
  training?: AlphaDiagnostics;
  validation_individual?: AlphaDiagnostics;
  validation_net_return?: number | null;
  operator?: string | null;
  parent_id?: string | null;
  model_evidence?: {
    tokens: number[];
    response_sha256: string;
    updates_before?: number;
    initial_weights_sha256?: string;
    weights_sha256?: string;
    batch?: number;
    training_reward?: number;
    reward_metric?: AlphaReward;
    seed_formula_ids?: string[];
    feedback?: {
      reward: number | null;
      baseline: number;
      advantage: number;
      loss: number;
      updates: number;
      weights_sha256: string;
    } | null;
  };
  can_preview?: boolean;
}

export type AlphaOutcome =
  | "completed"
  | "partially_completed"
  | "selected"
  | "cancelled"
  | "failed"
  | "no_qualified_candidate"
  | "not_run";

interface AlphaCoverage {
  rows: number;
  retained: number;
  valid_signal_days: number;
  first_entry: string | null;
  last_exit: string | null;
  last_maturity: string | null;
  exclusions: Record<string, number>;
}

export interface AlphaHoldout {
  backtest_id: string;
  evaluation_id: string;
  factor_run_id: string;
  metrics: Record<string, number | null>;
  diagnostics: AlphaDiagnostics;
  coverage: AlphaCoverage & {
    scored_stock_days: number;
    observation_cutoff: string;
  };
}

export interface AlphaFoldResult {
  fold: number;
  status: AlphaOutcome;
  reason?: string | null;
  message?: string;
  attempts?: AlphaCandidate[];
  coverage?: Record<string, AlphaCoverage>;
  validation?: Record<string, AlphaDiagnostics>;
  validation_metric?: AlphaReward;
  winner?: string | null;
  holdout?: AlphaHoldout | null;
  training?: AlphaTraining & {
    optimizer_steps: number;
    samples: number;
    elapsed_seconds: number;
    reward_seconds: number;
    reward_metric?: AlphaReward;
    model_seconds: number;
    device_name?: string;
    parameter_device?: string;
    gradient_device?: string;
    peak_cuda_bytes?: number;
    seeds?: {
      formula_id: string;
      training_reward: number | null;
      logit_prior: number;
      used_in_samples: number;
    }[];
  };
}

export interface AlphaHorizonResult {
  horizon_id: string;
  status: AlphaOutcome;
  reason?: string | null;
  folds: AlphaFoldResult[];
}

export interface AlphaSearchResult {
  run_id: string;
  plan?: {
    certification: "synthetic" | "unverified";
    model_version?: string;
    folds?: Omit<AlphaFold, "observation_end">[];
    portfolio?: { rebalance_frequency?: string; holding_policy?: string };
  };
  dataset_id?: string | null;
  selection_sha256: string;
  holdout_state: "sealed" | "evaluated" | "cancelled";
  usage: { proposals: number; model_calls: number; search_seconds: number };
  horizons: AlphaHorizonResult[];
  cross_horizon: Array<{
    fold: number;
    candidates: Array<{ formula_id: string; expression: FormulaInput }>;
    by_horizon: Record<string, Record<string, AlphaDiagnostics>>;
    on_common_rows: Record<string, Record<string, AlphaDiagnostics>>;
  }>;
}

export interface AlphaSearchTask {
  task: AlphaSearchResearchTask;
  plan: AlphaSearchRequest;
  bindings: {
    snapshot: { data_version: string; manifest_sha256: string };
    financials: { version: string } | null;
    observation_cutoffs: string[];
  };
  result: AlphaSearchResult | null;
  stop_requested: boolean;
}

const base = "/formulas/alpha-search";
const taskPath = (id: string) => base + "/" + encodeURIComponent(id);

export interface AlphaSearchJob {
  id: string;
  status: ResearchTask["status"];
  message: string;
  created_at: string;
  mode: AlphaMode;
  snapshot_id: string;
  certification: "synthetic" | "unverified" | null;
  stock_count: number;
  horizon_ids: string[];
  fold_count: number;
  backtested_folds: number | null;
  holdout_state: AlphaSearchResult["holdout_state"] | null;
}

export const alphaSearchApi = {
  list: (
    offset: number,
    limit: number,
    status: ResearchTask["status"] | undefined,
    signal: AbortSignal,
  ) => {
    const params = new URLSearchParams({
      offset: String(offset),
      limit: String(limit),
    });
    if (status) params.set("status", status);
    return request<{ items: AlphaSearchJob[]; total: number }>(
      base + "?" + params,
      { signal },
    );
  },
  options: (signal: AbortSignal) =>
    request<AlphaSearchOptions>(base + "/options", { signal }),
  start: (body: AlphaSearchRequest, key: string) =>
    request<AlphaSearchResearchTask>(base, {
      method: "POST",
      body,
      headers: { "Idempotency-Key": key },
    }),
  task: (id: string, signal: AbortSignal) =>
    request<AlphaSearchTask>(taskPath(id), { signal }),
  stop: (id: string) =>
    request<AlphaSearchResearchTask>(taskPath(id) + "/stop", {
      method: "POST",
      body: {},
    }),
  download: (id: string) => "/api/v1" + taskPath(id) + "/download",
};

export interface AlphaModelJob {
  id: string;
  status: ResearchTask["status"];
  progress?: ResearchTask["progress"];
  message?: string;
  error?: string | null;
  request: { parameters: AlphaSearchRequest; parent_id?: string };
  result: {
    alpha_model: {
      id: string;
      fields: string[];
      snapshot_id: string;
      parent_id: string | null;
      checkpoint_sha256: string | null;
      reward_metric?: AlphaReward;
      segments: Record<
        string,
        {
          train: AlphaPeriod;
          cutoff?: string;
          samples: number;
          optimizer_steps: number;
          total_optimizer_steps: number;
          gradient_device?: string;
          candidates?: FormulaInput[];
        }
      >;
      skipped: Record<string, string>;
    };
  } | null;
}

const models = "/formulas/alpha-models";
export const alphaModelApi = {
  list: (signal: AbortSignal) =>
    request<{ items: AlphaModelJob[] }>(models, { signal }),
  start: (
    search: AlphaSearchRequest,
    parentId: string | undefined,
    key: string,
  ) =>
    request<AlphaModelJob>(models, {
      method: "POST",
      body: { search, parent_id: parentId },
      headers: { "Idempotency-Key": key },
    }),
  task: (id: string, signal: AbortSignal) =>
    request<AlphaModelJob>(models + "/" + encodeURIComponent(id), { signal }),
  candidateScores: (id: string, signal: AbortSignal) =>
    request<{
      segments: Record<
        string,
        {
          source: "recorded" | "replayed";
          values: (number | null)[];
          net_returns?: (number | null)[];
        }
      >;
    }>(models + "/" + encodeURIComponent(id) + "/candidate-scores", { signal }),
};
