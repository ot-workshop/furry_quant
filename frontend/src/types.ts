import type { ResearchFactor } from "./api/research";

export interface Overview {
  mode: string;
  notice: string;
  factor_runs: number;
  backtests: number;
  instruments: number;
}

export interface Instrument {
  instrument: string;
  name: string;
  exchange?: string;
}

export interface InstrumentList {
  items: Instrument[];
  total: number;
}

export interface FactorRun {
  available_dates?: string[];
  id: string;
  name: string;
  as_of: string;
  universe: string;
  sample_size: number;
  scheme: string;
  data_version: string;
  dataset_id?: string | null;
  is_synthetic: boolean;
  source_label?: string;
  factor_definitions?: Record<string, FactorDescriptor>;
  factor_config?: Array<{
    name: string;
    weight: number;
    window: number | null;
    id?: string;
    skip?: number;
    baseline_window?: number;
    missing_policy?: "zero" | "neutral" | "exclude";
    saved_formula?: import("./api/formulas").FormulaSource;
  }>;
}

export interface FactorDescriptor {
  id: string;
  name: string;
  label: string;
  family: string;
  direction: "higher" | "lower";
  required_fields: string[];
  formula: string;
  params: Record<string, number>;
  lookback: number;
  data_note?: string;
  missing_policy?: "zero" | "neutral" | "exclude";
  version?: string;
  saved_formula?: import("./api/formulas").FormulaSource;
}

/** A stock excluded from scoring on a date, with the reason per factor. */
export interface FactorExclusion {
  date: string;
  instrument: string;
  raw: NumericRecord;
  reasons: Record<string, string>;
  factor_details?: FactorScore["factor_details"];
}

export interface FactorRunList {
  items: FactorRun[];
  total: number;
}

export type NumericRecord = Record<string, number | null>;

export interface FactorScore {
  factor_details?: Record<
    string,
    {
      ttm_net_profit?: number | null;
      total_mv?: number | null;
      revenue_ttm?: number | null;
      operating_cost_ttm?: number | null;
      company_type?: string | null;
      status?: "applicable" | "not_applicable" | "missing";
      reason_label?: string | null;
      not_applicable_score?: number;
      historical_industry?: {
        industry_name?: string;
        industry_code?: string;
        classification?: string;
      };
      components?: Array<{
        report_period: string;
        coefficient: number;
        available_at: string | null;
        company_type: string | null;
        revenue: number | null;
        operating_cost: number | null;
      }>;
      report_period: string | null;
      financial_available_at: string | null;
      missing_policy: "zero" | "neutral" | "exclude";
      imputed: boolean;
      reason: string | null;
    }
  >;
  industry_code?: string | null;
  industry_name?: string | null;
  industry_status?: string;
  classification?: string;
  processed?: NumericRecord;
  before_scores?: NumericRecord;
  before_contributions?: NumericRecord;
  before_composite?: number;
  before_rank?: number;
  instrument: string;
  name: string;
  industry: string | null;
  date: string;
  raw: NumericRecord | null;
  scores: NumericRecord | null;
  composite: number | null;
  rank: number | null;
  contributions?: NumericRecord;
  valuation_asof?: string;
  is_suspended?: boolean;
}

export interface ScoreMetadata {
  temporal_audit?: TemporalAuditData;
  weights?: Record<string, number>;
  score_unit?: string;
  direction?: string;
  factor_definitions?: Record<string, FactorDescriptor>;
  coverage?: {
    universe: number;
    eligible: number;
    factors: Record<
      string,
      {
        valid: number;
        missing: number;
        positive?: number;
        zero?: number;
        negative?: number;
        imputed?: number;
        not_applicable?: number;
        not_applicable_scored?: number;
      }
    >;
  };
  [key: string]: unknown;
}

export interface Paginated<T> {
  items: T[];
  total: number;
  offset: number;
  limit: number;
}

export interface FactorScoresResponse extends Paginated<FactorScore> {
  metadata?: ScoreMetadata;
  diagnostics?: FactorExclusion[];
}

