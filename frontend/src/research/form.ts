/**
 * Research form state and request building. Pure functions only, so the rules can be
 * unit-tested without a DOM. The server re-validates everything; these checks exist
 * to give immediate, specific feedback.
 */
import type {
  Allocation,
  FactorDefinition,
  HistoricalIndexOption,
  IndustryLevel,
  ResearchBacktest,
  ResearchFactor,
  ResearchOptions,
  ResearchRequest,
  SavedResearchFormula,
  Snapshot,
  SourceMode,
  UniverseFilters,
} from "../api/research";

/** Factor families in display order, so the form groups price and fundamental factors. */
export const FAMILY_ORDER = [
  "momentum",
  "value",
  "size",
  "risk",
  "activity",
  "fundamental",
] as const;

export const DRAFT_KEY = "finance-quant.research-draft.v2";
export const INDUSTRY_LEVELS: IndustryLevel[] = ["L1", "L2", "L3"];
const SUPPORTED_CODE = /^(60\d{4}\.SH|(00|30)\d{4}\.SZ)$/;
export const SAVED_FORMULA_SCOPE =
  "请选择受管固定快照、沪深300历史成分或全市场行情仓库后再添加公式。";

export interface FactorRow {
  /** Instance key: the factor name, or ``name_N`` for an additional window. */
  key: string;
  name: string;
  enabled: boolean;
  /** Percent, 0–100. */
  weight: number;
  window: number | null;
  skip: number | null;
  baselineWindow: number | null;
  missingPolicy?: "zero" | "neutral" | "exclude";
  savedFormula?: SavedResearchFormula;
}

export const frequencyLabel = {
  daily: "每日",
  weekly: "每周",
  monthly: "每月",
};
export function allocationFrequency(
  policy: Allocation,
  keys = Object.keys(policy.limits),
) {
  const clocks = new Set(
    keys.map((key) => policy.limits[key]?.frequency ?? policy.frequency),
  );
  return clocks.size > 1
    ? "混合周期"
    : frequencyLabel[policy.limits[keys[0]]?.frequency ?? policy.frequency];
}

export interface FormState {
  dynamic?: boolean;
  allocation?: Allocation;
  name: string;
  sourceMode: SourceMode;
  snapshotId: string;
  codes: string[];
  warehouseId: string;
  marketWarehouseId: string;
  universeFilters: UniverseFilters;
  filtersEnabled: boolean;
  factors: FactorRow[];
  neutralization: "off" | "industry";
  industryVersion: string;
  industryLevel: IndustryLevel;
  benchmark: string;
  start: string;
  end: string;
  initialCash: number;
  riskFreeRate: number;
  topk: number;
  nDrop: number;
  /** Percent, 0–100. */
  riskDegree: number;
  rebalanceFrequency: "daily" | "weekly" | "monthly";
  costMode: "legacy" | "itemized";
  /** All rates below are percents. */
  openCost: number;
  closeCost: number;
  commissionRate: number;
  taxMode: "historical" | "fixed";
  stampTaxRate: number;
  transferFeeRate: number;
  impactCost: number;
  minCost: number;
  horizons: number[];
  grouping: "auto" | "manual" | "percentile";
  autoMaxGroups: number;
  percentileText: string;
  groups: number;
  minCrossSection: number;
}

export interface BuildResult {
  request: ResearchRequest | null;
  errors: string[];
}

const pct = (value: number | undefined, fallback: number) =>
  round((value ?? fallback) * 100);
const round = (value: number) => Number(value.toFixed(8));
const isDate = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value);
export const dateOnly = (value: string | undefined | null) => {
  if (!value) return "";
  const compact = /^(\d{4})(\d{2})(\d{2})$/.exec(value);
  return compact
    ? `${compact[1]}-${compact[2]}-${compact[3]}`
    : value.slice(0, 10);
};

export function industryLevels(options: ResearchOptions): IndustryLevel[] {
  const levels = options.industry_data?.levels;
  if (!levels) return [];
  return INDUSTRY_LEVELS.filter((level) => Boolean(levels[level]));
}

export function defaultIndustryLevel(options: ResearchOptions): IndustryLevel {
  const levels = industryLevels(options);
  return levels.includes("L1") ? "L1" : (levels[0] ?? "L1");
}

export function historicalOption(
  options: ResearchOptions,
  id?: string,
): HistoricalIndexOption | undefined {
  return (
    options.historical_indices?.find((item) => item.id === id) ??
    options.historical_indices?.[0]
  );
}

export function snapshotOf(
  options: ResearchOptions,
  id: string,
): Snapshot | undefined {
  return options.snapshots.find((item) => item.id === id);
}

export function marketOption(
  options: ResearchOptions,
  id?: string,
): HistoricalIndexOption | undefined {
  return id
    ? options.market_universes?.find((item) => item.id === id)
    : options.market_universes?.[0];
}

export function defaultUniverseFilters(): UniverseFilters {
  return {
    boards: ["main", "chinext", "star"],
    exclude_st: true,
    min_listing_days: 180,
    min_market_cap: null,
    max_market_cap: null,
    min_avg_amount: null,
    amount_window: 20,
    industries: [],
    industry_level: "L1",
  };
}

export function customStocks(form: FormState, options: ResearchOptions) {
  const snapshot = snapshotOf(options, form.snapshotId);
  if (snapshot) return snapshot.codes;
  const market = form.snapshotId
    ? marketOption(options, form.snapshotId)
    : undefined;
  return market?.codes?.map((code) => ({ code, name: code })) ?? [];
}

export function selectedCoverage(form: FormState, options: ResearchOptions) {
  const option =
    form.sourceMode === "market_warehouse"
      ? marketOption(options, form.marketWarehouseId)
      : form.sourceMode === "index_warehouse"
        ? historicalOption(options, form.warehouseId)
        : (snapshotOf(options, form.snapshotId) ??
          (form.snapshotId
            ? marketOption(options, form.snapshotId)
            : undefined));
  if (!option) return null;
  const codes =
    form.sourceMode === "snapshot"
      ? form.codes
      : "codes_count" in option
        ? (option.codes ?? [])
        : option.codes.map((item) => item.code);
  const coverage = (key: "st_coverage" | "listing_coverage") =>
    option.security_by_code
      ? {
          covered: codes.filter(
            (code) => option.security_by_code?.[code]?.[key],
          ).length,
          total: codes.length,
        }
      : option[key];
  return {
    option,
    st: coverage("st_coverage"),
    listing: coverage("listing_coverage"),
  };
}

