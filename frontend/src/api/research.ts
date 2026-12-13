import type { AlphaSearchRequest, AlphaSearchResult } from "./alphaSearch";
import type { SelectionReference } from "./factorSelection";
import type { FormulaSource } from "./formulas";
import { request } from "./http";

export type ValidationMode = "off" | "verify" | "fallback";
export type SourceMode = "snapshot" | "index_warehouse" | "market_warehouse";
export type MissingPolicy = "zero" | "neutral" | "exclude";
export type TaskKind = "research" | "experiment" | "backtest_purge";
export type TaskStatus =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "interrupted";
export type TaskStage =
  | "queued"
  | "prepare"
  | "factors"
  | "backtest"
  | "evaluation"
  | "publish"
  | "experiment"
  | "download"
  | "finished";

export interface SnapshotCode {
  code: string;
  name: string;
}

export interface Snapshot {
  fixed_pool?: boolean;
  id: string;
  label: string;
  start: string;
  end: string;
  trading_days: number;
  trading_dates?: string[];
  is_subset?: boolean;
  is_synthetic?: boolean;
  benchmark: string;
  codes: SnapshotCode[];
  validation_mode: ValidationMode;
  source: string;
  financial_coverage?: FinancialCoverage | null;
  formula_valuation_fields?: string[];
  st_coverage?: FinancialCoverage;
  listing_coverage?: FinancialCoverage;
  security_by_code?: Record<
    string,
    { st_coverage: boolean; listing_coverage: boolean }
  >;
}

export interface FactorDefinition {
  name: string;
  label: string;
  description: string;
  default_window: number | null;
  default_skip?: number | null;
  default_baseline_window?: number | null;
  family?: string;
  family_label?: string;
  direction?: "higher" | "lower";
  required_fields?: string[];
  formula?: string;
  data_note?: string;
  requires_financials?: boolean;
  missing_policy?: MissingPolicy;
  missing_policies?: MissingPolicy[];
}

export interface FinancialCoverage {
  covered: number;
  total: number;
}

export interface FinancialDataSummary {
  version: string;
  created_at?: string | null;
  codes: number;
  rows: number;
  quarantined: number;
  latest_report_period: string | null;
  earliest_report_period: string | null;
  calendar_start: string;
  calendar_end: string;
  policy: string;
  point_in_time_certified: boolean;
}

export interface BenchmarkOption {
  code: string;
  name: string;
  return_type?: "price" | "gross_total_return";
  coverage?: { start: string; end: string; rows: number; source: string };
}

export interface ResearchFactor {
  name: string;
  weight: number;
  window?: number | null;
  skip?: number;
  baseline_window?: number;
  id?: string;
  missing_policy?: MissingPolicy;
  saved_formula?: SavedResearchFormula;
}

export interface SavedResearchFormula extends FormulaSource {
  lookback: number;
}

export interface ResearchBacktest {
  benchmark?: string | null;
  start: string;
  end: string;
  initial_cash: number;
  topk: number;
  n_drop: number;
  risk_degree: number;
  open_cost: number;
  close_cost: number;
  min_cost: number;
  rebalance_frequency?: "daily" | "weekly" | "monthly";
  cost_mode?: "legacy" | "itemized";
  commission_rate?: number;
  tax_mode?: "historical" | "fixed";
  stamp_tax_rate?: number;
  transfer_fee_rate?: number;
  impact_cost?: number;
}

export interface ResearchEvaluation {
  horizons: number[];
  groups: number;
  min_cross_section: number;
}

export interface SnapshotData {
  mode: "snapshot";
  snapshot_id: string | null;
  codes: string[];
  filters?: UniverseFilters;
}

export interface HistoricalData {
  mode: "index_warehouse";
  warehouse_id: string;
  filters?: UniverseFilters;
}

export interface UniverseFilters {
  boards: Array<"main" | "chinext" | "star">;
  exclude_st: boolean;
  min_listing_days: number;
  min_market_cap: number | null;
  max_market_cap: number | null;
  min_avg_amount: number | null;
  amount_window: number;
  industries: string[];
  industry_level: IndustryLevel;
  industry_version?: string | null;
}