export interface FactorHistoryItem {
  date: string;
  run_id?: string;
  [key: string]: string | number | null | undefined;
}

export interface FactorHistoryResponse {
  items: FactorHistoryItem[];
  scheme: string;
  is_synthetic?: boolean;
}

export type BacktestStatus =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "interrupted"
  | string;

export interface BacktestMetrics {
  [key: string]: number | null;
}

export interface BacktestSummary {
  id: string;
  lifecycle_state?: import("./api/backtestLifecycle").BacktestState;
  name: string;
  status: BacktestStatus;
  strategy: string;
  start_date: string;
  end_date: string;
  created_at: string;
  is_synthetic: boolean;
  metrics: BacktestMetrics | null;
}

export interface BacktestList {
  items: BacktestSummary[];
  total: number;
  lifecycle_available?: boolean;
}

export interface BacktestDetail {
  allocation?: {
    labels?: Record<string, string>;
    initial_weights: Record<string, number>;
    policy: import("./api/research").Allocation;
    periods: {
      signal_date: string;
      first_execution: string;
      last_execution: string;
      training_evidence_cutoff_at: string;
      valid_signal_days: number;
      fallback_reason: string | null;
      weights: Record<string, number>;
      previous_weights: Record<string, number>;
      due: string[];
      statistics: Record<
        string,
        { icir: number | null; mean_rank_ic: number | null }
      >;
    }[];
  };
  source_label?: string;
  monthly_weights?: MonthlyWeightResult;
  dynamic_weights?: DynamicWeightComparison;
  formula_source?: import("./api/formulas").ArtifactFormulaSource;
  universe_kind?: "market" | "index" | "custom";
  universe_label?: string;
  st_policy?: string;
  universe_filters?: import("./api/research").UniverseFilters;
  pool_coverage_by_date?: Record<
    string,
    { available: number; selected: number; excluded: Record<string, number> }
  >;
  temporal_audit?: TemporalAuditData;
  benchmark_name?: string;
  execution_run_id?: string;
  benchmark?: {
    code: string;
    name: string;
    return_type: string;
    source: string;
    start: string;
    end: string;
    observations: number;
    methodology: string;
  };
  execution_costs?: {
    cost_mode: "legacy" | "itemized";
    commission_rate: number;
    tax_mode: "historical" | "fixed";
    stamp_tax_rate: number;
    transfer_fee_rate: number;
    impact_cost: number;
    min_cost: number;
  };
  cost_summary?: CostBreakdown;
  rebalance_policy?: {
    frequency: "daily" | "weekly" | "monthly";
    scheduled_count: number;
    dates: string[];
    timing: string;
    exit_policy: string;
  };
  execution_summary?: {
    events: number;
    blocked_exits: number;
    pending_exits: Array<{ instrument: string; reason: string }>;
  };
  id: string;
  name: string;
  status: BacktestStatus;
  strategy: string;
  start_date: string;
  end_date: string;
  created_at: string;
  is_synthetic: boolean;
  engine?: string | null;
  engine_version?: string | null;
  data_version?: string | null;
  dataset_id?: string | null;
  config?: Record<string, unknown> | null;
  provenance?: { factors?: EvaluationFactorConfig[] };
  limitations?: string[] | null;
  metrics: BacktestMetrics | null;
  performance?: BacktestPerformance | null;
}

export interface MonthlyWeightResult {
  plan_id: string;
  rule_version: string;
  snapshot_sha256: string;
  availability_sha256: string;
  signal_sha256: string;
  months: Array<{
    month: string;
    first_execution: string;
    cutoff_at: string;
    training_evidence_cutoff_at: string;
    weights: { momentum: number; volatility: number };
    fallback_reason:
      | "insufficient_common_days"
      | "zero_positive_rank_ic"
      | null;
    valid_signal_days: number;
    cost_yuan: number;
    average_daily_turnover: number;
  }>;
  weight_switch_topk: Array<{
    month: string;
    signal_date: string;
    execution_date: string;
    added: string[];
    removed: string[];
  }>;
}