export function factorRows(
  configs: ResearchFactor[],
  definitions: FactorDefinition[],
): FactorRow[] {
  const rows: FactorRow[] = [];
  for (const definition of definitions) {
    const configured = configs.filter((item) => item.name === definition.name);
    const instances = configured.length ? configured : [null];
    for (const config of instances) {
      rows.push({
        key: config?.id ?? definition.name,
        name: definition.name,
        enabled: Boolean(config),
        weight: config ? round(config.weight * 100) : 0,
        window: config?.window ?? definition.default_window ?? null,
        skip:
          config?.skip ??
          definition.default_skip ??
          (definition.name === "momentum" ? 0 : null),
        baselineWindow:
          config?.baseline_window ?? definition.default_baseline_window ?? null,
        ...(["value", "gross_margin_ttm"].includes(definition.name)
          ? { missingPolicy: config?.missing_policy ?? "zero" }
          : {}),
      });
    }
  }
  for (const config of configs)
    if (config.saved_formula)
      rows.push(
        savedFormulaRow(config.saved_formula, round(config.weight * 100)),
      );
  return rows;
}

export function savedFormulaRow(
  formula: SavedResearchFormula,
  weight = 0,
): FactorRow {
  const {
    id,
    revision,
    name,
    source,
    expression,
    formula_id,
    lookback,
    template_source,
  } = formula;
  return {
    key: id.replace("saved-formula-", "saved_formula_"),
    name: "manual_formula",
    enabled: true,
    weight,
    window: null,
    skip: null,
    baselineWindow: null,
    savedFormula: {
      id,
      revision,
      name,
      source,
      expression,
      formula_id,
      lookback,
      ...(template_source ? { template_source } : {}),
      ...(formula.training_source
        ? { training_source: formula.training_source }
        : {}),
    },
  };
}

export function poolCapabilities(form: FormState, options: ResearchOptions) {
  const snapshot =
    form.sourceMode === "snapshot"
      ? snapshotOf(options, form.snapshotId)
      : undefined;
  const fixed = Boolean(snapshot && snapshot.fixed_pool !== false);
  const warehouse =
    form.sourceMode === "index_warehouse"
      ? options.historical_indices?.some((item) => item.id === form.warehouseId)
      : form.sourceMode === "market_warehouse"
        ? marketOption(options, form.marketWarehouseId)
        : !snapshot &&
          form.snapshotId &&
          marketOption(options, form.snapshotId);
  if (!fixed && !warehouse)
    return {
      saved_formulas: SAVED_FORMULA_SCOPE,
      early_allocation: "提前调权或提前冻结证据需要未筛选的固定股票池",
    };
  const kind = !fixed
    ? "warehouse"
    : form.filtersEnabled
      ? "filtered"
      : "snapshot";
  return (
    options.capabilities?.[kind] ?? {
      saved_formulas: null,
      early_allocation:
        kind === "snapshot"
          ? null
          : "提前调权或提前冻结证据需要未筛选的固定股票池",
    }
  );
}

export function canMixSavedFormulas(
  form: FormState,
  options: ResearchOptions,
): boolean {
  return !poolCapabilities(form, options).saved_formulas;
}

/** Whether the selected dataset holds financial statements for at least two stocks. */
export function financialCoverage(
  form: FormState,
  options: ResearchOptions,
): { covered: number; total: number } | null {
  if (!options.financial_data) return null;
  if (form.sourceMode === "market_warehouse")
    return (
      marketOption(options, form.marketWarehouseId)?.financial_coverage ?? null
    );
  if (form.sourceMode === "index_warehouse") {
    return (
      historicalOption(options, form.warehouseId)?.financial_coverage ?? null
    );
  }
  const source =
    snapshotOf(options, form.snapshotId) ??
    (form.snapshotId ? marketOption(options, form.snapshotId) : undefined);
  const coverage = source?.financial_coverage;
  if (!coverage) return null;
  const selected = new Set(form.codes);
  if (coverage.covered_codes) {
    return {
      covered: coverage.covered_codes.filter((code) => selected.has(code))
        .length,
      total: selected.size,
    };
  }
  // Full and empty datasets do not need a per-stock list. Older partial summaries
  // cannot identify which stocks are missing and retain the original dataset count.
  if (coverage.covered === 0 || coverage.covered === coverage.total)
    return {
      covered: coverage.covered ? selected.size : 0,
      total: selected.size,
    };
  return coverage;
}

export const FINANCIAL_VERSION_REQUIRED =
  "暂无可用财务版本，请先在「数据管理 → 财务数据」下载。";

const FILLABLE_FINANCIAL_FACTORS = new Set(["value", "gross_margin_ttm"]);

export function requiresFinancialVersion(
  definition: FactorDefinition,
): boolean {
  return (
    Boolean(definition.requires_financials) ||
    FILLABLE_FINANCIAL_FACTORS.has(definition.name)
  );
}

export function factorAvailable(
  definition: FactorDefinition,
  coverage: { covered: number; total: number } | null,
  hasFinancialVersion: boolean,
  allowFinancialScoreFill = false,
): boolean {
  return (
    !requiresFinancialVersion(definition) ||
    (allowFinancialScoreFill &&
      FILLABLE_FINANCIAL_FACTORS.has(definition.name)) ||
    (hasFinancialVersion && factorFitsCoverage(definition, coverage))
  );
}

function factorFitsCoverage(
  definition: FactorDefinition,
  coverage: { covered: number; total: number } | null,
): boolean {
  return (
    FILLABLE_FINANCIAL_FACTORS.has(definition.name) ||
    !definition.requires_financials ||
    Boolean(coverage && coverage.covered >= 2)
  );
}

