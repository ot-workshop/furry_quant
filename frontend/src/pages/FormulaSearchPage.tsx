import { useEffect, useRef, useState, type ReactNode } from "react";
import { Alert, Button, Card, Flex, Input, Select, Tag } from "antd";
import {
  formulaApi,
  type FormulaPreview,
  type FormulaSearchInputs,
  type FormulaSearchResult,
  type SearchCandidate,
} from "../api/formulas";
import { describeError, newIdempotencyKey } from "../api/http";
import { researchApi, type ResearchTask } from "../api/research";
import { focusNavigationHeading, navigate, paths } from "../app/routes";
import {
  AppLink,
  ErrorState,
  Loading,
  PageHeader,
  StatusTag,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { formatDuration, formatNumber, formatPercent } from "../utils/format";
import { describeTaskFailure } from "../utils/taskFailure";
import AlphaSessionPage from "./AlphaSessionPage";
import AlphaSearchPage, { alphaMode, AlphaModeLinks } from "./AlphaSearchPage";
import { FormulaPreviewValues } from "./FormulaPreviewValues";
import "./formulaLibrary.css";

const active = (task: ResearchTask) =>
  task.status === "queued" || task.status === "running";
const TEMPLATES: Record<string, string> = {
  momentum: "动量",
  mean_reversion: "均值回归",
  low_volatility: "低波动",
};
const STATUS: Record<string, string> = {
  selected: "入选",
  not_selected: "未入选",
  insufficient_samples: "样本不足",
  evaluated: "已评估",
  not_executed: "未执行",
  interrupted: "中断",
  failed: "失败",
  rejected: "已拒绝",
};
const REASONS: Record<string, string> = {
  awaiting_execution: "等待执行",
  awaiting_common_selection: "等待按共同样本选优",
  candidate_execution_failed: "候选计算失败",
  candidate_execution_interrupted: "计算被中断",
  run_interrupted_before_candidate: "开始前任务中断",
  highest_common_rank_ic_then_formula_id:
    "按平均 Rank IC 排名第一，并列时按公式标识选择",
  ranked_behind_winner: "排名低于入选候选",
  insufficient_common_rank_ic_dates: "共同有效日期不足",
  common_sample_unavailable_after_candidate_failure:
    "候选失败，无法形成共同样本",
  duplicate_formula: "重复公式",
  template_not_allowlisted: "模板不在允许范围",
  window_not_allowlisted: "窗口不在允许范围",
};

const label = (candidate: Pick<SearchCandidate, "template" | "window">) =>
  `${TEMPLATES[candidate.template] ?? candidate.template} · ${candidate.window} 日`;
const reason = (value: string | null | undefined) =>
  value ? (REASONS[value] ?? value) : "";

export default function FormulaSearchPage({
  taskId,
  previewId,
  searchMode,
  sessionId,
}: {
  taskId: string | null;
  previewId: string | null;
  searchMode?: string | null;
  sessionId?: string | null;
}) {
  if (sessionId)
    return (
      <AlphaSessionPage id={sessionId === "new" ? undefined : sessionId} />
    );
  const mode = alphaMode(searchMode ?? null);
  if (mode)
    return <AlphaSearchPage key={taskId ?? mode} mode={mode} taskId={taskId} />;
  return (
    <>
      <PageHeader
        title="自动生成候选"
        headingRef={(heading) => focusNavigationHeading(heading)}
        tags={<Tag>合成样例</Tag>}
        extra={
          taskId ? (
            <AppLink to={paths.formulaGenerate()}>返回样例选择</AppLink>
          ) : null
        }
      />
      {taskId ? (
        <SearchTask key={taskId} id={taskId} previewId={previewId} />
      ) : (
        <>
          <AppLink
            to={paths.alphaSession()}
            button={{ type: "primary" }}
            focusHeading
          >
            新建或打开研究会话
          </AppLink>
          <AlphaModeLinks />
          <SearchForm />
        </>
      )}
    </>
  );
}

function useTask(id: string | null) {
  const [terminalId, setTerminalId] = useState<string | null>(null);
  const resource = useApiResource(
    id ? (signal) => researchApi.task(id, signal) : null,
    [id],
    {
      pollMs: id !== terminalId ? 1500 : null,
      discardUnavailableData: true,
    },
  );
  useEffect(() => {
    if (resource.data && !active(resource.data))
      setTerminalId(resource.data.id);
  }, [resource.data]);
  return resource;
}

function useWrite(prefix: string) {
  const inFlight = useRef(false);
  const keys = useRef(new Map<string, string>());
  const mounted = useRef(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  async function submit<T>(
    body: unknown,
    send: (key: string) => Promise<T>,
    onAccepted: (receipt: T) => void,
  ) {
    if (inFlight.current) return;
    inFlight.current = true;
    setPending(true);
    setError(null);
    const payload = JSON.stringify(body);
    const key = keys.current.get(payload) ?? newIdempotencyKey(prefix);
    keys.current.set(payload, key);
    try {
      const receipt = await send(key);
      keys.current.delete(payload);
      if (mounted.current) onAccepted(receipt);
    } catch (failure) {
      if (mounted.current) setError(describeError(failure));
    } finally {
      inFlight.current = false;
      if (mounted.current) setPending(false);
    }
  }
  return { submit, pending, error };
}

function SearchForm() {
  const options = useApiResource(formulaApi.searchOptions, []);
  const health = useApiResource(formulaApi.health, []);
  const search = useWrite("formula-search");
  const [selected, setSelected] = useState<string>();
  const samples = (options.data?.samples ?? []).filter(
    (item) => item.is_synthetic,
  );
  const sample =
    samples.find((item) => item.sample_id === selected) ?? samples[0];
  return (
    <Card title="选择合成样例">
      <Flex vertical gap={12} className="formula-fields">
        {options.error ? (
          <ErrorState message={options.error} onRetry={options.reload} />
        ) : null}
        {options.loading ? <Loading rows={3} /> : null}
        {options.data &&
        !options.error &&
        (!options.data.available || !sample) ? (
          <Alert
            type="info"
            title={options.data.reason ?? "当前没有已登记的合成样例。"}
            action={
              <Button
                className="formula-search-refresh"
                aria-label="刷新"
                autoInsertSpace={false}
                disabled={options.refreshing}
                onClick={options.reload}
              >
                刷新
              </Button>
            }
          />
        ) : null}
        {health.error ? (
          <ErrorState message={health.error} onRetry={health.reload} />
        ) : null}
        {health.data?.read_only ? (
          <Alert type="info" title="当前服务为只读，无法提交任务。" />
        ) : null}
        {sample && options.data?.available && !options.error ? (
          <>
            <label htmlFor="formula-search-sample">已登记样例</label>
            <Select
              id="formula-search-sample"
              className="formula-select"
              virtual={false}
              value={sample.sample_id}
              options={samples.map((item) => ({
                value: item.sample_id,
                label: item.sample_id,
              }))}
              onChange={setSelected}
              disabled={search.pending}
            />
            <SampleBudget sample={sample} budget={options.data.budget} />
            <Flex gap={8} wrap className="formula-actions">
              <Button
                type="primary"
                loading={search.pending}
                disabled={
                  health.data?.read_only !== false ||
                  Boolean(health.error) ||
                  options.refreshing
                }
                onClick={() =>
                  void search.submit(
                    sample.sample_id,
                    (key) => formulaApi.startSearch(sample.sample_id, key),
                    (task) =>
                      navigate(paths.formulaGenerate(task.id), {
                        focusHeading: true,
                      }),
                  )
                }
              >
                开始生成候选
              </Button>
            </Flex>
          </>
        ) : null}
        {search.error ? <Alert type="error" title={search.error} /> : null}
      </Flex>
    </Card>
  );
}

function SearchTask({
  id,
  previewId,
}: {
  id: string;
  previewId: string | null;
}) {
  const task = useTask(id);
  if (task.error)
    return <ErrorState message={task.error} onRetry={task.reload} />;
  if (!task.data) return <Loading rows={4} />;
  if (
    !("formula_action" in task.data.request) ||
    task.data.request.formula_action !== "formula_search"
  )
    return <Alert type="error" title="找不到这次候选搜索任务。" />;
  const record = task.data;
  const failure = describeTaskFailure(record);
  const pinned = record.formula_search;
  return (
    <>
      <Card title="搜索任务">
        <Flex vertical gap={12}>
          <Flex align="center" gap={8} wrap>
            <StatusTag status={record.status} />
            <AppLink to={paths.tasks(record.id)}>任务中心</AppLink>
          </Flex>
          {pinned ? <SampleBudget {...pinned} /> : null}
          {record.started_at ? (
            <p className="formula-muted">
              排队等待 {formatDuration(record.created_at, record.started_at)}
            </p>
          ) : null}
          <TaskStatusText task={record} />
          {failure ? (
            <Alert
              type={failure.tone === "neutral" ? "info" : "warning"}
              title={failure.fullText}
            />
          ) : null}
          {record.status === "succeeded" && !record.result?.formula_search ? (
            <Alert type="warning" title="找不到已封存的搜索结果。" />
          ) : null}
        </Flex>
      </Card>
      {record.result?.formula_search ? (
        <SearchResult
          task={record}
          result={record.result.formula_search}
          previewId={previewId}
        />
      ) : null}
    </>
  );
}

function TaskStatusText({ task }: { task: ResearchTask }): ReactNode {
  let message: string | null = null;
  if (task.status === "queued") {
    message = "等待工作进程启动。";
  } else if (task.status === "running") {
    message = task.message;
  } else if (
    task.status === "succeeded" &&
    task.result?.formula_search?.outcome === "complete"
  ) {
    message = "候选搜索已完成。";
  }
  return (
    <p className="formula-muted" role="status" aria-atomic="true">
      {message}
    </p>
  );
}

function SampleBudget({ sample, budget }: FormulaSearchInputs) {
  return (
    <div className="formula-fields">
      <p className="formula-muted">
        {sample.start} 至 {sample.end} · {sample.codes.length} 只股票 ·{" "}
        {sample.sessions} 个交易日 · 基准 {sample.benchmark}
      </p>
      <p className="formula-muted">
        {budget.candidate_count} 条公式 · {budget.fold_count} 折 ·{" "}
        {budget.trial_limit} 个验证名额 · 串行 · Worker 限时{" "}
        {budget.wall_seconds} 秒
      </p>
      <details className="formula-search-evidence">
        <summary>样例及预算版本</summary>
        <ul>
          <li>
            样例 <code>{sample.data_version}</code>
          </li>
          <li>
            行情快照摘要 <code>{sample.snapshot_sha256}</code>
          </li>
          <li>
            可用时间证据摘要 <code>{sample.evidence_sha256}</code>
          </li>
          <li>
            计划摘要 <code>{sample.plan_sha256}</code>
          </li>
          <li>
            规则版本 {budget.rules_version} · 预算版本 {budget.version}
          </li>
        </ul>
      </details>
    </div>
  );
}

function SearchResult({
  task,
  result,
  previewId,
}: {
  task: ResearchTask;
  result: FormulaSearchResult;
  previewId: string | null;
}) {
  const preview = useTask(previewId);
  const health = useApiResource(formulaApi.health, []);
  const submission = useWrite("formula-search-preview");
  const previewHeading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (previewId) previewHeading.current?.focus();
  }, [previewId]);
  const ready =
    task.status === "succeeded" &&
    result.outcome === "complete" &&
    result.sample.is_synthetic;
  const writable = health.data?.read_only === false && !health.error;
  const loadingPreview = Boolean(
    previewId && (!preview.data || active(preview.data)) && !preview.error,
  );
  const previewResult = preview.data?.result?.formula_preview;
  const previewSource = previewResult?.source;
  const previewRequest = preview.data?.request;
  const linkedPreview =
    previewRequest &&
    "formula_action" in previewRequest &&
    previewRequest.formula_action === "formula_preview" &&
    previewRequest.parameters.search_task_id === task.id;
  const candidate =
    ready &&
    linkedPreview &&
    preview.data?.status === "succeeded" &&
    previewResult &&
    previewSource?.search_task_id === task.id &&
    previewSource.rolling_id === result.rolling_id &&
    previewSource.sample.is_synthetic &&
    previewSource.sample.snapshot_sha256 === result.sample.snapshot_sha256 &&
    previewSource.sample.evidence_sha256 === result.sample.evidence_sha256 &&
    previewSource.sample.plan_sha256 === result.sample.plan_sha256 &&
    previewSource.budget.version === result.budget.version &&
    previewSource.budget.trial_limit === result.budget.trial_limit &&
    previewSource.trials_sha256 === result.trials_sha256 &&
    previewSource.selection_sha256 === result.selection_sha256 &&
    previewSource.result_sha256 === result.result_sha256 &&
    previewResult.data_version === result.sample.data_version &&
    previewResult.formula_id === previewSource.formula_id
      ? result.candidates.find(
          (item) =>
            item.can_preview && item.formula_id === previewSource.formula_id,
        )
      : undefined;
  const rejected = result.enumeration.filter(
    (entry) => entry.status === "rejected",
  );
  return (
    <>
      <Card title="搜索结果">
        <Flex vertical gap={12} className="formula-fields">
          {result.outcome === "no_comparable_candidates" ? (
            <Alert
              type="info"
              title="没有可比较的候选"
              description="请查看各折的样本与排除原因。"
            />
          ) : null}
          {result.outcome === "incomplete" ? (
            <Alert type="warning" title="搜索未完成，以下为已记录进度。" />
          ) : null}
          <p className="formula-muted">
            已完成 {result.completed_trials} / {result.budget.trial_limit} ·
            未执行 {result.unexecuted_trials} · 中断 {result.interrupted_trials}
            {result.elapsed_seconds == null
              ? " · Worker 耗时未记录"
              : ` · Worker 耗时 ${formatNumber(result.elapsed_seconds, 3)} 秒`}
          </p>
          <details className="formula-search-evidence">
            <summary>封存摘要与排除记录</summary>
            <ul>
              <li>
                滚动验证 <code>{result.rolling_id ?? "未记录"}</code>
              </li>
              <li>
                试验账本 <code>{result.trials_sha256 ?? "未记录"}</code>
              </li>
              <li>
                选优摘要 <code>{result.selection_sha256 ?? "未封存"}</code>
              </li>
              <li>
                结果摘要 <code>{result.result_sha256 ?? "未封存"}</code>
              </li>
              {rejected.map((item) => (
                <li key={`${item.template}:${item.window}:${item.reason}`}>
                  {label(item)} · {reason(item.reason)}
                </li>
              ))}
            </ul>
          </details>
          {health.error ? (
            <ErrorState message={health.error} onRetry={health.reload} />
          ) : null}
          {health.data?.read_only ? (
            <Alert type="info" title="当前服务为只读，无法试算或保存。" />
          ) : null}
          <ul className="formula-search-list">
            {result.candidates.map((item) => (
              <li key={item.formula_id}>
                <h4>{label(item)}</h4>
                <code>{item.expression}</code>
                <ul>
                  {item.folds.map((fold) => (
                    <li key={fold.fold}>
                      第 {fold.fold} 折 · {STATUS[fold.status] ?? fold.status} ·
                      有效日数 {fold.common_valid_dates ?? "缺失"} · 平均 Rank
                      IC{" "}
                      {fold.mean_rank_ic == null
                        ? "缺失"
                        : formatNumber(fold.mean_rank_ic, 3)}
                      {fold.reason ? ` · ${reason(fold.reason)}` : ""}
                    </li>
                  ))}
                </ul>
                {ready && item.can_preview ? (
                  <Button
                    className="formula-handwrite"
                    aria-label={`试算 ${label(item)}`}
                    disabled={!writable || loadingPreview || submission.pending}
                    onClick={() => {
                      const body = {
                        search_task_id: task.id,
                        formula_id: item.formula_id,
                      };
                      void submission.submit(
                        body,
                        (key) => formulaApi.preview(body, key),
                        (receipt) =>
                          navigate(paths.formulaGenerate(task.id, receipt.id), {
                            replace: true,
                          }),
                      );
                    }}
                  >
                    试算
                  </Button>
                ) : null}
              </li>
            ))}
          </ul>
          {submission.error ? (
            <Alert type="error" title={submission.error} />
          ) : null}
        </Flex>
      </Card>
      {previewId ? (
        <Card
          title={
            <h3
              ref={previewHeading}
              tabIndex={-1}
              className="formula-card-heading"
            >
              候选试算
            </h3>
          }
          className="formula-surface"
          id="formula-search-preview"
        >
          <Flex vertical gap={8}>
            {preview.error ? (
              <ErrorState message={preview.error} onRetry={preview.reload} />
            ) : null}
            {linkedPreview && preview.data ? (
              <StatusTag status={preview.data.status} />
            ) : null}
            <p className="formula-muted" role="status" aria-atomic="true">
              {candidate
                ? "候选试算已完成。"
                : loadingPreview
                  ? "等待候选试算结果…"
                  : null}
            </p>
            {linkedPreview && preview.data?.error ? (
              <Alert type="warning" title={preview.data.error} />
            ) : null}
            {preview.data &&
            (!linkedPreview ||
              (preview.data.status === "succeeded" && !candidate)) ? (
              <Alert type="warning" title="试算与此搜索的封存候选不匹配。" />
            ) : null}
            {candidate && previewResult ? (
              <SaveCandidate
                key={previewId}
                candidate={candidate}
                preview={previewResult}
                previewId={previewId}
                taskId={task.id}
                writable={writable && !submission.pending}
              />
            ) : null}
          </Flex>
        </Card>
      ) : null}
      {result.folds.length ? (
        <Card title="留出段结果">
          <ul className="formula-search-list">
            {result.folds.map((fold) => {
              const winner = result.candidates.find(
                (item) => item.formula_id === fold.held_out?.winner,
              );
              return (
                <li key={fold.fold}>
                  <h4>第 {fold.fold} 折</h4>
                  <p>
                    训练 {fold.train.join(" 至 ")} · 验证{" "}
                    {fold.validation.join(" 至 ")} · 留出{" "}
                    {fold.test.join(" 至 ")}
                  </p>
                  {winner ? (
                    <p>
                      {label(winner)} · 总收益{" "}
                      {formatPercent(fold.held_out?.metrics?.total_return)} ·
                      最大回撤{" "}
                      {formatPercent(fold.held_out?.metrics?.max_drawdown)}
                    </p>
                  ) : (
                    <p>{reason(fold.held_out?.reason) || "未评估留出段"}</p>
                  )}
                </li>
              );
            })}
          </ul>
        </Card>
      ) : null}
    </>
  );
}

