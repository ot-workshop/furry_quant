import { useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Collapse,
  Descriptions,
  Flex,
  Form,
  Progress,
  Typography,
} from "antd";
import { PlayCircleOutlined, SwapOutlined } from "@ant-design/icons";
import { describeError, newIdempotencyKey } from "../api/http";
import {
  researchApi,
  type ResearchOptions,
  type ResearchRequest,
} from "../api/research";
import {
  strategyApi,
  type RunChoice,
  type StrategyDetail,
} from "../api/strategies";
import { navigate, paths } from "../app/routes";
import { ResearchSummary } from "../components/tasks";
import { AppLink, Resource, Section } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import {
  checkDates,
  dataRange,
  earliestStart,
  formFromRequest,
  frequencyLabel,
} from "../research/form";
import { BacktestPeriod } from "../research/sections/BacktestSection";
import {
  factorConfigLabel,
  formatMoney,
  formatPercent,
  formatWeight,
} from "../utils/format";

function FactorWeights({ request }: { request: ResearchRequest }) {
  const policy = request.allocation;
  return (
    <Section
      title="因子与权重"
      description={policy ? "初始权重及允许范围" : "固定权重"}
    >
      <Flex vertical gap={16}>
        {request.factors.map((f) => {
          const id = f.id ?? f.name;
          const limits = policy?.limits[id];
          const saved = f.saved_formula;
          return (
            <Flex vertical key={id} gap={4}>
              <Flex justify="space-between" gap={8} wrap align="center">
                {saved ? (
                  <AppLink to={paths.formulaResearch(saved.id, saved.revision)}>
                    {factorConfigLabel(f)}
                  </AppLink>
                ) : (
                  <Typography.Text strong>
                    {factorConfigLabel(f)}
                  </Typography.Text>
                )}
                <Typography.Text strong>
                  {formatWeight(f.weight)}
                </Typography.Text>
              </Flex>
              <Progress
                size="small"
                percent={f.weight * 100}
                showInfo={false}
              />
              {policy && (
                <Typography.Text type="secondary">
                  {frequencyLabel[limits?.frequency ?? policy.frequency]}调权 ·{" "}
                  {formatWeight(limits?.minimum ?? 0)} 至{" "}
                  {formatWeight(
                    limits?.maximum ?? policy.rules.maximum_weight ?? 1,
                  )}
                </Typography.Text>
              )}
            </Flex>
          );
        })}
        {policy && (
          <Descriptions
            size="small"
            column={{ xs: 1, md: 2 }}
            items={[
              {
                key: "window",
                label: "训练窗口",
                children: policy.rules.window_sessions + " 日",
              },
              {
                key: "horizon",
                label: "持有期",
                children: policy.holding_sessions + " 日",
              },
              {
                key: "min",
                label: "最少有效样本",
                children:
                  policy.rules.minimum_common_days +
                  " 日 · " +
                  policy.rules.minimum_common_stocks +
                  " 只",
              },
              {
                key: "move",
                label: "单次最大变化",
                children: formatPercent(policy.rules.maximum_change),
              },
              {
                key: "half",
                label: "半衰期",
                children: policy.rules.half_life + " 日",
              },
              {
                key: "smooth",
                label: "平滑系数",
                children: policy.rules.smoothing,
              },
              {
                key: "static",
                label: "静态权重占比",
                children: formatPercent(policy.rules.static_share),
              },
              {
                key: "start",
                label: "调权起点",
                children: policy.weight_start ?? "随回测开始",
              },
              ...(policy.holdout_start
                ? [
                    {
                      key: "cut",
                      label: "留出起点",
                      children: policy.holdout_start,
                    },
                  ]
                : []),
            ]}
          />
        )}
      </Flex>
    </Section>
  );
}

