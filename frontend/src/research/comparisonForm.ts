import dayjs from "dayjs";
import type { ResearchOptions } from "../api/research";
import type { ExperimentCandidateDraft } from "./experiments";
import {
  customStocks,
  dataRange,
  earliestStart,
  marketOption,
  requiredHistory,
  snapshotOf,
  tradingDates,
  type FormState,
} from "./form";

export function publishedComparisonLongRange(options: ResearchOptions) {
  const longRange = options.comparison_limits?.long_range;
  return longRange?.comparison_kind === "return_comparison" &&
    longRange.data_mode === "market_warehouse"
    ? longRange
    : undefined;
}

export function comparisonAdvice(
  form: FormState,
  options: ResearchOptions,
  candidates: ExperimentCandidateDraft[],
  mode: "split" | "common" | "independent",
) {
  const limits = options.comparison_limits;
  const market =
    form.sourceMode === "market_warehouse"
      ? marketOption(options, form.marketWarehouseId)
      : form.sourceMode === "snapshot" && form.snapshotId
        ? marketOption(options, form.snapshotId)
        : undefined;
  const snapshot =
    form.sourceMode === "snapshot"
      ? snapshotOf(options, form.snapshotId)
      : undefined;
  const warehouse = Boolean(market || form.sourceMode === "index_warehouse");
  const maxStocks = snapshot
    ? options.limits.max_codes
    : warehouse
      ? limits?.max_stocks
      : undefined;
  const stockCount =
    form.sourceMode === "snapshot"
      ? new Set(form.codes).size
      : market?.codes_count;
  const stockIssues: string[] = [];
  const dateIssues: string[] = [];
  const holdingIssue =
    stockCount !== undefined && stockCount >= 2 && form.topk > stockCount
      ? `目标持股 ${form.topk} 只超过当前股票池的 ${stockCount} 只。请减少目标持股数量或增加选股。`
      : null;
  const planIssues: string[] = [];
  const dates = tradingDates(form, options);
  const range = dataRange(form, options);
  if (!range)
    stockIssues.push(
      "当前行情版本不可用，请选择可用的数据集。没有可用版本时，请到数据管理下载行情。",
    );
  if (form.sourceMode === "snapshot" && range) {
    const availableCodes = new Set(
      customStocks(form, options).map((stock) => stock.code),
    );
    if ((stockCount ?? 0) < 2)
      stockIssues.push(
        `当前已选 ${stockCount ?? 0} 只，至少需要 2 只。请在所选数据集中添加股票。`,
      );
    const missing = form.codes.filter((code) => !availableCodes.has(code));
    if (missing.length)
      stockIssues.push(
        `${missing.slice(0, 5).join("、")} 不在当前版本。请移除这些股票或换回原数据集。`,
      );
  }
  if (
    stockCount !== undefined &&
    maxStocks !== undefined &&
    stockCount > maxStocks
  ) {
    stockIssues.push(
      `当前 ${stockCount} 只，上限 ${maxStocks} 只。${form.sourceMode === "snapshot" ? "请减少已选股票。" : "请改用自选股票缩小股票池。"}`,
    );
  }
  const histories = candidates.map((candidate) =>
    requiredHistory(
      { ...form, factors: candidate.factors },
      options.factor_definitions,
    ),
  );
  const warmup = histories.every((value) => value !== null)
    ? Math.max(1, ...histories.map((value) => value ?? 0))
    : null;
  const left = dates.indexOf(form.start);
  const right = dates.indexOf(form.end);
  const sessions = left >= 0 && right >= left ? right - left + 1 : null;
  const calendarDays =
    form.start && form.end && form.start <= form.end
      ? dayjs(form.end).diff(dayjs(form.start), "day") + 1
      : null;
  const startIndex = range
    ? dates.findIndex((day) => day >= range.dataStart)
    : -1;
  if (range && form.start && form.end) {
    if (form.start > form.end || form.start === form.end)
      dateIssues.push("当前起点须早于结束日期，请调整回测区间。");
    else if (form.start < range.start || form.end > range.end)
      dateIssues.push(
        `当前区间 ${form.start} 至 ${form.end}。请在数据范围 ${range.start} 至 ${range.end} 内选日期。`,
      );
    else if (dates.length && (left < 0 || right < 0))
      dateIssues.push("起止日期须为当前数据集的交易日，请从日历改选。");
  }
  if (
    startIndex >= 0 &&
    left >= startIndex &&
    warmup !== null &&
    left - startIndex < warmup
  )
    dateIssues.push(
      `回测前有 ${left - startIndex} 个交易日，当前配置需要 ${warmup} 个预热交易日。请延后起点或缩短窗口。`,
    );

  const passes =
    mode === "independent"
      ? limits?.independent_passes
      : limits?.paired_or_split_passes;
  const candidateFactors = candidates.map((candidate) =>
    candidate.factors.filter((row) => row.enabled),
  );
  const planWeight =
    passes === undefined
      ? null
      : passes *
        candidateFactors.reduce((sum, factors) => sum + 1 + factors.length, 0);
  const longRange =
    mode === "split" ? undefined : publishedComparisonLongRange(options);
  const longRangeIssues: string[] = [];
  if (longRange) {
    const explicit = form.sourceMode === "snapshot";
    if (!market) {
      longRangeIssues.push("在「股票池与数据」中选择共享行情仓库。");
    } else if (longRange.requires_explicit_codes && !explicit) {
      longRangeIssues.push("在「股票池与数据」中点击「在此仓库自选股票」。");
    }
    if (market && (explicit || !longRange.requires_explicit_codes)) {
      const selected = stockCount ?? 0;
      if (selected < longRange.min_stocks)
        longRangeIssues.push(
          `已选 ${selected} 只股票，至少再选 ${longRange.min_stocks - selected} 只。`,
        );
      if (selected > longRange.max_stocks)
        longRangeIssues.push(
          `已选 ${selected} 只股票，请移除至少 ${selected - longRange.max_stocks} 只。`,
        );
    }
    if (candidateFactors.length !== longRange.candidate_count)
      longRangeIssues.push(
        `当前有 ${candidateFactors.length} 个方案，请保留 ${longRange.candidate_count} 个。`,
      );
    const allowed = longRange.factor_names
      .map(
        (name) =>
          options.factor_definitions.find((item) => item.name === name)
            ?.label ?? name,
      )
      .join("、");
    candidateFactors.forEach((rows, index) => {
      if (
        rows.length !== longRange.factors_per_candidate ||
        rows.some((row) => !longRange.factor_names.includes(row.name))
      ) {
        const name = candidates[index].name || `方案 ${index + 1}`;
        longRangeIssues.push(
          `「${name}」启用了 ${rows.length} 个因子，请从 ${allowed} 中选 ${longRange.factors_per_candidate} 个。`,
        );
      }
    });
  }
  const eligibleForLongRange = longRange && longRangeIssues.length === 0;
  const durationLimits = eligibleForLongRange ? longRange : limits;
  if (warehouse && limits && durationLimits) {
    if (
      calendarDays !== null &&
      calendarDays > durationLimits.max_calendar_days
    )
      dateIssues.push(
        `当前 ${calendarDays} 个自然日，上限 ${durationLimits.max_calendar_days} 个自然日。请缩短回测区间。`,
      );
    const totalSessions = warmup === null ? null : (sessions ?? 1) + warmup;
    if (totalSessions !== null && totalSessions > durationLimits.max_sessions)
      dateIssues.push(
        `当前至少需要 ${totalSessions} 个含预热交易日，上限 ${durationLimits.max_sessions} 个。请缩短区间或预热窗口。`,
      );
    const next =
      mode === "common"
        ? "请减少方案或因子，或取消固定相同股票样本。"
        : "请减少方案或因子。";
    if (planWeight !== null && planWeight > limits.max_plan_weight)
      planIssues.push(
        `当前方案工作量系数为 ${planWeight}，上限 ${limits.max_plan_weight}。${next}`,
      );
    if (
      stockCount !== undefined &&
      totalSessions !== null &&
      sessions !== null &&
      planWeight !== null
    ) {
      const work = stockCount * totalSessions * planWeight;
      if (work > limits.max_weighted_sessions)
        planIssues.push(
          `当前加权股票交易日为 ${work.toLocaleString("zh-CN")}，上限 ${limits.max_weighted_sessions.toLocaleString("zh-CN")}。请减少股票或交易日。${next}`,
        );
    }
  }
  return {
    stockIssues,
    dateIssues,
    planIssues,
    errors: [
      ...stockIssues,
      ...dateIssues,
      ...planIssues,
      ...(holdingIssue ? [holdingIssue] : []),
    ],
    holdingIssue,
    maxStocks,
    dateLimit: warehouse ? durationLimits?.max_calendar_days : undefined,
    mode,
    longRange: longRange
      ? {
          maxCalendarDays: longRange.max_calendar_days,
          maxSessions: longRange.max_sessions,
          issues: longRangeIssues,
        }
      : undefined,
    sessions,
    warmup,
  };
}

