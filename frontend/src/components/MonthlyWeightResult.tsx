import { Card, Descriptions, Flex, Typography } from "antd";
import type { MonthlyWeightResult as MonthlyWeightData } from "../types";
import { formatDateTime, formatPercent } from "../utils/format";
import { MonoId } from "./ui";

const FALLBACK = {
  insufficient_common_days: "共同有效训练日不足",
  zero_positive_rank_ic: "两个因子的平均 Rank IC 均无正值",
};

export function MonthlyWeightResult({ result }: { result: MonthlyWeightData }) {
  return (
    <Card title="月度动态权重（合成试验）">
      <Flex vertical gap={16}>
        {result.months.map((month) => {
          const change = result.weight_switch_topk.find(
            (item) => item.month === month.month,
          );
          return (
            <section key={month.month}>
              <Typography.Title level={5}>{month.month}</Typography.Title>
              <Descriptions
                size="small"
                column={{ xs: 1, lg: 2 }}
                items={[
                  {
                    key: "date",
                    label: "生效日",
                    children: month.first_execution,
                  },
                  {
                    key: "cutoff",
                    label: "该月决策截止",
                    children: formatDateTime(month.cutoff_at),
                  },
                  {
                    key: "seal",
                    label: "训练证据封存",
                    children: formatDateTime(month.training_evidence_cutoff_at),
                  },
                  {
                    key: "days",
                    label: "共同有效训练日",
                    children: month.valid_signal_days,
                  },
                  {
                    key: "weights",
                    label: "实际权重",
                    children: `动量 ${formatPercent(month.weights.momentum, 6)} · 波动 ${formatPercent(month.weights.volatility, 6)}`,
                  },
                  {
                    key: "fallback",
                    label: "静态回退",
                    children: month.fallback_reason
                      ? FALLBACK[month.fallback_reason]
                      : "无",
                  },
                  {
                    key: "cost",
                    label: "费用",
                    children: `${month.cost_yuan.toFixed(2)} 元`,
                  },
                  {
                    key: "turnover",
                    label: "日均换手",
                    children: formatPercent(month.average_daily_turnover),
                  },
                  {
                    key: "topk",
                    label: "同截面 TopK 变化",
                    children: change
                      ? `换入 ${change.added.join("、") || "—"} · 换出 ${change.removed.join("、") || "—"}`
                      : "—",
                  },
                ]}
              />
            </section>
          );
        })}
        <Descriptions
          size="small"
          column={1}
          items={[
            {
              key: "version",
              label: "规则版本",
              children: result.rule_version,
            },
            {
              key: "plan",
              label: "封存计划",
              children: <MonoId value={result.plan_id} />,
            },
            {
              key: "snapshot",
              label: "行情清单摘要",
              children: <MonoId value={result.snapshot_sha256} />,
            },
            {
              key: "evidence",
              label: "时点原件摘要",
              children: <MonoId value={result.availability_sha256} />,
            },
            {
              key: "signals",
              label: "实际信号摘要",
              children: <MonoId value={result.signal_sha256} />,
            },
          ]}
        />
      </Flex>
    </Card>
  );
}
