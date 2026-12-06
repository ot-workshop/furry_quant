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
  Flex,
  Input,
  InputNumber,
  Segmented,
  Select,
} from "antd";
import {
  alphaSearchApi,
  type AlphaDevice,
  type AlphaMode,
  type AlphaSearchRequest,
  type AlphaSnapshot,
} from "../api/alphaSearch";
import { describeError, newIdempotencyKey } from "../api/http";
import { expressionText, type FormulaInput } from "../api/formulas";
import { focusNavigationHeading, navigate, paths } from "../app/routes";
import {
  AppLink,
  ErrorState,
  Loading,
  PageHeader,
  StatusTag,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { AlphaSearchResults } from "./AlphaSearchResults";
import AlphaSeedSources, { seedLine, seedsFromText } from "./AlphaSeedSources";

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

export function AlphaModeLinks({ current }: { current?: AlphaMode }) {
  return (
    <Flex gap={8} wrap className="formula-actions" aria-label="搜索方式">
      {(Object.entries(ALPHA_MODES) as [AlphaMode, string][]).map(
        ([id, label]) => (
          <AppLink
            key={id}
            to={paths.alphaSearch(id)}
            aria-current={id === current ? "page" : undefined}
            button={{ type: id === current ? "primary" : "default" }}
            focusHeading
          >
            {label}
          </AppLink>
        ),
      )}
    </Flex>
  );
}

export default function AlphaSearchPage({
  mode,
  taskId,
}: {
  mode: AlphaMode;
  taskId: string | null;
}) {
  return (
    <>
      <PageHeader
        title={ALPHA_MODES[mode]}
        headingRef={(heading) => focusNavigationHeading(heading)}
        back={
          taskId
            ? { to: paths.alphaSearch(mode), label: "搜索配置" }
            : undefined
        }
        extra={
          !taskId ? (
            <AppLink to={paths.formulaGenerate()}>原固定样例</AppLink>
          ) : undefined
        }
      />
      <AlphaModeLinks current={mode} />
      {taskId ? (
        <AlphaTask key={taskId} id={taskId} />
      ) : (
        <AlphaForm mode={mode} />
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
};

export function AlphaForm({
  mode,
  initial,
  onSubmit,
  seedPanel,
}: AlphaFormProps) {
  const data = useApiResource(alphaSearchApi.options, []);
  const [snapshotId, setSnapshotId] = useState(initial?.snapshot_id);
  if (data.error)
    return <ErrorState message={data.error} onRetry={data.reload} />;
  if (!data.data) return <Loading rows={4} />;
  const options = data.data;
  const modeOption = options.modes.find((option) => option.id === mode);
  const snapshot =
    options.snapshots.find((item) => item.id === snapshotId) ??
    options.snapshots[0];
  return (
    <Card title="搜索条件">
      <Flex vertical gap={12} className="formula-fields">
        {!modeOption?.available ? (
          <Alert
            type="warning"
            title={modeOption?.reason ?? "此搜索方式暂不可用"}
            action={<Button onClick={data.reload}>重新检查</Button>}
          />
        ) : null}
        {options.snapshots.length ? (
          <>
            <label htmlFor="alpha-snapshot">行情数据集</label>
            <Select
              id="alpha-snapshot"
              value={snapshot?.id}
              options={options.snapshots.map((item) => ({
                value: item.id,
                label: item.label,
              }))}
              onChange={setSnapshotId}
            />
          </>
        ) : null}
        {snapshot ? (
          <AlphaParameters
            key={snapshot.id}
            options={options}
            snapshot={snapshot}
            mode={mode}
            available={modeOption?.available === true}
            initial={snapshot.id === initial?.snapshot_id ? initial : undefined}
            onSubmit={onSubmit}
            seedPanel={seedPanel}
          />
        ) : (
          <Alert
            type="info"
            title="当前没有符合条件的快照"
            action={<AppLink to={paths.data()}>数据管理</AppLink>}
          />
        )}
      </Flex>
    </Card>
  );
}

function AlphaParameters({
  options,
  snapshot,
  mode,
  available,
  initial,
  onSubmit,
  seedPanel,
}: AlphaFormProps & {
  options: Options;
  snapshot: AlphaSnapshot;
  available: boolean;
}) {
  const { limits, horizons } = options;
  const deviceLabel = useId();
  const trainingOptions = options.transformer;
  const batchEnabled = mode === "transformer" && !!trainingOptions;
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
    initial?.seeds.map(seedLine).join("\n") ?? "",
  );
  const [selectedHorizon, setSelectedHorizon] = useState(
    initial?.horizon_ids.length === 5
      ? "all"
      : (initial?.horizon_ids[0] ?? horizons[0]?.id ?? ""),
  );
  const [folds, setFolds] = useState(initial?.folds ?? snapshot.defaults);
  const [candidateCount, setCandidateCount] = useState(
    initial?.candidate_count ??
      Math.min(mode === "transformer" ? 24 : 6, limits.candidate_count),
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
    if (active.current || !available) return;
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
      ...(batchEnabled
        ? {
            device,
            training: { batch_size: batchSize, updates_per_fold: updates },
          }
        : {}),
    };
    if (
      codes.length < limits.min_codes ||
      codes.length > limits.max_codes ||
      !fields.length ||
      !selectedHorizon
    ) {
      setError("请在允许的范围内选择股票、计算字段和持有周期。");
      return;
    }
    if (seedList.length > candidateCount) {
      setError("种子数超过验证候选数，请移除种子或增加验证候选数。");
      return;
    }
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
      navigate(paths.alphaSearch(mode, task.id), { focusHeading: true });
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      active.current = false;
      setPending(false);
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)}>
      <Flex vertical gap={12} className="formula-fields">
        <p>{snapshot.label}</p>
        <p className="formula-muted">
          {snapshot.start} 至 {snapshot.end} · {snapshot.codes.length} 只股票 ·{" "}
          {snapshot.sessions} 个交易日
          <br />
          行情版本 <code>{snapshot.version}</code>
          {snapshot.financial_version ? (
            <>
              {" "}
              · 财务版本 <code>{snapshot.financial_version}</code>
            </>
          ) : null}
        </p>
        <label htmlFor="alpha-codes">
          股票池（{limits.min_codes}–{limits.max_codes} 只）
        </label>
        <Select
          mode="multiple"
          id="alpha-codes"
          value={codes}
          options={snapshot.codes.map((code) => ({ label: code, value: code }))}
          onChange={setCodes}
          maxCount={limits.max_codes}
          maxTagCount="responsive"
        />
        <p className="formula-muted" aria-live="polite">
          已选 {codes.length} 只股票
        </p>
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
        {seedPanel?.(
          fields,
          mode === "transformer"
            ? appendSeeds
            : (items) => {
                setSeeds(items.join("\n"));
                setCandidateCount((current) => Math.max(current, items.length));
              },
        )}
        {mode === "transformer" ? (
          <AlphaSeedSources
            fields={fields}
            seeds={seedList}
            apply={appendSeeds}
          />
        ) : null}
        <label htmlFor="alpha-seeds">种子公式（每行一条）</label>
        <Input.TextArea
          id="alpha-seeds"
          value={seeds}
          rows={3}
          onChange={(event) => setSeeds(event.target.value)}
        />
        {mode === "transformer" ? (
          <p className="formula-muted">
            也可以直接粘贴公式。种子会用训练段评分，模型可在抽样时把它们作为子公式组合。
          </p>
        ) : null}
        <label htmlFor="alpha-horizon">持有周期</label>
        <Select
          id="alpha-horizon"
          value={selectedHorizon}
          options={[
            ...horizons.map((item) => ({ label: item.label, value: item.id })),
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
            {batchEnabled ? "每档每折验证候选数" : "每档每折候选数"}
            <InputNumber
              aria-label="每档每折候选数"
              value={candidateCount}
              min={1}
              max={limits.candidate_count}
              precision={0}
              onChange={(value) => value !== null && setCandidateCount(value)}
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
                  onChange={(value) => value !== null && setBatchSize(value)}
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
            <p className="formula-muted">
              每折训练抽样 {(batchSize * updates).toLocaleString("zh-CN")} 条，
              种子 {seedList.length} 条，最多 {modelSlots} 条模型候选进入验证。
              {trainingOptions.devices.cuda
                ? ""
                : "当前 Worker 未检测到可用的 CUDA 环境。"}
            </p>
          </>
        ) : null}
        <p className="formula-muted">
          {horizonIds.length} 档 × {folds.length} 折 · 分档预算合计 {planned} 秒
          · 本次最多 {totalSeconds} 秒
        </p>
        {mode === "transformer" && !batchEnabled ? (
          <p className="formula-muted">
            每折种子占 {seedList.length} 个名额，模型最多提议 {modelSlots} 次。
            {modelSlots === 0
              ? "本轮没有模型提议名额。"
              : modelSlots === 1
                ? "首条提议后更新，本折没有后续提议使用更新后的权重。"
                : "模型每折重新初始化，后续提议使用本折训练奖励更新后的权重。"}
          </p>
        ) : null}
        {error ? (
          <div ref={errorSummary} tabIndex={-1}>
            <Alert title={error} type="error" />
          </div>
        ) : null}
        <Flex wrap gap={8} className="formula-actions">
          <Button
            type="primary"
            htmlType="submit"
            loading={pending}
            disabled={
              !available || (batchEnabled && !trainingOptions?.devices[device])
            }
          >
            {onSubmit ? "检查本轮设置" : "开始搜索"}
          </Button>
        </Flex>
      </Flex>
    </form>
  );
}