export interface MarketUniverseData {
  mode: "market_warehouse";
  warehouse_id: string;
  filters?: UniverseFilters;
  codes?: string[];
}

export interface HistoricalIndexOption {
  listing_coverage?: FinancialCoverage;
  security_by_code?: Record<
    string,
    { st_coverage: boolean; listing_coverage: boolean }
  >;
  full_market?: boolean;
  st_policy?: string;
  st_coverage?: { covered: number; total: number };
  id: string;
  label: string;
  source_label?: string;
  start: string;
  end: string;
  data_start: string;
  shared_version?: string;
  trading_dates: string[];
  codes_count: number;
  membership_policy: string;
  point_in_time_certified: boolean;
  note: string;
  codes?: string[];
  financial_coverage?: FinancialCoverage | null;
}

export type IndustryLevel = "L1" | "L2" | "L3";

export interface IndustryLevelData {
  label: string;
  rows: number;
  instruments: number;
  sectors: number;
}

export interface Neutralization {
  mode: "off" | "industry";
  industry_version?: string;
  industry_level?: IndustryLevel;
}

export type WeightFrequency = "daily" | "weekly" | "monthly";
export interface FactorLimit {
  minimum?: number;
  maximum?: number;
  frequency?: WeightFrequency;
}
export interface Allocation {
  weight_start?: string;
  frequency: WeightFrequency;
  holding_sessions: number;
  holdout_start?: string;
  rules: DynamicWeightRules;
  limits: Record<string, FactorLimit>;
}
export interface ResearchRequest {
  allocation?: Allocation;
  financial_version?: string | null;
  financials?: {
    version: string;
    availability_policy?: string;
  };
  neutralization?: Neutralization;
  name: string;
  data: SnapshotData | HistoricalData | MarketUniverseData;
  factors: ResearchFactor[];
  backtest: ResearchBacktest;
  evaluation: ResearchEvaluation;
}

export interface MonthlyWeightRequest {
  weight_mode: "monthly";
  sample_id: string;
  name: string;
  backtest?: Partial<Omit<ResearchBacktest, "start" | "end" | "benchmark">>;
}

export interface DynamicWeightRules {
  window_sessions: number;
  minimum_common_days: number;
  minimum_common_stocks: number;
  half_life: number;
  static_share: number;
  smoothing: number;
  maximum_weight: number | null;
  maximum_change: number;
}

export interface DynamicWeightRequest {
  weight_mode: "dynamic_weights";
  financial_version?: string | null;
  name: string;
  data: SnapshotData;
  backtest: ResearchBacktest;
  factors: ResearchFactor[];
  holding_sessions: number;
  holdout_start?: string;
  rules: DynamicWeightRules;
}

export interface ExperimentCandidateInput {
  allocation?: Allocation;
  id: string;
  name: string;
  factors: ResearchFactor[];
  neutralization?: Neutralization;
}

export interface ExperimentRequest {
  factor_selection?: SelectionReference;
  name: string;
  data: ResearchRequest["data"];
  backtest: Omit<ResearchBacktest, "start" | "end">;
  plan:
    | {
        comparison?: undefined;
        periods: Record<
          "development" | "validation" | "test",
          { start: string; end: string }
        >;
        candidates: ExperimentCandidateInput[];
      }
    | {
        comparison: {
          baseline_id: string;
          sample_mode: "common" | "independent";
        };
        periods: { analysis: { start: string; end: string } };
        candidates: ExperimentCandidateInput[];
      };
  evaluation: ResearchEvaluation;
  neutralization?: Neutralization;
}

export interface ResearchResult {
  validation_runs?: Record<string, string>;
  validation_failures?: Record<string, string>;
  alpha_model?: { checkpoint_sha256?: string | null; id: string };
  alpha_search?: AlphaSearchResult;
  alpha_lab_model?: string;
  alpha_lab_portfolio?: string;
  formula_preview?: import("./formulas").FormulaPreview;
  formula_search?: import("./formulas").FormulaSearchResult;
  factor_as_of?: string;
  dataset_id?: string;
  data_version?: string;
  factor_run_id?: string;
  backtest_run_id?: string;
  evaluation_run_id?: string;
  experiment_run_id?: string;
  selected_candidate?: string | null;
  reused?: boolean;
}

