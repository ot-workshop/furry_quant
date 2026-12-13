import { useLayoutEffect, useEffect, useMemo, useRef, useState } from "react";
import { Alert, App, Button, Card, Divider, Flex, Typography } from "antd";
import {
  CheckCircleFilled,
  ExclamationCircleFilled,
  RocketOutlined,
  SaveOutlined,
  UndoOutlined,
} from "@ant-design/icons";
import { ApiError, describeError, newIdempotencyKey } from "../api/http";
import {
  useTrainingDraft,
  exploratoryNotice,
  type TrainingDraft,
} from "../research/trainingDraft";
import { formulaApi, type SavedFormula } from "../api/formulas";
import {
  researchApi,
  type ResearchOptions,
  type ResearchSource,
} from "../api/research";
import { strategyApi, type StrategyDetail } from "../api/strategies";
import { TopKComparison } from "../research/TopKComparison";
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
  allocationFrequency,
  frequencyLabel,
  clearDraft,
  dataRange,
  defaultForm,
  earliestStart,
  factorRows,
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
import { useApiResource, type ApiState } from "../hooks/useApiResource";
import {
  AllocationSection,
  WeightMode,
} from "../research/sections/AllocationSection";

export default function ResearchNewPage({
  fromTask,
  backtestId = null,
  formulaRef = null,
  marketVersion = null,
  dynamicSnapshot = null,
  strategy,
  enableDynamic = false,
}: {
  fromTask: string | null;
  backtestId?: string | null;
  formulaRef?: string | null;
  marketVersion?: string | null;
  dynamicSnapshot?: string | null;
  strategy?: StrategyDetail;
  enableDynamic?: boolean;
}) {
  const options = useApiResource((signal) => researchApi.options(signal), []);
  const training = useTrainingDraft(options.data);
  const formulaCatalog = useApiResource(formulaApi.list, [formulaRef]);
  const [selection, setSelection] = useState<{
    id: string;
    index: number;
  } | null>(null);
  const source = useApiResource(
    !training.enabled && (fromTask || backtestId)
      ? async (signal) => {
          if (backtestId)
            return (await researchApi.sources(backtestId, signal)).items;
          const task = await researchApi.task(fromTask!, signal);
          if (
            task.id !== fromTask ||
            task.kind === "experiment" ||
            !("factors" in task.request) ||
            !("backtest" in task.request)
          )
            throw new Error("所选任务没有可复用的普通研究配置。");
          return [
            { task_id: task.id, label: task.name, request: task.request },
          ] as ResearchSource[];
        }
      : null,
    [fromTask, backtestId, training.enabled],
    { discardUnavailableData: true },
  );
  let chosen: ResearchSource | undefined;
  let saved: SavedFormula | undefined;
  if (formulaRef !== null) {
    if (
      fromTask ||
      backtestId ||
      training.enabled ||
      marketVersion ||
      dynamicSnapshot
    )
      return <ErrorState message="研究来源冲突，请从公式库重新进入。" />;
    if (formulaCatalog.error)
      return (
        <ErrorState
          message={formulaCatalog.error}
          onRetry={formulaCatalog.reload}
        />
      );
    if (!formulaCatalog.data) return <Loading rows={8} />;
    saved = formulaCatalog.data.items.find(
      (item) => item.id + "." + item.revision === formulaRef,
    );
    if (!saved)
      return (
        <ErrorState
          message="所选公式已更新或删除，请从公式库重新选择版本。"
          onRetry={formulaCatalog.reload}
        />
      );
  }
  if (!training.enabled && (fromTask || backtestId)) {
    if (source.error)
      return <ErrorState message={source.error} onRetry={source.reload} />;
    if (!source.data) return <Loading rows={8} />;
    const entries = source.data;
    if (!entries.length)
      return <ErrorState message="未找到原研究配置" onRetry={source.reload} />;
    const id = backtestId ?? fromTask!;
    chosen =
      entries.length === 1
        ? entries[0]
        : selection?.id === id
          ? entries[selection.index]
          : undefined;
    if (!chosen)
      return (
        <Card title="此回测关联多个任务，请选择要复用的配置">
          <Flex vertical gap={12}>
            {entries.map((entry, index) => (
              <Button key={index} onClick={() => setSelection({ id, index })}>
                {entry.label} · {entry.task_id}
              </Button>
            ))}
          </Flex>
        </Card>
      );
  }
  if (training.enabled && options.data && !training.data)
    return training.error ? (
      <ErrorState message={training.error} onRetry={training.reload} />
    ) : (
      <Loading rows={8} />
    );
  if (options.data === null)
    return options.error ? (
      <ErrorState message={options.error} onRetry={options.reload} />
    ) : (
      <Loading rows={10} />
    );
  return (
    <ResearchForm
      key={
        training.enabled
          ? training.query
          : strategy
            ? strategy.id + "-" + strategy.revision + "-" + enableDynamic
            : (formulaRef ??
              backtestId ??
              chosen?.task_id ??
              marketVersion ??
              dynamicSnapshot ??
              "draft")
      }
      training={training.data}
      formulaCatalog={formulaCatalog}
      saved={saved}
      options={options.data}
      source={chosen}
      strategy={strategy}
      enableDynamic={enableDynamic}
      marketVersion={marketVersion}
      dynamicSnapshot={dynamicSnapshot}
    />
  );
}