export interface TemporalAuditData {
  version: string;
  point_in_time_certified: false;
  valuation_fields_used: string[];
  note: string;
  items: Array<{ key: string; label: string; status: string; detail: string }>;
  capacity_diagnostics?: {
    valid_stock_days: number;
    missing_lookback_stock_days: number;
    max_prior_turnover_ratio: number | null;
    above_ten_percent: number;
    note: string;
  };
}

export interface AnnualReturn {
  year: number;
  start_date: string;
  end_date: string;
  trading_days: number;
  strategy_return: number | null;
  benchmark_return: number | null;
}

export interface BacktestPerformance {
  version: string;
  available: boolean;
  metrics: BacktestMetrics;
  benchmark_metrics: BacktestMetrics;
  drawdown: { peak_date: string | null; trough_date: string | null };
  benchmark_drawdown: { peak_date: string | null; trough_date: string | null };
  annual_returns: AnnualReturn[];
  methodology: {
    trading_days_per_year: number;
    annual_risk_free_rate: number;
    std_ddof: number;
  };
}

export interface EquityPoint {
  date: string;
  equity: number | null;
  benchmark: number | null;
  drawdown: number | null;
  cost: number | null;
}

export interface EquityResponse {
  items: EquityPoint[];
}

export interface Position {
  date: string;
  instrument: string;
  name: string;
  amount: number | null;
  price: number | null;
  weight: number | null;
  cash: number | null;
}

export type PositionResponse = Paginated<Position>;

export interface Trade {
  cost_breakdown?: CostBreakdown;
  date: string;
  instrument: string;
  name?: string | null;
  side: string;
  amount: number | null;
  requested_amount?: number | null;
  price: number | null;
  value: number | null;
  cost: number | null;
}

export type TradeResponse = Paginated<Trade>;
export interface CostBreakdown {
  commission: number;
  stamp_tax: number;
  transfer_fee: number;
  impact: number;
  legacy_fee: number;
  total: number;
}

/* --------------------------------------------------------------- data status */

export type CoverageStatus = "complete" | "incomplete" | string;

export interface StockCoverage {
  code: string;
  expected: number;
  actual: number;
  missing_dates: string[];
  extra_dates: string[];
  duplicate_dates: string[];
  invalid_dates: string[];
  complete: boolean;
  missing_valuation_dates?: string[];
  suspended_dates?: string[];
}

export interface CrossValidationStock {
  code: string;
  status: string;
  primary_issues: string[];
  reason?: string;
  price_source: string;
  adjustment_source: string;
  raw_price_differences: string[];
  return_differences: Array<{
    date: string;
    primary_return: number | null;
    secondary_return: number;
    absolute_difference: number | null;
  }>;
  corporate_action_differences: Array<{
    date: string;
    primary_return: number | null;
    secondary_return: number;
    absolute_difference: number | null;
  }>;
}

export interface CrossValidationReport {
  policy: string;
  mode: string;
  status: string;
  price_absolute_tolerance_cny: number;
  return_absolute_tolerance: number;
  fallback_codes: string[];
  conflict_codes: string[];
  stocks: CrossValidationStock[];
  notes: string[];
}

export interface ResearchDataset {
  id: string;
  source: string | null;
  schema_version: string | null;
  start: string;
  end: string;
  codes: string[];
  benchmark: string | null;
  trading_days: number | null;
  rows: number | null;
  is_subset: boolean;
  parent_id: string | null;
  shared_version: string | null;
  validation_counts: Record<string, number> | null;
  coverage: {
    status: CoverageStatus | null;
    expected_sessions: number | null;
    stock_count: number | null;
    stocks: StockCoverage[] | null;
    benchmark: StockCoverage | null;
    note: string | null;
  };
  cross_validation: CrossValidationReport | null;
  notes: string[];
}

export interface DatabaseStatus {
  schema_version: string;
  row_counts: Record<string, number>;
  releases: number;
  revisions: number;
  datasets: number;
  securities: number;
  coverage_start: string | null;
  coverage_end: string | null;
  checks: Record<string, number>;
  latest_release: null | {
    id: number;
    source: string;
    changed_rows: number;
    created_at: string;
  };
}

