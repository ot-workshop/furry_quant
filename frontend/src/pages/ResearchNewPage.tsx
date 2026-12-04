import { useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  App,
  Button,
  Card,
  Divider,
  Flex,
  Radio,
  Typography,
} from "antd";
import {
  CheckCircleFilled,
  ExclamationCircleFilled,
  RocketOutlined,
  UndoOutlined,
} from "@ant-design/icons";
import { ApiError, describeError, newIdempotencyKey } from "../api/http";
import { formulaApi } from "../api/formulas";
import {
  researchApi,
  type DynamicWeightRequest,
  type MonthlyWeightRequest,
  type ResearchOptions,
  type ResearchRequest,
} from "../api/research";
import { navigate, paths } from "../app/routes";
import {
  BacktestSection,
  CostSection,
  DataSection,
  UniverseFilters,
  EvaluationSection,
  FactorSection,
} from "../research/sections";
import {
  buildRequest,
  clearDraft,
  dataRange,
  defaultForm,
  earliestStart,
  formFromRequest,
  mergeDraft,
  marketOption,
  poolSize,
  pruneFactors,
  readDraft,
  saveDraft,
  weightTotal,
  type FormState,
} from "../research/form";
import {
  AppLink,
  EmptyState,
  ErrorState,
  Loading,
  PageHeader,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import DynamicWeightResearch, {
  DYNAMIC_WEIGHT_LABEL,
} from "./DynamicWeightResearch";
import MonthlyWeightResearch, {
  MONTHLY_WEIGHT_LABEL,
} from "./MonthlyWeightResearch";

export default function ResearchNewPage({
  fromTask,
  marketVersion = null,
  dynamicSnapshot = null,
}: {
  fromTask: string | null;
  marketVersion?: string | null;
  dynamicSnapshot?: string | null;
}) {
  const options = useApiResource((signal) => researchApi.options(signal), []);
  if (options.data === null)
    return options.error ? (
      <ErrorState message={options.error} onRetry={options.reload} />
    ) : (
      <Loading rows={10} />
    );
  return (
    <ResearchForm
      key={fromTask ?? marketVersion ?? dynamicSnapshot ?? "draft"}
      options={options.data}
      fromTask={fromTask}
      marketVersion={marketVersion}
      dynamicSnapshot={dynamicSnapshot}
    />
  );
}

function ResearchForm({
  options,
  fromTask,
  marketVersion,
  dynamicSnapshot,
}: {
  options: ResearchOptions;
  fromTask: string | null;
  marketVersion: string | null;
  dynamicSnapshot: string | null;
}) {
  const { message } = App.useApp();
  const formulaCatalog = useApiResource(formulaApi.list, []);
  const [form, setForm] = useState<FormState>(() => {
    const draft = fromTask || marketVersion ? null : readDraft();
    let initial = draft
      ? mergeDraft(defaultForm(options), draft, options)
      : defaultForm(options);
    if (marketVersion && marketOption(options, marketVersion)) {
      initial = {
        ...initial,
        sourceMode: "market_warehouse",
        marketWarehouseId: marketVersion,
        filtersEnabled: true,
      };
      const option = marketOption(options, marketVersion)!;
      const earliest = earliestStart(initial, options) ?? option.start;
      initial = {
        ...initial,
        start:
          initial.start < earliest || initial.start > option.end
            ? earliest
            : initial.start,
        end:
          initial.end < earliest || initial.end > option.end
            ? option.end
            : initial.end,
      };
    }
    return pruneFactors(initial, options);
  });
  const [notice, setNotice] = useState<string[]>([]);
  const [weightMode, setWeightMode] = useState<
    "fixed" | "monthly" | "dynamic_weights"
  >(dynamicSnapshot ? "dynamic_weights" : "fixed");
  const [dynamicSeed, setDynamicSeed] = useState<DynamicWeightRequest>();
  const [dynamicOptions, setDynamicOptions] = useState<ResearchOptions>();
  const [financialVersionChanged, setFinancialVersionChanged] = useState(false);
  const [refreshingFinancials, setRefreshingFinancials] = useState(false);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [monthly, setMonthly] = useState<
    Pick<MonthlyWeightRequest, "name" | "backtest">
  >({
    name: MONTHLY_WEIGHT_LABEL,
  });
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const idempotency = useRef<{ fingerprint: string; key: string } | null>(null);

  useEffect(() => {
    if (!fromTask) return;
    const controller = new AbortController();
    researchApi
      .task(fromTask, controller.signal)
      .then((task) => {
        if (
          task.kind === "experiment" ||
          task.kind === "backtest_purge" ||
          "formula_action" in task.request
        )
          return;
        if (
          "weight_mode" in task.request &&
          task.request.weight_mode === "dynamic_weights"
        ) {
          setDynamicSeed(task.request);
          setWeightMode("dynamic_weights");
          return;
        }
        if ("weight_mode" in task.request) {
          setWeightMode("monthly");
          setMonthly({
            name: task.request.name,
            backtest: task.request.backtest,
          });
          setNotice(["已载入月度动态权重的任务配置，可修改后重新提交。"]);
          return;
        }
        const restored = formFromRequest(
          task.request as ResearchRequest,
          options,
        );
        setForm(pruneFactors(restored.form, options));
        setNotice([
          `已载入任务「${task.name}」的配置，可修改后重新提交。`,
          ...restored.warnings,
        ]);
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setNotice([`无法载入任务配置：${describeError(error)}`]);
      });
    return () => controller.abort();
  }, [fromTask, options]);

  useEffect(() => saveDraft(form), [form]);

  const built = useMemo(
    () => buildRequest(form, options, formulaCatalog.data?.items ?? []),
    [form, options, formulaCatalog.data],
  );
  const update = (patch: Partial<FormState>) => {
    setSubmitError(null);
    setForm((current) => pruneFactors({ ...current, ...patch }, options));
  };

  async function submit(
    request:
      | ResearchRequest
      | MonthlyWeightRequest
      | DynamicWeightRequest
      | null = built.request,
  ) {
    if (!request || submitting) return;
    const fingerprint = JSON.stringify(request);
    if (idempotency.current?.fingerprint !== fingerprint)
      idempotency.current = { fingerprint, key: newIdempotencyKey("research") };
    setSubmitting(true);
    setSubmitError(null);
    try {
      const task = await researchApi.submit(request, idempotency.current.key);
      idempotency.current = null;
      message.success(`已提交「${task.name}」，正在排队运行`);
      navigate(paths.tasks(task.id));
    } catch (error) {
      if (
        error instanceof ApiError &&
        error.code === "financial_version_changed"
      ) {
        setFinancialVersionChanged(true);
      } else {
        setSubmitError(describeError(error));
      }
      if (
        error instanceof ApiError &&
        error.status === 409 &&
        "factors" in request &&
        request.factors.some((factor) => factor.saved_formula)
      )
        formulaCatalog.reload();
    } finally {
      setSubmitting(false);
    }
  }

  async function refreshFinancialVersion(beforeRefreshCommit: () => void) {
    setRefreshingFinancials(true);
    setRefreshError(null);
    try {
      const refreshed = await researchApi.options();
      beforeRefreshCommit();
      setDynamicOptions(refreshed);
      setFinancialVersionChanged(false);
    } catch (error) {
      setRefreshError(describeError(error));
    } finally {
      setRefreshingFinancials(false);
    }
  }

  const modePicker =
    options.monthly_weights || options.dynamic_weights ? (
      <Radio.Group
        aria-label="因子权重模式"
        value={weightMode}
        onChange={(event) => {
          setWeightMode(event.target.value);
          setSubmitError(null);
          setNotice([]);
        }}
        options={[
          { label: "固定权重", value: "fixed" },
          ...(options.dynamic_weights
            ? [{ label: DYNAMIC_WEIGHT_LABEL, value: "dynamic_weights" }]
            : []),
          ...(options.monthly_weights
            ? [{ label: MONTHLY_WEIGHT_LABEL, value: "monthly" }]
            : []),
        ]}
      />
    ) : null;
  if (weightMode === "dynamic_weights")
    return (
      <>
        <PageHeader title={DYNAMIC_WEIGHT_LABEL} />
        <Flex vertical gap={16}>
          {modePicker}
          <DynamicWeightResearch
            options={dynamicOptions ?? options}
            seed={dynamicSeed}
            chosenSnapshot={dynamicSnapshot}
            financialVersionChanged={financialVersionChanged}
            refreshingFinancials={refreshingFinancials}
            refreshError={refreshError}
            onRefreshFinancialVersion={(beforeRefreshCommit) =>
              void refreshFinancialVersion(beforeRefreshCommit)
            }
            onSubmit={(request) => void submit(request)}
            submitting={submitting}
            error={submitError}
          />
        </Flex>
      </>
    );
  if (weightMode === "monthly")
    return (
      <>
        <PageHeader title="新建研究" />
        <Flex vertical gap={16}>
          {modePicker}
          {notice.map((text) => (
            <Alert key={text} type="info" showIcon title={text} />
          ))}
          <MonthlyWeightResearch
            option={options.monthly_weights}
            request={monthly}
            onChange={(request) => {
              setMonthly(request);
              setSubmitError(null);
            }}
            onSubmit={(request) => void submit(request)}
            submitting={submitting}
            error={submitError}
          />
        </Flex>
      </>
    );

  if (
    !options.snapshots.length &&
    !options.historical_indices?.length &&
    !options.market_universes?.length
  )
    return (
      <>
        <PageHeader
          title="新建研究"
          extra={<AppLink to={paths.formulas()}>使用已保存公式</AppLink>}
        />
        {modePicker}
        <Card>
          <EmptyState
            title="还没有可用于研究的数据集"
            description="研究需要先下载行情。到数据管理中选择自选股票或沪深300，预览后确认下载；完成后回到这里即可选择。"
            action={
              <Button
                type="primary"
                onClick={() => navigate(paths.data("market"))}
              >
                去下载行情
              </Button>
            }
          />
        </Card>
      </>
    );

  const range = dataRange(form, options);
  const earliest = earliestStart(form, options);
  const total = weightTotal(form);
  return (
    <>
      <PageHeader
        title="新建研究"
        subtitle="选择数据与股票池，设置因子和回测参数；提交后在后台计算因子、回测与评估"
        extra={
          <>
            <AppLink to={paths.formulas()}>使用已保存公式</AppLink>
            <Button
              icon={<UndoOutlined />}
              onClick={() => {
                clearDraft();
                setForm(defaultForm(options));
                setNotice([]);
              }}
            >
              恢复默认
            </Button>
          </>
        }
      />
      {modePicker}
      {notice.map((text) => (
        <Alert key={text} type="info" showIcon closable title={text} />
      ))}
      <div className="with-aside">
        <Flex vertical gap={16}>
          <DataSection form={form} options={options} update={update} />
          <UniverseFilters form={form} options={options} update={update} />
          <FactorSection
            form={form}
            options={options}
            update={update}
            setForm={setForm}
            formulaCatalog={formulaCatalog}
          />
          <BacktestSection
            form={form}
            options={options}
            update={update}
            earliest={earliest}
          />
          <CostSection form={form} update={update} />
          <EvaluationSection form={form} update={update} />
        </Flex>
        <div className="aside-sticky">
          <Card title="研究摘要">
            <Flex vertical gap={8}>
              <Summary label="名称" value={form.name || "—"} />
              <Summary
                label="数据"
                value={
                  form.sourceMode === "market_warehouse"
                    ? `动态股票池 · 数据覆盖${poolSize(form, options)}只`
                    : form.sourceMode === "index_warehouse"
                      ? "沪深300历史成分（动态）"
                      : `${poolSize(form, options)} 只股票`
                }
              />
              <Summary
                label="条件筛选"
                value={form.filtersEnabled ? "开启" : "关闭"}
              />
              <Summary
                label="数据范围"
                value={range ? `${range.start} ~ ${range.end}` : "—"}
              />
              <Summary
                label="回测区间"
                value={
                  form.start && form.end ? `${form.start} ~ ${form.end}` : "—"
                }
              />
              <Summary label="最早可回测" value={earliest ?? "—"} />
              <Summary
                label="因子权重合计"
                value={
                  <Typography.Text
                    type={Math.abs(total - 100) < 1e-6 ? "success" : "danger"}
                  >
                    {total}%
                  </Typography.Text>
                }
              />
              <Summary label="目标持股" value={`${form.topk} 只`} />
            </Flex>
            <Divider style={{ margin: "16px 0" }} />
            {built.errors.length ? (
              <div>
                <Typography.Text type="warning">
                  <ExclamationCircleFilled /> 还有 {built.errors.length}{" "}
                  项需要处理
                </Typography.Text>
                {built.errors.map((item) => (
                  <div key={item} style={{ paddingBlock: 8 }}>
                    <Typography.Text style={{ fontSize: 13 }}>
                      {item}
                    </Typography.Text>
                  </div>
                ))}
              </div>
            ) : (
              <Typography.Text type="success">
                <CheckCircleFilled /> 配置检查通过，可以提交
              </Typography.Text>
            )}
            {submitError ? (
              <Alert
                type="error"
                showIcon
                title="提交失败"
                description={submitError}
                style={{ marginTop: 12 }}
              />
            ) : null}
            <Button
              type="primary"
              block
              size="large"
              icon={<RocketOutlined />}
              style={{ marginTop: 16 }}
              disabled={!built.request}
              loading={submitting}
              onClick={() => void submit()}
            >
              提交研究
            </Button>
          </Card>
        </div>
      </div>
    </>
  );
}

function Summary({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <Flex justify="space-between" gap={12}>
      <Typography.Text type="secondary">{label}</Typography.Text>
      <Typography.Text style={{ textAlign: "right" }}>{value}</Typography.Text>
    </Flex>
  );
}