function ResearchForm({
  options: initialOptions,
  training,
  formulaCatalog,
  saved,
  source,
  strategy,
  enableDynamic,
  marketVersion,
  dynamicSnapshot,
}: {
  options: ResearchOptions;
  training: TrainingDraft | null;
  formulaCatalog: ApiState<{ items: SavedFormula[] }>;
  saved?: SavedFormula;
  source?: ResearchSource;
  strategy?: StrategyDetail;
  enableDynamic: boolean;
  marketVersion: string | null;
  dynamicSnapshot: string | null;
}) {
  const { message } = App.useApp();
  const [options, setOptions] = useState(initialOptions);
  const original = strategy?.request ?? source?.request;
  const restored = useMemo(
    () => (original ? formFromRequest(original, initialOptions) : null),
    [original, initialOptions],
  );
  const [form, setForm] = useState<FormState>(() => {
    if (saved) {
      const initial = defaultForm(options);
      initial.name = ("公式研究 · " + saved.name).slice(0, 80);
      initial.factors = factorRows(
        [{ name: "manual_formula", weight: 1, saved_formula: saved }],
        options.factor_definitions,
      );
      const earliest = earliestStart(initial, options);
      if (earliest && initial.start < earliest) initial.start = earliest;
      return initial;
    }
    if (training) return training.form;
    if (restored)
      return strategy && enableDynamic
        ? { ...restored.form, dynamic: true }
        : restored.form;
    const draft = marketVersion ? null : readDraft();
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
    if (dynamicSnapshot) {
      initial.dynamic = true;
      const snapshot = options.snapshots.find(
        (item) => item.id === dynamicSnapshot,
      );
      if (snapshot) {
        initial = {
          ...initial,
          sourceMode: "snapshot",
          snapshotId: snapshot.id,
          codes: snapshot.codes.map((item) => item.code),
          filtersEnabled: false,
          end: snapshot.end,
        };
        initial.start = earliestStart(initial, options) ?? snapshot.start;
      }
    }
    return pruneFactors(initial, options);
  });
  const [notice, setNotice] = useState<string[]>(() =>
    strategy && restored
      ? restored.warnings
      : source && restored
        ? [
            `已载入任务「${source.label}」的配置，可修改后重新提交。`,
            ...(source.common
              ? [
                  "原回测使用多个方案的共同样本。新建单独研究只按当前因子筛选，股票样本可能改变。",
                ]
              : []),
            ...restored.warnings,
          ]
        : [],
  );
  const [financialVersionChanged, setFinancialVersionChanged] = useState(false);
  const [refreshingFinancials, setRefreshingFinancials] = useState(false);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const submitButton = useRef<HTMLButtonElement | HTMLAnchorElement>(null);
  const restoreFocus = useRef(false);
  useLayoutEffect(() => {
    if (financialVersionChanged || !restoreFocus.current) return;
    restoreFocus.current = false;
    if (document.activeElement === document.body) submitButton.current?.focus();
  }, [financialVersionChanged]);
  const [submitting, setSubmitting] = useState<"research" | "strategy" | null>(
    null,
  );
  const [submitError, setSubmitError] = useState<string | null>(null);
  const idempotency = useRef<{ fingerprint: string; key: string } | null>(null);

  useEffect(() => {
    if (!strategy) saveDraft(form);
  }, [form, strategy]);

  const built = useMemo(
    () => buildRequest(form, options, formulaCatalog.data?.items ?? []),
    [form, options, formulaCatalog.data],
  );
  const update = (patch: Partial<FormState>) => {
    setSubmitError(null);
    setForm((current) => ({ ...current, ...patch }));
  };

  async function submit(action: "research" | "strategy") {
    const request = built.request;
    if (!request || submitting || financialVersionChanged) return;
    const fingerprint = JSON.stringify([action, request]);
    if (idempotency.current?.fingerprint !== fingerprint)
      idempotency.current = { fingerprint, key: newIdempotencyKey("research") };
    setSubmitting(action);
    setSubmitError(null);
    try {
      if (action === "strategy") {
        const version = await strategyApi.save(
          request,
          idempotency.current.key,
          strategy,
        );
        idempotency.current = null;
        message.success(`已保存「${version.name}」第 ${version.revision} 版`);
        navigate(paths.strategy(version.id, version.revision));
        return;
      }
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
      setSubmitting(null);
    }
  }

  async function refreshFinancialVersion(trigger: HTMLElement) {
    setRefreshingFinancials(true);
    setRefreshError(null);
    try {
      const refreshed = await researchApi.options();
      restoreFocus.current = document.activeElement === trigger;
      setOptions(refreshed);
      setFinancialVersionChanged(false);
    } catch (error) {
      setRefreshError(describeError(error));
    } finally {
      setRefreshingFinancials(false);
    }
  }

  const modePicker = options.allocation ? (
    <WeightMode
      dynamic={Boolean(form.dynamic)}
      onChange={(dynamic) => update({ dynamic })}
    />
  ) : null;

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
        title={strategy ? "编辑策略" : "新建研究"}
        back={
          strategy
            ? {
                to: paths.strategy(strategy.id, strategy.revision),
                label: "返回策略详情",
              }
            : undefined
        }
        subtitle={
          strategy
            ? `基于「${strategy.name}」第 ${strategy.revision} 版。保存将创建新版本，既有回测保持原配置。`
            : "选择数据与股票池，设置因子和回测参数。可保存策略或直接提交研究。"
        }
        extra={
          <>
            {!strategy && (
              <AppLink to={paths.formulas()}>使用已保存公式</AppLink>
            )}
            <Button
              icon={<UndoOutlined />}
              onClick={() => {
                if (strategy && restored) {
                  setForm(restored.form);
                  setNotice(restored.warnings);
                  return;
                }
                clearDraft();
                setForm(defaultForm(options));
                setNotice([]);
              }}
            >
              {strategy ? "还原此版本" : "恢复默认"}
            </Button>
          </>
        }
      />
      {training && <Alert type="info" showIcon title={exploratoryNotice} />}
      {notice.map((text) => (
        <Alert key={text} type="info" showIcon closable title={text} />
      ))}
      <div className="with-aside">
        <Flex vertical gap={16}>
          <DataSection form={form} options={options} update={update} />
          <UniverseFilters form={form} options={options} update={update} />
          <Card size="small">
            <Flex wrap gap={12} align="center">
              <Typography.Text strong>因子权重</Typography.Text>
              {modePicker}
              <Typography.Text type="secondary">
                {form.dynamic
                  ? "按已兑现的 Rank ICIR 调整因子权重，股票调仓另设。"
                  : "回测全程使用下方设置的因子权重。"}
              </Typography.Text>
            </Flex>
          </Card>
          <FactorSection
            form={form}
            options={options}
            update={update}
            setForm={setForm}
            formulaCatalog={formulaCatalog}
          />
          {form.dynamic && form.allocation && (
            <AllocationSection
              form={form}
              config={form.allocation}
              options={options}
              update={update}
            />
          )}
          <BacktestSection
            form={form}
            options={options}
            update={update}
            earliest={earliest}
          />
          <CostSection form={form} update={update} />
          <EvaluationSection form={form} update={update} options={options} />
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
              <Summary
                label="权重方式"
                value={
                  form.dynamic && form.allocation
                    ? "动态 · " +
                      allocationFrequency(
                        form.allocation,
                        form.factors
                          .filter((row) => row.enabled)
                          .map((row) => row.key),
                      )
                    : "固定权重"
                }
              />
              <Summary
                label="股票调仓"
                value={frequencyLabel[form.rebalanceFrequency]}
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
                <CheckCircleFilled />{" "}
                {strategy ? "配置检查通过，可以保存" : "配置检查通过，可以提交"}
              </Typography.Text>
            )}
            {financialVersionChanged && (
              <Alert
                type="warning"
                showIcon
                title="财务版本已更新"
                description={
                  <>
                    {refreshError ?? "刷新并确认财务版本后再提交。"}
                    <Button
                      loading={refreshingFinancials}
                      onClick={(event) =>
                        void refreshFinancialVersion(event.currentTarget)
                      }
                    >
                      刷新财务版本
                    </Button>
                  </>
                }
              />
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
              icon={strategy ? <SaveOutlined /> : <RocketOutlined />}
              style={{ marginTop: 16 }}
              ref={submitButton}
              disabled={
                !built.request || financialVersionChanged || !!submitting
              }
              loading={submitting === (strategy ? "strategy" : "research")}
              onClick={() => void submit(strategy ? "strategy" : "research")}
            >
              {strategy ? "保存新版本" : "提交研究"}
            </Button>
            {!strategy && (
              <>
                <Button
                  block
                  style={{ marginTop: 8 }}
                  icon={<SaveOutlined />}
                  loading={submitting === "strategy"}
                  disabled={
                    !built.request || financialVersionChanged || !!submitting
                  }
                  onClick={() => void submit("strategy")}
                >
                  保存为策略
                </Button>
                <TopKComparison
                  request={
                    financialVersionChanged || submitting ? null : built.request
                  }
                  size={poolSize(form, options)}
                />
              </>
            )}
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
