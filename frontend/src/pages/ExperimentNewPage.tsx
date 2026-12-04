import { CandidateEditor } from "../components/CandidateEditor";
import {
  ExperimentParameters,
  ExperimentSubmission,
} from "../components/ExperimentSubmission";
import { useExperimentSubmission } from "../hooks/useExperimentSubmission";
import ReturnComparisonNew from "./ReturnComparisonNew";
import type { ExperimentCandidateDraft as Candidate } from "../research/experiments";
import {
  selectionApi,
  parseSelectionReference,
  type SelectionDraft,
} from "../api/factorSelection";
import { selectionOptions } from "../research/selection-draft";
import {
  comparisonSplitDates,
  comparisonSuggestion,
  publishedComparisonLongRange,
} from "../research/comparisonForm";
import { buildExperiment } from "../research/experiments";
import { NeutralizationControls } from "../research/sections/NeutralizationControls";
import { useId, useEffect, useMemo, useRef, useState, type Ref } from "react";
import {
  Alert,
  App,
  Button,
  Card,
  ConfigProvider,
  DatePicker,
  Flex,
  Form,
  List,
  Space,
  Typography,
  Tabs,
} from "antd";
import { PlusOutlined } from "@ant-design/icons";
import dayjs from "dayjs";
import {
  comparisonPrefill,
  researchApi,
  type FactorDefinition,
  type FinancialCoverage,
  type ResearchOptions,
} from "../api/research";
import { navigate, paths } from "../app/routes";
import {
  AppLink,
  EmptyState,
  ErrorState,
  Loading,
  PageHeader,
} from "../components/ui";
import { useApiResource, type ApiState } from "../hooks/useApiResource";
import {
  defaultForm,
  formFromRequest,
  factorAvailable,
  factorRows,
  financialCoverage,
  type FormState,
} from "../research/form";
import {
  BacktestSection,
  CostSection,
  DataSection,
  EvaluationSection,
  UniverseFilters,
} from "../research/sections";

function candidate(
  index: number,
  names: string[],
  definitions: FactorDefinition[],
  coverage: FinancialCoverage | null,
  hasFinancialVersion: boolean,
): Candidate {
  const preferred = names.find((name) =>
    definitions.some(
      (definition) =>
        name === definition.name &&
        factorAvailable(definition, coverage, hasFinancialVersion),
    ),
  );
  const rows = factorRows(
    preferred ? [{ name: preferred, weight: 1, window: null }] : [],
    definitions,
  );
  return {
    id: `plan_${index}`,
    name: `方案 ${String.fromCharCode(65 + index)}`,
    factors: rows,
  };
}

