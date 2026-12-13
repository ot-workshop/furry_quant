import type { SelectionReference } from "../api/factorSelection";
import type {
  ExperimentRequest,
  Allocation,
  SavedResearchFormula,
  ResearchOptions,
  Neutralization,
} from "../api/research";
import { comparisonAdvice } from "./comparisonForm";
import {
  buildRequest,
  earliestStart,
  tradingDates,
  type FactorRow,
  type FormState,
} from "./form";

export interface ExperimentCandidateDraft {
  id: string;
  name: string;
  factors: FactorRow[];
  neutralization?: Neutralization;
  allocation?: Allocation;
}

function financialVersion(
  requests: ({ financial_version?: string | null } | null)[],
) {
  const source = requests.find(
    (request) => request && "financial_version" in request,
  );
  return source ? { financial_version: source.financial_version } : {};
}

export function buildReturnComparison(
  form: FormState,
  options: ResearchOptions,
  candidates: ExperimentCandidateDraft[],
  baseline: string,
  common: boolean,
  formulas?: SavedResearchFormula[],
) {
  const advice = comparisonAdvice(form, options, candidates);
  const errors = [...advice.errors];
  if (candidates.length < 2 || candidates.length > 8)
    errors.push("对照方案需为2–8个。");
  if (!candidates.some((c) => c.id === baseline))
    errors.push("请选择基准方案。");
  const built = candidates.map((candidate) => {
    const neutral = candidate.neutralization;
    const state = {
      ...form,
      factors: candidate.factors,
      dynamic: Boolean(candidate.allocation),
      allocation: candidate.allocation,
      ...(neutral
        ? {
            neutralization: neutral.mode,
            industryLevel: neutral.industry_level ?? ("L1" as const),
          }
        : {}),
    };
    const result = buildRequest(state, options, formulas);
    errors.push(...result.errors.map((e) => `${candidate.name}：${e}`));
    if (!candidate.name.trim()) errors.push("请填写每个方案的名称。");
    return result.request;
  });
  const fingerprints = built.filter(Boolean).map((r) =>
    JSON.stringify({
      factors: r!.factors,
      allocation: r!.allocation,
      neutralization: r!.neutralization ?? { mode: "off" },
    }),
  );
  if (new Set(fingerprints).size !== fingerprints.length)
    errors.push("对照方案的因子、权重和行业处理不能完全相同。");
  const first = built[0];
  const earliest =
    candidates
      .map((c) => earliestStart({ ...form, factors: c.factors }, options))
      .filter((v): v is string => Boolean(v))
      .sort()
      .at(-1) ?? null;
  const request: ExperimentRequest | null =
    errors.length || !first
      ? null
      : {
          name: form.name,
          data: first.data,
          ...financialVersion(built),
          evaluation: first.evaluation,
          backtest: Object.fromEntries(
            Object.entries(first.backtest).filter(
              ([key]) => key !== "start" && key !== "end",
            ),
          ) as ExperimentRequest["backtest"],
          ...(form.industryVersion || options.industry_data?.id
            ? {
                neutralization: {
                  mode: "off",
                  industry_version:
                    form.industryVersion || options.industry_data?.id,
                },
              }
            : {}),
          plan: {
            periods: { analysis: { start: form.start, end: form.end } },
            comparison: {
              baseline_id: baseline,
              sample_mode: common ? "common" : "independent",
            },
            candidates: candidates.map((c, i) => ({
              id: c.id,
              name: c.name.trim(),
              factors: built[i]!.factors,
              ...(built[i]!.allocation
                ? { allocation: built[i]!.allocation }
                : {}),
              neutralization: built[i]!.neutralization ?? { mode: "off" },
            })),
          },
        };
  return { request, errors: [...new Set(errors)], earliest, advice };
}