/** Published CSI 300 dynamic-universe version as listed by `/data-status`. */
export interface HistoricalDataset {
  id: string;
  label: string;
  shared_version?: string;
  start: string;
  end: string;
  data_start: string;
  trading_days: number;
  codes_count: number;
  membership_policy: string;
  point_in_time_certified: boolean;
  note: string;
}

export interface DataStatus {
  market_universes?: HistoricalDataset[];
  snapshots: ResearchDataset[];
  historical_indices?: HistoricalDataset[];
  database: DatabaseStatus | null;
}

export interface DashboardDatabaseSummary {
  securities: number;
  coverage_start: string | null;
  coverage_end: string | null;
}

export interface DashboardSummary {
  database: DashboardDatabaseSummary | null;
  counts: {
    fixed: number;
    historical: number;
    market: number;
    invalid?: number;
  };
  as_of: string;
  counts_as_of?: string;
  counts_basis?: string;
  cache_ttl_seconds?: number;
}

/* ------------------------------------------------------------ diagnostics */

export interface IndustryRow {
  industry_code: string;
  industry_name: string;
  count: number;
  singleton?: boolean;
  weight?: number;
  benchmark_weight?: number | null;
  active_weight?: number | null;
  before_mean?: Record<string, number>;
  after_mean?: Record<string, number>;
  residual_mean?: Record<string, number> | null;
}

export interface IndustryReport {
  items: IndustryRow[];
  available?: boolean;
  date?: string;
  note?: string;
  benchmark_note?: string;
  benchmark_available?: boolean;
  benchmark_snapshot_date?: string | null;
  cash_weight?: number;
  unknown_weight?: number;
  max_industry_weight?: number;
  industry_hhi?: number;
  coverage?: {
    universe: number;
    known: number;
    missing: number;
    conflict: number;
    singleton_stocks?: number;
  } | null;
  industry_data?: {
    id: string;
    policy: string;
    point_in_time_certified: boolean;
    data_asof?: string | null;
  };
  neutralization?: { mode: string };
}

export interface ExecutionEvent {
  date: string;
  instrument: string;
  action: string;
  reason: string;
  status: string;
  block_reason: string | null;
}

export type ExecutionEventPage = Paginated<ExecutionEvent>;

/* -------------------------------------------------------------- evaluations */

export interface EvaluationFactorConfig {
  name: string;
  weight: number;
  window: number | null;
  id?: string;
  skip?: number;
  baseline_window?: number;
  saved_formula?: import("./api/formulas").FormulaSource;
}

export interface EvaluationConfig {
  horizons: number[];
  groups: number;
  min_cross_section: number;
}

export interface EvaluationMetadata {
  source_label?: string;
  formula_source?: import("./api/formulas").FormulaSource;
  temporal_audit?: TemporalAuditData;
  id: string;
  name: string;
  is_synthetic: boolean;
  created_at: string;
  data_version: string;
  dataset_id?: string | null;
  factor_run_id: string;
  factor_config: EvaluationFactorConfig[];
  evaluation: EvaluationConfig;
  start: string;
  end: string;
  sample_size: number;
  provenance: Record<string, unknown>;
  factor_definitions?: Record<string, FactorDescriptor>;
}

export interface EvaluationList {
  items: unknown[];
  total: number;
  unavailable?: unknown[];
}

export interface ICStats {
  mean: number | null;
  std: number | null;
  ir: number | null;
  positive_fraction: number | null;
  valid_dates: number;
}

export interface FactorGroupReturn {
  group: number;
  mean_return: number | null;
  dates: number;
  observations: number;
}

export interface FactorDailyDiagnostic {
  date: string;
  entry_date: string;
  exit_date: string | null;
  observations: number;
  ic: number | null;
  rank_ic: number | null;
  ic_exclusion: string | null;
  group_returns: Record<string, number | null>;
  group_counts: Record<string, number>;
  high_minus_low: number | null;
}

export interface FactorDiagnostic {
  summary: {
    ic: ICStats;
    rank_ic: ICStats;
    mean_high_minus_low: number | null;
    spread_dates: number;
    signal_dates: number;
    label_observations: number;
  };
  groups: FactorGroupReturn[];
  daily: FactorDailyDiagnostic[];
}