export default function ExperimentNewPage({
  selection = null,
}: {
  selection?: string | null;
}) {
  const search = new URLSearchParams(window.location.search);
  const fromTask = selection ? null : search.get("from");
  const [tab, setTab] = useState(() =>
    fromTask || search.get("mode") === "comparison"
      ? "comparison"
      : "split",
  );
  const [openedFromSplit, setOpenedFromSplit] = useState(false);
  const pendingFocus = useRef<"comparison" | "split" | null>(null);
  const comparisonGuide = useRef<HTMLHeadingElement>(null);
  const splitShortcut = useRef<HTMLButtonElement | HTMLAnchorElement>(null);

  useEffect(() => {
    if (pendingFocus.current !== tab) return;
    const frame = requestAnimationFrame(() => {
      const target =
        tab === "comparison" ? comparisonGuide.current : splitShortcut.current;
      pendingFocus.current = null;
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: "center" });
    });
    return () => cancelAnimationFrame(frame);
  }, [tab]);

  function switchFromDateGuide(next: "split" | "comparison") {
    pendingFocus.current = next;
    setOpenedFromSplit(next === "comparison");
    setTab(next);
  }

  const sourceTask = useApiResource(
    fromTask ? (signal) => researchApi.task(fromTask, signal) : null,
    [fromTask],
  );
  const resource = useApiResource(
    async (signal) => {
      const reference = selection ? parseSelectionReference(selection) : null;
      const [options, seed] = await Promise.all([
        researchApi.options(signal),
        reference
          ? selectionApi.draft(reference, signal)
          : Promise.resolve(null),
      ]);
      return {
        options: seed ? selectionOptions(options, seed) : options,
        seed,
      };
    },
    [selection],
  );
  const [retainingDraft, setRetainingDraft] = useState(false);
  const prefill = sourceTask.data ? comparisonPrefill(sourceTask.data) : null;
  const sourceUnavailable =
    sourceTask.errorStatus === 404 || sourceTask.errorStatus === 403;
  const prefillIssue =
    prefill?.reason ??
    (sourceUnavailable
      ? "原任务已不可用。"
      : sourceTask.error
        ? "暂时无法读取原任务配置。"
        : null);

  if (fromTask && prefillIssue)
    return (
      <>
        <PageHeader
          title="收益来源对照"
          back={{ to: paths.tasks(fromTask), label: "返回原任务" }}
        />
        <Card>
          <Flex vertical align="start" gap={16}>
            <Alert
              type="warning"
              showIcon
              title="无法复用原任务配置"
              description={prefillIssue}
            />
            <Flex gap={8} wrap>
              <AppLink
                to={paths.newReturnComparison()}
                button={{ type: "primary" }}
              >
                新建收益来源对照
              </AppLink>
              {sourceTask.error && !sourceUnavailable ? (
                <Button
                  onClick={sourceTask.reload}
                  loading={sourceTask.refreshing}
                >
                  重试读取原任务
                </Button>
              ) : null}
            </Flex>
          </Flex>
        </Card>
      </>
    );
  if (fromTask && !sourceTask.data) return <Loading rows={10} />;

  const options = { ...resource, data: resource.data?.options ?? null };
  if (options.data === null)
    return options.error ? (
      <ErrorState message={options.error} onRetry={options.reload} />
    ) : (
      <Loading rows={10} />
    );
  if (
    !retainingDraft &&
    !options.data.snapshots.length &&
    !options.data.historical_indices?.length &&
    !options.data.market_universes?.length
  )
    return (
      <>
        <PageHeader
          title="新建方案比较"
          back={{ to: paths.experiments(), label: "全部方案比较" }}
        />
        <Card>
          <EmptyState
            title="还没有可用于比较的数据集"
            description="请先在数据管理中下载自选股票、沪深300或全市场行情。"
            action={
              <Space>
                <Button
                  type="primary"
                  onClick={() => navigate(paths.data("market"))}
                >
                  去下载行情
                </Button>
                {options.data.historical_indices?.length ? (
                  <Button onClick={() => navigate(paths.newResearch())}>
                    新建研究
                  </Button>
                ) : null}
              </Space>
            }
          />
        </Card>
      </>
    );
  const sourceRefresh = {
    refreshing: options.refreshing,
    error: options.error,
    reload: () => {
      setRetainingDraft(true);
      options.reload();
    },
  };
  const longRange = publishedComparisonLongRange(options.data);
  const shortDateLimit = options.data.comparison_limits?.max_calendar_days;
  const canOpenLongRange =
    !selection &&
    longRange &&
    shortDateLimit !== undefined &&
    options.data.market_universes?.some(
      (market) =>
        market.codes_count >= longRange.min_stocks &&
        dayjs(market.end).diff(dayjs(market.start), "day") + 1 > shortDateLimit,
    );
  const splitForm = (
    <ExperimentForm
      key={selection ?? "manual"}
      options={options.data}
      seed={resource.data?.seed ?? null}
      active={Boolean(selection) || tab === "split"}
      sourceRefresh={sourceRefresh}
      openLongRange={
        canOpenLongRange ? () => switchFromDateGuide("comparison") : undefined
      }
      longRangeButtonRef={splitShortcut}
    />
  );
  if (selection) return splitForm;
  return (
    <Tabs
      activeKey={tab}
      destroyOnHidden={false}
      onChange={(next) => {
        setOpenedFromSplit(false);
        setTab(next);
      }}
      items={[
        { key: "split", label: "分段比较", children: splitForm },
        {
          key: "comparison",
          label: "收益来源对照",
          children: (
            <ReturnComparisonNew
              options={options.data}
              research={prefill?.request ?? null}
              active={tab === "comparison"}
              dateGuideRef={comparisonGuide}
              returnToSplit={
                openedFromSplit ? () => switchFromDateGuide("split") : undefined
              }
              sourceRefresh={sourceRefresh}
            />
          ),
        },
      ]}
    />
  );
}