export function comparisonSuggestion(
  form: FormState,
  options: ResearchOptions,
  candidates: ExperimentCandidateDraft[],
  mode: "split" | "common" | "independent",
) {
  const dataset =
    form.sourceMode === "market_warehouse"
      ? form.marketWarehouseId
      : form.snapshotId;
  if (form.sourceMode === "index_warehouse" || !dataset) return null;
  const stockForm = {
    ...form,
    sourceMode: "snapshot" as const,
    snapshotId: dataset,
  };
  const available = customStocks(stockForm, options);
  const selected =
    form.sourceMode === "snapshot" && form.codes.length
      ? form.codes
      : available.length <= 8
        ? available.map((stock) => stock.code)
        : [];
  if (selected.length < 2 || form.topk > selected.length) return null;

  const earliest = candidates.map((candidate) =>
    earliestStart({ ...stockForm, factors: candidate.factors }, options),
  );
  if (earliest.some((day) => day === null)) return null;
  const firstEligible = earliest.reduce<string>(
    (latest, value) => (value && value > latest ? value : latest),
    "",
  );
  const eligible = tradingDates(stockForm, options)
    .filter((day) => day >= firstEligible)
    .slice(-90);
  const minimum =
    (Math.max(1, ...form.horizons) + 1) * (mode === "split" ? 3 : 1);
  const end = eligible.at(-1);
  if (!end) return null;
  const next = {
    sourceMode: "snapshot" as const,
    snapshotId: dataset,
    codes: selected,
    end,
  };
  for (const start of eligible.slice(
    0,
    Math.max(0, eligible.length - minimum + 1),
  )) {
    const patch = { ...next, start };
    const advice = comparisonAdvice(
      { ...form, ...patch },
      options,
      candidates,
      mode,
    );
    if (!advice.errors.length) return patch;
  }
  return null;
}

export function comparisonSplitDates(
  form: FormState,
  options: ResearchOptions,
) {
  return tradingDates(form, options).filter(
    (day) => day >= form.start && day <= form.end,
  );
}