/** Drop enabled factors that the chosen dataset cannot serve. */
export function pruneFactors(
  form: FormState,
  options: ResearchOptions,
): FormState {
  // A missing version blocks submission, but the existing draft must remain editable.
  if (!options.financial_data?.version) return form;
  const coverage = financialCoverage(form, options);
  const unavailable = new Set(
    options.factor_definitions
      .filter((definition) => !factorFitsCoverage(definition, coverage))
      .map((definition) => definition.name),
  );
  if (!unavailable.size) return form;
  return {
    ...form,
    factors: form.factors.map((row) =>
      unavailable.has(row.name) ? { ...row, enabled: false, weight: 0 } : row,
    ),
  };
}

function backtestFields(backtest: Partial<ResearchBacktest>) {
  return {
    initialCash: backtest.initial_cash ?? 100000,
    riskFreeRate: pct(backtest.risk_free_rate, 0.03),
    topk: backtest.topk ?? 3,
    nDrop: backtest.n_drop ?? 1,
    riskDegree: pct(backtest.risk_degree, 0.9),
    rebalanceFrequency: backtest.rebalance_frequency ?? "daily",
    costMode: backtest.cost_mode ?? "legacy",
    openCost: pct(backtest.open_cost, 0.001),
    closeCost: pct(backtest.close_cost, 0.001),
    commissionRate: pct(backtest.commission_rate, 0.0003),
    taxMode: backtest.tax_mode ?? "historical",
    stampTaxRate: pct(backtest.stamp_tax_rate, 0.0005),
    transferFeeRate: pct(backtest.transfer_fee_rate, 0.00001),
    impactCost: pct(backtest.impact_cost, 0.0005),
    minCost: backtest.min_cost ?? 5,
    benchmark: backtest.benchmark ?? "",
  } as const;
}

export function defaultForm(options: ResearchOptions): FormState {
  const defaults = options.defaults;
  const snapshot =
    defaults.data.mode === "snapshot" && defaults.data.snapshot_id
      ? snapshotOf(options, defaults.data.snapshot_id)
      : options.snapshots[0];
  const historical = historicalOption(options);
  const market = marketOption(options);
  const defaultFactors = options.financial_data?.version
    ? defaults.factors
    : defaults.factors.filter((factor) => {
        const definition = options.factor_definitions.find(
          (item) => item.name === factor.name,
        );
        return !definition || !requiresFinancialVersion(definition);
      });
  const form: FormState = {
    dynamic: false,
    allocation: options.allocation,
    name: defaults.name ?? "我的研究",
    sourceMode: snapshot
      ? "snapshot"
      : historical
        ? "index_warehouse"
        : market
          ? "market_warehouse"
          : "snapshot",
    snapshotId: snapshot?.id ?? "",
    codes: snapshot?.codes.map((item) => item.code) ?? [],
    warehouseId: historical?.id ?? "",
    marketWarehouseId: market?.id ?? "",
    universeFilters: defaults.data.filters
      ? { ...defaultUniverseFilters(), ...defaults.data.filters }
      : defaultUniverseFilters(),
    filtersEnabled:
      Boolean(defaults.data.filters) ||
      (!snapshot && !historical && Boolean(market)),
    factors: factorRows(defaultFactors, options.factor_definitions),
    neutralization: defaults.neutralization?.mode ?? "off",
    industryVersion:
      defaults.neutralization?.industry_version ??
      options.industry_data?.id ??
      "",
    industryLevel:
      defaults.neutralization?.industry_level ?? defaultIndustryLevel(options),
    start: dateOnly(defaults.backtest.start),
    end: dateOnly(defaults.backtest.end),
    ...backtestFields(defaults.backtest),
    horizons: defaults.evaluation.horizons,
    grouping: "auto",
    autoMaxGroups: defaults.evaluation.auto_max_groups ?? 10,
    percentileText: "1, 5, 10, 20, 50",
    groups: defaults.evaluation.groups,
    minCrossSection: defaults.evaluation.min_cross_section,
  };
  return defaultFactors.length === defaults.factors.length
    ? form
    : equalWeights(form);
}

/** Restore a submitted request into the form, reporting anything that no longer applies. */
export function formFromRequest(
  request: ResearchRequest,
  options: ResearchOptions,
): { form: FormState; warnings: string[] } {
  const base = defaultForm(options);
  const warnings: string[] = [];
  if (
    request.factors.some(
      (f) =>
        !f.saved_formula &&
        !options.factor_definitions.some((def) => def.name === f.name),
    )
  )
    warnings.push("原研究存在当前无法使用的因子，请核对因子和权重。");
  const originalFinancial =
    request.financials?.version ?? request.financial_version;
  if (
    originalFinancial &&
    originalFinancial !== options.financial_data?.version
  )
    warnings.push("原财务版本与当前版本不一致，请核对财务数据后再提交。");
  if (
    request.neutralization?.industry_version &&
    request.neutralization.industry_version !== options.industry_data?.id
  )
    warnings.push("原行业版本与当前版本不一致，请重新核对行业设置。");
  if (
    request.factors.some(
      (factor) =>
        factor.name === "value" && factor.missing_policy === undefined,
    )
  )
    warnings.push("盈利收益率将按TTM归母净利润除以市值重新计算，原结果保留。");
  if (
    request.factors.some(
      (factor) =>
        factor.name === "gross_margin_ttm" &&
        factor.missing_policy === undefined,
    )
  )
    warnings.push(
      "毛利率将按营业收入与营业成本重新计算，金融报表不适用记50分，原结果保留。",
    );
  let form: FormState = {
    ...base,
    filtersEnabled: Boolean(request.data.filters),
    universeFilters: { ...defaultUniverseFilters(), ...request.data.filters },
    name: request.name,
    dynamic: Boolean(request.allocation),
    allocation: request.allocation ?? base.allocation,
    factors: factorRows(request.factors, options.factor_definitions),
    neutralization: request.neutralization?.mode ?? "off",
    industryVersion:
      request.neutralization?.industry_version ?? base.industryVersion,
    industryLevel: request.neutralization?.industry_level ?? base.industryLevel,
    start: dateOnly(request.backtest.start),
    end: dateOnly(request.backtest.end),
    ...backtestFields(request.backtest),
    horizons: request.evaluation.horizons,
    grouping:
      request.evaluation.auto_max_groups != null
        ? "auto"
        : request.evaluation.percentiles?.length
          ? "percentile"
          : "manual",
    autoMaxGroups: request.evaluation.auto_max_groups ?? 10,
    percentileText:
      request.evaluation.percentiles?.join(", ") ?? "1, 5, 10, 20, 50",
    groups: request.evaluation.groups,
    minCrossSection: request.evaluation.min_cross_section,
  };
  if (request.data.mode === "market_warehouse") {
    const option = marketOption(options, request.data.warehouse_id);
    if (!option) warnings.push("原股票池行情版本已不可用，请重新选择数据集。");
    form = {
      ...form,
      sourceMode: request.data.codes ? "snapshot" : "market_warehouse",
      ...(request.data.codes
        ? { snapshotId: request.data.warehouse_id, codes: request.data.codes }
        : {}),
      marketWarehouseId: option?.id ?? request.data.warehouse_id,
      universeFilters: { ...defaultUniverseFilters(), ...request.data.filters },
    };
  } else if (request.data.mode === "index_warehouse") {
    const warehouseId = request.data.warehouse_id;
    const option = options.historical_indices?.find(
      (item) => item.id === warehouseId,
    );
    if (!option) warnings.push("原历史成分仓库已不可用，请重新选择数据集。");
    form = {
      ...form,
      sourceMode: "index_warehouse",
      warehouseId: option?.id ?? "",
    };
  } else {
    const snapshot = request.data.snapshot_id
      ? snapshotOf(options, request.data.snapshot_id)
      : undefined;
    if (!snapshot) {
      warnings.push("原数据快照已不可用，请重新选择数据集。");
      form = { ...form, sourceMode: "snapshot", snapshotId: "", codes: [] };
    } else {
      const available = new Set(snapshot.codes.map((item) => item.code));
      const codes = request.data.codes.filter((code) => available.has(code));
      if (codes.length !== request.data.codes.length)
        warnings.push("部分股票已不在该快照中，已从股票池移除。");
      form = {
        ...form,
        sourceMode: "snapshot",
        snapshotId: snapshot.id,
        codes,
      };
    }
  }
  return { form, warnings };
}

