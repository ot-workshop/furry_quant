import { Alert, Button, Card, Flex, Input, InputNumber, Select } from "antd";
import type {
  MonthlyWeightOption,
  MonthlyWeightRequest,
} from "../api/research";
import "./monthlyWeightResearch.css";

export const MONTHLY_WEIGHT_LABEL = "月度动态权重（合成试验）";

export default function MonthlyWeightResearch({
  option,
  request,
  onChange,
  onSubmit,
  submitting,
  error,
}: {
  option: MonthlyWeightOption | undefined;
  request: Pick<MonthlyWeightRequest, "name" | "backtest">;
  onChange: (request: Pick<MonthlyWeightRequest, "name" | "backtest">) => void;
  onSubmit: (request: MonthlyWeightRequest) => void;
  submitting: boolean;
  error: string | null;
}) {
  const sample = option?.sample;
  if (!sample)
    return (
      <Alert
        type="info"
        showIcon
        title={
          option?.reason ?? "月度动态权重需要已登记的冻结合成样例和时点证据"
        }
      />
    );

  const backtest = { ...sample.backtest, ...request.backtest };
  const valid =
    request.name.trim().length > 0 &&
    backtest.initial_cash > 0 &&
    Number.isInteger(backtest.topk) &&
    backtest.topk >= 2 &&
    backtest.topk <= sample.stock_count &&
    Number.isInteger(backtest.n_drop) &&
    backtest.n_drop >= 0 &&
    backtest.n_drop <= backtest.topk;
  const update = (next: MonthlyWeightRequest["backtest"]) =>
    onChange({ ...request, backtest: { ...request.backtest, ...next } });

  return (
    <Card title={MONTHLY_WEIGHT_LABEL}>
      <Flex vertical gap={12}>
        <div>
          冻结合成行情 · {sample.stock_count} 只股票 · {sample.trading_days}{" "}
          个交易日
          <br />
          {sample.start} 至 {sample.end}
        </div>
        <div>
          20 日动量（高值优先）和 10 日波动（低值优先）。
          每月用决策截止前可用的历史样本计算权重。共同有效训练日不足，或两项平均
          Rank IC 均无正值时，动量与波动权重回退到 4/7 和 3/7。
        </div>
        <div>
          规则 {sample.rule_version} · 样例行情 {sample.history_start} 至{" "}
          {sample.history_end}
        </div>
        <div className="monthly-weight-controls">
          <label>
            研究名称
            <Input
              maxLength={80}
              value={request.name}
              onChange={(event) =>
                onChange({ ...request, name: event.target.value })
              }
            />
          </label>
          <label>
            初始资金（元）
            <InputNumber
              min={1}
              value={backtest.initial_cash}
              onChange={(value) => update({ initial_cash: value ?? 0 })}
            />
          </label>
          <label>
            持股数
            <InputNumber
              min={2}
              max={sample.stock_count}
              precision={0}
              value={backtest.topk}
              onChange={(value) => update({ topk: value ?? 0 })}
            />
          </label>
          <label>
            每次换出上限
            <InputNumber
              min={0}
              max={backtest.topk}
              precision={0}
              value={backtest.n_drop}
              onChange={(value) => update({ n_drop: value ?? 0 })}
            />
          </label>
          <label htmlFor="monthly-rebalance">
            调仓频率
            <Select
              id="monthly-rebalance"
              value={backtest.rebalance_frequency}
              options={[
                { label: "日度", value: "daily" },
                { label: "月度", value: "monthly" },
              ]}
              onChange={(rebalance_frequency) =>
                update({ rebalance_frequency })
              }
            />
          </label>
          <label htmlFor="monthly-cost">
            费用模式
            <Select
              id="monthly-cost"
              value={backtest.cost_mode}
              options={[
                { label: "分项费用", value: "itemized" },
                { label: "综合费率", value: "legacy" },
              ]}
              onChange={(cost_mode) => update({ cost_mode })}
            />
          </label>
        </div>
        {error && (
          <Alert type="error" showIcon title="提交失败" description={error} />
        )}
        <Flex>
          <Button
            type="primary"
            disabled={!valid}
            loading={submitting}
            onClick={() =>
              onSubmit({
                ...request,
                weight_mode: "monthly",
                sample_id: sample.id,
              })
            }
          >
            提交研究
          </Button>
        </Flex>
      </Flex>
    </Card>
  );
}
