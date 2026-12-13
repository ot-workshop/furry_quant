import {
  useTrainingDraft,
  type TrainingDraft,
} from "../research/trainingDraft";
import { formulaApi } from "../api/formulas";
import type { SavedResearchFormula } from "../api/research";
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
import { comparisonSuggestion } from "../research/comparisonForm";
import { buildExperiment } from "../research/experiments";
import { NeutralizationControls } from "../research/sections/NeutralizationControls";
import { useMemo, useState, useRef } from "react";
import {
  Alert,
  App,
  Button,
  Card,
  ConfigProvider,
  Flex,
  List,
  Space,
  Typography,
  Tabs,
} from "antd";
import { PlusOutlined } from "@ant-design/icons";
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
import { ExperimentSplitFields } from "./ExperimentSplitFields";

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
    fromTask || search.get("mode") === "comparison" ? "comparison" : "split",
  );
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
  const training = useTrainingDraft(resource.data?.options ?? null, true);
  const catalog = useApiResource(
    resource.data?.options.allocation && !selection ? formulaApi.list : null,
    [Boolean(resource.data?.options.allocation), selection],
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

  if (training.enabled && resource.data && !training.data)
    return training.error ? (
      <ErrorState message={training.error} onRetry={training.reload} />
    ) : (
      <Loading rows={8} />
    );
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
  const splitForm = (
    <ExperimentForm
      key={selection ?? training.query}
      training={training.data}
      options={options.data}
      formulas={catalog.data?.items}
      seed={resource.data?.seed ?? null}
      active={Boolean(selection) || tab === "split"}
      sourceRefresh={sourceRefresh}
    />
  );
  if (selection || training.enabled) return splitForm;
  return (
    <>
      {catalog.error && (
        <Alert
          type="warning"
          showIcon
          title="公式库暂不可用，普通因子仍可使用"
          action={<Button onClick={catalog.reload}>重试</Button>}
        />
      )}
      <Tabs
        activeKey={tab}
        destroyOnHidden={false}
        onChange={setTab}
        items={[
          { key: "split", label: "分段比较", children: splitForm },
          {
            key: "comparison",
            label: "收益来源对照",
            children: (
              <ReturnComparisonNew
                options={options.data}
                research={prefill?.request ?? null}
                formulas={catalog.data?.items}
                active={tab === "comparison"}
                sourceRefresh={sourceRefresh}
              />
            ),
          },
        ]}
      />
    </>
  );
}

function ExperimentForm({
  training,
  formulas,
  options,
  seed,
  active,
  sourceRefresh,
}: {
  formulas?: SavedResearchFormula[];
  options: ResearchOptions;
  seed: SelectionDraft | null;
  training: TrainingDraft | null;
  active: boolean;
  sourceRefresh: Pick<ApiState<unknown>, "reload" | "refreshing" | "error">;
}) {
  const { message } = App.useApp();
  const definitions = options.factor_definitions;
  const [form, setForm] = useState<FormState>(() =>
    training
      ? training.form
      : seed
        ? formFromRequest(seed.research, options).form
        : {
            ...defaultForm(options),
            name: "方案比较",
          },
  );
  const coverage = financialCoverage(form, options);
  const hasFinancialVersion = Boolean(options.financial_data?.version);
  const [candidates, setCandidates] = useState<Candidate[]>(() =>
    training
      ? [
          {
            id: "selected",
            name: "训练公式 · 固定权重",
            factors: training.form.factors,
          },
          ...(training.form.factors.filter((f) => f.enabled).length > 1 &&
          options.allocation
            ? [
                {
                  id: "adaptive",
                  name: "训练公式 · 动态权重",
                  factors: training.form.factors,
                  allocation: options.allocation,
                },
              ]
            : []),
        ]
      : seed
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
  const serial = useRef(candidates.length);
  const [splits, setSplits] = useState<{
    validation: string;
    trainEnd?: string;
  }>({
    trainEnd: training?.trainEnd ?? seed?.periods.train.end,
    validation: training?.validation ?? seed?.periods.validation.start ?? "",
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

  const built = useMemo(
    () =>
      buildExperiment(
        form,
        options,
        candidates,
        splits,
        seed?.reference,
        formulas,
      ),
    [form, options, candidates, splits, seed, formulas],
  );
  const suggestion = useMemo(
    () =>
      seed ? null : comparisonSuggestion(form, options, candidates, "split"),
    [form, options, candidates, seed],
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
          {training && (
            <Alert
              type="info"
              showIcon
              title="探索性比较 · 按训练段选优，验证段只测试入选方案"
              description="沿用模型的训练与验证区间、交易费用和无风险利率，区间间隔不计入选优。初始等权，按 1 日收益评估，分组与最小截面沿用研究默认值。"
            />
          )}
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
          />
          <ExperimentSplitFields
            form={form}
            options={options}
            splits={splits}
            setSplits={setSplits}
            built={built}
          />
          <Card
            title="候选方案"
            extra={
              <Button
                icon={<PlusOutlined />}
                disabled={candidates.length >= 8}
                onClick={() => {
                  const index = serial.current++;
                  setCandidates((current) => [
                    ...current,
                    candidate(
                      index,
                      training ? [] : ["momentum"],
                      definitions,
                      coverage,
                      hasFinancialVersion,
                    ),
                  ]);
                }}
              >
                添加方案
              </Button>
            }
          >
            <Flex vertical gap={16}>
              {training && candidates.length === 1 && (
                <Alert
                  type="info"
                  showIcon
                  title="请自行添加第二个方案，或复制已有方案后修改因子和权重。"
                  action={
                    <Button
                      onClick={() => {
                        const index = serial.current++;
                        setCandidates((current) => [
                          ...current,
                          candidate(
                            index,
                            ["momentum"],
                            definitions,
                            coverage,
                            hasFinancialVersion,
                          ),
                        ]);
                      }}
                    >
                      添加动量对照
                    </Button>
                  }
                />
              )}
              {candidates.map((item, index) => (
                <ConfigProvider
                  key={item.id}
                  componentDisabled={
                    Boolean(seed && item.id === "milp") || waiting
                  }
                >
                  <CandidateEditor
                    value={item}
                    formulas={formulas}
                    split
                    onCopy={
                      candidates.length < 8
                        ? () => {
                            const index = serial.current++;
                            setCandidates((current) => [
                              ...current,
                              {
                                ...item,
                                id: `plan_${index}`,
                                name: `${item.name} 副本 ${index}`,
                                factors: item.factors.map((f) => ({ ...f })),
                              },
                            ]);
                          }
                        : undefined
                    }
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
          <EvaluationSection form={form} update={update} options={options} />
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