export function poolSize(form: FormState, options: ResearchOptions): number {
  if (form.sourceMode === "market_warehouse")
    return marketOption(options, form.marketWarehouseId)?.codes_count ?? 0;
  if (form.sourceMode === "index_warehouse")
    return historicalOption(options, form.warehouseId)?.codes_count ?? 300;
  return form.codes.length;
}

export function tradingDates(
  form: FormState,
  options: ResearchOptions,
): string[] {
  if (form.sourceMode === "market_warehouse")
    return marketOption(options, form.marketWarehouseId)?.trading_dates ?? [];
  if (form.sourceMode === "index_warehouse")
    return historicalOption(options, form.warehouseId)?.trading_dates ?? [];
  return (
    snapshotOf(options, form.snapshotId)?.trading_dates ??
    (form.snapshotId
      ? marketOption(options, form.snapshotId)?.trading_dates
      : undefined) ??
    []
  );
}

export function dataRange(
  form: FormState,
  options: ResearchOptions,
): { start: string; end: string; dataStart: string } | null {
  if (form.sourceMode === "market_warehouse") {
    const option = marketOption(options, form.marketWarehouseId);
    return option
      ? { start: option.start, end: option.end, dataStart: option.data_start }
      : null;
  }
  if (form.sourceMode === "index_warehouse") {
    const option = historicalOption(options, form.warehouseId);
    return option
      ? { start: option.start, end: option.end, dataStart: option.data_start }
      : null;
  }
  const snapshot = snapshotOf(options, form.snapshotId);
  if (!snapshot && form.snapshotId) {
    const market = marketOption(options, form.snapshotId);
    return market
      ? { start: market.start, end: market.end, dataStart: market.data_start }
      : null;
  }
  return snapshot
    ? {
        start: dateOnly(snapshot.start),
        end: dateOnly(snapshot.end),
        dataStart: dateOnly(snapshot.start),
      }
    : null;
}

/** Trading days of history each enabled factor needs before the first signal. */
export function requiredHistory(
  form: FormState,
  definitions: FactorDefinition[],
): number | null {
  const spans: number[] = [];
  if (form.filtersEnabled && form.universeFilters.min_avg_amount !== null)
    spans.push(form.universeFilters.amount_window - 1);
  for (const row of form.factors.filter((item) => item.enabled)) {
    if (row.savedFormula) {
      spans.push(row.savedFormula.lookback);
      continue;
    }
    const definition = definitions.find((item) => item.name === row.name);
    if (!definition || definition.default_window == null) {
      spans.push(0);
      continue;
    }
    if (!Number.isInteger(row.window) || (row.window as number) < 2)
      return null;
    const baseline =
      definition.default_baseline_window != null
        ? (row.baselineWindow ?? definition.default_baseline_window)
        : 1;
    spans.push((row.window as number) + baseline - 1);
  }
  return spans.length ? Math.max(...spans) + 1 : null;
}

/** Earliest backtest start date that leaves enough history for the enabled factors. */
export function earliestStart(
  form: FormState,
  options: ResearchOptions,
): string | null {
  const required = requiredHistory(form, options.factor_definitions);
  const range = dataRange(form, options);
  if (required === null || !range) return null;
  const dates = tradingDates(form, options).filter(
    (day) => day >= range.dataStart,
  );
  const candidate = dates[required];
  if (!candidate) return null;
  return candidate < range.start
    ? (dates.find((day) => day >= range.start) ?? null)
    : candidate;
}

export function weightTotal(form: FormState): number {
  return round(
    form.factors
      .filter((row) => row.enabled)
      .reduce((sum, row) => sum + (row.weight || 0), 0),
  );
}

export function equalWeights(form: FormState): FormState {
  const enabled = form.factors.filter((row) => row.enabled);
  if (!enabled.length) return form;
  const base = Math.floor(10000 / enabled.length);
  let remainder = 10000 - base * enabled.length;
  return {
    ...form,
    factors: form.factors.map((row) => {
      if (!row.enabled) return row;
      const basis = base + (remainder-- > 0 ? 1 : 0);
      return { ...row, weight: basis / 100 };
    }),
  };
}

