import { DeleteOutlined } from "@ant-design/icons";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Flex,
  Input,
  InputNumber,
  Modal,
  Segmented,
  Select,
  Tag,
} from "antd";
import {
  ALPHA_REWARD_LABELS,
  alphaModelApi,
  alphaSearchApi,
  type AlphaDevice,
  type AlphaModelJob,
  type AlphaMode,
  type AlphaReward,
  type AlphaSearchRequest,
  type AlphaSnapshot,
} from "../api/alphaSearch";
import { describeError, newIdempotencyKey } from "../api/http";
import { expressionText, type FormulaInput } from "../api/formulas";
import { focusNavigationHeading, navigate, paths } from "../app/routes";
import { Disclosure } from "../components/Disclosure";
import { AppLink, ErrorState, Loading, PageHeader } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import AlphaModelResults from "./AlphaModelResults";
import { AlphaRunStatus } from "./AlphaRunStatus";
import { AlphaSearchResults } from "./AlphaSearchResults";
import AlphaSeedSources, {
  seedLine,
  seedsFromText,
  trainingCandidates,
  type TrainingSeed,
} from "./AlphaSeedSources";
import "./alphaResearch.css";

export const ALPHA_MODES: Record<AlphaMode, string> = {
  template: "固定模板",
  mutation: "公式变异",
  transformer: "Transformer 搜索",
};

const PERIODS = [
  ["train", "训练"],
  ["validation", "验证"],
  ["test", "留出"],
] as const;

export function alphaMode(value: string | null): AlphaMode | null {
  return value === "template" || value === "mutation" || value === "transformer"
    ? value
    : null;
}

export default function AlphaSearchPage({
  mode,
  modelId,
  seedRefs,
  prefilledSeeds,
  snapshotId,
  from,
}: {
  mode: AlphaMode;
  modelId: string | null;
  seedRefs: string[];
  prefilledSeeds?: string[];
  snapshotId?: string;
  from: string | null;
}) {
  const original = useApiResource(
    from ? (signal) => alphaSearchApi.task(from, signal) : null,
    [from],
  );
  const copied = original.data?.plan;
  const savedId = copied?.model_seeds?.model_id ?? modelId;
  const refs = copied?.model_seeds
    ? Object.entries(copied.model_seeds.segments).flatMap(([key, offsets]) =>
        offsets.map((index) => key + ":" + index),
      )
    : seedRefs;
  const saved = useApiResource(
    savedId ? (signal) => alphaModelApi.task(savedId, signal) : null,
    [savedId],
  );
  const model = saved.data?.result?.alpha_model;
  const chosen = model?.checkpoint_sha256
    ? trainingCandidates(model, refs)
    : [];
  const initial =
    copied ??
    (!refs.length && model?.checkpoint_sha256 && saved.data
      ? {
          ...saved.data.request.parameters,
          mode: "mutation" as const,
          model_version: model.id,
        }
      : undefined);
  return (
    <>
      <PageHeader
        title="新建筛选"
        headingRef={focusNavigationHeading}
        back={{
          to: from ? paths.alphaRun(from) : paths.alphaWorkspace(),
          label: from ? "原筛选任务" : "筛选任务",
        }}
      />
      {original.error ? (
        <ErrorState message={original.error} onRetry={original.reload} />
      ) : original.loading || saved.loading ? (
        <Loading rows={4} />
      ) : saved.error ? (
        <ErrorState message={saved.error} onRetry={saved.reload} />
      ) : refs.length > chosen.length ? (
        <Alert
          type="error"
          title="有训练候选无法读取"
          action={
            <AppLink to={paths.alphaNew()} button={{}}>
              打开空白配置
            </AppLink>
          }
        />
      ) : (
        <AlphaForm
          mode={initial?.mode ?? mode}
          initial={initial}
          preferredSnapshot={model?.snapshot_id ?? snapshotId}
          prefilledSeeds={prefilledSeeds}
          workbench
          trainingSeeds={
            model && chosen.length
              ? { modelId: model.id, candidates: chosen }
              : undefined
          }
        />
      )}
    </>
  );
}

type Options = NonNullable<Awaited<ReturnType<typeof alphaSearchApi.options>>>;

type AlphaFormProps = {
  mode: AlphaMode;
  initial?: AlphaSearchRequest;
  onSubmit?: (body: AlphaSearchRequest) => void;
  seedPanel?: (fields: string[], apply: (items: string[]) => void) => ReactNode;
  trainingOnly?: boolean;
  workbench?: boolean;
  preferredSnapshot?: string;
  prefilledSeeds?: string[];
  submitting?: boolean;
  trainingSeeds?: {
    modelId: string;
    candidates: TrainingSeed[];
  };
};