export interface SignalCoverageRow {
  signal_date: string;
  entry_date: string;
  scored_instruments: number;
  universe: number;
}

export interface LabelCoverageRow {
  date: string;
  scored: number;
  valid_labels: number;
  exclusions?: Record<string, number> | null;
}

export interface LabelObservation {
  date: string;
  instrument: string;
  entry_date: string;
  exit_date: string;
  forward_return: number;
}

export interface LabelDiagnostic {
  coverage: LabelCoverageRow[];
  observations: LabelObservation[];
  valid_observations: number;
  excluded_observations: number;
}

export interface CorrelationDailyPoint {
  date: string;
  rank_correlation: number | null;
}

export interface CorrelationPair {
  first: string;
  second: string;
  mean_rank_correlation: number | null;
  valid_dates: number;
  daily: CorrelationDailyPoint[];
}

export interface EvaluationCorrelations {
  method: string;
  pairs: CorrelationPair[];
}

export interface EvaluationMethodology {
  ic_engine: string;
  label: string;
  signal_range: string;
  groups: string;
  statistics: string;
  directions: Record<string, string>;
  limitations: string[];
}

export interface EvaluationResult {
  tables?: Record<string, { file: string; rows: number; sha256: string }>;
  metadata: EvaluationMetadata;
  methodology: EvaluationMethodology;
  signal_coverage: SignalCoverageRow[];
  labels: Record<string, LabelDiagnostic>;
  factors: Record<string, { horizons: Record<string, FactorDiagnostic> }>;
  correlations: EvaluationCorrelations;
}

export interface RollingICPoint {
  date: string;
  observations: number;
  ic: number | null;
  rank_ic: number | null;
  ic_mean: number | null;
  rank_ic_mean: number | null;
  ic_ir: number | null;
  rank_ic_ir: number | null;
  cumulative_ic: number | null;
  cumulative_rank_ic: number | null;
  ic_count: number;
  rank_ic_count: number;
  available_on: string | null;
}

export interface CorrelationCell {
  first: string;
  second: string;
  value: number | null;
  mean_absolute: number | null;
  valid_dates: number;
}

export interface EvaluationAnalysis {
  factor: string;
  horizon: number;
  window: number;
  min_periods: number;
  start: string | null;
  end: string | null;
  series: RollingICPoint[];
  summary: { ic: ICStats; rank_ic: ICStats };
  correlations: {
    names: string[];
    cells: CorrelationCell[];
    pair: {
      first: string | null;
      second: string | null;
      daily: CorrelationDailyPoint[];
    };
    method: string;
  };
  methodology: Record<string, string>;
}

export interface EvidenceExclusionItem {
  code: string;
  label: string;
  count: number;
}