function AlphaTask({ id }: { id: string }) {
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
  if (result.error)
    return <ErrorState message={result.error} onRetry={result.reload} />;
  if (!result.data) return <Loading rows={5} />;
  const {
    plan,
    task,
    bindings,
    result: search,
    stop_requested: stopRequested,
  } = result.data;
  return (
    <>
      <Card title="搜索任务">
        <Flex vertical gap={12}>
          <Flex wrap gap={8} align="center">
            <StatusTag status={task.status} />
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
          </Flex>
          <p role="status">{task.message}</p>
          {cancelError || task.error ? (
            <Alert type="warning" title={cancelError ?? task.error} />
          ) : null}
          <details className="formula-search-evidence">
            <summary>冻结计划</summary>
            <dl>
              <dt>行情</dt>
              <dd>
                {plan.snapshot_id} · {plan.codes.length} 只
              </dd>
              <dt>采用快照</dt>
              <dd>
                <code>{bindings.snapshot.data_version}</code>
              </dd>
              {bindings.financials ? (
                <>
                  <dt>财务版本</dt>
                  <dd>
                    <code>{bindings.financials.version}</code>
                  </dd>
                </>
              ) : null}
              <dt>字段</dt>
              <dd>{plan.fields.join("、")}</dd>
              <dt>预算</dt>
              <dd>
                每档每折 {plan.candidate_count} 条 / {plan.fold_seconds}{" "}
                秒，累计最多 {plan.total_seconds} 秒
              </dd>
              {plan.training ? (
                <>
                  <dt>Transformer 训练</dt>
                  <dd>
                    {plan.device === "cuda" ? "GPU" : "CPU"} · 每折{" "}
                    {plan.training.batch_size} 条／批 ×{" "}
                    {plan.training.updates_per_fold} 次
                  </dd>
                </>
              ) : null}
              <dt>周期</dt>
              <dd>{plan.horizon_ids.join("、")}</dd>
            </dl>
          </details>
        </Flex>
      </Card>
      {search ? (
        <AlphaSearchResults
          result={search}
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