export function AlphaForm(props: AlphaFormProps) {
  const { mode, initial, preferredSnapshot, workbench, trainingOnly } = props;
  const data = useApiResource(alphaSearchApi.options, []);
  const [snapshotId, setSnapshotId] = useState(
    initial?.snapshot_id ?? preferredSnapshot,
  );
  if (data.error)
    return <ErrorState message={data.error} onRetry={data.reload} />;
  if (!data.data) return <Loading rows={4} />;
  const options = data.data;
  const snapshot = snapshotId
    ? options.snapshots.find((item) => item.id === snapshotId)
    : options.snapshots[0];
  const dataset = options.snapshots.length > 0 && (
    <Flex vertical gap={6}>
      <label htmlFor="alpha-snapshot">行情数据集</label>
      <Select
        id="alpha-snapshot"
        value={snapshot?.id}
        placeholder="请选择行情数据集"
        options={options.snapshots.map((item) => ({
          value: item.id,
          label: item.label,
        }))}
        onChange={setSnapshotId}
      />
    </Flex>
  );
  const content = snapshot ? (
    <AlphaParameters
      key={snapshot.id}
      {...props}
      options={options}
      snapshot={snapshot}
      dataset={dataset}
      initial={snapshot.id === initial?.snapshot_id ? initial : undefined}
    />
  ) : (
    <Card title="数据与股票池">
      <Flex vertical gap={12}>
        {dataset}
        <Alert
          type="info"
          title={
            options.snapshots.length
              ? "原行情数据集不可用，请明确选择新数据集"
              : "当前没有可用于筛选的固定股票池"
          }
          action={<AppLink to={paths.data("market")}>行情下载</AppLink>}
        />
      </Flex>
    </Card>
  );
  return workbench || !snapshot ? (
    content
  ) : (
    <Card
      className="alpha-conditions"
      title={trainingOnly ? "训练条件" : ALPHA_MODES[mode]}
    >
      {content}
    </Card>
  );
}

function FormGroup({
  workbench,
  title,
  children,
}: {
  workbench?: boolean;
  title: string;
  children: ReactNode;
}) {
  const body = (
    <Flex vertical gap={12} className="formula-fields">
      {children}
    </Flex>
  );
  return workbench ? (
    <Card className="alpha-conditions" title={title}>
      {body}
    </Card>
  ) : (
    body
  );
}

function ModelSeedPicker({
  jobs,
  initialId,
  initialSeeds,
  onClose,
  onImport,
}: {
  jobs: AlphaModelJob[];
  initialId?: string;
  initialSeeds: TrainingSeed[];
  onClose: () => void;
  onImport: (id: string, candidates: TrainingSeed[]) => void;
}) {
  const [id, setId] = useState(initialId ?? jobs[0]?.id);
  const model = jobs.find((job) => job.id === id)?.result?.alpha_model;
  return (
    <Modal
      open
      title="从 Transformer 导入已生成公式"
      width={920}
      footer={null}
      onCancel={onClose}
    >
      <Flex vertical gap={12}>
        <Select
          aria-label="选择训练候选的来源模型"
          value={id}
          disabled={Boolean(initialId)}
          options={jobs.map((job) => ({
            value: job.id,
            label:
              job.request.parameters.snapshot_id + " · " + job.id.slice(-8),
          }))}
          onChange={setId}
        />
        {model && (
          <AlphaModelResults
            key={model.id}
            model={model}
            initialRefs={initialSeeds.map(
              ({ key, index }) => key + ":" + index,
            )}
            onImport={(refs) =>
              onImport(model.id, trainingCandidates(model, refs))
            }
          />
        )}
      </Flex>
    </Modal>
  );
}

