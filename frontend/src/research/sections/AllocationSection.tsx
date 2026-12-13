import {
  Alert,
  Button,
  Card,
  Flex,
  Form,
  Input,
  InputNumber,
  Segmented,
  Radio,
  Table,
  Typography,
} from "antd";
import type {
  Allocation,
  FactorLimit,
  ResearchOptions,
  WeightFrequency,
} from "../../api/research";
import { Disclosure } from "../../components/Disclosure";
import {
  poolSize,
  frequencyLabel,
  tradingDates,
  poolCapabilities,
  type FormState,
} from "../form";
const frequencies = Object.entries(frequencyLabel).map(([value, label]) => ({
  value,
  label,
}));
interface LimitRow {
  key: string;
  label: string;
  initial: number;
}

export function FactorLimits({
  rows,
  value = {},
  onChange,
  cap = 1,
}: {
  rows: LimitRow[];
  value?: Record<string, FactorLimit>;
  onChange?: (value: Record<string, FactorLimit>) => void;
  cap?: number;
}) {
  const change = (key: string, item: FactorLimit) =>
    onChange?.({ ...value, [key]: { ...value[key], ...item } });
  const bound = (row: LimitRow, field: "minimum" | "maximum") => {
    const min = field === "minimum",
      current = value[row.key]?.[field] ?? (min ? 0 : cap);
    return (
      <InputNumber
        aria-label={row.label + (min ? "下限" : "上限")}
        min={0}
        max={100}
        step={1}
        precision={2}
        suffix="%"
        autoComplete="off"
        status={
          (min ? current > row.initial : current < row.initial) || current > cap
            ? "error"
            : undefined
        }
        value={current * 100}
        onChange={(next) =>
          change(row.key, { [field]: next == null ? undefined : next / 100 })
        }
      />
    );
  };
  return (
    <Flex vertical gap={8}>
      <Table<LimitRow>
        size="small"
        pagination={false}
        scroll={{ x: 655 }}
        dataSource={rows}
        locale={{ emptyText: "请先启用因子" }}
        columns={[
          { title: "因子", dataIndex: "label" },
          {
            title: "初始",
            width: 76,
            render: (_, row) => +(row.initial * 100).toFixed(2) + "%",
          },
          {
            title: "下限",
            width: 115,
            render: (_, row) => bound(row, "minimum"),
          },
          {
            title: "上限",
            width: 115,
            render: (_, row) => bound(row, "maximum"),
          },
          {
            title: "调权周期",
            width: 245,
            render: (_, row) => (
              <Segmented
                aria-label={row.label + "调权周期"}
                options={[{ label: "跟随", value: "inherit" }, ...frequencies]}
                value={value[row.key]?.frequency ?? "inherit"}
                onChange={(v) =>
                  change(row.key, {
                    frequency:
                      v === "inherit" ? undefined : (v as WeightFrequency),
                  })
                }
              />
            ),
          },
        ]}
      />
      <Typography.Text type="secondary">
        跟随统一周期，或为因子单独指定周期。未到期的权重锁定，只有一个因子可调时保持原权重。上下限相同可锁定因子。
      </Typography.Text>
    </Flex>
  );
}

export function HoldingPeriod({
  value,
  onChange,
  name,
}: {
  value?: number;
  onChange?: (value: number) => void;
  name?: string;
}) {
  return (
    <Form.Item
      name={name}
      label="收益标签持有期"
      tooltip="信号日后的首个交易日开盘买入，持有指定交易日后按开盘价计算收益。"
    >
      <InputNumber<number>
        autoComplete="off"
        style={{ width: "100%" }}
        min={1}
        max={252}
        precision={0}
        aria-label="收益标签持有期"
        value={value}
        suffix="交易日"
        onChange={(v) => onChange?.(v ?? 1)}
      />
    </Form.Item>
  );
}

export function WeightMode({
  dynamic,
  onChange,
}: {
  dynamic: boolean;
  onChange: (value: boolean) => void;
}) {
  return (
    <Radio.Group
      aria-label="因子权重模式"
      optionType="button"
      buttonStyle="solid"
      value={dynamic ? "dynamic" : "fixed"}
      onChange={(event) => onChange(event.target.value === "dynamic")}
      options={[
        { label: "固定权重", value: "fixed" },
        { label: "动态权重", value: "dynamic" },
      ]}
    />
  );
}

