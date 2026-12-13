import { lab } from "../api/alphaLab";
import { formulaApi } from "../api/formulas";
import { newIdempotencyKey } from "../api/http";
import { paths } from "../app/routes";
import type { ResearchOptions } from "../api/research";
import { equalWeights, formFromRequest } from "./form";
import { useApiResource } from "../hooks/useApiResource";

export async function trainingDestination(
  id: string,
  ids: string[],
  target: "library" | "research" | "comparison",
) {
  const { items } = await formulaApi.fromTraining(
    id,
    ids,
    newIdempotencyKey("training"),
  );
  if (
    items.length !== ids.length ||
    items.some((item, index) => item.formula_id !== ids[index])
  )
    throw new Error("保存结果与所选公式不一致，请刷新后重新选择。");
  if (target === "library") return paths.formulas(items[0].id);
  const query = new URLSearchParams({ training: id });
  for (const item of items)
    query.append("revision", item.id + "." + item.revision);
  return (
    (target === "research" ? paths.newResearch() : paths.newExperiment()) +
    "?" +
    query
  );
}

export const exploratoryNotice =
  "探索性回测 · 已带入训练快照、验证日期、交易费用、无风险利率及所选公式。初始等权，按 1 日收益评估，分组与最小截面沿用研究默认值。手选或看过验证结果后重组的策略不能作为独立验证。";

export async function trainingDraft(
  query: string,
  options: ResearchOptions,
  comparison: boolean,
  signal: AbortSignal,
) {
  const search = new URLSearchParams(query);
  const id = search.get("training");
  if (!id) throw new Error("缺少训练编号");
  const [model, library] = await Promise.all([
    lab.model(id, signal),
    formulaApi.list(signal),
  ]);
  const refs = search.getAll("revision");
  if (!refs.length || new Set(refs).size !== refs.length || model.id !== id)
    throw new Error("训练来源或公式选择无效");
  const { data, periods, backtest } = model.plan;
  const factors = refs.map((ref) => {
    const saved = library.items.find(
      (item) => item.id + "." + item.revision === ref,
    );
    if (!saved || !model.selected_ids.includes(saved.formula_id))
      throw new Error("已选公式已更新或不在冻结名单内，请从候选页重新带入。");
    return {
      name: "manual_formula",
      weight: 1 / refs.length,
      saved_formula: saved,
    };
  });
  const snapshot = options.snapshots.find((s) => s.id === data.snapshot_id);
  if (
    !snapshot ||
    !data.codes.length ||
    data.codes.some((code) => !snapshot.codes.some((c) => c.code === code))
  )
    throw new Error("模型的股票池已不可用，未替换为其他快照。");
  if (
    data.financial_version &&
    data.financial_version !== options.financial_data?.version
  )
    throw new Error("财务版本已变化，请核对模型快照后重新研究。");
  const days = snapshot.trading_dates ?? [];
  const start = days.find(
    (d) => d >= (comparison ? periods.train : periods.validation)[0],
  );
  const validation = days.find((d) => d >= periods.validation[0]);
  const trainEnd = days.filter((d) => d <= periods.train[1]).at(-1);
  const end = days.filter((d) => d <= periods.validation[1]).at(-1);
  if (
    !start ||
    !trainEnd ||
    !end ||
    !validation ||
    validation > end ||
    trainEnd >= validation ||
    (comparison && start > trainEnd)
  )
    throw new Error("快照不覆盖所选日期");
  const { form, warnings } = formFromRequest(
    {
      name: "探索 · " + model.name.slice(0, 65),
      data: { mode: "snapshot", snapshot_id: snapshot.id, codes: data.codes },
      backtest: {
        ...backtest,
        start,
        end,
        risk_free_rate: model.plan.reward.risk_free_rate,
      },
      factors,
      evaluation: { ...options.defaults.evaluation, horizons: [1] },
    },
    options,
  );
  if (warnings.length) throw new Error(warnings.join(" "));
  return { form: equalWeights(form), trainEnd, validation, modelId: id };
}
export type TrainingDraft = Awaited<ReturnType<typeof trainingDraft>>;
export function useTrainingDraft(
  options: ResearchOptions | null,
  comparison = false,
) {
  const query = typeof window === "undefined" ? "" : window.location.search;
  const enabled = new URLSearchParams(query).has("training");
  const state = useApiResource(
    enabled && options
      ? (signal) => trainingDraft(query, options, comparison, signal)
      : null,
    [enabled, query, options, comparison],
  );
  return { ...state, enabled, query };
}
