import type { FormulaInput } from "../api/formulas";
import type {
  EvaluationMetadata,
  EvaluationResult,
  FactorGroupReturn,
  ICStats,
} from "../types";

interface ReportIdentity {
  id: string;
  name: string;
  created_at: string;
}

export interface RollingEvaluationMetadata extends ReportIdentity {
  rolling_id: string;
  formula_id: string;
  fold: number;
  horizon_id?: unknown;
  factor_run_id?: unknown;
  is_synthetic?: unknown;
  dataset_id?: unknown;
  report_cutoff?: unknown;
}

export interface RollingEvaluation {
  metadata: RollingEvaluationMetadata;
  rows?: unknown;
  rank_ic: {
    summary: {
      ic?: Partial<ICStats>;
      rank_ic?: Partial<ICStats>;
      label_observations?: number;
      mean_high_minus_low?: number | null;
    };
    groups: FactorGroupReturn[];
    daily: Array<{
      date: string;
      ic: number | null;
      rank_ic: number | null;
      observations: number;
    }>;
  };
}

const HORIZONS = new Map([
  ["d1", "1 个交易日"],
  ["d3", "3 个交易日"],
  ["d5", "5 个交易日"],
  ["w1_calendar", "自然一周"],
  ["m1_calendar", "自然一月"],
]);

export function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function text(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

export function rollingHorizon(value: unknown): string {
  if (value == null || value === "") return "未记录";
  if (!text(value)) return "格式异常";
  return HORIZONS.get(value) ?? `未识别（${value}）`;
}

export function isRollingMetadata(
  value: unknown,
): value is RollingEvaluationMetadata {
  return (
    record(value) &&
    text(value.id) &&
    text(value.name) &&
    text(value.created_at) &&
    text(value.rolling_id) &&
    text(value.formula_id) &&
    typeof value.fold === "number" &&
    Number.isInteger(value.fold) &&
    value.fold > 0
  );
}

export function isStandardMetadata(
  value: unknown,
): value is EvaluationMetadata {
  return (
    record(value) &&
    text(value.id) &&
    text(value.name) &&
    text(value.created_at) &&
    text(value.start) &&
    text(value.end) &&
    typeof value.sample_size === "number" &&
    Array.isArray(value.factor_config) &&
    value.factor_config.every(
      (factor) => record(factor) && text(factor.name),
    ) &&
    record(value.evaluation) &&
    Array.isArray(value.evaluation.horizons) &&
    value.evaluation.horizons.every((horizon) => typeof horizon === "number")
  );
}

export function isRollingEvaluation(
  value: unknown,
): value is RollingEvaluation {
  if (!record(value) || !isRollingMetadata(value.metadata)) return false;
  const diagnostics = value.rank_ic;
  return (
    record(diagnostics) &&
    record(diagnostics.summary) &&
    Array.isArray(diagnostics.groups) &&
    diagnostics.groups.every(
      (group) => record(group) && typeof group.group === "number",
    ) &&
    Array.isArray(diagnostics.daily) &&
    diagnostics.daily.every((day) => record(day) && text(day.date))
  );
}

function isStandardDiagnostic(value: unknown): boolean {
  if (!record(value)) return false;
  const { summary, groups } = value;
  return (
    record(summary) &&
    record(summary.ic) &&
    record(summary.rank_ic) &&
    Array.isArray(groups) &&
    groups.every((group) => record(group) && typeof group.group === "number")
  );
}

export function isStandardEvaluation(
  value: unknown,
): value is EvaluationResult {
  return (
    record(value) &&
    isStandardMetadata(value.metadata) &&
    record(value.methodology) &&
    Array.isArray(value.methodology.limitations) &&
    record(value.factors) &&
    Object.values(value.factors).every(
      (factor) =>
        record(factor) &&
        record(factor.horizons) &&
        Object.values(factor.horizons).every(isStandardDiagnostic),
    ) &&
    record(value.labels) &&
    record(value.correlations) &&
    Array.isArray(value.signal_coverage)
  );
}

export function frozenExpression(
  metadata: unknown,
  factorRunId: string,
  formulaId: string,
): FormulaInput | null {
  if (
    !record(metadata) ||
    metadata.id !== factorRunId ||
    !Array.isArray(metadata.factor_config)
  )
    return null;
  for (const config of metadata.factor_config) {
    if (!record(config) || !record(config.formula_version)) continue;
    const { sha256, expression } = config.formula_version;
    if (
      config.formula_version.family === "manual_formula" &&
      config.formula_version.operator === "expression" &&
      typeof sha256 === "string" &&
      /^[0-9a-f]{64}$/.test(sha256) &&
      formulaId === `formula-${sha256}` &&
      (text(expression) ||
        (Array.isArray(expression) &&
          text(expression[0]) &&
          expression.length > 1))
    )
      return expression;
  }
  return null;
}

export function rollingCoverage(rows: unknown) {
  if (!Array.isArray(rows) || !rows.length) return null;
  const stocks = new Set<string>();
  const dates = new Set<string>();
  for (const row of rows) {
    if (!record(row) || !text(row.instrument) || !text(row.date)) return null;
    stocks.add(row.instrument);
    dates.add(row.date);
  }
  const ordered = [...dates].sort();
  return {
    stocks: stocks.size,
    start: ordered[0],
    end: ordered[ordered.length - 1],
  };
}
