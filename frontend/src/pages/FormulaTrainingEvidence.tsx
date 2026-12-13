import { Alert, Button, Card, Flex, Select, Tag, Typography } from "antd";
import { lab } from "../api/alphaLab";
import type { FormulaDiscovery, FormulaResearch } from "../api/formulas";
import { paths, setSearch } from "../app/routes";
import { AppLink, ErrorState, Loading } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { formatNumber } from "../utils/format";
import AlphaLabFactorAnalysis from "./AlphaLabFactorAnalysis";
import { AccountSummary } from "./FormulaResults";
import "./alphaLab.css";

type Origin = NonNullable<FormulaDiscovery["training_source"]>;

export default function FormulaTrainingEvidence({
  origins,
  report,
  search,
}: {
  origins: Origin[];
  report: FormulaResearch;
  search: URLSearchParams;
}) {
  const modelId = search.get("model") ?? origins[0]?.model_id;
  const origin = origins.find((item) => item.model_id === modelId);
  return (
    <Card title="训练来源与可行性">
      {origins.length > 1 && (
        <Select
          className="formula-context"
          aria-label="训练来源"
          options={origins.map((source) => ({
            value: source.model_id,
            label: source.model_id,
          }))}
          value={origin?.model_id}
          onChange={(value) => setSearch({ model: value })}
        />
      )}
      {origin ? (
        <Evidence
          key={modelId + ":" + report.validations.map((v) => v.id).join(",")}
          source={origin}
          report={report}
        />
      ) : (
        <Alert
          type="warning"
          title="此版本没有指定的训练来源。"
          action={
            <Button onClick={() => setSearch({ model: null })}>清除选择</Button>
          }
        />
      )}
    </Card>
  );
}

function Evidence({
  source,
  report,
}: {
  source: Origin;
  report: FormulaResearch;
}) {
  const modelId = source.model_id;
  const formulaId = report.formula_id;
  const detail = useApiResource(
    async (signal) => {
      const [model, candidate] = await Promise.all([
        lab.model(modelId, signal),
        lab.candidate(modelId, formulaId, signal),
      ]);
      if (
        model.id !== modelId ||
        model.selection_sha256 !== source.selection_sha256 ||
        candidate.selected_goal !== source.selected_goal ||
        candidate.formula_id !== formulaId ||
        model.selected_ids.includes(formulaId) !== Boolean(source.selected_goal)
      )
        throw new Error("训练档案与保存版本不一致，已停止展示训练结果。");
      return { model, candidate };
    },
    [modelId, formulaId, source.selection_sha256],
  );
  if (detail.error)
    return <ErrorState message={detail.error} onRetry={detail.reload} />;
  if (!detail.data) return <Loading rows={4} />;
  const { model, candidate } = detail.data;
  const runs = report.validations.filter((item) => item.model_id === modelId);
  const current = candidate.validation_run_id;
  const linked = current && runs.some((item) => item.id === current);
  return (
    <Flex vertical gap={12}>
      <Flex align="center" wrap gap={8}>
        <Tag color="blue">{source.selected_goal ? "训练入选" : "探索候选"}</Tag>
        <AppLink to={paths.alphaLabTraining(source.training_model_id)}>
          {model.name}
        </AppLink>
        <AppLink to={paths.alphaCandidates(modelId, formulaId)}>
          打开原候选
        </AppLink>
      </Flex>
      <Typography.Text type="secondary">
        训练快照 {model.plan.data.snapshot_id} · {model.plan.data.codes.length}{" "}
        只股票
      </Typography.Text>
      <Flex wrap gap={18}>
        <span>
          训练段 {model.plan.periods.train.join(" 至 ")} · Rank IC{" "}
          <strong>{formatNumber(candidate.training_rank_ic, 4)}</strong>
        </span>
        {source.selected_goal && (
          <span>
            验证段 {model.plan.periods.validation.join(" 至 ")} · Rank IC{" "}
            <strong>{formatNumber(candidate.validation_rank_ic, 4)}</strong>
          </span>
        )}
      </Flex>
      {model.plan.data.financial_version && (
        <Typography.Text type="secondary">
          训练财务版本 {model.plan.data.financial_version}
        </Typography.Text>
      )}
      {runs.map((run) => (
        <div className="formula-research-row" key={run.id}>
          <AppLink
            to={paths.alphaCandidates(modelId, formulaId, { run: run.id })}
          >
            {current === run.id ? "当前验证账户" : "历史验证账户"}
          </AppLink>
          <AccountSummary account={run} />
        </div>
      ))}
      {!source.selected_goal ? (
        <Typography.Text type="secondary">
          这条公式未进入训练冻结名单，验证段不作评估。
        </Typography.Text>
      ) : current && !linked ? (
        <Alert
          type="warning"
          showIcon
          title="无法核验当前单因子账户，请在原候选中检查补跑记录。"
        />
      ) : (
        <AlphaLabFactorAnalysis
          key={current ?? "pending"}
          modelId={modelId}
          formulaId={formulaId}
          runId={current ?? undefined}
        />
      )}
    </Flex>
  );
}
