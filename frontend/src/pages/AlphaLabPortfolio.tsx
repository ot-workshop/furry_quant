import { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Col,
  Form,
  Input,
  Row,
  Segmented,
  Space,
  Steps,
  Tag,
} from "antd";
import { SlidersOutlined } from "@ant-design/icons";
import {
  lab,
  type Frequency,
  type LabModel,
  type LabPortfolio,
  type LabTask,
  type PortfolioRequest,
} from "../api/alphaLab";
import { describeError, newIdempotencyKey, query } from "../api/http";
import { focusNavigationHeading, navigate } from "../app/routes";
import {
  FactorLimits,
  HoldingPeriod,
} from "../research/sections/AllocationSection";
import { Disclosure } from "../components/Disclosure";
import {
  ErrorState,
  Loading,
  PageHeader,
  Section,
  StatusTag,
} from "../components/ui";
import { formatDuration } from "../utils/format";
import { useApiResource } from "../hooks/useApiResource";
import {
  BacktestFields,
  DatePair,
  NumericFields,
  weightFields,
} from "./AlphaLabSettings";
import {
  backToFactorResearch,
  LabNavigation,
  portfolioUrl,
} from "./AlphaLabNavigation";
import { frequencies } from "../utils/alphaLabFormat";
import { PortfolioLedger } from "./AlphaLabLedger";

const defaultRules: Record<string, number> = {
  window_sessions: 126,
  minimum_common_days: 60,
  minimum_common_stocks: 8,
  half_life: 42,
  static_share: 0.5,
  smoothing: 0.5,
  maximum_weight: 0.35,
  maximum_change: 0.1,
};

const phases = [
  { key: "prepare", title: "核对数据" },
  { key: "factors", title: "计算因子历史" },
  { key: "backtest", title: "调权与回测" },
  { key: "publish", title: "发布报告" },
];