export function addFactorInstance(form: FormState, key: string): FormState {
  const source = form.factors.find((row) => row.key === key);
  if (!source) return form;
  let n = 2;
  while (form.factors.some((row) => row.key === `${source.name}_${n}`)) n += 1;
  const index = form.factors.findIndex((row) => row.key === key);
  const copy: FactorRow = {
    ...source,
    key: `${source.name}_${n}`,
    enabled: true,
    weight: 0,
  };
  return {
    ...form,
    factors: [
      ...form.factors.slice(0, index + 1),
      copy,
      ...form.factors.slice(index + 1),
    ],
  };
}

export function removeFactorInstance(form: FormState, key: string): FormState {
  return {
    ...form,
    factors: form.factors.filter(
      (row) => row.key !== key || row.key === row.name,
    ),
  };
}

export function buildFactors(
  form: FormState,
  definitions: FactorDefinition[],
  errors: string[],
): ResearchFactor[] {
  const enabled = form.factors.filter((row) => row.enabled);
  if (!enabled.length) errors.push("请至少启用一个因子。");
  if (enabled.length > 20) errors.push("最多启用 20 个因子实例。");
  const result: ResearchFactor[] = [];
  for (const row of enabled) {
    const definition = definitions.find((item) => item.name === row.name);
    const label = row.savedFormula?.name ?? definition?.label ?? row.name;
    if (!(row.weight > 0 && row.weight <= 100))
      errors.push(`${label}的权重需在 0–100% 之间且大于 0。`);
    if (row.savedFormula) {
      result.push({
        name: row.name,
        id: row.key,
        weight: round(row.weight / 100),
        saved_formula: row.savedFormula,
      });
      continue;
    }
    if (!definition) {
      errors.push(`不支持的因子：${row.name}`);
      continue;
    }
    const factor: ResearchFactor = {
      name: row.name,
      weight: round(row.weight / 100),
      window: null,
    };
    if (definition.default_window != null) {
      if (
        !Number.isInteger(row.window) ||
        (row.window as number) < 2 ||
        (row.window as number) > 252
      )
        errors.push(`${label}的窗口需为 2–252 的整数。`);
      else factor.window = row.window;
    }
    if (definition.default_skip != null || row.name === "momentum") {
      const skip = row.skip ?? 0;
      if (
        !Number.isInteger(skip) ||
        skip < 0 ||
        (factor.window != null && skip >= factor.window)
      )
        errors.push(`${label}的剔除天数需为非负整数且小于窗口。`);
      else if (row.name !== "momentum" || skip !== 0) factor.skip = skip;
    }
    if (definition.default_baseline_window != null) {
      const baseline = row.baselineWindow ?? definition.default_baseline_window;
      if (!Number.isInteger(baseline) || baseline < 2 || baseline > 252)
        errors.push(`${label}的基准窗口需为 2–252 的整数。`);
      else factor.baseline_window = baseline;
    }
    if (row.key !== row.name) factor.id = row.key;
    if (["value", "gross_margin_ttm"].includes(row.name)) {
      factor.missing_policy = row.missingPolicy ?? "zero";
      if (!["zero", "neutral", "exclude"].includes(factor.missing_policy))
        errors.push(`${label}的缺失处理方式无效。`);
    }
    result.push(factor);
  }
  const total = weightTotal(form);
  if (enabled.length && Math.abs(total - 100) > 1e-6)
    errors.push(`已启用因子的权重合计需为 100%，当前为 ${total}%。`);
  return result;
}

export function buildBacktest(
  form: FormState,
  errors: string[],
): Omit<ResearchBacktest, "start" | "end"> {
  const rate = (value: number, label: string, active: boolean) => {
    if (active && !(value >= 0 && value < 100))
      errors.push(`${label}需在 0%–100% 之间。`);
    return round(value / 100);
  };
  if (!(form.initialCash > 0) || form.initialCash > 1e12)
    errors.push("初始资金需为正数且不超过一万亿元。");
  if (!Number.isInteger(form.topk) || form.topk < 1)
    errors.push("目标持股数量需为正整数。");
  if (!Number.isInteger(form.nDrop) || form.nDrop < 0 || form.nDrop > form.topk)
    errors.push("每次最多替换数量需为非负整数，且不超过目标持股数量。");
  if (!(form.riskDegree > 0 && form.riskDegree <= 100))
    errors.push("股票仓位需在 0–100% 之间。");
  if (!(form.minCost >= 0)) errors.push("最低费用需为非负数。");
  const legacy = form.costMode === "legacy";
  const fixedTax = form.costMode === "itemized" && form.taxMode === "fixed";
  return {
    initial_cash: form.initialCash,
    ...(form.riskFreeRate != null && form.riskFreeRate !== 3
      ? { risk_free_rate: rate(form.riskFreeRate, "年化无风险利率", true) }
      : {}),
    topk: form.topk,
    n_drop: form.nDrop,
    risk_degree: round(form.riskDegree / 100),
    open_cost: rate(form.openCost, "买入综合费率", legacy),
    close_cost: rate(form.closeCost, "卖出综合费率", legacy),
    min_cost: form.minCost,
    rebalance_frequency: form.rebalanceFrequency,
    cost_mode: form.costMode,
    commission_rate: rate(form.commissionRate, "券商佣金", !legacy),
    tax_mode: form.taxMode,
    stamp_tax_rate: rate(form.stampTaxRate, "卖出印花税", fixedTax),
    transfer_fee_rate: rate(form.transferFeeRate, "过户费", fixedTax),
    impact_cost: rate(form.impactCost, "冲击成本", true),
    ...(form.benchmark ? { benchmark: form.benchmark } : {}),
  };
}

export function parseHoldings(text: string) {
  return [
    ...new Set(
      text
        .trim()
        .split(/[,，\s]+/)
        .map(Number),
    ),
  ].sort((a, b) => a - b);
}

export function suggestedHoldings(
  minimum: number,
  maximum: number,
  current: number,
) {
  const options = maximum <= 20 ? [1, 2, 3, 5, 10] : [5, 10, 20, 50, 100];
  const sizes = options.filter((k) => k >= minimum && k <= maximum);
  return [
    ...new Set([
      current,
      ...sizes,
      ...(sizes.length < 2 ? [minimum, maximum] : []),
    ]),
  ].sort((a, b) => a - b);
}

// The server resolves the final size from signal coverage, never from future labels.
export function suggestedGroups(size: number, maximum: number) {
  return Math.min(
    maximum,
    size < 100 ? 3 : size < 300 ? 5 : Math.max(10, Math.floor(size / 50)),
  );
}