function ExperimentForm({
  options,
  seed,
  active,
  sourceRefresh,
  openLongRange,
  longRangeButtonRef,
}: {
  options: ResearchOptions;
  seed: SelectionDraft | null;
  active: boolean;
  sourceRefresh: Pick<ApiState<unknown>, "reload" | "refreshing" | "error">;
  openLongRange?: () => void;
  longRangeButtonRef: Ref<HTMLButtonElement | HTMLAnchorElement>;
}) {
  const { message } = App.useApp();
  const definitions = options.factor_definitions;
  const [form, setForm] = useState<FormState>(() =>
    seed
      ? formFromRequest(seed.research, options).form
      : {
          ...defaultForm(options),
          name: "方案比较",
        },
  );
  const coverage = financialCoverage(form, options);
  const hasFinancialVersion = Boolean(options.financial_data?.version);
  const [candidates, setCandidates] = useState<Candidate[]>(() =>
    seed
      ? seed.candidates.map((item) => ({
          ...item,
          factors: factorRows(item.factors, definitions),
        }))
      : [
          candidate(
            0,
            ["momentum"],
            definitions,
            coverage,
            hasFinancialVersion,
          ),
          candidate(
            1,
            ["value", "volatility"],
            definitions,
            coverage,
            hasFinancialVersion,
          ),
        ],
  );
  const [splits, setSplits] = useState<{ validation: string; test: string }>({
    validation: seed?.periods.validation.start ?? "",
    test: seed?.periods.test.start ?? "",
  });
  const submission = useExperimentSubmission(
    "experiment",
    (task) => {
      message.success(`已提交「${task.name || form.name}」`);
      navigate(paths.tasks(task.id));
    },
    active,
  );
  const waiting = submission.state.kind === "waiting";
  const update = (patch: Partial<FormState>) =>
    setForm((current) => ({ ...current, ...patch }));

  const splitHint = useId();
  const built = useMemo(
    () => buildExperiment(form, options, candidates, splits, seed?.reference),
    [form, options, candidates, splits, seed],
  );
  const suggestion = useMemo(
    () =>
      seed ? null : comparisonSuggestion(form, options, candidates, "split"),
    [form, options, candidates, seed],
  );
  const dates = comparisonSplitDates(form, options);
  const longest = Math.max(0, ...form.horizons);
  const minDays = Math.max(2, longest + 1);
  const testIndex = dates.indexOf(splits.test);
  const validationIndex = dates.indexOf(splits.validation);
  const validTest =
    testIndex >= 2 * minDays && testIndex <= dates.length - minDays;
  const validValidation =
    validationIndex >= minDays && validationIndex <= dates.length - 2 * minDays;
  const validationDates = dates.filter(
    (_, index) =>
      index >= minDays &&
      index <= (validTest ? testIndex - minDays : dates.length - 2 * minDays),
  );
  const testDates = dates.filter(
    (_, index) =>
      index >= (validValidation ? validationIndex + minDays : 2 * minDays) &&
      index <= dates.length - minDays,
  );

  return (
    <>
      <PageHeader
        title="新建方案比较"
        back={{ to: paths.experiments(), label: "全部方案比较" }}
        subtitle="在同一股票池和交易参数下比较多个因子方案"
      />
      <div className="with-aside">
        <ExperimentParameters waiting={waiting}>
          {seed ? (
            <Alert
              type="info"
              showIcon
              title={`组合筛选截止日：${seed.reference.parameters.cutoff}`}
              description={seed.warnings.join(" ")}
            />
          ) : null}
          <ConfigProvider componentDisabled={Boolean(seed) || waiting}>
            <DataSection
              form={form}
              options={options}
              update={update}
              comparison={built.advice}
              suggestion={suggestion}
              sourceRefresh={seed ? undefined : sourceRefresh}
            />
            <UniverseFilters form={form} options={options} update={update} />
          </ConfigProvider>
          <BacktestSection
            form={form}
            options={options}
            update={update}
            earliest={built.earliest}
            comparison={built.advice}
            rangeAction={
              openLongRange && !waiting ? (
                <Button
                  className="comparison-range-action"
                  onClick={openLongRange}
                  ref={longRangeButtonRef}
                >
                  转到收益来源对照
                </Button>
              ) : undefined
            }
          />
          <Card title="分段">
            <Typography.Paragraph id={splitHint} type="secondary">
              开发、验证和测试依次使用互不重叠的交易日。每段须超过最长评估持有期（
              {longest} 日），至少 {minDays}{" "}
              个交易日。总区间之前的预热不计入分段。
            </Typography.Paragraph>
            <Space size={24} wrap>
              {(
                [
                  ["validation", "验证段开始", validationDates],
                  ["test", "测试段开始", testDates],
                ] as const
              ).map(([key, label, available]) => {
                const first = available[0];
                const last = available.at(-1);
                return (
                  <Form.Item
                    key={key}
                    label={label}
                    htmlFor={`${splitHint}-${key}`}
                    style={{ marginBottom: 0 }}
                  >
                    <DatePicker
                      id={`${splitHint}-${key}`}
                      aria-describedby={splitHint}
                      popupAlign={{
                        offset: [0, 0],
                        overflow: {
                          adjustX: false,
                          shiftX: true,
                          adjustY: true,
                          shiftY: true,
                        },
                      }}
                      value={splits[key] ? dayjs(splits[key]) : null}
                      defaultPickerValue={first ? dayjs(first) : undefined}
                      minDate={first ? dayjs(first) : undefined}
                      maxDate={last ? dayjs(last) : undefined}
                      disabled={!first && !splits[key]}
                      disabledDate={(day, info) =>
                        info.type === "date" &&
                        !available.includes(day.format("YYYY-MM-DD"))
                      }
                      onChange={(day) =>
                        setSplits((current) => ({
                          ...current,
                          [key]: day?.format("YYYY-MM-DD") ?? "",
                        }))
                      }
                    />
                  </Form.Item>
                );
              })}
            </Space>
            {!validationDates.length || !testDates.length ? (
              <Typography.Paragraph type="secondary" style={{ marginTop: 12 }}>
                当前区间没有可选的分段起点。请扩大总区间、缩短最长持有期或清除已选分段日期。
              </Typography.Paragraph>
            ) : null}
            {built.segments.map((period) => (
              <Typography.Paragraph
                key={period.name}
                style={{ marginTop: 8, marginBottom: 0 }}
              >
                {period.name} {period.start} 至 {period.end || "未确定"} ·{" "}
                {period.count} 个交易日
              </Typography.Paragraph>
            ))}
            {splits.validation && splits.test && built.periodIssues.length ? (
              <Typography.Paragraph
                type="danger"
                role="status"
                style={{ marginTop: 8, marginBottom: 0 }}
              >
                {built.periodIssues.join(" ")}
              </Typography.Paragraph>
            ) : null}
          </Card>
          <Card
            title="候选方案"
            extra={
              <Button
                icon={<PlusOutlined />}
                disabled={candidates.length >= 8}
                onClick={() =>
                  setCandidates((current) => [
                    ...current,
                    candidate(
                      current.length,
                      ["momentum"],
                      definitions,
                      coverage,
                      hasFinancialVersion,
                    ),
                  ])
                }
              >
                添加方案
              </Button>
            }
          >
            {built.advice.planIssues.map((issue) => (
              <Typography.Paragraph key={issue} type="danger" role="status">
                {issue}
              </Typography.Paragraph>
            ))}
            <Flex vertical gap={16}>
              {candidates.map((item, index) => (
                <ConfigProvider
                  key={item.id}
                  componentDisabled={
                    Boolean(seed && item.id === "milp") || waiting
                  }
                >
                  <CandidateEditor
                    value={item}
                    definitions={definitions}
                    form={form}
                    options={options}
                    coverage={coverage}
                    removable={
                      candidates.length > 2 && !(seed && item.id === "milp")
                    }
                    onChange={(next) =>
                      setCandidates((current) =>
                        current.map((c, i) => (i === index ? next : c)),
                      )
                    }
                    onRemove={() =>
                      setCandidates((current) =>
                        current.filter((_, i) => i !== index),
                      )
                    }
                  />
                </ConfigProvider>
              ))}
            </Flex>
          </Card>
          <Card title="行业处理">
            <ConfigProvider componentDisabled={Boolean(seed) || waiting}>
              <NeutralizationControls
                form={form}
                options={options}
                update={update}
              />
            </ConfigProvider>
          </Card>
          <CostSection form={form} update={update} />
          <EvaluationSection form={form} update={update} />
        </ExperimentParameters>
        <div className="aside-sticky">
          <Card title="检查">
            {built.errors.length ? (
              <List
                size="small"
                dataSource={built.errors}
                renderItem={(text) => (
                  <List.Item style={{ paddingInline: 0 }}>
                    <Typography.Text style={{ fontSize: 13 }}>
                      {text}
                    </Typography.Text>
                  </List.Item>
                )}
              />
            ) : (
              <Typography.Text type="success">
                配置检查通过；服务器会再检查每个方案的历史预热。
              </Typography.Text>
            )}
            <ExperimentSubmission
              label="提交方案比较"
              state={submission.state}
              fingerprint={built.request ? JSON.stringify(built.request) : null}
              onSubmit={() => void submission.submit(built.request)}
              onStop={submission.stopWaiting}
            />
          </Card>
        </div>
      </div>
    </>
  );
}