export interface EvaluationEvidence {
  factor: string;
  horizon: number;
  status:
    | "ready"
    | "no_valid_observations"
    | "insufficient_observations"
    | "undefined_variance"
    | "missing_frozen_calendar"
    | "no_signal_dates"
    | string;
  status_label: string;
  status_reason: string;
  range: {
    start: string | null;
    end: string | null;
    cutoff: string;
    latest_exit_date: string | null;
  };
  lag: {
    method: string;
    lag: number;
    default_lag: number;
    is_shorter_than_default: boolean;
    min_dates_required: number;
    finite_sample_correction: string;
    confidence_level: number;
    z_critical: number;
  };
  counts: {
    signal_dates: number | null;
    valid_rank_ic_dates: number | null;
    matured_dates: number | null;
    unmatured_dates: number | null;
    missing_exit_date_dates: number | null;
    invalid_exit_date_dates?: number | null;
    excluded_matured_dates: number | null;
    missing_daily_rows: number | null;
    lag_pairs: number | null;
    paired_observations_on_valid_ic_days: number | null;
    paired_observations?: {
      total: number | null;
      recorded_dates: number | null;
      valid_ic_dates: number | null;
      min: number | null;
      max: number | null;
    };
  };
  rank_ic: {
    mean: number | null;
    sample_std: number | null;
    se: number | null;
    ci_low: number | null;
    ci_high: number | null;
    variance: number | null;
  };
  exclusions: {
    ic: EvidenceExclusionItem[];
    labels: EvidenceExclusionItem[];
  };
  label_coverage: {
    scope?: string;
    evaluation_end?: string | null;
    matched_signal_dates?: number;
    total_signal_dates?: number;
    scored_stock_days: number | null;
    valid_stock_days: number | null;
    excluded_stock_days: number | null;
    exclusions_complete?: boolean;
  } | null;
  raw_availability: {
    available: boolean;
    coverage_status?: "complete" | "partial" | "unavailable";
    reason?: string;
    factor_run_id?: string;
    matched_signal_dates?: number | null;
    total_signal_dates?: number | null;
    universe_stock_days: number | null;
    eligible_stock_days: number | null;
    raw_valid_stock_days: number | null;
    raw_missing_stock_days: number | null;
    imputed_stock_days: number | null;
    not_applicable_stock_days: number | null;
    not_applicable_scored_stock_days: number | null;
    missing_policy: string | null;
    component_imputations: Array<{
      factor: string;
      matched_signal_dates?: number;
      total_signal_dates?: number;
      raw_valid_stock_days: number | null;
      raw_missing_stock_days: number | null;
      imputed_stock_days: number | null;
      not_applicable_stock_days?: number | null;
      not_applicable_scored_stock_days: number | null;
      missing_policy: string | null;
    }>;
  };
  common_sample: {
    available: boolean;
    policy: string | null;
    sha256: string | null;
    label: string;
  };
  financials?: {
    status?: string;
    status_label?: string;
    label?: string;
    detail?: string;
    [key: string]: unknown;
  } | null;
}

export interface DynamicWeightPeriod {
  month: string;
  first_execution: string;
  last_execution: string;
  signal_date: string;
  cutoff_at: string;
  training_evidence_cutoff_at: string;
  training_start: string;
  training_end: string;
  valid_signal_days: number;
  effective_sample_size: number;
  common_stock_range: [number, number];
  fallback_reason: "insufficient_common_days" | "no_positive_icir" | null;
  static_weights: Record<string, number>;
  previous_weights: Record<string, number>;
  target_weights: Record<string, number>;
  smoothed_weights: Record<string, number>;
  weights: Record<string, number>;
  statistics: Record<
    string,
    { mean_rank_ic: number | null; icir: number | null }
  >;
  rebalance_dates: string[];
  first_rebalance: string | null;
  topk_change: { added: string[]; removed: string[] };
  account: {
    opening_account_yuan: number;
    opening_cash_yuan: number;
    closing_account_yuan: number;
    closing_cash_yuan: number;
    cost_yuan: number;
    average_daily_turnover: number;
  };
}

export interface DynamicWeightComparison {
  rule_version: string;
  snapshot_sha256: string;
  financial_version: string | null;
  holdout_start: string;
  weight_frequency: "monthly";
  task_id: string | null;
  rebalance_frequency: "daily" | "weekly" | "monthly";
  configuration: {
    factors: Array<Pick<ResearchFactor, "name" | "id" | "missing_policy">>;
    factor_labels: Record<string, string>;
    holding_sessions: number;
  };
  variants: Array<{
    key: "equal" | "static" | "dynamic";
    label: string;
    metrics: BacktestMetrics;
    equity: Array<Pick<EquityPoint, "date" | "equity">>;
    holdout: { net_return: number; max_drawdown: number; cost_yuan: number };
    account_sha256: string;
  }>;
  months: DynamicWeightPeriod[];
}

export interface DynamicWeightDecision {
  date: string;
  signal_date: string;
  targets: Array<{
    instrument: string;
    name: string;
    composite: number;
    contributions: Record<string, number>;
    held: boolean;
    filled: boolean;
    ordered: boolean;
  }>;
  orders: Array<{
    instrument: string;
    name: string;
    side: "buy" | "sell";
    requested_amount: number;
    amount: number;
    value: number;
    cost: number;
  }>;
}