export type ForwardTaskRequest = { name: string; registration_id: string } & (
  | { score_snapshot_id: string }
  | { score_attempt_id: string }
);

export interface TaskErrorDetails {
  kind?: "runtime";
  stage?: string | null;
  exit_code?: number | null;
  oom_killed?: boolean | null;
  exception_type?: string;
  summary?: string;
  trace?: Array<{ file: string; function: string; line: number }>;
  missing_scores?: {
    candidate_id: string;
    candidate_name: string;
    stocks: Array<{
      code: string;
      first_date: string;
      last_date: string;
      missing_days: number;
      reasons: Array<{ factor: string; message: string }>;
    }>;
  };
}

export interface ResearchTask {
  training_summary?: {
    snapshot_id: string;
    stock_count: number;
    device: string;
    batch_size: number;
    updates: number;
    train: string[];
    validation: string[];
    holdout: string[];
    parent?: string | null;
    vocabulary?: string;
    completed?: number;
    target?: number;
    candidate_count?: number;
    selected_count?: number;
    checkpoint?: boolean;
  };
  portfolio_summary?: { dates: string[]; count: number; variants: string[] };
  id: string;
  kind?: TaskKind;
  name: string;
  status: TaskStatus;
  stage: TaskStage;
  message: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  progress: { completed: number; total: number };
  request:
    | ResearchRequest
    | MonthlyWeightRequest
    | DynamicWeightRequest
    | ExperimentRequest
    | ForwardTaskRequest
    | FormulaTaskRequest
    | AlphaSearchTaskRequest
    | AlphaModelTaskRequest
    | {
        name: string;
        formula_action:
          | "conditioned_alpha_training"
          | "conditioned_alpha_reselect"
          | "conditioned_alpha_portfolio"
          | "conditioned_alpha_validation";
        model_id?: string;
        candidate_ids?: string[];
      }
    | { name: string; run_id: string };
  forward_stage?: "score" | "verify";
  forward_attempt_id?: string | null;
  formula_search?: import("./formulas").FormulaSearchInputs;
  result: ResearchResult | null;
  error: string | null;
  error_details?: TaskErrorDetails | null;
}

export interface AlphaSearchTaskRequest {
  name: string;
  formula_action: "alpha_search";
  parameters: AlphaSearchRequest;
  selection_task_id?: string;
}

export interface AlphaModelTaskRequest {
  name: string;
  formula_action: "alpha_model_training";
  parameters: AlphaSearchRequest;
  parent_id?: string;
}

export type AlphaSearchResearchTask = ResearchTask & {
  request: AlphaSearchTaskRequest;
};

export interface FormulaTaskRequest {
  name: string;
  formula_action:
    | "formula_preview"
    | "formula_research"
    | "formula_replay"
    | "formula_search";
  formula_entry?: string | null;
  parameters: {
    snapshot_id?: string;
    evaluation_id?: string;
    sample_id?: string;
    search_task_id?: string;
    formula_id?: string;
  };
}

export interface ResearchOptions {
  allocation?: Allocation;
  industry_data?: {
    id: string;
    source: string;
    rows: number;
    instruments: number;
    policy: string;
    point_in_time_certified: boolean;
    data_asof?: string | null;
    levels?: Partial<Record<IndustryLevel, IndustryLevelData>>;
    sectors?: Array<{
      level: IndustryLevel;
      industry_code: string;
      industry_name: string;
    }>;
  } | null;
  historical_indices?: HistoricalIndexOption[];
  market_universes?: HistoricalIndexOption[];
  snapshots: Snapshot[];
  financial_data?: FinancialDataSummary | null;
  factor_definitions: FactorDefinition[];
  benchmarks: BenchmarkOption[];
  comparison_benchmarks?: BenchmarkOption[];
  defaults: ResearchRequest;
  limits: { max_codes: number; max_queued_tasks: number };
}

export type TaskFilter = "all" | "active" | "succeeded" | "paused" | "failed";
export interface TaskList {
  counts?: Record<TaskFilter, number>;
  items: ResearchTask[];
  total: number;
}

const id = encodeURIComponent;

