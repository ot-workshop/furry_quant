import { useState } from "react";
import { Descriptions, Segmented, Space } from "antd";
import type { Frequency, LabPortfolio } from "../api/alphaLab";
import { paths } from "../app/routes";
import { Chart } from "../components/charts";
import { Disclosure } from "../components/Disclosure";
import { AppLink, EmptyState, Section, TableScroll } from "../components/ui";
import { pct, score, frequencies } from "../utils/alphaLabFormat";

export function PortfolioLedger({ record }: { record: LabPortfolio }) {
  const accounts = Object.entries(record.accounts) as [
    Frequency,
    NonNullable<LabPortfolio["accounts"][Frequency]>,
  ][];
  const [detail, setDetail] = useState<Frequency>(
    record.accounts.weekly ? "weekly" : (accounts[0]?.[0] ?? "fixed"),
  );
  const [view, setView] = useState<"equity" | "drawdown" | "weights">("equity");
  const selected = record.accounts[detail] ?? accounts[0]?.[1];
  const first = accounts[0]?.[1];
  const periodLabel =
    record.year === "2024"
      ? "训练期历史回放"
      : record.evidence_policy === "pre_holdout"
        ? "严格留出 · 证据截止于留出期前"
        : record.evidence_policy === "rolling"
          ? "滚动回放 · 使用当时已兑现的收益"
          : "历史记录 · 未标注调权证据范围";
  if (!first || !selected) return <EmptyState title="本次组合未保存账户" />;
  return (
    <>
      <Section
        title="组合表现"
        description={`Qlib · ${record.dates.join(" 至 ")} · ${periodLabel}${record.holding_sessions && selected.adjustments?.length ? ` · 收益标签持有 ${record.holding_sessions} 个交易日` : ""}`}
      >
        <div className="alpha-lab-portfolio-stats">
          {accounts.map(([key, account]) => (
            <div className="alpha-lab-stat-card" key={key}>
              <span>{frequencies[key]}</span>
              <strong>{pct(account.metrics.total_return)}</strong>
              <span>扣费净收益</span>
              <dl>
                <div>
                  <dt>扣费超额</dt>
                  <dd>
                    {account.metrics.excess_return == null
                      ? "—"
                      : `${(100 * account.metrics.excess_return).toFixed(2)} pp`}
                  </dd>
                </div>
                <div>
                  <dt>最大回撤</dt>
                  <dd>{pct(account.metrics.max_drawdown)}</dd>
                </div>
                <div>
                  <dt>日均换手</dt>
                  <dd>{pct(account.metrics.avg_turnover)}</dd>
                </div>
              </dl>
            </div>
          ))}
        </div>
        <div className="alpha-lab-toolbar alpha-lab-chart-toolbar">
          <Segmented
            value={view}
            onChange={setView}
            aria-label="组合图表"
            options={[
              { label: "策略净值", value: "equity" },
              { label: "最大回撤曲线", value: "drawdown" },
              { label: "因子权重", value: "weights" },
            ]}
          />
          {view === "weights" && (
            <Segmented
              value={detail}
              onChange={setDetail}
              options={accounts.map(([key]) => ({
                value: key,
                label: frequencies[key],
              }))}
              aria-label="权重方案"
            />
          )}
        </div>
        <Chart
          height={view === "weights" ? 290 : 342}
          deps={[record, view, detail]}
          ariaLabel={
            view === "drawdown"
              ? "组合回撤对照"
              : view === "weights"
                ? "因子权重变化"
                : "扣费策略净值与基准对照"
          }
          build={(palette, width) => {
            const weightKeys = Object.keys(selected.weights[0]?.weights ?? {});
            const percent = view !== "equity";
            const axis = (number: number) =>
              percent ? `${(number * 100).toFixed(0)}%` : number.toFixed(2);
            const series =
              view === "weights"
                ? weightKeys.map((key, index) => ({
                    type: "line" as const,
                    name: `因子 ${index + 1}`,
                    symbol: "none",
                    step: "end" as const,
                    data: selected.weights.map((row) => row.weights[key]),
                  }))
                : [
                    ...accounts.map(([key, account]) => ({
                      type: "line" as const,
                      name: frequencies[key],
                      symbol: "none",
                      data: account.equity.map((row) => row[view]),
                    })),
                    ...(view === "equity"
                      ? [
                          {
                            type: "line" as const,
                            name: "基准",
                            symbol: "none",
                            data: first.equity.map((row) => row.benchmark),
                            lineStyle: {
                              type: "dashed" as const,
                              color: palette.benchmark,
                            },
                            itemStyle: { color: palette.benchmark },
                          },
                        ]
                      : []),
                  ];
            return {
              color: palette.series,
              animation: false,
              textStyle: { color: palette.text },
              legend: {
                top: 0,
                textStyle: { color: palette.text },
                type: "scroll",
              },
              grid: {
                left: 52,
                right: width < 600 ? 20 : 34,
                bottom: 32,
                top: 48,
              },
              tooltip: {
                trigger: "axis",
                valueFormatter: (x) => axis(Number(x)),
              },
              xAxis: {
                type: "category",
                boundaryGap: false,
                axisLabel: { color: palette.muted, hideOverlap: true },
                data:
                  view === "weights"
                    ? selected.weights.map((row) => row.first_execution)
                    : first.equity.map((row) => row.date),
              },
              yAxis: {
                type: "value",
                scale: true,
                axisLabel: { color: palette.muted, formatter: axis },
                splitLine: { lineStyle: { color: palette.split } },
              },
              series,
            };
          }}
        />
        <Descriptions
          size="small"
          column={{ xs: 1, sm: 3 }}
          items={[
            {
              key: "net",
              label: "同期基准",
              children: pct(first.metrics.benchmark_return),
            },
            {
              key: "fees",
              label: "费率模式",
              children:
                record.backtest.cost_mode === "legacy"
                  ? "固定买卖费率"
                  : "A 股分项",
            },
            {
              key: "pool",
              label: "入池公式",
              children: record.candidate_ids.length,
            },
          ]}
        />
      </Section>
      <Section
        title="回测明细"
        extra={
          <Segmented
            value={detail}
            onChange={setDetail}
            aria-label="成交账本方案"
            options={accounts.map(([key]) => ({
              value: key,
              label: frequencies[key],
            }))}
          />
        }
      >
        <Space wrap size={18}>
          <span>扣费年化 {pct(selected.metrics.annualized_return)}</span>
          <span>夏普 {score(selected.metrics.sharpe_ratio)}</span>
          <span>实际成交 {selected.trade_count.toLocaleString()} 笔</span>
          {selected.run_id && (
            <AppLink to={paths.backtest(selected.run_id)}>打开完整回测</AppLink>
          )}
        </Space>
        {record.evidence_policy && !!selected.adjustments?.length && (
          <Disclosure label="调权依据与分期表现">
            <TableScroll label="调权记录">
              <table className="data-table alpha-lab-table">
                <thead>
                  <tr>
                    <th>生效区间</th>
                    <th>证据截止</th>
                    <th>有效天数</th>
                    <th>权重依据</th>
                    <th>扣费净收益</th>
                    <th>日均换手</th>
                    <th>费用（元）</th>
                  </tr>
                </thead>
                <tbody>
                  {selected.adjustments.map((row) => (
                    <tr key={row.first_execution}>
                      <td>
                        {row.first_execution} 至 {row.last_execution}
                      </td>
                      <td>{row.training_evidence_cutoff_at.slice(0, 10)}</td>
                      <td>{row.valid_days}</td>
                      <td>
                        {row.fallback_reason === "insufficient_common_days"
                          ? "有效天数不足，回退"
                          : row.fallback_reason === "no_positive_icir"
                            ? "无正 ICIR，回退"
                            : (row.fallback_reason ?? "动态估计")}
                      </td>
                      <td>{pct(row.net_return)}</td>
                      <td>{pct(row.average_daily_turnover)}</td>
                      <td>{row.cost_yuan.toFixed(2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableScroll>
          </Disclosure>
        )}
        <Disclosure label="最近成交">
          <TableScroll label="实际成交账本">
            <table className="data-table alpha-lab-table">
              <thead>
                <tr>
                  <th>交易日</th>
                  <th>证券</th>
                  <th>方向</th>
                  <th>成交金额</th>
                  <th>费用</th>
                </tr>
              </thead>
              <tbody>
                {selected.trades
                  .slice(-12)
                  .reverse()
                  .map((trade, index) => (
                    <tr key={index}>
                      <td>{trade.date ?? "—"}</td>
                      <td>{trade.instrument ?? "—"}</td>
                      <td>
                        {trade.side === "buy"
                          ? "买入"
                          : trade.side === "sell"
                            ? "卖出"
                            : (trade.side ?? "—")}
                      </td>
                      <td>
                        {trade.value?.toLocaleString(undefined, {
                          maximumFractionDigits: 2,
                        }) ?? "—"}
                      </td>
                      <td>{trade.cost?.toFixed(2) ?? "—"}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </TableScroll>
        </Disclosure>
      </Section>
    </>
  );
}