export function buildExperiment(
  form: FormState,
  options: ResearchOptions,
  candidates: ExperimentCandidateDraft[],
  splits: { validation: string; trainEnd?: string },
  selection?: SelectionReference,
  formulas?: SavedResearchFormula[],
) {
  const advice = comparisonAdvice(form, options, candidates);
  const errors = [...advice.errors];
  const periodIssues: string[] = [];
  const dates = tradingDates(form, options);
  const previous = (day: string) =>
    dates.filter((value) => value < day).at(-1) ?? "";
  const periods =
    form.start && form.end && splits.validation
      ? {
          train: {
            start: form.start,
            end: splits.trainEnd || previous(splits.validation),
          },
          validation: { start: splits.validation, end: form.end },
        }
      : null;
  if (periods && periods.train.end >= periods.validation.start)
    periodIssues.push("训练结束须早于验证开始。");
  if (!periods) periodIssues.push("请设置总区间以及验证段的开始日期。");
  if (candidates.length < 2 || candidates.length > 8)
    errors.push("候选方案需为 2–8 个。");
  const built = candidates.map((candidate) => {
    const result = buildRequest(
      {
        ...form,
        factors: candidate.factors,
        dynamic: Boolean(candidate.allocation),
        allocation: candidate.allocation,
      },
      options,
      formulas,
    );
    errors.push(
      ...result.errors.map(
        (error) => `${candidate.name || candidate.id}：${error}`,
      ),
    );
    if (!candidate.name.trim()) errors.push("请填写每个方案的名称。");
    return result.request;
  });
  const base = built[0];
  const earliest =
    candidates
      .map((candidate) =>
        earliestStart({ ...form, factors: candidate.factors }, options),
      )
      .filter((value): value is string => Boolean(value))
      .sort()
      .at(-1) ?? null;
  const segments = periods
    ? [
        { name: "训练", ...periods.train },
        { name: "验证", ...periods.validation },
      ].map((period) => ({
        ...period,
        count: dates.filter((day) => day >= period.start && day <= period.end)
          .length,
      }))
    : [];
  const longest = Math.max(0, ...form.horizons);
  for (const period of segments) {
    if (
      !dates.includes(period.start) ||
      !dates.includes(period.end) ||
      period.start > period.end
    )
      periodIssues.push(`${period.name}段须选择数据范围内按先后排列的交易日。`);
    else if (longest > 0 && period.count <= longest)
      periodIssues.push(
        `${period.name}段有 ${period.count} 个交易日，须超过最长评估持有期 ${longest} 日。请调整分段起点或持有期。`,
      );
  }
  errors.push(...periodIssues);
  const fingerprints = built
    .filter(Boolean)
    .map((request) => JSON.stringify([request!.factors, request!.allocation]));
  if (new Set(fingerprints).size !== fingerprints.length)
    errors.push("候选方案的因子配置不能完全相同。");
  if (selection && form.start <= selection.parameters.cutoff)
    errors.push("比较区间须晚于推荐截止日。");
  const request: ExperimentRequest | null =
    errors.length || !base || !periods
      ? null
      : {
          name: base.name,
          ...(selection ? { factor_selection: selection } : {}),
          data: base.data,
          ...financialVersion(built),
          backtest: Object.fromEntries(
            Object.entries(base.backtest).filter(
              ([key]) => key !== "start" && key !== "end",
            ),
          ) as ExperimentRequest["backtest"],
          evaluation: base.evaluation,
          ...(base.neutralization
            ? { neutralization: base.neutralization }
            : {}),
          plan: {
            periods,
            candidates: candidates.map((candidate, index) => ({
              id: candidate.id,
              name: candidate.name.trim(),
              factors: built[index]!.factors,
              ...(built[index]!.allocation
                ? {
                    allocation: built[index]!.allocation,
                  }
                : {}),
            })),
          },
        };
  return {
    request,
    segments,
    periodIssues,
    earliest,
    advice,
    errors: [...new Set(errors)],
  };
}
