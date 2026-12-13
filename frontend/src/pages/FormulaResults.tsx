import {
  Alert,
  Button,
  Card,
  Empty,
  Flex,
  Segmented,
  Select,
  Statistic,
  Tag,
  Typography,
} from "antd";
import { api } from "../api/client";
import type {
  FormulaResearch,
  FormulaEvaluation,
  FormulaAccount,
} from "../api/formulas";
import { paths, setSearch } from "../app/routes";
import { GroupReturnsChart } from "../components/charts";
import { AppLink, ErrorState, Loading, MonoId } from "../components/ui";
import { isStandardEvaluation } from "../evaluation/evaluationReports";
import { useApiResource } from "../hooks/useApiResource";
import { factorLabel, formatNumber, formatPercent } from "../utils/format";

const periods: Record<string, string> = {
  train: "训练段",
  validation: "验证段",
  analysis: "分析段",
};

function contextLabel(item: FormulaEvaluation) {
  const use = item.uses[0];
  return [
    item.single ? "单因子" : "组合内",
    item.scope,
    item.start + " 至 " + item.end,
    use?.period && periods[use.period],
    use?.sample === "common" ? "共同样本" : "",
    item.id.slice(-8),
  ]
    .filter(Boolean)
    .join(" · ");
}

export default function FormulaResults({
  report,
  search,
}: {
  report: FormulaResearch;
  search: URLSearchParams;
}) {
  const id = search.get("evaluation");
  const account = search.get("account");
  const options =
    account === null
      ? report.evaluations
      : report.evaluations.filter((item) =>
          item.uses.some((use) => use.account?.id === account),
        );
  const ambiguous = account !== null && id === null && options.length > 1;
  const record =
    id === null
      ? ambiguous
        ? undefined
        : options[0]
      : options.find((row) => row.id === id);
  const horizon = search.get("horizon") ?? String(record?.horizons[0] ?? "");
  const reset = (
    <Button
      onClick={() =>
        setSearch({ evaluation: null, horizon: null, account: null })
      }
    >
      清除选择
    </Button>
  );
  const singles = report.evaluations.flatMap((row) =>
    row.single ? row.uses.filter((use) => use.account?.filled) : [],
  );
  return (
    <div id="formula-results" className="formula-research">
      <Card title="评估与回测">
        <Flex vertical gap={14}>
          {account !== null && (
            <Alert
              type={record || ambiguous ? "info" : "warning"}
              showIcon
              title={
                ambiguous
                  ? "该账户关联多份评估，请选择研究样本。"
                  : record
                    ? "已定位来源账户。"
                    : "当前版本无法核对指定账户与评估。"
              }
              action={reset}
            />
          )}
          {!report.evaluations.length ? (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description="该版本暂无已保存的因子评估。完成研究后可在这里按持有期查看结果。"
            />
          ) : (
            <Flex align="center" gap={10} wrap>
              <Typography.Text>研究样本</Typography.Text>
              <Select
                className="formula-context"
                aria-label="研究样本"
                showSearch={{ optionFilterProp: "label" }}
                options={options.map((item) => ({
                  value: item.id,
                  label: contextLabel(item),
                }))}
                value={record?.id}
                placeholder="请选择研究样本"
                onChange={(value) =>
                  setSearch({ evaluation: value, horizon: null })
                }
              />
              {record && (
                <Segmented
                  aria-label="评估持有期"
                  options={record.horizons.map((n) => ({
                    label: n + " 日",
                    value: String(n),
                  }))}
                  value={horizon}
                  onChange={(value) =>
                    setSearch({ evaluation: record.id, horizon: String(value) })
                  }
                />
              )}
            </Flex>
          )}
          {((!record && id !== null && account === null) ||
            (record && !record.horizons.map(String).includes(horizon))) && (
            <Alert
              showIcon
              type="warning"
              title="指定评估或持有期不属于这个公式版本。"
              action={reset}
            />
          )}
          {record && (
            <Flex vertical gap={6}>
              <Flex align="center" gap={8} wrap>
                <Tag color="blue">
                  {record.scope} · 涉及 {record.sample_size} 只
                </Tag>
                {record.filtered && <Tag>逐日筛选</Tag>}
                {record.neutralized && <Tag>行业中性化</Tag>}
                <Typography.Text>
                  {record.start} 至 {record.end}
                </Typography.Text>
                <AppLink to={paths.factors({ run: record.factor_run_id })}>
                  查看评分
                </AppLink>
                <AppLink to={paths.evaluation(record.id, horizon)}>
                  完整评估
                </AppLink>
              </Flex>
              <div>
                行情版本 <MonoId value={record.data_version} />
              </div>
              {record.financial_version && (
                <div>
                  财务版本 <MonoId value={record.financial_version} />
                </div>
              )}
              {record.industry_version && (
                <div>
                  行业版本 <MonoId value={record.industry_version} />
                </div>
              )}
              {record.dataset_id && (
                <div>
                  冻结数据集 <MonoId value={record.dataset_id} />
                </div>
              )}
            </Flex>
          )}
          {!singles.length &&
            !report.validations.some((item) => item.filled) && (
              <Typography.Text type="secondary">
                尚无可核验的单因子成交。单因子研究只保留该公式，权重设为 100%。
              </Typography.Text>
            )}
        </Flex>
      </Card>
      {record && record.horizons.map(String).includes(horizon) && (
        <SelectedReport
          key={record.id}
          record={record}
          horizon={horizon}
          report={report}
          account={account}
        />
      )}
    </div>
  );
}