function Settings({ request }: { request: ResearchRequest }) {
  const { backtest: b, evaluation: e, data } = request;
  const version =
    data.mode === "snapshot" ? data.snapshot_id : data.warehouse_id;
  const codes = data.mode === "index_warehouse" ? null : data.codes;
  const fee =
    b.cost_mode === "itemized"
      ? `佣金 ${formatPercent(b.commission_rate, 3)} · 过户费 ${formatPercent(b.transfer_fee_rate, 3)} · 印花税 ${b.tax_mode === "historical" ? "历史税率" : formatPercent(b.stamp_tax_rate, 3)}`
      : `买入 ${formatPercent(b.open_cost, 3)} · 卖出 ${formatPercent(b.close_cost, 3)}`;
  return (
    <Section title="保存的研究配置">
      <ResearchSummary request={request} />
      <Descriptions
        size="small"
        column={{ xs: 1, md: 2 }}
        items={[
          {
            key: "risk",
            label: "股票仓位",
            children: formatPercent(b.risk_degree),
          },
          { key: "drop", label: "每次最多替换", children: b.n_drop + " 只" },
          { key: "fee", label: "交易费用", children: fee, span: 2 },
          { key: "min", label: "最低费用", children: formatMoney(b.min_cost) },
          {
            key: "impact",
            label: "冲击成本",
            children: formatPercent(b.impact_cost, 3),
          },
          {
            key: "rate",
            label: "年化无风险利率",
            children: formatPercent(b.risk_free_rate),
          },
          {
            key: "horizon",
            label: "评估持有期",
            children: e.horizons.join("、") + " 日",
          },
          {
            key: "groups",
            label: "分组",
            children: e.auto_max_groups
              ? `自动 · 最多 ${e.auto_max_groups} 组`
              : e.percentiles
                ? "分位 " + e.percentiles.join("%、") + "%"
                : e.groups + " 组",
          },
          {
            key: "minN",
            label: "IC 最少样本",
            children: e.min_cross_section + " 只",
          },
        ]}
      />
      <Collapse
        ghost
        size="small"
        items={[
          {
            key: "data",
            label: "数据版本与股票池",
            children: (
              <Descriptions
                size="small"
                column={1}
                styles={{ content: { overflowWrap: "anywhere" } }}
                items={[
                  { key: "version", label: "行情版本", children: version },
                  {
                    key: "financial",
                    label: "财务版本",
                    children: request.financials?.version ?? "未绑定",
                  },
                  {
                    key: "industry",
                    label: "行业版本",
                    children:
                      request.neutralization?.industry_version ?? "未绑定",
                  },
                  ...(codes
                    ? [
                        {
                          key: "codes",
                          label: "股票代码",
                          children: (
                            <Typography.Paragraph
                              ellipsis={{
                                rows: 3,
                                expandable: true,
                                symbol: "展开",
                              }}
                            >
                              {codes.join("、")}
                            </Typography.Paragraph>
                          ),
                        },
                      ]
                    : []),
                  ...(data.filters
                    ? [
                        {
                          key: "market",
                          label: "市值范围",
                          children: `${data.filters.min_market_cap ?? "不限"} 至 ${data.filters.max_market_cap ?? "不限"}`,
                        },
                        {
                          key: "amount",
                          label: "最低日均成交额",
                          children: `${data.filters.min_avg_amount ?? "不限"} · ${data.filters.amount_window} 日`,
                        },
                        {
                          key: "industries",
                          label: "行业",
                          children:
                            data.filters.industries?.join("、") || "不限",
                        },
                      ]
                    : []),
                ]}
              />
            ),
          },
        ]}
      />
    </Section>
  );
}

function RunForm({
  strategy,
  options,
  latest,
}: {
  strategy: StrategyDetail;
  options: ResearchOptions;
  latest: boolean;
}) {
  const [form, setForm] = useState(
    () => formFromRequest(strategy.request, options).form,
  );
  const [pending, setPending] = useState<RunChoice["mode"] | null>(null);
  const [failure, setFailure] = useState("");
  const receipt = useRef<{ fingerprint: string; key: string } | null>(null);
  const errors: string[] = [];
  if (!dataRange(form, options))
    errors.push("原行情版本当前不可用，请核对数据管理中的版本。");
  checkDates(
    form,
    options,
    form.start,
    form.end,
    errors,
    Math.max(...form.horizons),
  );
  async function run(mode: RunChoice["mode"]) {
    if (pending || errors.length) return;
    const choice = { mode, start: form.start, end: form.end };
    const fingerprint = JSON.stringify(choice);
    if (receipt.current?.fingerprint !== fingerprint)
      receipt.current = { fingerprint, key: newIdempotencyKey("strategy-run") };
    setPending(mode);
    setFailure("");
    try {
      const task = await strategyApi.run(strategy, choice, receipt.current.key);
      receipt.current = null;
      navigate(paths.tasks(task.id));
    } catch (e) {
      setFailure(describeError(e));
    } finally {
      setPending(null);
    }
  }
  const disabled = !!pending || !!errors.length;
  return (
    <Flex vertical gap={12}>
      <Form layout="vertical">
        <BacktestPeriod
          form={form}
          options={options}
          earliest={earliestStart(form, options)}
          update={(patch) => {
            setForm((prev) => ({ ...prev, ...patch }));
            setFailure("");
          }}
          fixedBenchmark={form.benchmark}
        />
      </Form>
      <Typography.Text type="secondary">
        只调整本次回测区间。公式、权重规则、数据版本和费用沿用第{" "}
        {strategy.revision} 版。
      </Typography.Text>
      {errors.length > 0 && (
        <Alert type="warning" showIcon title={errors.join(" ")} />
      )}
      {failure && <Alert type="error" showIcon title={failure} />}
      <Button
        type="primary"
        icon={<PlayCircleOutlined />}
        loading={pending === "single"}
        disabled={disabled}
        onClick={() => void run("single")}
      >
        提交策略回测
      </Button>
      {strategy.request.allocation ? (
        <>
          <Button
            icon={<SwapOutlined />}
            disabled={disabled}
            loading={pending === "comparison"}
            onClick={() => void run("comparison")}
          >
            固定与动态权重对照
          </Button>
          <Typography.Text type="secondary">
            同一组因子和初始权重，分别运行固定与动态两个账户。
          </Typography.Text>
        </>
      ) : (
        latest &&
        options.allocation && (
          <AppLink
            to={paths.editStrategy(strategy.id, strategy.revision, true)}
          >
            配置动态权重并创建新版本
          </AppLink>
        )
      )}
    </Flex>
  );
}

export default function StrategyConfiguration({
  strategy,
  latest,
}: {
  strategy: StrategyDetail;
  latest: boolean;
}) {
  const options = useApiResource((signal) => researchApi.options(signal), []);
  return (
    <>
      <div className="grid-2" style={{ alignItems: "start" }}>
        <FactorWeights request={strategy.request} />
        <Card title="运行此版本">
          <Resource state={options}>
            {(value) => (
              <RunForm strategy={strategy} options={value} latest={latest} />
            )}
          </Resource>
        </Card>
      </div>
      <Settings request={strategy.request} />
    </>
  );
}
