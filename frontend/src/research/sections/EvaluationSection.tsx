import {
  Collapse,
  Form,
  Input,
  InputNumber,
  Segmented,
  Select,
  Space,
  Typography,
} from "antd";
import {
  type FormState,
  poolSize,
  suggestedGroups,
  percentileCuts,
} from "../form";
import type { ResearchOptions } from "../../api/research";
import type { Update } from "./types";
export function EvaluationSection({
  form,
  update,
  options,
}: {
  options: ResearchOptions;
  form: FormState;
  update: Update;
}) {
  const size = poolSize(form, options);
  const auto = form.grouping === "auto";
  const percentiles = form.grouping === "percentile";
  const n = auto
    ? suggestedGroups(size, form.autoMaxGroups)
    : percentiles
      ? percentileCuts(form.percentileText).length + 1
      : form.groups;
  const summary = auto
    ? size
      ? `自动 · 预计 ${n} 组`
      : "自动分组"
    : `${percentiles ? "头部分位" : "手动"} · ${n} 组`;
  return (
    <Collapse
      items={[
        {
          key: "evaluation",
          label: (
            <Space>
              <Typography.Text strong>5. 因子评估</Typography.Text>
              <Typography.Text type="secondary" style={{ fontSize: 13 }}>
                持有期 {form.horizons.join("、")} 日 · {summary}
              </Typography.Text>
            </Space>
          ),
          children: (
            <Form layout="vertical">
              <div className="grid-3">
                <Form.Item
                  label="年化无风险利率"
                  tooltip="用于夏普比率计算，不改变账户净值。"
                >
                  <InputNumber
                    aria-label="年化无风险利率"
                    min={0}
                    max={99.9999}
                    step={0.1}
                    suffix="%"
                    value={form.riskFreeRate}
                    onChange={(v) => update({ riskFreeRate: v ?? 0 })}
                  />
                </Form.Item>
                <Form.Item
                  label="评估持有期（交易日）"
                  tooltip="只用于计算 IC 与分组收益，不影响回测"
                >
                  <Select
                    mode="tags"
                    value={form.horizons.map(String)}
                    onChange={(values: string[]) =>
                      update({
                        horizons: values
                          .map(Number)
                          .filter((n) => Number.isInteger(n) && n > 0),
                      })
                    }
                    options={[1, 5, 10, 20].map((n) => ({
                      value: String(n),
                      label: `${n} 日`,
                    }))}
                    tokenSeparators={[",", " ", "，"]}
                  />
                </Form.Item>

                <Form.Item
                  label="最少有效股票数"
                  tooltip="IC 和相关性使用此门槛。分组另需有效股票数不少于组数。"
                >
                  <InputNumber
                    min={3}
                    value={form.minCrossSection}
                    onChange={(v) =>
                      update({ minCrossSection: Number(v ?? 3) })
                    }
                    style={{ width: "100%" }}
                  />
                </Form.Item>
              </div>
              <div className="grid-3">
                <Form.Item label="分组方式">
                  <Segmented<FormState["grouping"]>
                    options={[
                      { value: "auto", label: "自动" },
                      { value: "manual", label: "手动" },
                      { value: "percentile", label: "头部分位" },
                    ]}
                    value={form.grouping}
                    onChange={(grouping) => update({ grouping })}
                  />
                </Form.Item>
                {percentiles ? (
                  <Form.Item
                    label="从高分端起的分位边界（%）"
                    tooltip="例如 1, 5, 10，依次观察前 1%、1% 至 5%、5% 至 10% 和其余股票。"
                  >
                    <Input
                      aria-label="分位边界"
                      autoComplete="off"
                      value={form.percentileText}
                      onChange={(e) =>
                        update({ percentileText: e.target.value })
                      }
                    />
                  </Form.Item>
                ) : (
                  <Form.Item
                    label={auto ? "自动分组上限" : "分组数"}
                    tooltip={
                      auto
                        ? "默认上限为 10，可改大或改小。100 只起分 5 组，300 只起至少建议 10 组，大股票池按约每 50 只一组估算，再应用上限。"
                        : "分组数可超过 10，结果每页展示最多 10 组。"
                    }
                  >
                    <InputNumber
                      aria-label={auto ? "自动分组上限" : "分组数"}
                      min={2}
                      value={auto ? form.autoMaxGroups : form.groups}
                      onChange={(v) =>
                        update(
                          auto
                            ? { autoMaxGroups: v ?? 10 }
                            : { groups: v ?? 2 },
                        )
                      }
                      style={{ width: "100%" }}
                    />
                  </Form.Item>
                )}
                <Form.Item label="预计分布">
                  <Typography.Text strong>
                    {size && size < Math.max(n, form.minCrossSection)
                      ? "当前样本不足"
                      : size && n >= 2
                        ? `${n} 组${percentiles ? "" : ` · 每组约 ${Math.floor(size / n)} 只`}`
                        : "待选择股票池"}
                  </Typography.Text>
                </Form.Item>
              </div>
              <Typography.Paragraph
                type="secondary"
                style={{ marginBottom: 0 }}
              >
                {auto
                  ? "按股票池规模预估。实际按首个达标信号日的可评分股票数确定，分段比较沿用训练段的组数。"
                  : percentiles
                    ? "分位从高分端起算，Q1 仍为低分组。同分股票不拆开，空组保留。"
                    : "按因子分数从低到高分组，同分股票不拆开。"}
                {n > form.minCrossSection &&
                  ` 有效股票少于 ${n} 只时跳过当日分组，IC 仍按原门槛计算。`}{" "}
                分组收益不扣交易费，不改变回测持仓。
              </Typography.Paragraph>
            </Form>
          ),
        },
      ]}
    />
  );
}