function submittedFactors(factors: ResearchFactor[], includeId: boolean) {
  return factors.map(({ saved_formula, ...factor }) =>
    saved_formula
      ? {
          saved_formula: {
            id: saved_formula.id,
            revision: saved_formula.revision,
            ...(includeId ? { formula_id: saved_formula.formula_id } : {}),
          },
          weight: factor.weight,
        }
      : factor,
  );
}

export const researchApi = {
  options: (signal?: AbortSignal) =>
    request<ResearchOptions>("/research/options", { signal }),
  taskPage: (
    view: TaskFilter,
    offset: number,
    limit: number,
    signal?: AbortSignal,
  ) =>
    request<TaskList>(
      `/research/tasks?view=${view}&offset=${offset}&limit=${limit}`,
      { signal },
    ),
  tasks: (signal?: AbortSignal) =>
    request<TaskList>("/research/tasks", { signal }),
  task: (taskId: string, signal?: AbortSignal) =>
    request<ResearchTask>(`/research/tasks/${id(taskId)}`, { signal }),
  submit: (body: ResearchRequest, key: string) =>
    request<ResearchTask>("/research/tasks", {
      method: "POST",
      body: {
        ...body,
        factors: submittedFactors(body.factors, Boolean(body.allocation)),
      },
      headers: { "Idempotency-Key": key },
    }),
  submitExperiment: (
    body: ExperimentRequest,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<ResearchTask>("/research/experiments", {
      method: "POST",
      body: !body.plan?.candidates?.some((c) =>
        c.factors.some((f) => f.saved_formula),
      )
        ? body
        : {
            ...body,
            plan: {
              ...body.plan,
              candidates: body.plan.candidates.map((candidate) => ({
                ...candidate,
                factors: submittedFactors(candidate.factors, true),
              })),
            },
          },
      signal,
      headers: { "Idempotency-Key": key },
    }),
  cancel: (taskId: string) =>
    request<ResearchTask>(`/research/tasks/${id(taskId)}/cancel`, {
      method: "POST",
      body: {},
    }),
};

export function isExperimentTask(
  task: ResearchTask,
): task is ResearchTask & { request: ExperimentRequest } {
  return task.kind === "experiment";
}

export function isForwardTask(
  task: ResearchTask,
): task is ResearchTask & { request: ForwardTaskRequest } {
  return task.kind !== "experiment" && "registration_id" in task.request;
}

/** Only ordinary research can supply the baseline of a return comparison. */
export function comparisonPrefill(
  task: ResearchTask,
):
  | { request: ResearchRequest; reason?: never }
  | { request?: never; reason: string } {
  const { kind, request } = task;
  if ("weight_mode" in request)
    return {
      reason:
        request.weight_mode === "dynamic_weights"
          ? "动态权重研究包含训练和留出设置，无法回填到收益来源对照。"
          : "月度权重研究使用固定的样例配置，无法回填到收益来源对照。",
    };
  if (
    (kind && kind !== "research") ||
    isForwardTask(task) ||
    "formula_action" in request ||
    "plan" in request
  )
    return { reason: "收益来源对照只能复用普通研究任务的配置。" };

  if (
    !("evaluation" in request) ||
    !request.evaluation ||
    !Array.isArray(request.evaluation.horizons) ||
    !request.evaluation.horizons.every(Number.isFinite) ||
    !Number.isFinite(request.evaluation.groups) ||
    !Number.isFinite(request.evaluation.min_cross_section) ||
    !request.backtest ||
    typeof request.backtest.start !== "string" ||
    typeof request.backtest.end !== "string" ||
    !Array.isArray(request.factors) ||
    !request.factors.every(
      (factor) => factor && typeof factor.name === "string",
    ) ||
    !request.data
  )
    return { reason: "原任务缺少完整的回测、因子或评价配置，无法回填。" };

  const { data } = request;
  if (
    !(
      (data.mode === "snapshot" && Array.isArray(data.codes)) ||
      (data.mode === "index_warehouse" &&
        typeof data.warehouse_id === "string") ||
      (data.mode === "market_warehouse" &&
        typeof data.warehouse_id === "string" &&
        (data.codes == null || Array.isArray(data.codes)))
    )
  )
    return { reason: "原任务的数据集配置不完整，无法回填。" };
  return { request };
}
