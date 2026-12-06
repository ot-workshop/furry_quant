import { useId, useRef, useState, type FormEvent } from "react";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Flex,
  Input,
  InputNumber,
  Select,
} from "antd";
import {
  alphaSessionApi,
  type AlphaRound,
  type AlphaRoundInput,
  type AlphaSession,
  type Citation,
  type SessionBudget,
} from "../api/alphaSessions";
import type {
  AlphaMode,
  AlphaSearchRequest,
  AlphaSearchResult,
  AlphaSelection,
} from "../api/alphaSearch";
import {
  FORWARD_SOURCE_PAGE_SIZE,
  forwardRegistrationsApi,
  type ForwardSource,
} from "../api/forwardRegistrations";
import { expressionText, type SavedFormula } from "../api/formulas";
import { describeError, newIdempotencyKey } from "../api/http";
import { navigate, paths, useReturnFocus } from "../app/routes";
import {
  AppLink,
  ErrorState,
  Loading,
  PageHeader,
  StatusTag,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { ALPHA_MODES, AlphaForm } from "./AlphaSearchPage";
import { AlphaSearchResults } from "./AlphaSearchResults";
import "./formulaLibrary.css";

const BUDGETS = [
  { id: "max_rounds", label: "最多轮次", max: 20, min: 1 },
  { id: "max_proposals", label: "最多候选提议", max: 100_000_000, min: 1 },
  { id: "max_model_calls", label: "最多模型提议", max: 100_000_000, min: 0 },
  { id: "max_search_seconds", label: "总搜索时间（秒）", max: 36000, min: 1 },
] as const;
const DEFAULTS: SessionBudget = {
  max_rounds: 2,
  max_proposals: 1_638_400,
  max_model_calls: 1_638_400,
  max_search_seconds: 3600,
};
const STAGES: Record<string, string> = {
  completed: "已完成",
  selected: "已选优",
  budget_exhausted: "预算用完",
  cancelled: "已停止",
  cancelling: "正在停止",
  failed: "失败",
  no_qualified_candidate: "无合格候选",
  not_run: "未运行",
  partially_completed: "部分完成",
};
const CHANGE_LABELS: Record<string, string> = {
  snapshot: "行情",
  financials: "财务",
  portfolio: "账户",
  folds: "研究区间",
  budget: "搜索预算",
  horizon_ids: "周期",
  mode: "方式",
  field_names: "字段",
  seeds: "种子",
  seed_overrides: "分折种子",
  observation_cutoffs: "观察截止",
};

type CitationSelection = { query: string; items: Citation[] };

function useWriteKey(prefix: string) {
  const last = useRef<{ body: string; key: string } | undefined>(undefined);
  return (body: unknown) => {
    const encoded = JSON.stringify(body);
    if (last.current?.body !== encoded)
      last.current = { body: encoded, key: newIdempotencyKey(prefix) };
    return last.current.key;
  };
}

export default function AlphaSessionPage({ id }: { id?: string }) {
  return (
    <>
      <PageHeader
        title={id ? "Alpha-GPT 研究会话" : "Alpha-GPT 研究"}
        back={{
          to: id ? paths.alphaSession() : paths.formulaGenerate(),
          label: id ? "全部会话" : "自动因子",
        }}
      />
      {id ? <SessionDetail key={id} id={id} /> : <SessionIndex />}
    </>
  );
}

function SessionIndex() {
  const sessions = useApiResource(alphaSessionApi.list, []);
  const [intent, setIntent] = useState("");
  const [autonomous, setAutonomous] = useState(false);
  const [budget, setBudget] = useState(DEFAULTS);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const key = useWriteKey("alpha-session");
  async function create(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const body = { intent, autonomous, budget };
    setBusy(true);
    setError(undefined);
    try {
      const result = await alphaSessionApi.create(body, key(body));
      navigate(paths.alphaSession(result.session_id), { focusHeading: true });
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Flex vertical gap={16}>
      <Card title="新建研究会话">
        <form onSubmit={(event) => void create(event)}>
          <Flex vertical gap={12} className="formula-fields">
            <label htmlFor="alpha-intent">研究意图</label>
            <Input.TextArea
              id="alpha-intent"
              maxLength={1000}
              rows={4}
              value={intent}
              onChange={(event) => setIntent(event.target.value)}
              required={!autonomous}
            />
            <Checkbox
              checked={autonomous}
              onChange={(event) => setAutonomous(event.target.checked)}
            >
              允许在总预算内自动探索
            </Checkbox>
            <div className="alpha-search-budget">
              {BUDGETS.map(({ id, label, min, max }) => (
                <label key={id}>
                  {label}
                  <InputNumber
                    aria-label={label}
                    min={min}
                    max={max}
                    precision={0}
                    value={budget[id]}
                    onChange={(value) =>
                      value !== null && setBudget({ ...budget, [id]: value })
                    }
                  />
                </label>
              ))}
            </div>
            {error ? <Alert type="error" title={error} /> : null}
            <Flex className="formula-actions">
              <Button type="primary" htmlType="submit" loading={busy}>
                创建会话
              </Button>
            </Flex>
          </Flex>
        </form>
      </Card>
      <Card title="已建会话">
        {sessions.error ? (
          <ErrorState message={sessions.error} onRetry={sessions.reload} />
        ) : sessions.loading ? (
          <Loading rows={3} />
        ) : null}
        {sessions.data?.items.length ? (
          <ul>
            {sessions.data.items.map((row) => (
              <li key={row.session_id}>
                <AppLink to={paths.alphaSession(row.session_id)}>
                  {row.intent || "自主探索会话"}
                </AppLink>
                {row.cancelled_at ? " · 已停止" : null}
              </li>
            ))}
          </ul>
        ) : sessions.data ? (
          <p>暂无研究会话</p>
        ) : null}
      </Card>
    </Flex>
  );
}

function SessionDetail({ id }: { id: string }) {
  const session = useApiResource(
    (signal) => alphaSessionApi.detail(id, signal),
    [id],
    { pollMs: 2000 },
  );
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string>();
  useReturnFocus(Boolean(session.data), paths.alphaSession(id));
  if (!session.data)
    return session.error ? (
      <ErrorState message={session.error} onRetry={session.reload} />
    ) : (
      <Loading rows={4} />
    );
  const data = session.data;
  const parent = data.rounds.at(-1);
  const active = data.rounds.some(
    (round) =>
      !round.settled_at ||
      round.holdout_task?.status === "queued" ||
      round.holdout_task?.status === "running",
  );
  const canRun = !data.cancelled_at && !active && data.remaining.max_rounds > 0;
  return (
    <Flex vertical gap={16}>
      <Card title="研究目标与预算">
        <p>{data.intent || "按所选字段探索趋势、反转和波动假设"}</p>
        <p>{data.autonomous ? "按预算自动推进" : "由研究员确认每轮"}</p>
        <p>预算余量 / 上限</p>
        <ul>
          {BUDGETS.map(({ id: key, label }) => (
            <li key={key}>
              {label} {data.remaining[key]} / {data.budget[key]}
            </li>
          ))}
        </ul>
        <Flex wrap gap={8} className="formula-actions">
          <Button href={alphaSessionApi.download(id)}>下载会话证据</Button>
          {active && !data.cancelled_at ? (
            <Button
              loading={busy}
              onClick={async () => {
                setBusy(true);
                setNotice(undefined);
                try {
                  await alphaSessionApi.stop(id);
                  session.reload();
                } catch (failure) {
                  setNotice(describeError(failure));
                } finally {
                  setBusy(false);
                }
              }}
            >
              停止会话
            </Button>
          ) : null}
          {canRun && parent && !editing ? (
            <Button type="primary" onClick={() => setEditing(true)}>
              根据本轮反馈继续
            </Button>
          ) : null}
        </Flex>
        {data.cancelled_at ? <p role="status">会话已停止</p> : null}
        {notice || session.error ? (
          <Alert type="warning" title={notice ?? session.error} />
        ) : null}
      </Card>
      {canRun && (!parent || editing) ? (
        <RoundEditor
          key={parent?.round_id ?? id}
          session={data}
          parent={parent}
          onQueued={() => {
            setEditing(false);
            session.reload();
          }}
        />
      ) : null}
      {[...data.rounds].reverse().map((round) => (
        <RoundDetail
          key={round.round_id}
          sessionId={id}
          round={round}
          canEvaluate={!data.cancelled_at && !active}
          onQueued={session.reload}
        />
      ))}
    </Flex>
  );
}

function RoundEditor({
  session,
  parent,
  onQueued,
}: {
  session: AlphaSession;
  parent?: AlphaRound;
  onQueued: () => void;
}) {
  const previous = parent?.task.request;
  const [mode, setMode] = useState<AlphaMode>(
    previous?.parameters?.mode ?? "template",
  );
  const [feedback, setFeedback] = useState("");
  const [feedbackCandidate, setFeedbackCandidate] = useState<string | null>(
    null,
  );
  const [selection, setSelection] = useState<CitationSelection>(
    parent?.plan.retrieval ?? { query: "", items: [] },
  );
  const [confirm, setConfirm] = useState<AlphaSearchRequest>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const key = useWriteKey("alpha-round");
  const feedbackOptions = Array.from(
    new Set(
      parent?.task.result?.alpha_search?.horizons.flatMap((horizon) =>
        horizon.folds.flatMap((fold) => (fold.winner ? [fold.winner] : [])),
      ),
    ),
  );
  async function prepare(search: AlphaSearchRequest) {
    setError(undefined);
    if (!session.autonomous || search.seeds.length) {
      setConfirm(search);
      return;
    }
    setBusy(true);
    try {
      const proposal = await alphaSessionApi.seeds({
        intent: session.intent,
        fields: search.fields,
        autonomous: true,
      });
      if (proposal.kind === "clarification") {
        setError(proposal.question);
        return;
      }
      // Retain a proposal slot for an actual model when the budget permits.
      const room =
        search.mode === "transformer" && search.candidate_count > 1
          ? search.candidate_count - 1
          : search.candidate_count;
      setConfirm({
        ...search,
        seeds: proposal.seeds
          .slice(0, Math.min(2, room))
          .map((seed) => seed.expression),
      });
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function run() {
    if (!confirm || busy) return;
    const body: AlphaRoundInput = {
      parent_round_id: parent?.round_id ?? null,
      ...(!session.autonomous ? { holdout_policy: "seal" as const } : {}),
      feedback: { text: feedback, candidate_id: feedbackCandidate },
      search: confirm,
      retrieval: {
        query: selection.query,
        items: selection.items.map(
          ({ document_id, location, version, content_sha256 }) => ({
            document_id,
            location,
            version,
            content_sha256,
          }),
        ),
      },
    };
    setBusy(true);
    setError(undefined);
    try {
      await alphaSessionApi.run(session.session_id, body, key(body));
      onQueued();
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Flex vertical gap={12}>
      <CitationPicker
        intent={session.intent}
        selection={selection}
        onChange={(value) => {
          setSelection(value);
          setConfirm(undefined);
        }}
      />
      <Card title={parent ? "子轮设置" : "第一轮设置"}>
        <Flex vertical gap={8} className="formula-fields">
          {parent ? (
            <>
              <label htmlFor="alpha-feedback">本轮反馈</label>
              <Input.TextArea
                id="alpha-feedback"
                rows={2}
                maxLength={1000}
                value={feedback}
                onChange={(event) => setFeedback(event.target.value)}
              />
              {feedbackOptions.length ? (
                <>
                  <label htmlFor="alpha-feedback-candidate">父轮候选</label>
                  <Select
                    id="alpha-feedback-candidate"
                    allowClear
                    value={feedbackCandidate}
                    onChange={(value) => setFeedbackCandidate(value ?? null)}
                    options={feedbackOptions.map((value) => ({
                      value,
                      label: value,
                    }))}
                  />
                </>
              ) : null}
            </>
          ) : null}
          <label htmlFor="alpha-round-mode">搜索方式</label>
          <Select
            id="alpha-round-mode"
            value={mode}
            onChange={(value) => {
              setMode(value);
              setConfirm(undefined);
            }}
            options={Object.entries(ALPHA_MODES).map(([value, label]) => ({
              value,
              label,
            }))}
          />
        </Flex>
      </Card>
      <div hidden={Boolean(confirm)}>
        <AlphaForm
          key={mode}
          mode={mode}
          initial={previous?.parameters}
          onSubmit={(body) => void prepare(body)}
          seedPanel={(fields, apply) => (
            <SeedSuggestions
              intent={session.intent}
              autonomous={session.autonomous}
              fields={fields}
              apply={apply}
            />
          )}
        />
      </div>
      {!confirm && error ? <Alert type="error" title={error} /> : null}
      {confirm ? (
        <Card title="确认本轮参数">
          <p>
            {ALPHA_MODES[confirm.mode]} · {confirm.snapshot_id} ·{" "}
            {confirm.codes.length} 只 · {confirm.horizon_ids.length} 档 · 两折
          </p>
          <p>
            {confirm.fields.join("、")} · 每档每折最多 {confirm.candidate_count}{" "}
            条 · 总限时 {confirm.total_seconds} 秒
          </p>
          <p>
            {session.autonomous && !selection.items.length
              ? "提交时自动检索已核准资料"
              : `引用 ${selection.items.length} 条`}{" "}
            · 种子 {confirm.seeds.length} 条
          </p>
          {confirm.seeds.length ? (
            <ul>
              {confirm.seeds.map((seed, index) => (
                <li key={index}>
                  <code>{expressionText(seed)}</code>
                </li>
              ))}
            </ul>
          ) : null}
          {error ? <Alert type="error" title={error} /> : null}
          <Flex gap={8} wrap className="formula-actions">
            <Button type="primary" loading={busy} onClick={() => void run()}>
              确认并运行此轮
            </Button>
            <Button onClick={() => setConfirm(undefined)}>返回编辑</Button>
          </Flex>
        </Card>
      ) : null}
    </Flex>
  );
}

function CitationPicker({
  intent,
  selection,
  onChange,
}: {
  intent: string;
  selection: CitationSelection;
  onChange: (selection: CitationSelection) => void;
}) {
  const [draft, setDraft] = useState(selection.query || intent);
  const data = useApiResource(
    (signal) => alphaSessionApi.references(selection.query, signal),
    [selection.query],
  );
  const key = (row: Citation) =>
    `${row.document_id}:${row.location}:${row.version}:${row.content_sha256}`;
  const selectedKeys = new Set(selection.items.map(key));
  const matching = data.data?.query === selection.query ? data.data.items : [];
  const choices = [
    ...selection.items,
    ...matching.filter((row) => !selectedKeys.has(key(row))),
  ];
  return (
    <Card title="查找和选择资料">
      <Flex vertical gap={8} className="formula-fields">
        <label htmlFor="alpha-reference-query">资料检索词</label>
        <Flex wrap gap={8} className="formula-actions">
          <Input
            id="alpha-reference-query"
            maxLength={1000}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <Button
            onClick={() => {
              onChange({ query: draft, items: [] });
              if (draft === selection.query) data.reload();
            }}
          >
            检索资料
          </Button>
        </Flex>
        {data.error ? (
          <ErrorState message={data.error} onRetry={data.reload} />
        ) : null}
        {!data.loading &&
        data.data?.query === selection.query &&
        !choices.length ? (
          <p>没有找到匹配段落，可修改检索词后重试。</p>
        ) : null}
        {choices.map((row) => (
          <div key={key(row)} className="alpha-evidence-block">
            <Checkbox
              checked={selectedKeys.has(key(row))}
              onChange={(event) => {
                onChange({
                  query: selection.query,
                  items: event.target.checked
                    ? [...selection.items, row]
                    : selection.items.filter((item) => key(item) !== key(row)),
                });
              }}
            >
              {row.title} · {row.location}
            </Checkbox>
            <details>
              <summary>查看资料原文</summary>
              <CitationDetails row={row} />
            </details>
          </div>
        ))}
      </Flex>
    </Card>
  );
}

function CitationDetails({ row }: { row: Citation }) {
  return (
    <div className="alpha-evidence-block">
      <p className="alpha-citation-text">{row.text}</p>
      <p>
        版本 <code>{row.version}</code> · 段落摘要{" "}
        <code>{row.content_sha256}</code>
      </p>
      <a href={row.source}>查阅来源</a>
    </div>
  );
}

function SeedSuggestions({
  intent,
  autonomous,
  fields,
  apply,
}: {
  intent: string;
  autonomous: boolean;
  fields: string[];
  apply: (seeds: string[]) => void;
}) {
  const [description, setDescription] = useState(intent);
  const [result, setResult] =
    useState<Awaited<ReturnType<typeof alphaSessionApi.seeds>>>();
  const [error, setError] = useState<string>();
  const [pending, setPending] = useState(false);
  const label = useId();
  return (
    <details className="formula-search-evidence">
      <summary>按意图建议种子</summary>
      <Flex vertical gap={8} className="formula-fields">
        <label htmlFor={label}>补充或明确本轮意图</label>
        <Input.TextArea
          id={label}
          value={description}
          maxLength={1000}
          onChange={(event) => {
            setDescription(event.target.value);
            setResult(undefined);
          }}
        />
        <Flex className="formula-actions">
          <Button
            loading={pending}
            onClick={async () => {
              setPending(true);
              setError(undefined);
              try {
                setResult(
                  await alphaSessionApi.seeds({
                    intent: description,
                    fields,
                    autonomous,
                  }),
                );
              } catch (failure) {
                setError(describeError(failure));
              } finally {
                setPending(false);
              }
            }}
          >
            生成种子建议
          </Button>
        </Flex>
        {error ? <Alert type="error" title={error} /> : null}
        {result?.kind === "clarification" ? (
          <Alert type="info" title={result.question} />
        ) : result?.kind === "suggestions" ? (
          <>
            <p>待验证假设 {result.hypothesis}</p>
            {result.seeds.map((row) => (
              <div key={row.formula_id}>
                {row.name} <code>{row.expression}</code>
              </div>
            ))}
            <Flex className="formula-actions">
              <Button
                onClick={() => apply(result.seeds.map((row) => row.expression))}
              >
                采用这些种子
              </Button>
            </Flex>
          </>
        ) : null}
      </Flex>
    </details>
  );
}

function RoundDetail({
  sessionId,
  round,
  canEvaluate,
  onQueued,
}: {
  sessionId: string;
  round: AlphaRound;
  canEvaluate: boolean;
  onQueued: () => void;
}) {
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const key = useWriteKey("alpha-holdout");
  const holdout = round.holdout_task;
  const sealed = round.task.result?.alpha_search;
  const evaluated = holdout?.result?.alpha_search;
  const missing = holdout
    ? holdout.status === "succeeded" && !evaluated
    : round.task.status === "succeeded" && !sealed;
  const result = missing ? undefined : (evaluated ?? sealed);
  return (
    <Card
      title={`第 ${round.ordinal} 轮${round.plan.automatic ? " · 自动" : ""}`}
    >
      <Flex vertical gap={10}>
        <Flex gap={8} wrap align="center">
          <StatusTag
            status={holdout?.status ?? round.task.status}
            label={STAGES[round.status]}
          />
          <AppLink to={paths.tasks(round.task_id)}>打开选优任务</AppLink>
          {holdout && (evaluated || holdout.status === "succeeded") ? (
            <AppLink
              className="task-search-result-link"
              to={paths.alphaSearch(
                holdout.request.parameters.mode,
                holdout.id,
              )}
              returnFocusId={`alpha-holdout-result-${holdout.id}`}
              focusHeading
            >
              查看留出结果
            </AppLink>
          ) : holdout ? (
            <AppLink to={paths.tasks(holdout.id)}>打开留出任务</AppLink>
          ) : null}
        </Flex>
        <p role="status">
          {holdout?.error ??
            holdout?.message ??
            round.task.error ??
            round.task.message}
        </p>
        {round.plan.historical_replay ? (
          <Alert
            type="info"
            title="历史复盘"
            description="本轮沿用了已查看结果的留出范围。"
          />
        ) : null}
        {missing ? (
          <Alert
            type="warning"
            title={
              holdout
                ? "留出评价已完成，结果暂不可读。"
                : "搜索已完成，结果暂不可读。"
            }
            action={<Button onClick={onQueued}>重试</Button>}
          />
        ) : null}
        {result ? (
          <AlphaSearchResults
            result={result}
            selectionTaskId={round.task_id}
            renderSaved={(saved, selection) => (
              <ForwardCandidate
                sessionId={sessionId}
                result={result}
                round={round}
                saved={saved}
                selection={selection}
              />
            )}
          />
        ) : null}
        {round.plan.feedback.text ? (
          <p>反馈 {round.plan.feedback.text}</p>
        ) : null}
        {round.plan.hypothesis ? (
          <p>待验证假设 {round.plan.hypothesis.text}</p>
        ) : null}
        {round.plan.retrieval?.method === "automatic" ? (
          <p>
            自动检索「{round.plan.retrieval.query}」 · 采用{" "}
            {round.plan.retrieval.items.length} 条引用
          </p>
        ) : null}
        {round.parent_round_id ? (
          <details className="formula-search-evidence">
            <summary>与父轮的参数变化</summary>
            {Object.entries(round.plan.changes)
              .filter(([key]) => key in CHANGE_LABELS)
              .map(([key, value]) => (
                <div key={key} className="alpha-evidence-block">
                  <strong>{CHANGE_LABELS[key]}</strong>
                  <pre className="formula-search-expression">
                    {JSON.stringify(value.before)} →{" "}
                    {JSON.stringify(value.after)}
                  </pre>
                </div>
              ))}
          </details>
        ) : null}
        {round.plan.retrieval?.items?.map((row) => (
          <details
            key={`${row.document_id}:${row.location}`}
            className="formula-search-evidence"
          >
            <summary>
              {row.title} · {row.location}
            </summary>
            <CitationDetails row={row} />
          </details>
        ))}
        {canEvaluate && round.status === "awaiting_feedback" ? (
          <details className="formula-search-evidence">
            <summary>评价封存的留出区间</summary>
            <p>
              留出数据将首次用于检验本轮选择。沿用该区间的后续轮次将标记为历史复盘。
            </p>
            <Flex className="formula-actions">
              <Button
                type="primary"
                loading={busy}
                onClick={async () => {
                  setBusy(true);
                  setError(undefined);
                  try {
                    await alphaSessionApi.holdout(
                      sessionId,
                      round.round_id,
                      key({}),
                    );
                    onQueued();
                  } catch (failure) {
                    setError(describeError(failure));
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                确认评价留出
              </Button>
            </Flex>
            {error ? <Alert type="error" title={error} /> : null}
          </details>
        ) : null}
      </Flex>
    </Card>
  );
}

function ForwardCandidate({
  sessionId,
  result,
  round,
  saved,
  selection,
}: {
  sessionId: string;
  result: AlphaSearchResult;
  round: AlphaRound;
  saved: SavedFormula;
  selection: AlphaSelection;
}) {
  const [date, setDate] = useState("");
  const [dataset, setDataset] = useState<ForwardSource>();
  const [sourceOffset, setSourceOffset] = useState(0);
  const sources = useApiResource(
    (signal) =>
      forwardRegistrationsApi.sources(
        sourceOffset,
        FORWARD_SOURCE_PAGE_SIZE,
        signal,
      ),
    [sourceOffset],
  );
  const choices = sources.data?.items ?? [];
  const visibleSources =
    dataset && !choices.some((item) => item.id === dataset.id)
      ? [dataset, ...choices]
      : choices;
  const [receipt, setReceipt] = useState<string>();
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const key = useWriteKey("alpha-forward");
  const horizon = result.horizons.find(
    (row) => row.horizon_id === selection.horizon_id,
  );
  const fold = horizon?.folds.find((row) => row.fold === selection.fold);
  if (fold?.status !== "completed" || fold.winner !== saved.formula_id)
    return null;
  return (
    <details className="formula-search-evidence">
      <summary>登记前瞻</summary>
      <Flex vertical gap={8}>
        <label htmlFor={`alpha-forward-${saved.id}`}>前瞻交易日历</label>
        <Select
          id={`alpha-forward-${saved.id}`}
          value={dataset?.id}
          onChange={(id) =>
            setDataset(visibleSources.find((item) => item.id === id))
          }
          loading={sources.loading}
          showSearch={{ optionFilterProp: "label" }}
          options={visibleSources.map((item) => ({
            value: item.id,
            label: `${item.name} · ${item.start ?? "—"} 至 ${item.end ?? "—"}`,
          }))}
        />
        {sources.error ? (
          <ErrorState message={sources.error} onRetry={sources.reload} />
        ) : null}
        {sourceOffset > 0 || sources.data?.has_more ? (
          <Flex wrap gap={8} className="formula-actions">
            <Button
              disabled={!sourceOffset || sources.loading}
              onClick={() =>
                setSourceOffset(sourceOffset - FORWARD_SOURCE_PAGE_SIZE)
              }
            >
              上一页日历
            </Button>
            <Button
              disabled={!sources.data?.has_more || sources.loading}
              onClick={() =>
                setSourceOffset(sourceOffset + FORWARD_SOURCE_PAGE_SIZE)
              }
            >
              下一页日历
            </Button>
          </Flex>
        ) : null}
        <label>
          冻结信号日{" "}
          <Input
            type="date"
            value={date}
            onChange={(event) => setDate(event.target.value)}
          />
        </label>
        <Flex className="formula-actions">
          <Button
            loading={busy}
            disabled={!date || !dataset || !!receipt}
            onClick={async () => {
              if (!dataset) return;
              const body = {
                round_id: round.round_id,
                horizon_id: selection.horizon_id,
                fold: selection.fold,
                saved_formula_id: saved.id,
                revision: saved.revision,
                name: saved.name,
                signal_date: date,
                dataset_id: dataset.id,
              };
              setBusy(true);
              setError(undefined);
              try {
                setReceipt(
                  (await alphaSessionApi.forward(sessionId, body, key(body)))
                    .registration_id,
                );
              } catch (failure) {
                setError(describeError(failure));
              } finally {
                setBusy(false);
              }
            }}
          >
            确认登记
          </Button>
        </Flex>
        {receipt ? (
          <AppLink to={paths.forwardRegistration(receipt)}>
            打开前瞻登记
          </AppLink>
        ) : null}
        {error ? <Alert type="error" title={error} /> : null}
      </Flex>
    </details>
  );
}
