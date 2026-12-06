import { useId } from "react";
import { Alert, Button, Card, Flex, Input, Select, Typography } from "antd";
import type {
  MonthlyWeightOption,
  MonthlyWeightRequest,
} from "../api/research";
import "./monthlyWeightResearch.css";

export const MONTHLY_WEIGHT_LABEL = "月度动态权重（合成试验）";

type NumericField = "initial_cash" | "topk" | "n_drop";
type BacktestOverrides = NonNullable<MonthlyWeightRequest["backtest"]>;

export type MonthlyWeightDraft = {
  name: string;
  backtest?: Omit<BacktestOverrides, NumericField> &
    Partial<Record<NumericField, number | null>>;
};

export default function MonthlyWeightResearch({
  option,
  request,
  onChange,
  onSubmit,
  submitting,
  error,
}: {
  option: MonthlyWeightOption | undefined;
  request: MonthlyWeightDraft;
  onChange: (request: MonthlyWeightDraft) => void;
  onSubmit: (request: MonthlyWeightRequest) => void;
  submitting: boolean;
  error: string | null;
}) {
  const id = useId();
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
  const { initial_cash, topk, n_drop } = backtest;
  const validTopk =
    topk !== null &&
    Number.isInteger(topk) &&
    topk >= 2 &&
    topk <= sample.stock_count;
  const nameError = request.name.trim() ? null : "请输入研究名称。";
  const numericFields = [
    {
      key: "initial_cash",
      label: "初始资金（元）",
      min: 0,
      max: undefined,
      step: "any",
      error:
        initial_cash === null || !(initial_cash > 0)
          ? "请输入大于 0 元的初始资金。"
          : null,
    },
    {
      key: "topk",
      label: "持股数",
      min: 2,
      max: sample.stock_count,
      step: 1,
      error: validTopk
        ? null
        : `请输入 2 至 ${sample.stock_count} 之间的整数。`,
    },
    {
      key: "n_drop",
      label: "每次换出上限",
      min: 0,
      max: validTopk ? topk : undefined,
      step: 1,
      error:
        n_drop === null ||
        !Number.isInteger(n_drop) ||
        n_drop < 0 ||
        (validTopk && n_drop > topk)
          ? "请输入 0 至持股数之间的整数。"
          : null,
    },
  ] as const;
  const errors = [
    ...(nameError ? [`${id}-name-error`] : []),
    ...numericFields
      .filter(({ error }) => error)
      .map(({ key }) => `${id}-${key}-error`),
  ];
  const update = (next: MonthlyWeightDraft["backtest"]) =>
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
          <div className="monthly-weight-field">
            <label htmlFor={`${id}-name`}>研究名称</label>
            <Input
              id={`${id}-name`}
              maxLength={80}
              value={request.name}
              aria-invalid={Boolean(nameError)}
              aria-describedby={nameError ? `${id}-name-error` : undefined}
              status={nameError ? "error" : undefined}
              onChange={(event) =>
                onChange({ ...request, name: event.target.value })
              }
            />
            {nameError && (
              <Typography.Text
                id={`${id}-name-error`}
                type="danger"
                role="status"
              >
                {nameError}
              </Typography.Text>
            )}
          </div>
          {numericFields.map(
            ({ key, label, min, max, step, error: reason }) => (
              <div key={key} className="monthly-weight-field">
                <label htmlFor={`${id}-${key}`}>{label}</label>
                <Input
                  id={`${id}-${key}`}
                  type="number"
                  min={min}
                  max={max}
                  step={step}
                  value={backtest[key] ?? ""}
                  aria-invalid={Boolean(reason)}
                  aria-describedby={reason ? `${id}-${key}-error` : undefined}
                  status={reason ? "error" : undefined}
                  onChange={(event) => {
                    const value = event.target.valueAsNumber;
                    update({ [key]: Number.isFinite(value) ? value : null });
                  }}
                />
                {reason && (
                  <Typography.Text
                    id={`${id}-${key}-error`}
                    type="danger"
                    role="status"
                  >
                    {reason}
                  </Typography.Text>
                )}
              </div>
            ),
          )}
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
            disabled={errors.length > 0}
            aria-describedby={errors.length ? errors.join(" ") : undefined}
            loading={submitting}
            onClick={() => {
              if (errors.length > 0) return;
              const { initial_cash, topk, n_drop, ...overrides } =
                request.backtest ?? {};
              onSubmit({
                name: request.name,
                weight_mode: "monthly",
                sample_id: sample.id,
                backtest: {
                  ...overrides,
                  ...(initial_cash != null && { initial_cash }),
                  ...(topk != null && { topk }),
                  ...(n_drop != null && { n_drop }),
                },
              });
            }}
          >
            提交研究
          </Button>
        </Flex>
      </Flex>
    </Card>
  );
}