export function percentileCuts(text: string) {
  return text
    .trim()
    .split(/[,，\s]+/)
    .map(Number);
}

export function buildEvaluation(
  form: FormState,
  errors: string[],
  size?: number,
): ResearchRequest["evaluation"] {
  if (!form.horizons.length) errors.push("请至少填写一个评估持有期。");
  if (form.horizons.some((h) => !Number.isInteger(h) || h < 1 || h > 252))
    errors.push("评估持有期需为 1–252 的整数。");
  const auto = form.grouping === "auto";
  const cuts =
    form.grouping === "percentile"
      ? percentileCuts(form.percentileText)
      : undefined;
  if (
    cuts &&
    cuts.some(
      (cut, i) =>
        !Number.isFinite(cut) || cut <= (cuts[i - 1] ?? 0) || cut >= 100,
    )
  )
    errors.push("分位边界须在 0 与 100 之间，按从小到大填写且不能重复。");
  if (
    auto &&
    (!Number.isSafeInteger(form.autoMaxGroups) || form.autoMaxGroups < 2)
  )
    errors.push("自动分组上限需为至少 2 的整数。");
  const groups = auto ? 3 : cuts ? cuts.length + 1 : form.groups;
  if (!Number.isSafeInteger(groups) || groups < 2)
    errors.push("分组数需为至少 2 的整数。");
  if (!auto && size && groups > size)
    errors.push(`设置了 ${groups} 组，当前股票池仅有 ${size} 只股票。`);
  if (
    !Number.isSafeInteger(form.minCrossSection) ||
    form.minCrossSection < 3 ||
    form.minCrossSection > 100000
  )
    errors.push("最少股票数需为 3 到 100000 之间的整数。");
  return {
    horizons: [...new Set(form.horizons)].sort((a, b) => a - b),
    groups,
    min_cross_section: form.minCrossSection,
    ...(auto ? { auto_max_groups: form.autoMaxGroups } : {}),
    ...(cuts ? { percentiles: cuts } : {}),
  };
}

function filterData(
  form: FormState,
  options: ResearchOptions,
  errors: string[],
) {
  if (!form.filtersEnabled) return {};
  const filters = form.universeFilters;
  const coverage = selectedCoverage(form, options);
  if (filters.exclude_st && (coverage?.st?.covered ?? 0) < 2)
    errors.push("历史名称记录不足两只，请更新该范围的历史状态，或关闭ST筛选。");
  if (filters.min_listing_days > 0 && (coverage?.listing?.covered ?? 0) < 2)
    errors.push("历史上市日期不足两只，请更新该数据范围，或将上市天数设为0。");
  if (!filters.boards.length) errors.push("请至少选择一个板块。");
  if (
    !Number.isInteger(filters.min_listing_days) ||
    filters.min_listing_days < 0 ||
    filters.min_listing_days > 36500
  )
    errors.push("上市天数须为0至36500的整数。");
  if (
    !Number.isInteger(filters.amount_window) ||
    filters.amount_window < 2 ||
    filters.amount_window > 252
  )
    errors.push("成交额窗口须为2至252个交易日。");
  for (const value of [
    filters.min_market_cap,
    filters.max_market_cap,
    filters.min_avg_amount,
  ])
    if (value !== null && (!Number.isFinite(value) || value < 0))
      errors.push("市值与成交额条件须为非负金额。");
  if (
    filters.min_market_cap !== null &&
    filters.max_market_cap !== null &&
    filters.min_market_cap > filters.max_market_cap
  )
    errors.push("市值下限不能大于上限。");
  if (filters.industries.length && !options.industry_data)
    errors.push("行业筛选需要先下载历史行业数据。");
  return { filters: { ...filters } };
}

export function buildData(
  form: FormState,
  options: ResearchOptions,
  errors: string[],
): ResearchRequest["data"] | null {
  const filters = filterData(form, options, errors);
  if (form.sourceMode === "market_warehouse") {
    const option = marketOption(options, form.marketWarehouseId);
    if (!option) {
      errors.push("请选择可用的股票池行情版本。");
      return null;
    }
    if (form.topk > Math.min(300, option.codes_count))
      errors.push("目标持股不能超过数据覆盖股票数或300只。");
    return { mode: "market_warehouse", warehouse_id: option.id, ...filters };
  }
  if (form.sourceMode === "index_warehouse") {
    const option = historicalOption(options, form.warehouseId);
    if (!option || option.id !== form.warehouseId) {
      errors.push("请选择可用的沪深300历史成分仓库。");
      return null;
    }
    if (form.topk > 300) errors.push("历史动态池目标持股数不能超过 300 只。");
    return { mode: "index_warehouse", warehouse_id: option.id, ...filters };
  }
  const snapshot = snapshotOf(options, form.snapshotId);
  const market = form.snapshotId
    ? marketOption(options, form.snapshotId)
    : undefined;
  if (!snapshot && !market) {
    errors.push("请选择数据集。没有可用数据集时，请先到“数据管理”下载行情。");
    return null;
  }
  const available = new Set(
    customStocks(form, options).map((item) => item.code),
  );
  const codes = [...new Set(form.codes)];
  if (codes.some((code) => !available.has(code)))
    errors.push("部分自选股票不在所选数据集的覆盖范围内。");
  if (codes.length < 2) errors.push("股票池至少需要 2 只股票。");
  const unsupported = codes.filter(
    (code) =>
      !(
        market
          ? /^(60\d{4}\.SH|688\d{3}\.SH|(00|30)\d{4}\.SZ)$/
          : SUPPORTED_CODE
      ).test(code),
  );
  if (unsupported.length)
    errors.push(
      `当前数据集不支持这些股票的成交规则：${unsupported.slice(0, 5).join("、")}。`,
    );
  if (form.topk > codes.length && codes.length)
    errors.push(`目标持股数量不能超过股票池数量（${codes.length}）。`);
  return market
    ? { mode: "market_warehouse", warehouse_id: market.id, codes, ...filters }
    : { mode: "snapshot", snapshot_id: snapshot!.id, codes, ...filters };
}

