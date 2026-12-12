import { Card, Flex, Table, Tag, Typography } from "antd";
import type { BacktestDetail } from "../types";
import { Chart } from "./charts";
import { allocationFrequency, frequencyLabel } from "../research/form";

type AllocationResultData = NonNullable<BacktestDetail["allocation"]>;
export function AllocationResult({ data }: { data: AllocationResultData }) {
  const { periods, policy, initial_weights } = data;
  const keys = Object.keys(initial_weights);
  const clock = allocationFrequency(policy, keys);
  const name = (key: string) => data.labels?.[key] ?? key;
  const percent = (v: number) => +(v * 100).toFixed(2) + "%";
  return (
    <Card
      title="动态权重"
      extra={
        <Tag color="blue">
          {clock}调权 · {periods.length} 期 ·{" "}
          {policy.holdout_start ? "严格留出" : "滚动回放"}
        </Tag>
      }
    >
      <Flex vertical gap={12}>
        <Typography.Text type="secondary">
          各期按生效日展示，股票按回测调仓周期交易。
          {policy.holdout_start
            ? "仅使用 " +
              policy.holdout_start +
              " 之前已兑现的收益，留出期内按既定目标逐步调权。"
            : "仅使用调权时已兑现的收益。"}
          单次最多变动 {+(policy.rules.maximum_change * 100).toFixed(2)}{" "}
          个百分点。
        </Typography.Text>
        <Chart
          height={290}
          ariaLabel="各期因子权重"
          deps={[data]}
          build={(palette) => ({
            color: palette.series,
            textStyle: { color: palette.text },
            grid: { top: 58, bottom: 42, left: 56, right: 24 },
            legend: { type: "scroll" },
            tooltip: {
              trigger: "axis",
              valueFormatter: (v) => String(v) + "%",
            },
            xAxis: {
              type: "category",
              data: periods.map((p) => p.first_execution),
            },
            yAxis: {
              type: "value",
              axisLabel: { formatter: "{value}%" },
              min: 0,
            },
            series: keys.map((key) => ({
              name: name(key),
              type: "line",
              step: "end",
              showSymbol: periods.length < 3,
              data: periods.map((p) => +(p.weights[key] * 100).toFixed(2)),
            })),
          })}
        />
        <Table<AllocationResultData["periods"][number]>
          size="small"
          rowKey="first_execution"
          pagination={{ pageSize: 8, showSizeChanger: false }}
          scroll={{ x: "max-content" }}
          dataSource={periods}
          columns={[
            { title: "生效日", dataIndex: "first_execution", fixed: "left" },
            {
              title: "证据截止",
              render: (_, row) => row.training_evidence_cutoff_at.slice(0, 10),
            },
            { title: "有效天数", dataIndex: "valid_signal_days" },
            ...keys.map((key) => ({
              title: name(key),
              key,
              render: (
                _: unknown,
                row: AllocationResultData["periods"][number],
              ) => (
                <span>
                  {percent(row.weights[key])}
                  {!row.due.includes(key) ? " · 锁定" : ""}
                </span>
              ),
            })),
            {
              title: "调权依据",
              render: (_, row) =>
                row.fallback_reason === "insufficient_common_days"
                  ? "样本不足"
                  : row.fallback_reason
                    ? "无正 ICIR"
                    : row.due.length < 2
                      ? "单项到期，维持"
                      : "Rank ICIR",
            },
          ]}
          expandable={{
            expandedRowRender: (row) => (
              <Table
                size="small"
                pagination={false}
                rowKey="key"
                dataSource={keys.map((key) => ({ key }))}
                columns={[
                  { title: "因子", render: (_, r) => name(r.key) },
                  {
                    title: "周期",
                    render: (_, r) =>
                      frequencyLabel[
                        policy.limits[r.key].frequency ?? policy.frequency
                      ],
                  },
                  {
                    title: "上下限",
                    render: (_, r) =>
                      percent(policy.limits[r.key].minimum ?? 0) +
                      " – " +
                      percent(policy.limits[r.key].maximum ?? 1),
                  },
                  {
                    title: "初始",
                    render: (_, r) => percent(initial_weights[r.key]),
                  },
                  {
                    title: "上期",
                    render: (_, r) => percent(row.previous_weights[r.key]),
                  },
                  {
                    title: "Rank IC 均值",
                    render: (_, r) =>
                      row.statistics[r.key].mean_rank_ic?.toFixed(4) ?? "—",
                  },
                  {
                    title: "ICIR",
                    render: (_, r) =>
                      row.statistics[r.key].icir?.toFixed(4) ?? "—",
                  },
                ]}
              />
            ),
          }}
        />
      </Flex>
    </Card>
  );
}