function AlphaParameters({
  options,
  snapshot,
  mode: initialMode,
  dataset,
  initial,
  onSubmit,
  seedPanel,
  trainingOnly,
  workbench,
  submitting,
  trainingSeeds,
  prefilledSeeds,
}: AlphaFormProps & {
  options: Options;
  snapshot: AlphaSnapshot;
  dataset: ReactNode;
}) {
  const { limits, horizons } = options;
  const [mode, setMode] = useState(initialMode);
  const modeOption = options.modes.find((option) => option.id === mode);
  const available = modeOption?.available === true;
  const canSwitchMode =
    workbench && !trainingOnly && initialMode !== "transformer";
  const usesMutation = mode === "mutation";
  const deviceLabel = useId();
  const rewardLabel = useId();
  const seedHeading = useId();
  const importedHeading = useId();
  const trainingOptions = options.transformer;
  const batchEnabled = mode === "transformer" && !!trainingOptions;
  const models = useApiResource(usesMutation ? alphaModelApi.list : null, [
    mode,
  ]);
  const [modelVersion, setModelVersion] = useState<string | undefined>(
    initial?.model_version,
  );
  const [imported, setImported] = useState(trainingSeeds?.candidates ?? []);
  const [importModel, setImportModel] = useState(trainingSeeds?.modelId);
  const [picking, setPicking] = useState(false);
  const storedModels = (models.data?.items ?? []).filter(
    (job) => job.result?.alpha_model.checkpoint_sha256,
  );
  const selectableModels = imported.length
    ? storedModels.filter((job) => job.id === importModel)
    : storedModels;
  const [device, setDevice] = useState<AlphaDevice>(
    initial?.device ??
      (trainingOptions?.devices.cpu === false && trainingOptions.devices.cuda
        ? "cuda"
        : "cpu"),
  );
  const [batchSize, setBatchSize] = useState(
    initial?.training?.batch_size ??
      trainingOptions?.defaults.batch_size ??
      1024,
  );
  const [updates, setUpdates] = useState(
    initial?.training?.updates_per_fold ??
      trainingOptions?.defaults.updates_per_fold ??
      400,
  );
  const [reward, setReward] = useState<AlphaReward>(
    initial?.training?.reward ?? "rank_ic",
  );
  const [codes, setCodes] = useState(
    initial
      ? initial.codes.filter((code) => snapshot.codes.includes(code))
      : snapshot.codes.slice(0, limits.max_codes),
  );
  const [fields, setFields] = useState(
    initial
      ? initial.fields.filter((field) => snapshot.fields.includes(field))
      : snapshot.fields,
  );
  const [seeds, setSeeds] = useState(
    (initial?.seeds ?? prefilledSeeds ?? []).map(seedLine).join("\n"),
  );
  const [selectedHorizon, setSelectedHorizon] = useState(
    initial?.horizon_ids.length === 5
      ? "all"
      : (initial?.horizon_ids[0] ?? horizons[0]?.id ?? ""),
  );
  const [folds, setFolds] = useState(initial?.folds ?? snapshot.defaults);
  const [candidateCount, setCandidateCount] = useState(
    Math.min(
      Math.max(
        initial?.candidate_count ?? (mode === "transformer" ? 24 : 6),
        imported.length + 2,
      ),
      limits.candidate_count,
    ),
  );
  const [foldSeconds, setFoldSeconds] = useState(
    initial?.fold_seconds ??
      Math.min(batchEnabled ? 600 : 180, limits.fold_seconds),
  );
  const [totalSeconds, setTotalSeconds] = useState(
    initial?.total_seconds ??
      Math.min(folds.length * foldSeconds, limits.total_seconds),
  );
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const active = useRef(false);
  const submission = useRef<{ payload: string; key: string } | undefined>(
    undefined,
  );
  const errorSummary = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (error) errorSummary.current?.focus();
  }, [error]);

  const horizonIds =
    selectedHorizon === "all"
      ? horizons.map((row) => row.id)
      : [selectedHorizon];
  const planned = horizonIds.length * folds.length * foldSeconds;
  const seedList = seedsFromText(seeds);
  const modelSlots = Math.max(0, candidateCount - seedList.length);
  const currentImports = usesMutation ? imported : [];
  const scopedSeeds = currentImports.reduce<Record<string, number[]>>(
    (groups, candidate) => {
      (groups[candidate.key] ??= []).push(candidate.index);
      return groups;
    },
    {},
  );
  const maxSeedCount = Math.max(
    seedList.length,
    ...Object.values(scopedSeeds).map(
      (indices) => indices.length + seedList.length,
    ),
  );
  function seedIssue({ key, cutoff }: TrainingSeed) {
    const [horizon, fold] = key.split(":");
    const target = folds[Number(fold) - 1];
    if (!horizonIds.includes(horizon) || !target) return "此周期或折次未选中";
    if (cutoff && cutoff.slice(0, 10) >= target.validation[0])
      return "验证起点须晚于 " + cutoff.slice(0, 10);
    return null;
  }
  const settingsIssue = !available
    ? (modeOption?.reason ?? "当前生成方式不可用")
    : codes.length < limits.min_codes ||
        codes.length > limits.max_codes ||
        !fields.length ||
        !selectedHorizon
      ? "请在允许的范围内选择股票、计算字段和预测周期。"
      : currentImports.some(seedIssue)
        ? "请处理训练候选的周期或日期冲突。"
        : maxSeedCount > candidateCount
          ? "种子数超过候选名额，请移除种子或增加每折候选数。"
          : usesMutation && modelVersion && candidateCount - maxSeedCount < 2
            ? "请为已训练模型和公式变异各留至少一个验证名额。"
            : batchEnabled && !trainingOptions?.devices[device]
              ? "当前训练设备不可用。"
              : null;

  function importCandidates(id: string, items: TrainingSeed[]) {
    setImported(items);
    setImportModel(id);
    setPicking(false);
  }
  function appendSeeds(items: FormulaInput[]) {
    setSeeds((current) => {
      const lines = new Map(
        seedsFromText(current).map((seed) => [
          expressionText(seed),
          seedLine(seed),
        ]),
      );
      for (const seed of items) lines.set(expressionText(seed), seedLine(seed));
      return Array.from(lines.values()).join("\n");
    });
  }
  function updatePeriod(
    index: number,
    phase: (typeof PERIODS)[number][0],
    side: 0 | 1,
    value: string,
  ) {
    setFolds((current) =>
      current.map((fold, i) =>
        i === index
          ? {
              ...fold,
              [phase]:
                side === 0 ? [value, fold[phase][1]] : [fold[phase][0], value],
            }
          : fold,
      ),
    );
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (active.current || settingsIssue) return;
    const request: AlphaSearchRequest = {
      mode,
      snapshot_id: snapshot.id,
      financial_version: snapshot.financial_version,
      codes,
      fields,
      seeds: seedList,
      folds,
      horizon_ids: horizonIds,
      candidate_count: candidateCount,
      fold_seconds: foldSeconds,
      total_seconds: totalSeconds,
      ...(mode === "mutation" && modelVersion
        ? { model_version: modelVersion }
        : {}),
      ...(importModel && currentImports.length
        ? {
            model_seeds: {
              model_id: importModel,
              segments: scopedSeeds,
            },
          }
        : {}),
      ...(batchEnabled
        ? {
            device,
            training: {
              batch_size: batchSize,
              updates_per_fold: updates,
              ...(reward === "net_return" ? { reward } : {}),
              ...(!trainingOnly && initial?.training?.validation_metric
                ? { validation_metric: initial.training.validation_metric }
                : {}),
            },
          }
        : {}),
    };
    if (onSubmit) {
      setError(null);
      onSubmit(request);
      return;
    }
    const payload = JSON.stringify(request);
    if (submission.current?.payload !== payload)
      submission.current = { payload, key: newIdempotencyKey("alpha-search") };
    active.current = true;
    setPending(true);
    setError(null);
    try {
      const task = await alphaSearchApi.start(request, submission.current.key);
      submission.current = undefined;
      navigate(paths.alphaRun(task.id), { focusHeading: true });
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      active.current = false;
      setPending(false);
    }
  }

  const action = (
    <Flex vertical gap={8} className="formula-fields">
      {settingsIssue && <Alert type="warning" title={settingsIssue} />}
      {error && (
        <div ref={errorSummary} tabIndex={-1}>
          <Alert title={error} type="error" />
        </div>
      )}
      <Button
        type="primary"
        htmlType="submit"
        loading={pending || submitting}
        disabled={Boolean(settingsIssue)}
      >
        {trainingOnly
          ? "开始训练"
          : onSubmit
            ? "检查本轮设置"
            : workbench
              ? "开始筛选"
              : "开始搜索"}
      </Button>
    </Flex>
  );

  return (
    <form autoComplete="off" onSubmit={(event) => void submit(event)}>
      <div className={workbench ? "with-aside alpha-editor" : undefined}>
        <Flex vertical gap={16} className="formula-fields">
          <FormGroup title="数据与股票池" workbench={workbench}>
            {dataset}
            <div className="alpha-dataset-meta">
              <span>
                {snapshot.start} 至 {snapshot.end} · {snapshot.codes.length}{" "}
                只股票 · {snapshot.sessions} 个交易日
              </span>
              <span>
                行情版本 <code>{snapshot.version}</code>
                {snapshot.financial_version ? (
                  <>
                    {" "}
                    · 财务版本 <code>{snapshot.financial_version}</code>
                  </>
                ) : null}
              </span>
            </div>
            {snapshot.is_synthetic === false ? (
              <Alert
                type="info"
                title="历史行情可用时点未认证"
                description="研究按交易日 18:00 估计当日行情可用。历史供应商修订和原始发布时间未认证。"
              />
            ) : null}
            <div className="alpha-data-fields">
              <Flex vertical gap={6}>
                <label htmlFor="alpha-codes">
                  股票池（{limits.min_codes}–{limits.max_codes} 只）
                </label>
                <Select
                  mode="multiple"
                  id="alpha-codes"
                  value={codes}
                  options={snapshot.codes.map((code) => ({
                    label: code,
                    value: code,
                  }))}
                  onChange={setCodes}
                  maxCount={limits.max_codes}
                  maxTagCount="responsive"
                />
                <p className="formula-muted" aria-live="polite">
                  已选 {codes.length} 只股票
                </p>
              </Flex>
              <Flex vertical gap={6}>
                <label htmlFor="alpha-fields">计算字段</label>
                <Select
                  mode="multiple"
                  id="alpha-fields"
                  value={fields}
                  options={snapshot.fields.map((field) => ({
                    label: field,
                    value: field,
                  }))}
                  onChange={setFields}
                  maxTagCount="responsive"
                />
              </Flex>
            </div>
          </FormGroup>
          {!trainingOnly && (
            <FormGroup title="候选生成" workbench={workbench}>
              {canSwitchMode && (
                <Segmented<AlphaMode>
                  aria-label="候选生成方式"
                  options={[
                    { value: "mutation", label: "公式变异" },
                    { value: "template", label: "固定模板" },
                  ]}
                  value={mode}
                  onChange={(value) => {
                    setMode(value);
                    setError(null);
                  }}
                />
              )}
              <section
                className="alpha-seed-config"
                aria-labelledby={seedHeading}
              >
                <h2 id={seedHeading}>种子来源</h2>
                {usesMutation && workbench && (
                  <Flex wrap align="center" gap={8}>
                    <Button
                      loading={models.loading}
                      disabled={!selectableModels.length}
                      onClick={() => setPicking(true)}
                    >
                      从 Transformer 导入公式
                    </Button>
                    {models.data && !storedModels.length && (
                      <AppLink to={paths.alphaModels()}>查看模型与训练</AppLink>
                    )}
                  </Flex>
                )}
                {usesMutation && workbench && models.error && (
                  <Alert
                    type="warning"
                    title={models.error}
                    action={
                      <Button onClick={models.reload}>重试读取模型</Button>
                    }
                  />
                )}
                {usesMutation && imported.length ? (
                  <section
                    className="alpha-imported-seeds"
                    aria-labelledby={importedHeading}
                  >
                    <header>
                      <h3 id={importedHeading}>带入的训练候选</h3>
                      {importModel && (
                        <AppLink to={paths.alphaModels(importModel)}>
                          模型 {importModel.slice(-8)}
                        </AppLink>
                      )}
                      <span className="formula-muted" aria-live="polite">
                        {imported.length} 条
                      </span>
                    </header>
                    <ul>
                      {imported.map((candidate) => {
                        const { key, index, formula } = candidate;
                        const [horizon, fold] = key.split(":");
                        const period =
                          horizons.find((item) => item.id === horizon)?.label ??
                          horizon;
                        const scope = `第 ${fold} 折 · ${period}`;
                        return (
                          <li key={key + ":" + index}>
                            <Tag>{scope}</Tag>
                            <Flex
                              vertical
                              gap={2}
                              className="alpha-imported-expression"
                            >
                              <code>{expressionText(formula)}</code>
                              {seedIssue(candidate) && (
                                <small className="alpha-seed-issue">
                                  {seedIssue(candidate)}
                                </small>
                              )}
                            </Flex>
                            <Button
                              type="text"
                              size="small"
                              icon={<DeleteOutlined />}
                              aria-label={`移除${scope}第 ${index + 1} 条候选`}
                              onClick={() =>
                                setImported((current) =>
                                  current.filter(
                                    (item) =>
                                      item.key !== key || item.index !== index,
                                  ),
                                )
                              }
                            >
                              移除
                            </Button>
                          </li>
                        );
                      })}
                    </ul>
                  </section>
                ) : null}
                {seedPanel?.(
                  fields,
                  mode === "transformer"
                    ? appendSeeds
                    : (items) => {
                        setSeeds(items.join("\n"));
                        setCandidateCount((current) =>
                          Math.max(current, items.length),
                        );
                      },
                )}
                {mode !== "template" ? (
                  <AlphaSeedSources
                    fields={fields}
                    seeds={seedList}
                    apply={appendSeeds}
                  />
                ) : null}
                <Flex vertical gap={6}>
                  <label htmlFor="alpha-seeds">种子公式（每行一条）</label>
                  <Input.TextArea
                    id="alpha-seeds"
                    autoComplete="off"
                    value={seeds}
                    rows={3}
                    onChange={(event) => setSeeds(event.target.value)}
                  />
                </Flex>
                {mode === "transformer" ? (
                  <p className="formula-muted">
                    也可以直接粘贴公式。种子会用训练段评分，模型可在抽样时把它们作为子公式组合。
                  </p>
                ) : null}
                {mode === "mutation" ? (
                  <Disclosure
                    label="使用已训练模型生成新候选"
                    className="alpha-seed-draft"
                  >
                    <Flex vertical gap={8} className="formula-fields">
                      <label htmlFor="alpha-saved-model">选择模型版本</label>
                      <Select
                        id="alpha-saved-model"
                        value={modelVersion}
                        allowClear
                        loading={models.loading}
                        placeholder="仅使用种子和公式变异"
                        options={(models.data?.items ?? []).flatMap((job) => {
                          const model = job.result?.alpha_model;
                          if (
                            !model?.checkpoint_sha256 ||
                            Object.keys(model.segments).length < 2
                          )
                            return [];
                          return [
                            {
                              value: model.id,
                              label: `${model.snapshot_id} · ${model.id.slice(-8)}`,
                              disabled: model.fields.some(
                                (field) => !fields.includes(field),
                              ),
                            },
                          ];
                        })}
                        onChange={setModelVersion}
                      />
                      {!workbench && models.error ? (
                        <Alert type="warning" title={models.error} />
                      ) : null}
                    </Flex>
                  </Disclosure>
                ) : null}
              </section>
            </FormGroup>
          )}
          <FormGroup
            title={trainingOnly ? "训练范围与预算" : "验证与回测"}
            workbench={workbench}
          >
            <label htmlFor="alpha-horizon">预测周期</label>
            <Select
              id="alpha-horizon"
              value={selectedHorizon}
              options={[
                ...horizons.map((item) => ({
                  label: item.label,
                  value: item.id,
                })),
                { label: "五档对照", value: "all" },
              ]}
              onChange={(value) => {
                setSelectedHorizon(value);
                const groups = value === "all" ? horizons.length : 1;
                setTotalSeconds(
                  Math.min(
                    groups * folds.length * foldSeconds,
                    limits.total_seconds,
                  ),
                );
              }}
            />
            <p className="formula-muted">
              次交易日开盘入场。自然周和自然月遇休市顺延到交易日。
            </p>
            {folds.map((fold, i) => (
              <fieldset className="alpha-search-fold" key={i}>
                <legend>第 {i + 1} 折</legend>
                {PERIODS.map(([phase, label]) => (
                  <div key={phase} className="alpha-search-period">
                    <label>
                      {label}起始
                      <Input
                        type="date"
                        required
                        min={snapshot.start}
                        max={snapshot.end}
                        value={fold[phase][0]}
                        onChange={(event) =>
                          updatePeriod(i, phase, 0, event.target.value)
                        }
                      />
                    </label>
                    <label>
                      {label}结束
                      <Input
                        type="date"
                        required
                        min={fold[phase][0] || snapshot.start}
                        max={snapshot.end}
                        value={fold[phase][1]}
                        onChange={(event) =>
                          updatePeriod(i, phase, 1, event.target.value)
                        }
                      />
                    </label>
                  </div>
                ))}
                <label>
                  观察截止
                  <Input
                    type="date"
                    required
                    min={fold.test[1] || snapshot.start}
                    max={snapshot.end}
                    value={fold.observation_end}
                    onChange={(event) =>
                      setFolds((current) =>
                        current.map((row, index) =>
                          index === i
                            ? { ...row, observation_end: event.target.value }
                            : row,
                        ),
                      )
                    }
                  />
                </label>
              </fieldset>
            ))}
            <div className="alpha-search-budget">
              <label>
                {trainingOnly
                  ? "每折保存的候选公式数"
                  : batchEnabled
                    ? "每档每折验证候选数"
                    : "每档每折候选数"}
                <InputNumber
                  aria-label="每档每折候选数"
                  value={candidateCount}
                  min={1}
                  max={limits.candidate_count}
                  precision={0}
                  onChange={(value) =>
                    value !== null && setCandidateCount(value)
                  }
                />
              </label>
              <label>
                每档每折限时（秒）
                <InputNumber
                  aria-label="每档每折限时（秒）"
                  value={foldSeconds}
                  min={1}
                  max={limits.fold_seconds}
                  precision={0}
                  onChange={(value) => value !== null && setFoldSeconds(value)}
                />
              </label>
              <label>
                总限时（秒）
                <InputNumber
                  aria-label="总限时（秒）"
                  value={totalSeconds}
                  min={1}
                  max={limits.total_seconds}
                  precision={0}
                  onChange={(value) => value !== null && setTotalSeconds(value)}
                />
              </label>
            </div>
            {batchEnabled && trainingOptions ? (
              <>
                <div className="alpha-search-budget">
                  <div className="alpha-training-device">
                    <span id={deviceLabel}>训练设备</span>
                    <Segmented<AlphaDevice>
                      aria-labelledby={deviceLabel}
                      value={device}
                      onChange={setDevice}
                      options={[
                        {
                          label: "CPU",
                          value: "cpu",
                          disabled: !trainingOptions.devices.cpu,
                        },
                        {
                          label: "GPU",
                          value: "cuda",
                          disabled: !trainingOptions.devices.cuda,
                        },
                      ]}
                    />
                  </div>
                  <label>
                    每批抽样公式数
                    <InputNumber
                      aria-label="每批抽样公式数"
                      value={batchSize}
                      min={trainingOptions.limits.batch_size[0]}
                      max={trainingOptions.limits.batch_size[1]}
                      precision={0}
                      onChange={(value) =>
                        value !== null && setBatchSize(value)
                      }
                    />
                  </label>
                  <label>
                    每档每折更新次数
                    <InputNumber
                      aria-label="每档每折更新次数"
                      value={updates}
                      min={trainingOptions.limits.updates_per_fold[0]}
                      max={trainingOptions.limits.updates_per_fold[1]}
                      precision={0}
                      onChange={(value) => value !== null && setUpdates(value)}
                    />
                  </label>
                </div>
                <div className="alpha-training-device">
                  <span id={rewardLabel}>训练奖励</span>
                  <Segmented<AlphaReward>
                    aria-labelledby={rewardLabel}
                    value={reward}
                    onChange={setReward}
                    options={[
                      { label: ALPHA_REWARD_LABELS.rank_ic, value: "rank_ic" },
                      {
                        label: ALPHA_REWARD_LABELS.net_return,
                        value: "net_return",
                      },
                    ]}
                  />
                </div>
                {reward === "net_return" && (
                  <p className="formula-muted">
                    用 Qlib
                    按日评估候选的扣费净收益。每日检查持仓，符合条件才换仓。建议先用小批量测时。
                  </p>
                )}
                <p className="formula-muted">
                  每折训练抽样 {(batchSize * updates).toLocaleString("zh-CN")}{" "}
                  条。
                  {trainingOnly
                    ? "训练完成后保存模型权重和候选。"
                    : `种子 ${seedList.length} 条，最多 ${modelSlots} 条模型候选进入验证。`}
                  {trainingOptions.devices.cuda
                    ? ""
                    : "当前 Worker 未检测到可用的 CUDA 环境。"}
                </p>
              </>
            ) : null}
            <p className="formula-muted">
              {horizonIds.length} 档 × {folds.length} 折 · 分档预算合计{" "}
              {planned} 秒 · 本次最多 {totalSeconds} 秒
            </p>
            {mode === "transformer" && !batchEnabled ? (
              <p className="formula-muted">
                每折种子占 {seedList.length} 个名额，模型最多提议 {modelSlots}{" "}
                次。
                {modelSlots === 0
                  ? "本轮没有模型提议名额。"
                  : modelSlots === 1
                    ? "首条提议后更新，本折没有后续提议使用更新后的权重。"
                    : "模型每折重新初始化，后续提议使用本折训练奖励更新后的权重。"}
              </p>
            ) : null}
          </FormGroup>
          {!workbench && action}
        </Flex>
        {workbench && (
          <aside className="aside-sticky">
            <Card title={trainingOnly ? "训练摘要" : "筛选摘要"}>
              <Flex vertical gap={14}>
                <Descriptions
                  size="small"
                  column={1}
                  items={[
                    { key: "data", label: "数据集", children: snapshot.label },
                    {
                      key: "codes",
                      label: "股票池",
                      children: codes.length + " 只股票",
                    },
                    {
                      key: "mode",
                      label: trainingOnly ? "设备" : "生成方式",
                      children: trainingOnly
                        ? device.toUpperCase()
                        : ALPHA_MODES[mode],
                    },
                    {
                      key: "horizon",
                      label: "预测周期",
                      children:
                        selectedHorizon === "all"
                          ? "全部五档"
                          : horizons.find((item) => item.id === selectedHorizon)
                              ?.label,
                    },
                    {
                      key: "folds",
                      label: "时间划分",
                      children: folds.length + " 折",
                    },
                    ...(trainingOnly
                      ? [
                          {
                            key: "training",
                            label: "每档每折",
                            children:
                              batchSize + " 条／批 × " + updates + " 次",
                          },
                        ]
                      : [
                          {
                            key: "seed",
                            label: "种子",
                            children:
                              seedList.length +
                              " 条通用 · " +
                              currentImports.length +
                              " 条按折导入",
                          },
                          {
                            key: "model",
                            label: "模型补充",
                            children:
                              usesMutation && modelVersion
                                ? modelVersion.slice(-8)
                                : "关闭",
                          },
                          {
                            key: "portfolio",
                            label: "组合调仓",
                            children: "每日",
                          },
                        ]),
                  ]}
                />
                {action}
              </Flex>
            </Card>
          </aside>
        )}
      </div>
      {picking && (
        <ModelSeedPicker
          jobs={selectableModels}
          initialId={imported.length ? importModel : undefined}
          initialSeeds={imported}
          onClose={() => setPicking(false)}
          onImport={importCandidates}
        />
      )}
    </form>
  );
}