export function checkDates(
  form: FormState,
  options: ResearchOptions,
  start: string,
  end: string,
  errors: string[],
  maxHorizon: number,
) {
  if (!isDate(start) || !isDate(end)) {
    errors.push("请填写回测开始与结束日期。");
    return;
  }
  if (start >= end) errors.push("回测开始日期需早于结束日期。");
  const range = dataRange(form, options);
  if (range && (start < range.start || end > range.end))
    errors.push(
      `回测区间需位于数据集范围 ${range.start} 至 ${range.end} 之内。`,
    );
  const dates = tradingDates(form, options);
  if (dates.length) {
    const left = dates.indexOf(start);
    const right = dates.indexOf(end);
    if (left < 0 || right < 0) errors.push("回测起止日期必须是交易日。");
    else if (right - left + 1 <= maxHorizon)
      errors.push("回测交易日数需超过最长评估持有期。");
  }
  const earliest = earliestStart(form, options);
  if (form.sourceMode === "market_warehouse" && dates.length && !earliest)
    errors.push(
      "当前行情历史不足以满足窗口，请缩短因子或成交额窗口，或补充预热数据。",
    );
  if (earliest && start < earliest)
    errors.push(
      `历史预热不足：按当前因子窗口，最早可从 ${earliest} 开始回测。`,
    );
}

export function buildRequest(
  form: FormState,
  options: ResearchOptions,
  currentFormulas?: SavedResearchFormula[],
  { allowFinancialScoreFill = false } = {},
): BuildResult {
  const errors: string[] = [];
  const name = form.name.trim();
  if (!name || name.length > 80) errors.push("请填写 1–80 个字符的研究名称。");
  const data = buildData(form, options, errors);
  const factors = buildFactors(form, options.factor_definitions, errors);
  const saved = factors.flatMap((factor) =>
    factor.saved_formula ? [factor.saved_formula] : [],
  );
  const capabilities = poolCapabilities(form, options);
  const coverage = financialCoverage(form, options);
  if (saved.length) {
    if (capabilities.saved_formulas) errors.push(capabilities.saved_formulas);
    else if (!currentFormulas) errors.push("请先加载已保存公式列表。");
    else if (
      saved.some(
        (entry) =>
          !currentFormulas.some(
            ({ id, revision, formula_id }) =>
              id === entry.id &&
              revision === entry.revision &&
              formula_id === entry.formula_id,
          ),
      )
    )
      errors.push("请选择当前有效的已保存公式版本后再提交。");
    if (new Set(saved.map((item) => item.formula_id)).size !== saved.length)
      errors.push("同一表达式不能重复加入同一方案。");
    const snapshot =
      data?.mode === "snapshot" && data.snapshot_id
        ? snapshotOf(options, data.snapshot_id)
        : undefined;
    for (const item of saved) {
      const current = currentFormulas?.find(
        (f) => f.id === item.id && f.revision === item.revision,
      );
      if (!current) continue;
      if (
        current.financial_fields?.length &&
        (!options.financial_data?.version || (coverage?.covered ?? 0) < 2)
      )
        errors.push(
          item.name +
            " · " +
            (options.capabilities?.financial_fields ??
              "财务数据须覆盖至少两只所选股票"),
        );
      const missing = current.fields?.filter(
        (name) =>
          !current.financial_fields?.includes(name) &&
          snapshot?.market_fields &&
          !snapshot.market_fields.includes(name),
      );
      if (missing?.length)
        errors.push(item.name + " 缺少行情字段 " + missing.join("、"));
    }
  }
  const hasFinancialVersion = Boolean(options.financial_data?.version);
  if (
    hasFinancialVersion &&
    factors.some(
      (factor) =>
        factor.name === "value" && factor.missing_policy === "exclude",
    ) &&
    (!coverage || coverage.covered < 2)
  )
    errors.push(
      "盈利收益率选择缺失时剔除，需要财务数据至少覆盖两只股票；请下载财务数据或切换缺失处理方式。",
    );
  const blocked = form.factors
    .filter((row) => row.enabled)
    .flatMap((row) => {
      const definition = options.factor_definitions.find(
        (item) => item.name === row.name,
      );
      const allowFill =
        allowFinancialScoreFill && row.missingPolicy !== "exclude";
      return definition &&
        !factorAvailable(definition, coverage, hasFinancialVersion, allowFill)
        ? [definition]
        : [];
    });
  if (blocked.length) {
    const names = blocked.map((definition) => definition.label).join("、");
    errors.push(
      hasFinancialVersion
        ? `当前数据集没有财务数据，不能使用基本面因子：${names}。请先在“数据管理 → 财务数据”下载。`
        : `${names}暂不能使用。${FINANCIAL_VERSION_REQUIRED}`,
    );
  }
  const rules = options.capabilities;
  if (rules && !rules.cost_modes.includes(form.costMode))
    errors.push("当前行情不支持所选费用模式。");
  if (
    rules &&
    form.costMode === "itemized" &&
    form.taxMode === "historical" &&
    form.start &&
    form.start < rules.historical_tax_start
  )
    errors.push(
      "历史税费仅支持 " +
        rules.historical_tax_start +
        " 起的区间，请使用自定义税费。",
    );
  const backtest = buildBacktest(form, errors);
  const evaluation = buildEvaluation(form, errors, poolSize(form, options));
  checkDates(
    form,
    options,
    form.start,
    form.end,
    errors,
    Math.max(0, ...evaluation.horizons),
  );
  if (
    form.neutralization === "industry" &&
    (!options.industry_data || rules?.industry)
  )
    errors.push(
      rules?.industry ?? "历史行业数据尚未准备，暂不能开启行业中性化。",
    );
  if (form.neutralization === "industry") {
    const levels = options.industry_data?.levels;
    const label =
      form.industryLevel === "L1"
        ? "一级"
        : form.industryLevel === "L2"
          ? "二级"
          : "三级";
    if (!levels || !levels[form.industryLevel])
      errors.push(`历史行业数据不包含${label}行业，请重新下载或切换级别。`);
  }
  let allocation: Allocation | undefined;
  if (form.dynamic) {
    const config = form.allocation;
    if (!config) errors.push("动态权重配置不可用，请刷新页面。");
    else {
      const { rules, holding_sessions, holdout_start } = config;
      const dates = tradingDates(form, options);
      const fixedPool = !capabilities.early_allocation;
      if (options.capabilities?.allocation)
        errors.push(options.capabilities.allocation);
      if (capabilities.early_allocation && config.weight_start)
        errors.push(capabilities.early_allocation);
      const weight_start = fixedPool ? config.weight_start : undefined;
      if (
        weight_start &&
        (weight_start > form.start || dates.indexOf(weight_start) < 2)
      )
        errors.push(
          "调权历史起点须为不晚于回测开始且有两个前置交易日的交易日。",
        );
      if (factors.length < (options.capabilities?.minimum_dynamic_factors ?? 2))
        errors.push("动态权重至少需要两个因子。");
      if (
        rules.minimum_common_days + holding_sessions + 1 >
        rules.window_sessions
      )
        errors.push("训练窗口过短，需覆盖有效天数、持有期和成交间隔。");
      if (
        holdout_start &&
        ((!fixedPool && holdout_start < form.start) ||
          holdout_start > form.end ||
          dates.indexOf(holdout_start) < 1)
      )
        errors.push(
          fixedPool
            ? "留出起点须为不晚于回测结束且有前置历史的交易日。"
            : "留出起点须为回测区间内的交易日。",
        );
      const limits: Allocation["limits"] = {};
      for (const factor of factors) {
        const key = factor.id ?? factor.name;
        const item = config.limits[key] ?? {};
        const minimum = item.minimum ?? 0;
        const maximum = item.maximum ?? 1;
        if (
          !(
            minimum >= 0 &&
            minimum <= factor.weight &&
            factor.weight <= maximum &&
            maximum <= 1
          )
        ) {
          const name =
            factor.saved_formula?.name ??
            options.factor_definitions.find((row) => row.name === factor.name)
              ?.label ??
            key;
          errors.push(name + "的初始权重须位于上下限内。");
        }
        limits[key] = { ...item, minimum, maximum };
      }
      allocation = { ...config, limits };
      if (!fixedPool) delete allocation.weight_start;
    }
  }
  if (errors.length || !data) return { request: null, errors };
  return {
    request: {
      ...(allocation ? { allocation } : {}),
      ...(allocation ||
      saved.some((item) =>
        currentFormulas?.some(
          (entry) => entry.id === item.id && entry.financial_fields?.length,
        ),
      ) ||
      factors.some((f) =>
        options.factor_definitions.some(
          (d) => d.name === f.name && requiresFinancialVersion(d),
        ),
      )
        ? { financial_version: options.financial_data?.version ?? null }
        : {}),
      name,
      data,
      factors,
      backtest: { ...backtest, start: form.start, end: form.end },
      evaluation,
      ...(form.neutralization === "industry"
        ? {
            neutralization: {
              mode: "industry",
              industry_version:
                form.industryVersion || options.industry_data?.id,
              ...(form.industryLevel !== "L1"
                ? { industry_level: form.industryLevel }
                : {}),
            },
          }
        : {}),
    },
    errors: [],
  };
}