function SaveCandidate({
  candidate,
  preview,
  previewId,
  taskId,
  writable,
}: {
  candidate: SearchCandidate;
  preview: FormulaPreview;
  previewId: string;
  taskId: string;
  writable: boolean;
}) {
  const save = useWrite("formula-search-save");
  const [name, setName] = useState("");
  return (
    <div className="formula-fields">
      <p>
        <Tag>合成样例</Tag> {label(candidate)}
      </p>
      <FormulaPreviewValues preview={preview} />
      <label htmlFor="formula-search-name">公式名称</label>
      <Input
        id="formula-search-name"
        value={name}
        maxLength={80}
        disabled={!writable || save.pending}
        onChange={(event) => setName(event.target.value)}
      />
      <Flex gap={8} wrap className="formula-actions">
        <Button
          type="primary"
          loading={save.pending}
          disabled={!writable || !name.trim()}
          onClick={() => {
            const body = {
              name: name.trim(),
              search_task_id: taskId,
              formula_id: candidate.formula_id,
              preview_task_id: previewId,
            };
            void save.submit(
              body,
              (key) => formulaApi.save(body, key),
              (entry) =>
                navigate(paths.formulas(entry.id, entry.revision), {
                  focusHeading: true,
                }),
            );
          }}
        >
          保存公式
        </Button>
      </Flex>
      {save.error ? <Alert type="error" title={save.error} /> : null}
    </div>
  );
}