function SelectedReport({
  record,
  horizon,
  report,
  account,
}: {
  account: string | null;
  record: FormulaEvaluation;
  horizon: string;
  report: FormulaResearch;
}) {
  const detail = useApiResource(
    async (signal) => {
      const result = await api.evaluation(record.id, signal);
      if (
        !isStandardEvaluation(result) ||
        result.metadata.id !== record.id ||
        result.metadata.factor_run_id !== record.factor_run_id ||
        result.metadata.data_version !== record.data_version ||
        result.metadata.start !== record.start ||
        result.metadata.end !== record.end
      )
        throw new Error("无法核对评估记录的股票池和区间。");
      const spec = result.metadata.factor_config.find(
        (f) => (f.id ?? f.name) === record.factor_key,
      );
      const source =
        spec?.saved_formula ??
        (record.single ? result.metadata.formula_source : undefined);
      if (
        !spec ||
        !source ||
        source.id !== report.id ||
        source.revision !== report.revision ||
        source.formula_id !== report.formula_id
      )
        throw new Error("评估记录与当前公式版本不一致。");
      return result;
    },
    [record.id, record.factor_run_id, report.id, report.revision],
  );
  if (detail.error)
    return <ErrorState message={detail.error} onRetry={detail.reload} />;
  if (!detail.data) return <Loading rows={6} />;
  const result = detail.data;
  const key = record.factor_key;
  const diagnostic = result.factors[key]?.horizons[horizon];
  if (!diagnostic)
    return (
      <Alert
        type="warning"
        showIcon
        title="本次评估没有该公式在所选持有期的结果。"
      />
    );
  const {
    ic,
    rank_ic: rank,
    mean_high_minus_low: spread,
    signal_dates: days,
  } = diagnostic.summary;
  const peers = result.correlations.pairs.filter(
    (p) => p.first !== p.second && (p.first === key || p.second === key),
  );
  return (
    <>
      <Card className="kpi-card">
        <Flex vertical gap={14}>
          <div className="formula-report-stats">
            <Statistic title="Rank IC" value={formatNumber(rank.mean, 4)} />
            <Statistic title="Rank ICIR" value={formatNumber(rank.ir, 4)} />
            <Statistic title="ICIR" value={formatNumber(ic.ir, 4)} />
            <Statistic title="高组减低组" value={formatPercent(spread)} />
            <Statistic
              title="Rank IC 有效日"
              value={rank.valid_dates + " / " + days}
            />
          </div>
          <Typography.Text type="secondary">
            只看该公式在当前样本的表现。ICIR
            使用日均值除以样本标准差，未年化。缺失值或标准差为零时比率显示为 —。
          </Typography.Text>
        </Flex>
      </Card>
      <div className="grid-2">
        <Card title="分组平均收益">
          <Typography.Text type="secondary">
            持有 {horizon} 个交易日，Q1 为低分组。按开盘价计算，未扣费。
          </Typography.Text>
          <GroupReturnsChart
            groups={diagnostic.groups}
            grouping={result.methodology.grouping}
            monotonicity={diagnostic.summary.group_monotonicity}
          />
        </Card>
        <Card title="同批因子相关性">
          <Typography.Text type="secondary">
            同一评分样本内的日均 Spearman 秩相关。与收益持有期无关。
          </Typography.Text>
          {peers.length ? (
            peers.map((pair) => {
              const other = pair.first === key ? pair.second : pair.first;
              return (
                <div key={other} className="formula-research-row">
                  <div>
                    {factorLabel(other, result.metadata.factor_definitions)}
                  </div>
                  <Flex gap={12}>
                    <Typography.Text type="secondary">
                      {pair.valid_dates} 个有效日
                    </Typography.Text>
                    <strong>
                      {formatNumber(pair.mean_rank_correlation, 4)}
                    </strong>
                  </Flex>
                </div>
              );
            })
          ) : (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description="本批没有其他可对照的因子"
            />
          )}
        </Card>
      </div>
      <Card title={record.single ? "单因子 Qlib 回测" : "组合 Qlib 回测"}>
        {!record.single && (
          <Typography.Text type="secondary">
            下方收益和换手属于整个组合，无法单独归因于这条公式。
          </Typography.Text>
        )}
        {!record.uses.length && (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="未找到能核对任务和因子批次的回测。"
          />
        )}
        {record.uses
          .filter((use) => account === null || use.account?.id === account)
          .map((use, index) => (
            <div className="formula-research-row" key={index}>
              <div>
                <AppLink to={paths.tasks(use.task_id)}>{use.name}</AppLink>
                <Flex wrap gap={4}>
                  {use.candidate_id && <Tag>方案 {use.candidate_id}</Tag>}
                  {use.period && <Tag>{periods[use.period] ?? use.period}</Tag>}
                  {use.sample && (
                    <Tag>
                      {use.sample === "common" ? "共同样本" : "独立样本"}
                    </Tag>
                  )}
                </Flex>
              </div>
              {use.account ? (
                <AccountSummary account={use.account} />
              ) : (
                <Typography.Text type="secondary">
                  原账户已移除或关联信息无法核对
                </Typography.Text>
              )}
            </div>
          ))}
      </Card>
    </>
  );
}

export function AccountSummary({ account }: { account: FormulaAccount }) {
  return (
    <Flex align="center" wrap gap={12}>
      <Tag color={account.filled ? "success" : "default"}>
        {account.filled ? "有成交" : "无成交"}
      </Tag>
      <span>
        扣费净收益 <strong>{formatPercent(account.net)}</strong>
      </span>
      <span>最大回撤 {formatPercent(account.drawdown)}</span>
      <span>日均换手 {formatPercent(account.turnover)}</span>
      <AppLink to={paths.backtest(account.id)}>查看回测</AppLink>
      <Typography.Text type="secondary" title={account.id}>
        {account.id.slice(-8)}
      </Typography.Text>
    </Flex>
  );
}
