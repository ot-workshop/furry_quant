import { useId, useState } from "react";
import {
  Alert,
  Card,
  Descriptions,
  Flex,
  Select,
  Table,
  Typography,
} from "antd";
import { api } from "../api/client";
import { paths } from "../app/routes";
import { useApiResource } from "../hooks/useApiResource";
import type { DynamicWeightComparison } from "../types";
import { formatDateTime, formatNumber, formatPercent } from "../utils/format";
import { DynamicWeightEquityChart } from "./charts";
import { MISSING_POLICY_LABELS } from "./FactorMissingPolicy";
import { AppLink, ErrorState, Loading, MonoId, TableScroll } from "./ui";
import "../pages/monthlyWeightResearch.css";

const FREQUENCY = { daily: "每日", weekly: "每周", monthly: "每月" };
const FALLBACK = {
  insufficient_common_days: "共同有效训练日不足，向静态先验回退",
  no_positive_icir: "没有正向有效 ICIR，向静态先验回退",
};

function yuan(value: number | null | undefined) {
  return `${formatNumber(value, 2)} 元`;
}

export function DynamicWeightResult({
  runId,
  result,
}: {
  runId: string;
  result: DynamicWeightComparison;
}) {
  const [selection, setSelection] = useState<string>();
  const [selectedDay, setSelectedDay] = useState<string>();
  const id = useId();
  const latest = result.months.at(-1);
  const month =
    result.months.find((item) => item.month === selection) ?? latest;
  const [cutoffDate, cutoffTime] = formatDateTime(
    month?.training_evidence_cutoff_at,
    "Asia/Shanghai",
  ).split(" ");
  const day =
    selectedDay && month?.rebalance_dates.includes(selectedDay)
      ? selectedDay
      : month?.first_rebalance;
  const decision = useApiResource(
    day ? (signal) => api.dynamicWeightDecision(runId, day, signal) : null,
    [runId, day],
  );
  const names = result.configuration.factor_labels;
  const missingPolicies = new Map(
    result.configuration.factors.map((factor) => [
      factor.id ?? factor.name,
      factor.missing_policy ?? "exclude",
    ]),
  );
  const staticResult = result.variants.find((item) => item.key === "static");
  const dynamicResult = result.variants.find((item) => item.key === "dynamic");
  const spread =
    (dynamicResult?.metrics.total_return ?? 0) -
    (staticResult?.metrics.total_return ?? 0);
  const weightRows = Object.keys(month?.weights ?? {}).map((factor) => ({
    factor: names[factor] ?? factor,
    key: factor,
    prior: month!.static_weights[factor],
    target: month!.target_weights[factor],
    smoothed: month!.smoothed_weights[factor],
    effective: month!.weights[factor],
    change: (month!.weights[factor] - month!.previous_weights[factor]) * 100,
    icir: month!.statistics[factor]?.icir,
  }));

  return (
    <Flex vertical gap={16} className="dynamic-weight-result">
      <Card
        title="动态权重三组对照"
        extra={
          result.task_id && (
            <AppLink to={paths.tasks(result.task_id)}>查看任务</AppLink>
          )
        }
      >
        <Flex vertical gap={12}>
          <Typography.Text>
            同一合成股票池与交易规则。月度更新因子权重，
            {FREQUENCY[result.rebalance_frequency]}调仓。
          </Typography.Text>
          <DynamicWeightEquityChart variants={result.variants} />
          <TableScroll label="三组净值与绩效">
            <Table
              size="small"
              pagination={false}
              rowKey="key"
              dataSource={result.variants}
              scroll={{ x: 735 }}
              columns={[
                { title: "方案", dataIndex: "label" },
                {
                  title: "扣费净收益",
                  render: (_, variant) =>
                    formatPercent(variant.metrics.total_return),
                },
                {
                  title: "最大回撤",
                  render: (_, variant) =>
                    formatPercent(variant.metrics.max_drawdown),
                },
                {
                  title: "日均换手",
                  render: (_, variant) =>
                    formatPercent(variant.metrics.avg_turnover),
                },
                {
                  title: "实际费用",
                  render: (_, variant) =>
                    yuan(variant.metrics.total_cost_amount),
                },
                {
                  title: "留出期净收益",
                  render: (_, variant) =>
                    formatPercent(variant.holdout.net_return),
                },
              ]}
            />
          </TableScroll>
          <Typography.Text>
            动态相对静态净收益差 {formatNumber(spread * 100, 2)}{" "}
            个百分点。留出自 {result.holdout_start} 起。
          </Typography.Text>
          <Descriptions
            size="small"
            column={{ xs: 1, md: 2 }}
            items={[
              { key: "rule", label: "规则", children: result.rule_version },
              {
                key: "lag",
                label: "标签持有期",
                children: `${result.configuration.holding_sessions} 个交易日`,
              },
              {
                key: "snapshot",
                label: "快照摘要",
                children: <MonoId value={result.snapshot_sha256} />,
              },
              {
                key: "finance",
                label: "财务版本",
                children: result.financial_version ? (
                  <MonoId value={result.financial_version} />
                ) : (
                  "未冻结财务版本"
                ),
              },
            ]}
          />
        </Flex>
      </Card>
      {month && (
        <Card title="权重与成交">
          <Flex vertical gap={12}>
            <div className="dynamic-weight-result-controls">
              <label htmlFor={`${id}-period`}>
                权重月份
                <Select
                  id={`${id}-period`}
                  aria-label="权重月份"
                  value={month.month}
                  onChange={(value) => {
                    setSelection(value);
                    setSelectedDay(undefined);
                  }}
                  options={[...result.months]
                    .reverse()
                    .map((item) => ({ label: item.month, value: item.month }))}
                />
              </label>
              <label htmlFor={`${id}-rebalance`}>
                实际调仓日
                <Select
                  id={`${id}-rebalance`}
                  aria-label="实际调仓日"
                  value={day ?? undefined}
                  onChange={setSelectedDay}
                  disabled={!month.rebalance_dates.length}
                  placeholder="当期无调仓"
                  options={month.rebalance_dates.map((item) => ({
                    label: item,
                    value: item,
                  }))}
                />
              </label>
            </div>
            <Descriptions
              size="small"
              column={{ xs: 1, lg: 2 }}
              items={[
                {
                  key: "cutoff",
                  label: "训练证据截止（北京时间）",
                  children: (
                    <time
                      className="dynamic-weight-cutoff"
                      dateTime={month.training_evidence_cutoff_at}
                    >
                      <span>{cutoffDate}</span> <span>{cutoffTime}</span>
                    </time>
                  ),
                },
                {
                  key: "signal",
                  label: "首个生效信号日",
                  children: month.signal_date,
                },
                {
                  key: "effective",
                  label: "权重生效日",
                  children: month.first_execution,
                },
                {
                  key: "rebalance",
                  label: "本月首次计划调仓",
                  children: month.first_rebalance ?? "无调仓",
                },
                {
                  key: "window",
                  label: "训练窗口",
                  children: `${month.training_start} 至 ${month.training_end}`,
                },
                {
                  key: "coverage",
                  label: "训练共同样本",
                  children: `${month.valid_signal_days} 日，每日 ${month.common_stock_range.join("–")} 只 · 衰减后折算 ${formatNumber(month.effective_sample_size, 2)} 日`,
                },
                {
                  key: "fallback",
                  label: "回退",
                  children: month.fallback_reason
                    ? FALLBACK[month.fallback_reason]
                    : "无",
                },
                {
                  key: "change",
                  label: "只替换权重时的目标变化",
                  children: `换入 ${month.topk_change.added.join("、") || "无"}，换出 ${month.topk_change.removed.join("、") || "无"}`,
                },
                {
                  key: "account",
                  label: "期初至期末权益",
                  children: `${yuan(month.account.opening_account_yuan)} 至 ${yuan(month.account.closing_account_yuan)}`,
                },
                {
                  key: "cash",
                  label: "期初至期末现金",
                  children: `${yuan(month.account.opening_cash_yuan)} 至 ${yuan(month.account.closing_cash_yuan)}`,
                },
                {
                  key: "cost",
                  label: "当期实际费用",
                  children: yuan(month.account.cost_yuan),
                },
              ]}
            />
            <Typography.Text type="secondary">
              训练只使用各因子都有真实原值的股票。执行缺失处理用于调仓评分。
            </Typography.Text>
            <TableScroll label="逐因子权重">
              <Table
                size="small"
                rowKey="key"
                pagination={false}
                dataSource={weightRows}
                scroll={{ x: 815 }}
                columns={[
                  { title: "因子", dataIndex: "factor" },
                  {
                    title: "执行缺失处理",
                    render: (_, row) =>
                      MISSING_POLICY_LABELS[
                        missingPolicies.get(row.key) ?? "exclude"
                      ],
                  },
                  {
                    title: "静态先验",
                    render: (_, row) => formatPercent(row.prior),
                  },
                  {
                    title: "模型目标",
                    render: (_, row) => formatPercent(row.target),
                  },
                  {
                    title: "平滑结果",
                    render: (_, row) => formatPercent(row.smoothed),
                  },
                  {
                    title: "实际打分权重",
                    render: (_, row) => (
                      <strong>{formatPercent(row.effective)}</strong>
                    ),
                  },
                  {
                    title: "较上期（百分点）",
                    render: (_, row) => formatNumber(row.change, 2),
                  },
                  {
                    title: "衰减 ICIR",
                    render: (_, row) => formatNumber(row.icir, 4),
                  },
                ]}
              />
            </TableScroll>
            {!day && (
              <Alert type="info" message="本期更新权重，当期无持仓调仓。" />
            )}
            {decision.loading && <Loading rows={3} />}
            {decision.error && (
              <ErrorState message={decision.error} onRetry={decision.reload} />
            )}
            {decision.data && (
              <>
                <Typography.Title level={5}>当日入选目标</Typography.Title>
                <Typography.Text type="secondary">
                  信号日 {decision.data.signal_date}，调仓日{" "}
                  {decision.data.date}
                </Typography.Text>
                <TableScroll label="入选目标与因子贡献">
                  <Table
                    size="small"
                    rowKey="instrument"
                    pagination={false}
                    dataSource={decision.data.targets}
                    scroll={{ x: 610 }}
                    columns={[
                      { title: "股票", dataIndex: "instrument" },
                      {
                        title: "综合分",
                        render: (_, row) => formatNumber(row.composite, 4),
                      },
                      {
                        title: "因子贡献",
                        render: (_, row) =>
                          Object.entries(row.contributions)
                            .map(
                              ([key, value]) =>
                                `${names[key] ?? key} ${formatNumber(value, 2)}`,
                            )
                            .join(" · "),
                      },
                      {
                        title: "实际结果",
                        render: (_, row) =>
                          row.filled
                            ? "买入成交"
                            : row.held
                              ? "继续持有"
                              : row.ordered
                                ? "委托未成交"
                                : "未形成买入委托",
                      },
                    ]}
                  />
                </TableScroll>
                <Typography.Title level={5}>实际委托与成交</Typography.Title>
                <TableScroll label="调仓委托与成交">
                  <Table
                    size="small"
                    pagination={false}
                    rowKey={(row) => `${row.instrument}-${row.side}`}
                    dataSource={decision.data.orders}
                    scroll={{ x: 575 }}
                    locale={{ emptyText: "本交易日无委托或成交" }}
                    columns={[
                      { title: "股票", dataIndex: "instrument" },
                      {
                        title: "方向",
                        render: (_, row) =>
                          row.side === "buy" ? "买入" : "卖出",
                      },
                      {
                        title: "委托股数",
                        render: (_, row) =>
                          formatNumber(row.requested_amount, 0),
                      },
                      {
                        title: "成交股数",
                        render: (_, row) => formatNumber(row.amount, 0),
                      },
                      { title: "成交额", render: (_, row) => yuan(row.value) },
                      { title: "费用", render: (_, row) => yuan(row.cost) },
                    ]}
                  />
                </TableScroll>
              </>
            )}
          </Flex>
        </Card>
      )}
    </Flex>
  );
}