export function AllocationSection({
  form,
  options,
  config,
  update,
  split = false,
}: {
  split?: boolean;
  form: FormState;
  options: ResearchOptions;
  config: Allocation;
  update: (patch: Partial<FormState>) => void;
}) {
  const rows = form.factors
    .filter((row) => row.enabled)
    .map((row) => ({
      key: row.key,
      initial: row.weight / 100,
      label:
        row.savedFormula?.name ??
        (options.factor_definitions.find((d) => d.name === row.name)?.label ??
          row.name) + (row.window ? " · " + row.window + "日" : ""),
    }));
  const { rules } = config;
  const { early_allocation: earlyReason } = poolCapabilities(form, options);
  const fixedPool = !earlyReason;
  const dates = tradingDates(form, options);
  const set = (patch: Partial<Allocation>) =>
    update({ allocation: { ...config, ...patch } });
  const number = (
    key: Exclude<keyof typeof rules, "maximum_weight">,
    title: string,
    min: number,
    max: number,
    unit = "",
    scale = 1,
  ) => (
    <Form.Item label={title}>
      <InputNumber
        style={{ width: "100%" }}
        min={min}
        max={max}
        autoComplete="off"
        suffix={unit}
        precision={scale === 100 ? 2 : 0}
        aria-label={title}
        value={rules[key] * scale}
        onChange={(v) =>
          set({ rules: { ...rules, [key]: (v ?? min) / scale } })
        }
      />
    </Form.Item>
  );
  const clocks = rows.map(
    (row) => config.limits[row.key]?.frequency ?? config.frequency,
  );
  return (
    <Card
      title="动态权重"
      extra={<Typography.Text type="secondary">滚动 Rank ICIR</Typography.Text>}
    >
      <Form layout="vertical" component={false}>
        <div className="grid-3">
          <Form.Item label="统一调权周期">
            <Segmented
              block
              aria-label="统一调权周期"
              options={frequencies}
              value={config.frequency}
              onChange={(v) => set({ frequency: v as WeightFrequency })}
            />
          </Form.Item>
          {number("maximum_change", "单次最大变动", 0, 100, "个百分点", 100)}
          <HoldingPeriod
            value={config.holding_sessions}
            onChange={(v) => set({ holding_sessions: v })}
          />
        </div>
        <Flex vertical gap={16}>
          <FactorLimits
            rows={rows}
            value={config.limits}
            onChange={(limits) => set({ limits })}
          />
          {poolSize(form, options) < rules.minimum_common_stocks && (
            <Alert
              showIcon
              type="warning"
              title="股票池小于每日最少共同股票数，调权将持续使用初始权重。请在下方估计窗口中调低门槛或扩大股票池。"
            />
          )}
          {(rules.maximum_change === 0 ||
            rules.static_share === 1 ||
            rules.smoothing === 1) && (
            <Alert
              showIcon
              type="warning"
              title="当前参数会一直保持初始权重。"
            />
          )}
          {clocks.length >= 2 && new Set(clocks).size > 1 && (
            <Alert
              type="info"
              showIcon
              title="混合周期仅在至少两个因子同时到期时才能相互调配。"
            />
          )}
          {earlyReason && (
            <Typography.Text type="secondary">
              {earlyReason}。
              {config.weight_start && (
                <Button
                  size="small"
                  onClick={() => set({ weight_start: undefined })}
                >
                  清除提前调权起点
                </Button>
              )}
            </Typography.Text>
          )}
          <Disclosure label="估计窗口与证据范围">
            <div className="grid-3">
              {number("window_sessions", "训练窗口", 2, 504, "交易日")}
              {number("minimum_common_days", "最少有效天数", 2, 504, "交易日")}
              {number(
                "minimum_common_stocks",
                "每日最少共同股票",
                2,
                Math.max(2, poolSize(form, options)),
                "只",
              )}
              {number("half_life", "衰减半衰期", 1, 504, "交易日")}
              {number("static_share", "初始权重占比", 0, 100, "%", 100)}
              {number("smoothing", "沿用上期权重比例", 0, 100, "%", 100)}
              {fixedPool && (
                <Form.Item
                  label="调权历史起点（可选）"
                  tooltip="默认从回测首日调权。提前积累权重时，预热期不计入账户收益。"
                >
                  <Input
                    type="date"
                    aria-label="调权历史起点"
                    min={dates[2]}
                    max={form.start}
                    autoComplete="off"
                    value={config.weight_start ?? ""}
                    onChange={(e) =>
                      set({ weight_start: e.target.value || undefined })
                    }
                  />
                </Form.Item>
              )}
              {!split && (
                <Form.Item label="证据截止日（不含）（可选）">
                  <Input
                    type="date"
                    aria-label="证据截止日（不含）"
                    min={fixedPool ? dates[1] : form.start}
                    max={form.end}
                    autoComplete="off"
                    value={config.holdout_start ?? ""}
                    onChange={(e) =>
                      set({ holdout_start: e.target.value || undefined })
                    }
                  />
                </Form.Item>
              )}
            </div>
            <Typography.Text type="secondary">
              {split
                ? "训练段冻结方案及调权规则。验证段只用各决策时点已经兑现的收益滚动调权。"
                : "默认只使用已兑现的收益。可设置证据截止日，排除该日及以后的收益。"}
              共同样本不足或没有正 ICIR
              时，目标回到初始权重，仍受平滑、变动幅度和上下限约束。
            </Typography.Text>
          </Disclosure>
        </Flex>
      </Form>
    </Card>
  );
}