export function readDraft(): Partial<FormState> | null {
  try {
    const raw = window.localStorage.getItem(DRAFT_KEY);
    const parsed = raw ? (JSON.parse(raw) as unknown) : null;
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Partial<FormState>)
      : null;
  } catch {
    return null;
  }
}

export function saveDraft(form: FormState) {
  try {
    window.localStorage.setItem(DRAFT_KEY, JSON.stringify(form));
  } catch {
    /* drafts are a convenience only */
  }
}

export function clearDraft() {
  try {
    window.localStorage.removeItem(DRAFT_KEY);
  } catch {
    /* ignore */
  }
}

/** Apply a saved draft over fresh defaults, dropping anything no longer valid. */
export function mergeDraft(
  base: FormState,
  draft: Partial<FormState>,
  options: ResearchOptions,
): FormState {
  const merged: FormState = { ...base };
  for (const key of Object.keys(base) as Array<keyof FormState>) {
    const value = draft[key];
    if (value !== undefined && typeof value === typeof base[key])
      (merged as unknown as Record<string, unknown>)[key] = value;
  }
  if (draft.grouping == null && draft.groups != null)
    merged.grouping = "manual";
  if (!["auto", "manual", "percentile"].includes(merged.grouping))
    merged.grouping = base.grouping;
  if (!merged.allocation?.rules || !merged.allocation?.limits)
    merged.allocation = base.allocation;
  if (Array.isArray(draft.factors)) {
    const known = new Set(options.factor_definitions.map((d) => d.name));
    merged.factors = draft.factors.filter(
      (row): row is FactorRow =>
        typeof row?.key === "string" &&
        (known.has(row.name) ||
          (typeof row.savedFormula?.id === "string" &&
            typeof row.savedFormula.name === "string" &&
            Number.isInteger(row.savedFormula.revision) &&
            Number.isInteger(row.savedFormula.lookback))),
    );
    for (const row of base.factors)
      if (!merged.factors.some((item) => item.name === row.name))
        merged.factors.push(row);
  }
  if (Array.isArray(draft.horizons))
    merged.horizons = draft.horizons.filter(Number.isInteger);
  merged.universeFilters = {
    ...base.universeFilters,
    ...(draft.universeFilters ?? {}),
  };
  if (
    draft.filtersEnabled === undefined &&
    draft.sourceMode === "market_warehouse"
  )
    merged.filtersEnabled = true;
  if (!marketOption(options, merged.marketWarehouseId))
    merged.marketWarehouseId = base.marketWarehouseId;
  if (merged.sourceMode === "market_warehouse" && !merged.marketWarehouseId)
    merged.sourceMode = base.sourceMode;
  const availableStocks = customStocks(merged, options);
  if (!availableStocks.length) {
    merged.snapshotId = base.snapshotId;
    merged.codes = base.codes;
  } else {
    const available = new Set(availableStocks.map((item) => item.code));
    merged.codes = (
      Array.isArray(draft.codes) ? draft.codes : base.codes
    ).filter((code) => available.has(code));
  }
  if (!industryLevels(options).includes(merged.industryLevel))
    merged.industryLevel = base.industryLevel;
  if (!historicalOption(options, merged.warehouseId))
    merged.warehouseId = base.warehouseId;
  if (merged.sourceMode === "index_warehouse" && !merged.warehouseId)
    merged.sourceMode = "snapshot";
  return merged;
}