function PortfolioProgress({ task }: { task: LabTask }) {
  const queued = task.status === "queued";
  const summary = task.portfolio_summary;
  const elapsed = formatDuration(
    queued ? (task.created_at ?? null) : (task.started_at ?? null),
    null,
  );
  const current = phases.findIndex((item) => item.key === task.stage);
  return (
    <Section
      title="组合回测进度"
      extra={
        <Space>
          <StatusTag status={task.status} />
          {queued ? "已排队" : "已运行"} {elapsed}
        </Space>
      }
      description={
        summary
          ? `${summary.dates.join(" 至 ")} · ${summary.count} 条公式 · ${summary.variants.map((key) => frequencies[key as Frequency] ?? key).join("、")}`
          : undefined
      }
    >
      {!queued && current >= 0 && (
        <Steps size="small" current={current} items={phases} />
      )}
      <p role="status">{queued ? "等待工作进程接收任务" : task.message}</p>
      <span className="muted">每 3 秒自动刷新，完成后显示回测报告。</span>
    </Section>
  );
}
function PortfolioConfig({
  model,
  ids,
  archive,
}: {
  model: LabModel;
  ids: string[];
  archive: LabPortfolio | null;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<{ body: string; key: string } | null>(null);
  const initial: PortfolioRequest = {
    model_id: model.id,
    candidate_ids: ids,
    dates: model.plan.periods.holdout,
    evidence_policy: "pre_holdout",
    holding_sessions: archive?.holding_sessions ?? 1,
    weight_start: model.weight_start ?? model.plan.periods.validation[0],
    backtest: model.plan.backtest,
    variants: ["weekly"],
    rules: {
      ...(archive?.rules ?? defaultRules),
      maximum_weight:
        ids.length === 2
          ? 0.7
          : (archive?.rules ?? defaultRules).maximum_weight,
    },
    weights: {},
  };
  async function run(values: PortfolioRequest) {
    const plan = {
      ...initial,
      ...values,
      model_id: model.id,
      candidate_ids: ids,
      weights: Object.values(values.weights ?? {}).some(
        (value) => value != null,
      )
        ? values.weights
        : {},
    };
    if (values.limits && Object.keys(values.limits).length) {
      plan.limits = Object.fromEntries(
        ids.map((id) => [id, values.limits?.[id] ?? {}]),
      );
    }
    const body = JSON.stringify(plan);
    const key =
      request.current?.body === body
        ? request.current.key
        : newIdempotencyKey("alpha-portfolio");
    request.current = { body, key };
    setBusy(true);
    setError("");
    try {
      const result = await lab.run(plan, key);
      navigate(portfolioUrl(model.id) + query({ run: result.id }), {
        focusHeading: true,
      });
    } catch (reason) {
      setError(describeError(reason));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Section
      title="新建组合回测"
      description={`已选择 ${ids.length} 条验证期公式。各组沿用相同交易口径，仅切换因子调权方案。`}
    >
      <Form<PortfolioRequest>
        initialValues={initial}
        layout="vertical"
        autoComplete="off"
        onFinish={run}
      >
        <Row gutter={20}>
          <Col xs={24} lg={16}>
            <DatePair path={["dates"]} name="留出期" />
          </Col>
          <Col xs={24} lg={8}>
            <Form.Item
              name="variants"
              label="权重方案（可多选比较）"
              rules={[{ required: true }]}
            >
              <Checkbox.Group
                options={Object.entries(frequencies).map(([value, label]) => ({
                  value,
                  label,
                }))}
              />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item
          name="evidence_policy"
          label="动态调权证据范围"
          extra="严格留出只用留出期开始前已兑现的收益。滚动回放可使用回放期间已兑现的收益，结果应分开比较。"
        >
          <Segmented
            options={[
              { value: "pre_holdout", label: "严格留出" },
              { value: "rolling", label: "滚动回放" },
            ]}
          />
        </Form.Item>
        <Disclosure label="交易费用与持仓口径">
          <BacktestFields />
        </Disclosure>
        <Disclosure label="动态权重参数">
          <Form.Item
            name="weight_start"
            label="调权历史起点"
            extra="回测开始前先积累权重历史，净值从所选留出期开始。"
          >
            <Input type="date" autoComplete="off" />
          </Form.Item>
          <HoldingPeriod name="holding_sessions" />
          <NumericFields path={["rules"]} fields={weightFields} />
        </Disclosure>
        <Disclosure label="自定义每条公式的初始权重">
          <p className="alpha-lab-note">留空使用等权。自定义权重总和须为 1。</p>
          <NumericFields
            path={["weights"]}
            fields={ids.map((id, index) => [
              id,
              `因子 ${index + 1} · ${id.slice(-6)}`,
              0.01,
            ])}
          />
        </Disclosure>
        <Disclosure label="因子权重上下限与调权周期">
          <Form.Item noStyle shouldUpdate>
            {({ getFieldValue }) => (
              <Form.Item
                name="limits"
                extra="指定单独周期时请选择一种动态方案，可同时勾选固定权重。"
              >
                <FactorLimits
                  rows={ids.map((id, i) => ({
                    key: id,
                    label: "因子 " + (i + 1) + " · " + id.slice(-6),
                    initial: getFieldValue(["weights", id]) ?? 1 / ids.length,
                  }))}
                  cap={
                    getFieldValue(["rules", "maximum_weight"]) ??
                    initial.rules.maximum_weight
                  }
                />
              </Form.Item>
            )}
          </Form.Item>
        </Disclosure>
        {error && <Alert type="error" title={error} showIcon />}
        <Button
          style={{ marginTop: 16 }}
          type="primary"
          htmlType="submit"
          loading={busy}
          disabled={ids.length < 2}
        >
          运行 Qlib 对照
        </Button>
      </Form>
    </Section>
  );
}

export default function AlphaLabPortfolio({
  id,
  search,
}: {
  id: string;
  search: URLSearchParams;
}) {
  const [configure, setConfigure] = useState(search.get("configure") === "1");
  const [year, setYear] = useState("2026");
  const model = useApiResource((signal) => lab.model(id, signal), [id]);
  const ids = search.getAll("factor");
  const runId = search.get("run");
  const [poll, setPoll] = useState(false);
  const archived = Boolean(
    model.data?.portfolio_years.includes(year) && !runId && !ids.length,
  );
  const task = useApiResource(
    runId
      ? async (signal) => {
          const item = await lab.task(runId, signal);
          if (
            item.id !== runId ||
            item.request.formula_action !== "conditioned_alpha_portfolio" ||
            (item.request.model_id ?? item.result?.alpha_lab_model) !== id ||
            (item.result?.alpha_lab_model &&
              item.result.alpha_lab_model !== id) ||
            (item.result?.alpha_lab_portfolio &&
              item.result.alpha_lab_portfolio !== runId)
          )
            throw Error("该组合任务与所选模型不匹配");
          return item;
        }
      : null,
    [id, runId],
    { pollMs: poll ? 3000 : null, discardUnavailableData: true },
  );
  const status = task.data?.status;
  useEffect(
    () => setPoll(status === "queued" || status === "running"),
    [status],
  );
  const runs = useApiResource(
    archived
      ? (signal) => lab.archive(id, year, signal)
      : runId && task.data?.status === "succeeded"
        ? (signal) => lab.portfolio(runId, signal)
        : null,
    [id, year, archived, runId, task.data?.status],
  );
  const modelIds = ids.length ? ids : (model.data?.selected_ids ?? []);
  const editing = runId
    ? Boolean(configure && task.data && !task.error)
    : configure || ids.length > 0 || !archived;
  return (
    <>
      <PageHeader
        title="组合回测"
        subtitle={
          model.data?.name && (
            <span>
              {model.data.name}
              {runId && " · 任务 " + runId.replace(/^task-/, "").slice(0, 8)}
            </span>
          )
        }
        headingRef={focusNavigationHeading}
        back={backToFactorResearch}
        extra={
          <Space wrap>
            {archived && <Tag color="blue">已导入 Qlib 账本</Tag>}
            {(archived || (runId && task.data && !task.error)) && (
              <Button
                icon={<SlidersOutlined />}
                onClick={() => setConfigure(!configure)}
              >
                {configure ? "收起参数" : "新建对照"}
              </Button>
            )}
          </Space>
        }
      />
      <LabNavigation
        current="portfolio"
        taskId={id}
        model={model.data?.status === "paused" ? undefined : id}
      />
      {model.error && (
        <ErrorState message={model.error} onRetry={model.reload} />
      )}
      {task.error && <ErrorState message={task.error} onRetry={task.reload} />}
      {runId &&
        task.data &&
        !task.error &&
        (status === "running" || status === "queued") && (
          <PortfolioProgress task={task.data} />
        )}
      {runId &&
        task.data &&
        status !== "succeeded" &&
        status !== "queued" &&
        status !== "running" && (
          <Alert
            showIcon
            type={task.data.status === "failed" ? "error" : "info"}
            title={task.data.error ?? task.data.message}
          />
        )}
      {editing && model.data?.status === "paused" && (
        <Alert type="info" title="训练已暂停，完成选优后才能建立组合。" />
      )}
      {editing && model.data && model.data.status !== "paused" && (
        <PortfolioConfig
          key={modelIds.join(",")}
          model={model.data}
          ids={modelIds}
          archive={runs.data}
        />
      )}
      {archived && model.data && (
        <Segmented
          aria-label="回测区间"
          value={year}
          onChange={setYear}
          options={model.data.portfolio_years.map((value) => ({
            value,
            label: value === "2026" ? "2026 留出期" : "2024 历史回放",
          }))}
        />
      )}
      {runs.error && <ErrorState message={runs.error} onRetry={runs.reload} />}
      {runs.loading && <Loading rows={5} />}
      {runs.data && (
        <PortfolioLedger key={runs.data.dates[0]} record={runs.data} />
      )}
    </>
  );
}