export function AlphaTaskPage({
  id,
  search: view,
}: {
  id: string;
  search: URLSearchParams;
}) {
  const [terminal, setTerminal] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const result = useApiResource(
    (signal) => alphaSearchApi.task(id, signal),
    [id],
    {
      pollMs: terminal ? null : 1500,
      discardUnavailableData: true,
    },
  );
  const status = result.data?.task.status;
  useEffect(() => {
    if (status && status !== "queued" && status !== "running")
      setTerminal(true);
  }, [status]);
  const taskHeader = (
    <PageHeader
      title="筛选任务详情"
      subtitle={
        result.data &&
        ALPHA_MODES[result.data.plan.mode] +
          " · " +
          result.data.task.id.slice(-8)
      }
      headingRef={focusNavigationHeading}
      back={{ to: paths.alphaWorkspace(), label: "返回因子筛选" }}
      extra={
        result.data && (
          <AppLink
            to={paths.alphaNew({ from: result.data.task.id })}
            button={{}}
          >
            复制配置
          </AppLink>
        )
      }
    />
  );
  if (result.error || !result.data)
    return (
      <>
        {taskHeader}
        {result.error ? (
          <ErrorState message={result.error} onRetry={result.reload} />
        ) : (
          <Loading rows={5} />
        )}
      </>
    );
  const {
    plan,
    task,
    bindings,
    result: search,
    stop_requested: stopRequested,
  } = result.data;
  return (
    <>
      {taskHeader}
      <AlphaRunStatus
        title="搜索任务"
        task={task}
        plan={plan}
        showHorizons={!search}
        error={cancelError ?? task.error}
        actions={
          <>
            <AppLink to={paths.tasks(task.id)}>任务中心</AppLink>
            {search ? (
              <Button href={alphaSearchApi.download(task.id)}>下载结果</Button>
            ) : null}
            {!terminal ? (
              <Button
                loading={stopping}
                disabled={stopRequested}
                onClick={async () => {
                  setStopping(true);
                  setCancelError(null);
                  try {
                    await alphaSearchApi.stop(task.id);
                    result.reload();
                  } catch (failure) {
                    setCancelError(describeError(failure));
                  } finally {
                    setStopping(false);
                  }
                }}
              >
                {stopRequested ? "已请求停止" : "停止任务"}
              </Button>
            ) : null}
          </>
        }
      >
        <Disclosure label="冻结计划" className="alpha-frozen-plan">
          <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }}>
            <Descriptions.Item label="行情">
              {plan.snapshot_id}
            </Descriptions.Item>
            <Descriptions.Item label="采用快照">
              <code>{bindings.snapshot.data_version}</code>
            </Descriptions.Item>
            {bindings.financials && (
              <Descriptions.Item label="财务版本">
                <code>{bindings.financials.version}</code>
              </Descriptions.Item>
            )}
            <Descriptions.Item label="字段">
              {plan.fields.join("、")}
            </Descriptions.Item>
            <Descriptions.Item label="预算">
              每档每折 {plan.candidate_count} 条 / {plan.fold_seconds}{" "}
              秒，累计最多 {plan.total_seconds} 秒
            </Descriptions.Item>
            {plan.training && (
              <Descriptions.Item label="Transformer 训练">
                {plan.device === "cuda" ? "GPU" : "CPU"} · 每折{" "}
                {plan.training.batch_size} 条／批 ×{" "}
                {plan.training.updates_per_fold} 次{" · "}
                {ALPHA_REWARD_LABELS[plan.training.reward ?? "rank_ic"]}
              </Descriptions.Item>
            )}
          </Descriptions>
        </Disclosure>
      </AlphaRunStatus>
      {search ? (
        <AlphaSearchResults
          result={search}
          view={view}
          selectionTaskId={task.request.selection_task_id ?? task.id}
        />
      ) : task.status === "succeeded" ? (
        <ErrorState
          message="搜索已完成，结果暂不可读。"
          onRetry={result.reload}
        />
      ) : null}
    </>
  );
}
