import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type RefObject,
} from "react";
import {
  Alert,
  Button,
  Card,
  Flex,
  Input,
  Modal,
  Select,
  type GetRef,
} from "antd";
import {
  expressionText,
  formulaOrigin,
  formulaApi,
  type FormulaOrigin,
  type SavedFormula,
  type ValidatedFormula,
} from "../api/formulas";
import { describeError, newIdempotencyKey } from "../api/http";
import { researchApi, type ResearchTask, type Snapshot } from "../api/research";
import { focusNavigationHeading, navigate, paths } from "../app/routes";
import { FormulaSearchSource } from "../components/FormulaSearchSource";
import {
  AppLink,
  ErrorState,
  Loading,
  PageHeader,
  StatusTag,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import FormulaDraftPanel from "./FormulaDraftPanel";
import { FormulaPreviewValues } from "./FormulaPreviewValues";
import { FormulaSyntaxReference } from "./FormulaSyntaxReference";
import "./formulaLibrary.css";

const IN_PROGRESS = new Set(["queued", "running"]);
const VALIDATED_NOTICE = "表达式校验通过";
type EditorFocus = {
  id: string;
  revision: number;
  target: "heading" | "version" | "removed";
};

interface DraftDescription {
  description: string;
  setDescription: (description: string) => void;
}

export default function FormulaLibraryPage({
  id,
  revision,
  draft,
}: {
  id?: string;
  revision: string | null;
  draft?: DraftDescription;
}) {
  const focusRequest = useRef<EditorFocus | null>(null);
  const fromText = Boolean(draft);
  const library = useApiResource(fromText ? null : formulaApi.list, [fromText]);
  const history = useApiResource(
    id ? (signal) => formulaApi.history(id, signal) : null,
    [id],
  );
  const health = useApiResource(formulaApi.health, []);
  const options = useApiResource(researchApi.options, []);
  // A successful edit already contains the immutable revision. The list and
  // history refresh independently, so neither should roll the editor back.
  const [confirmed, setConfirmed] = useState<SavedFormula[]>([]);
  const savedHead = confirmed[0];
  const fetched = history.data?.versions ?? [];
  const versions =
    fetched[0] &&
    savedHead?.id === fetched[0].id &&
    savedHead.revision > fetched[0].revision
      ? confirmed
      : fetched;
  const items = library.data?.items.map((item) =>
    savedHead?.id === item.id && savedHead.revision > item.revision
      ? savedHead
      : item,
  );
  const latest = versions[0];
  const selected = revision
    ? versions.find((entry) => String(entry.revision) === revision)
    : latest;
  const samples = (options.data?.snapshots ?? []).filter(
    (snapshot) => snapshot.codes.length >= 2 && snapshot.fixed_pool !== false,
  );
  const refresh = (saved?: SavedFormula) => {
    if (
      saved &&
      saved.id === id &&
      latest &&
      saved.revision === latest.revision + 1
    ) {
      setConfirmed([saved, ...versions]);
    }
    history.reload();
    library.reload();
  };
  return (
    <>
      <PageHeader
        title={draft ? "文字转因子" : "公式库"}
        headingRef={(heading) => focusNavigationHeading(heading)}
        extra={
          id ? (
            <Button
              className="formula-new-button"
              onClick={() => navigate(paths.formulas())}
            >
              新建公式
            </Button>
          ) : draft ? null : (
            <Flex gap={8} wrap className="formula-header-actions">
              <AppLink to={paths.formulaHelp()} button={{}} focusHeading>
                使用说明
              </AppLink>
              <AppLink to={paths.formulaFromText()} button={{}} focusHeading>
                文字转因子
              </AppLink>
            </Flex>
          )
        }
      />
      {health.data?.read_only ? (
        <Alert
          type="info"
          title="当前服务为只读"
          description="可以查看公式和版本，也可以校验表达式。"
        />
      ) : null}
      <div
        className={
          fromText
            ? "formula-workspace formula-workspace-single"
            : "formula-workspace"
        }
      >
        {id && !selected ? (
          history.error || history.data ? (
            <ErrorState
              message={history.error ?? "找不到该公式版本"}
              onRetry={history.reload}
            />
          ) : (
            <Loading rows={6} />
          )
        ) : (
          <FormulaEditor
            key={selected ? `${selected.id}:${selected.revision}` : "new"}
            entry={selected}
            latest={latest}
            versions={versions}
            samples={samples}
            sampleState={options}
            financialVersion={options.data?.financial_data?.version ?? null}
            readOnly={health.data?.read_only === true}
            draft={draft}
            focusRequest={focusRequest}
            refresh={refresh}
          />
        )}
        {draft ? null : (
          <Card title="已保存公式" className="formula-sidebar">
            {library.error ? (
              <ErrorState message={library.error} onRetry={library.reload} />
            ) : null}
            {library.loading ? <Loading rows={3} /> : null}
            {library.data?.items.length === 0 ? (
              <p className="formula-muted">保存后，公式会出现在这里。</p>
            ) : null}
            <ul className="formula-list">
              {items?.map((entry) => (
                <li key={entry.id}>
                  <AppLink
                    to={paths.formulas(entry.id)}
                    aria-current={entry.id === id ? "page" : undefined}
                  >
                    <span>{entry.name}</span>
                    <small>第 {entry.revision} 版</small>
                  </AppLink>
                </li>
              ))}
            </ul>
          </Card>
        )}
      </div>
    </>
  );
}

function FormulaEditor({
  entry,
  latest,
  versions,
  samples,
  sampleState,
  financialVersion,
  readOnly,
  draft,
  focusRequest,
  refresh,
}: {
  entry?: SavedFormula;
  latest?: SavedFormula;
  versions: SavedFormula[];
  samples: Snapshot[];
  sampleState: { loading: boolean; error: string | null; reload: () => void };
  financialVersion: string | null;
  readOnly: boolean;
  draft?: DraftDescription;
  focusRequest: RefObject<EditorFocus | null>;
  refresh: (saved?: SavedFormula) => void;
}) {
  const editable =
    !latest?.removed && (!entry || entry.revision === latest?.revision);
  const initial = entry ? expressionText(entry.expression) : "";
  const [name, setName] = useState(entry?.name ?? "");
  const [text, setText] = useState(initial);
  const [origin, setOrigin] = useState<FormulaOrigin>(
    entry?.source === "model" ? "model" : "manual",
  );
  const expressionInput = useRef<GetRef<typeof Input.TextArea>>(null);
  const insertCaret = useRef<number | null>(null);
  const [selection, setSelection] = useState<string | undefined>();
  const [validated, setValidated] = useState<ValidatedFormula | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const inFlight = useRef(false);
  const [confirm, setConfirm] = useState(false);
  const cancelButton = useRef<HTMLButtonElement | HTMLAnchorElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const versionSelect = useRef<GetRef<typeof Select>>(null);
  const removedTitle = useRef<HTMLSpanElement>(null);
  const [submission, setSubmission] = useState<{
    id: string;
    label: string;
  } | null>(null);
  const [finished, setFinished] = useState<string | null>(null);
  const keys = useRef(new Map<string, { payload: string; key: string }>());
  const sample = samples.find((item) => item.id === selection) ?? samples[0];
  const expression = entry && text === initial ? entry.expression : text;
  const requiredFinancials = (validated ?? (text === initial ? entry : null))
    ?.financial_fields;
  const financialAvailable = Boolean(
    financialVersion && (sample?.financial_coverage?.covered ?? 0) > 0,
  );
  const clean = entry && name === entry.name && text === initial;
  const task = useApiResource(
    submission ? (signal) => researchApi.task(submission.id, signal) : null,
    [submission?.id],
    { pollMs: submission && finished !== submission.id ? 1500 : null },
  );
  useEffect(() => {
    if (task.data && !IN_PROGRESS.has(task.data.status)) {
      setFinished(task.data.id);
      keys.current.delete("preview");
      keys.current.delete("run");
    }
  }, [task.data]);
  const taskPending = Boolean(submission && finished !== submission.id);

  useLayoutEffect(() => {
    const caret = insertCaret.current;
    if (caret === null) return;
    insertCaret.current = null;
    const field = expressionInput.current?.resizableTextArea?.textArea;
    field?.focus();
    field?.setSelectionRange(caret, caret);
  }, [text]);

  function changeExpression(next: string) {
    setText(next);
    setValidated(null);
    setNotice((current) => (current === VALIDATED_NOTICE ? null : current));
  }

  function insertExpression(snippet: string, caretOffset = snippet.length) {
    const field = expressionInput.current?.resizableTextArea?.textArea;
    if (!field || field.readOnly) return;
    const { selectionStart, selectionEnd } = field;
    const next =
      text.slice(0, selectionStart) + snippet + text.slice(selectionEnd);
    const caret = selectionStart + caretOffset;
    if (next === text) {
      field.focus();
      field.setSelectionRange(caret, caret);
      return;
    }
    insertCaret.current = caret;
    changeExpression(next);
  }

  // Version changes remount the editor, so restore focus after that version renders.
  useEffect(() => {
    const pending = focusRequest.current;
    if (!entry || pending?.id !== entry.id) return;
    switch (pending.target) {
      case "heading":
        if (entry.revision < pending.revision) return;
        heading.current?.focus();
        break;
      case "version":
        if (entry.revision !== pending.revision) return;
        versionSelect.current?.focus();
        break;
      case "removed":
        if (!latest?.removed || latest.revision < pending.revision) return;
        removedTitle.current?.focus();
        break;
    }
    focusRequest.current = null;
  }, [entry, latest, focusRequest]);

  function key(action: string, body: unknown) {
    const payload = JSON.stringify(body);
    const existing = keys.current.get(action);
    if (existing?.payload === payload) return existing.key;
    const next = newIdempotencyKey(`formula-${action}`);
    keys.current.set(action, { payload, key: next });
    return next;
  }

  async function perform(action: string, callback: () => Promise<void>) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(action);
    setError(null);
    setNotice(null);
    try {
      await callback();
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      inFlight.current = false;
      setBusy(null);
    }
  }

  function track(next: ResearchTask, label: string) {
    setFinished(null);
    setSubmission({ id: next.id, label });
  }

  const preview = () =>
    perform("preview", async () => {
      const body = {
        expression,
        snapshot_id: sample.id,
        ...(requiredFinancials?.length
          ? { financial_version: financialVersion }
          : {}),
      };
      track(
        await formulaApi.preview(body, key("preview", body)),
        `试算 · ${sample.label}`,
      );
    });
  const save = () =>
    perform("save", async () => {
      const body = {
        name,
        expression,
        ...(origin === "model" ? { source: origin } : {}),
      };
      const saved = entry
        ? await formulaApi.edit(
            entry.id,
            { ...body, revision: entry.revision },
            key("save", { ...body, revision: entry.revision }),
          )
        : await formulaApi.save(body, key("save", body));
      focusRequest.current = {
        id: saved.id,
        revision: saved.revision,
        target: "heading",
      };
      refresh(saved);
      navigate(paths.formulas(saved.id));
    });
  const remove = () =>
    perform("remove", async () => {
      if (!entry) return;
      const removed = await formulaApi.remove(
        entry.id,
        entry.revision,
        key("remove", entry.revision),
      );
      focusRequest.current = {
        id: removed.id,
        revision: removed.revision,
        target: "removed",
      };
      setConfirm(false);
    });
  const run = (start: string, end: string, topk: number) =>
    perform("run", async () => {
      if (!entry) return;
      const body = {
        revision: entry.revision,
        snapshot_id: sample.id,
        backtest: { start, end, topk },
        ...(entry.financial_fields?.length
          ? { financial_version: financialVersion }
          : {}),
      };
      track(
        await formulaApi.run(entry.id, body, key("run", body)),
        `公式研究 · ${sample.label}`,
      );
    });

  return (
    <div className="formula-main">
      <Card
        title={
          <h2 ref={heading} tabIndex={-1} className="formula-card-heading">
            {entry ? entry.name : draft ? "公式编辑器" : "新建公式"}
          </h2>
        }
        extra={
          entry || draft ? null : (
            <Button
              className="formula-handwrite"
              onClick={() => expressionInput.current?.focus()}
            >
              手写公式
            </Button>
          )
        }
        className="formula-surface"
      >
        <div className="formula-fields">
          {entry ? (
            <div className="formula-version-row">
              <label htmlFor="formula-version">保存版本</label>
              <Select
                ref={versionSelect}
                id="formula-version"
                className="formula-select"
                virtual={false}
                disabled={busy === "save"}
                value={entry.revision}
                onChange={(value) => {
                  focusRequest.current = {
                    id: entry.id,
                    revision: value,
                    target: "version",
                  };
                  navigate(paths.formulas(entry.id, value));
                }}
                options={versions.map((version) => ({
                  value: version.revision,
                  label: `第 ${version.revision} 版${version.removed ? "（已删除）" : ""}`,
                }))}
              />
              <span className="formula-muted">{formulaOrigin(entry)}</span>
              {!entry.removed && (
                <AppLink
                  to={paths.formulaResearch(entry.id, entry.revision)}
                  button={{}}
                  focusHeading
                >
                  研究档案
                </AppLink>
              )}
            </div>
          ) : null}
          {entry && (entry.training_source || entry.discoveries?.length) ? (
            <div className="formula-muted">
              <strong>发现来源</strong>
              {[entry, ...(entry.discoveries ?? [])].map((discovery, index) => {
                const origin = discovery.training_source;
                return (
                  <div key={index}>
                    {origin ? (
                      <AppLink
                        to={paths.alphaCandidates(
                          origin.model_id,
                          entry.formula_id,
                        )}
                      >
                        {origin.selected_goal ? "训练入选" : "探索候选"} ·{" "}
                        {origin.model_id}
                      </AppLink>
                    ) : discovery.source === "model" ? (
                      "大模型草稿"
                    ) : discovery.source === "template" ? (
                      "模板候选"
                    ) : (
                      "手写公式"
                    )}
                    {origin &&
                      origin.training_model_id &&
                      origin.training_model_id !== origin.model_id && (
                        <AppLink
                          to={paths.alphaLabTraining(origin.training_model_id)}
                        >
                          {" "}
                          · 来源模型 {origin.training_model_id}
                        </AppLink>
                      )}
                  </div>
                );
              })}
            </div>
          ) : null}
          {entry?.template_source ? (
            <FormulaSearchSource
              source={entry.template_source}
              previewId={entry.template_source.preview_task_id}
            />
          ) : null}
          {latest?.removed ? (
            <Alert
              type="info"
              title={
                <span
                  id="formula-removed-title"
                  ref={removedTitle}
                  tabIndex={-1}
                  aria-describedby="formula-removed-description"
                >
                  此公式已移出可选列表
                </span>
              }
              description={
                <span id="formula-removed-description">
                  以前保存的版本和研究结果仍可查看。
                </span>
              }
            />
          ) : null}
          {draft ? (
            <FormulaDraftPanel
              {...draft}
              editorText={text}
              editorBusy={Boolean(busy)}
              apply={(draft) => {
                setText(draft);
                setOrigin("model");
                setValidated(null);
                setError(null);
                setNotice("已将草稿加入表达式，可编辑后试算或保存。");
                expressionInput.current?.focus();
              }}
            />
          ) : null}
          <label htmlFor="formula-name">公式名称</label>
          <Input
            id="formula-name"
            value={name}
            maxLength={80}
            readOnly={!editable || Boolean(busy) || readOnly}
            onChange={(event) => setName(event.target.value)}
          />
          <label htmlFor="formula-expression">表达式</label>
          <Input.TextArea
            ref={expressionInput}
            id="formula-expression"
            className="formula-code"
            value={text}
            rows={4}
            spellCheck={false}
            autoCapitalize="off"
            aria-describedby="formula-syntax"
            readOnly={!editable || Boolean(busy)}
            onChange={(event) => changeExpression(event.target.value)}
          />
          <p id="formula-syntax" className="formula-muted">
            可用日线字段、数学函数和窗口运算。估值及财务字段取决于所选样本。
          </p>
          <FormulaSyntaxReference
            disabled={!editable || Boolean(busy)}
            insert={insertExpression}
            valuationFields={sample?.formula_valuation_fields ?? []}
            financialAvailable={financialAvailable}
          />
          {entry || validated ? (
            <div className="formula-evidence">
              <span>前置交易日 {(validated ?? entry)!.lookback}</span>
              <span>
                {(validated ?? entry)!.formula_version.operation_version}
              </span>
              <code>{(validated ?? entry)!.formula_id}</code>
            </div>
          ) : null}
          <label htmlFor="formula-sample">固定行情样本</label>
          <Select
            id="formula-sample"
            className="formula-select"
            value={sample?.id}
            loading={sampleState.loading}
            placeholder="选择受管固定股票池"
            options={samples.map((item) => ({
              value: item.id,
              label: item.label,
            }))}
            onChange={setSelection}
          />
          {sample ? (
            <p className="formula-muted formula-sample-caption">
              {sample.start} 至 {sample.end}，{sample.codes.length} 只股票
            </p>
          ) : null}
          {financialAvailable ? (
            <p className="formula-muted formula-preview-meta">
              财务版本 <code>{financialVersion}</code> ·{" "}
              {sample?.financial_coverage?.covered}/{sample?.codes.length}{" "}
              只股票
            </p>
          ) : null}
          {requiredFinancials?.length && !financialAvailable ? (
            <p className="formula-muted" role="status">
              此表达式需要已发布且覆盖所选股票的财务数据。
            </p>
          ) : null}
          {sampleState.error ? (
            <ErrorState
              message={sampleState.error}
              onRetry={sampleState.reload}
            />
          ) : null}
          {!sampleState.loading && !sampleState.error && !sample ? (
            <p className="formula-muted">
              试算前，请先准备包含至少 2 只股票的受管固定快照。
              已保存公式也可在新建研究中选择历史成分或全市场行情。
            </p>
          ) : null}
          <Flex gap={8} wrap className="formula-actions">
            <Button
              aria-label="校验表达式"
              loading={busy === "validate"}
              disabled={Boolean(busy) || !text.trim()}
              onClick={() =>
                perform("validate", async () => {
                  setValidated(await formulaApi.validate(expression));
                  setNotice(VALIDATED_NOTICE);
                })
              }
            >
              校验表达式
            </Button>
            <Button
              autoInsertSpace={false}
              aria-label="试算"
              loading={busy === "preview"}
              disabled={
                readOnly ||
                Boolean(busy) ||
                taskPending ||
                !sample ||
                Boolean(requiredFinancials?.length && !financialAvailable) ||
                !text.trim()
              }
              onClick={preview}
            >
              试算
            </Button>
            {editable ? (
              <Button
                type="primary"
                loading={busy === "save"}
                disabled={
                  readOnly ||
                  Boolean(busy) ||
                  !name.trim() ||
                  !text.trim() ||
                  Boolean(clean)
                }
                onClick={save}
              >
                {entry ? "保存修改" : "保存公式"}
              </Button>
            ) : null}
            {editable && entry && clean && !readOnly && !busy ? (
              <AppLink
                to={paths.researchFromFormula(entry.id, entry.revision)}
                button={{}}
                focusHeading
              >
                用此公式新建研究
              </AppLink>
            ) : null}
            {editable && entry ? (
              <Button
                danger
                disabled={readOnly || Boolean(busy)}
                onClick={() => {
                  setError(null);
                  setConfirm(true);
                }}
              >
                删除公式
              </Button>
            ) : null}
          </Flex>
          {notice ? <p role="status">{notice}</p> : null}
          {error && !confirm ? (
            <Alert
              type="error"
              title={error}
              action={
                error.includes("财务版本") ? (
                  <Button onClick={sampleState.reload}>刷新财务版本</Button>
                ) : entry ? (
                  <Button onClick={() => refresh()}>刷新版本</Button>
                ) : undefined
              }
            />
          ) : null}
        </div>
      </Card>
      {entry && editable && sample ? (
        <RunControls
          key={sample.id}
          sample={sample}
          entry={entry}
          disabled={
            readOnly ||
            !clean ||
            Boolean(busy) ||
            taskPending ||
            Boolean(entry.financial_fields?.length && !financialAvailable)
          }
          busy={busy === "run"}
          run={run}
        />
      ) : null}
      {submission ? (
        <TaskResult
          label={submission.label}
          task={task.data}
          error={task.error}
          retry={task.reload}
        />
      ) : null}
      <Modal
        title="删除公式"
        className="formula-delete-dialog"
        open={confirm}
        onCancel={() => {
          if (!busy) setConfirm(false);
        }}
        afterOpenChange={(open) => {
          if (open) cancelButton.current?.focus();
        }}
        afterClose={() => {
          // Keep this editor mounted until the dialog releases keyboard focus.
          if (focusRequest.current?.target === "removed") refresh();
        }}
        footer={[
          <Button
            key="cancel"
            autoInsertSpace={false}
            ref={cancelButton}
            disabled={Boolean(busy)}
            onClick={() => setConfirm(false)}
          >
            取消
          </Button>,
          <Button
            key="remove"
            className="formula-delete-confirm"
            danger
            type="primary"
            loading={busy === "remove"}
            onClick={remove}
          >
            确认删除
          </Button>,
        ]}
      >
        <p>
          将「{entry?.name}」移出可选列表。以前保存的版本、回测和评估仍可查看。
        </p>
        {error ? <Alert type="error" title={error} /> : null}
      </Modal>
    </div>
  );
}

function RunControls({
  sample,
  entry,
  disabled,
  busy,
  run,
}: {
  sample: Snapshot;
  entry: SavedFormula;
  disabled: boolean;
  busy: boolean;
  run: (start: string, end: string, topk: number) => void;
}) {
  const dates = (sample.trading_dates ?? []).slice(entry.lookback + 1);
  const [start, setStart] = useState(dates[0] ?? "");
  const [end, setEnd] = useState(dates.at(-1) ?? "");
  const [topk, setTopk] = useState(Math.min(3, sample.codes.length));
  return (
    <Card title="使用已保存公式运行研究" className="formula-surface">
      {dates.length ? (
        <div className="formula-run">
          <label>
            开始
            <select
              value={start}
              onChange={(event) => setStart(event.target.value)}
            >
              {dates
                .filter((day) => day <= end)
                .map((day) => (
                  <option key={day}>{day}</option>
                ))}
            </select>
          </label>
          <label>
            结束
            <select
              value={end}
              onChange={(event) => setEnd(event.target.value)}
            >
              {dates
                .filter((day) => day >= start)
                .map((day) => (
                  <option key={day}>{day}</option>
                ))}
            </select>
          </label>
          <label>
            持股数
            <input
              type="number"
              min={1}
              max={sample.codes.length}
              value={topk}
              onChange={(event) => setTopk(Number(event.target.value))}
            />
          </label>
          <Button
            loading={busy}
            disabled={
              disabled ||
              !Number.isInteger(topk) ||
              topk < 1 ||
              topk > sample.codes.length
            }
            onClick={() => run(start, end, topk)}
          >
            运行研究
          </Button>
        </div>
      ) : (
        <p className="formula-muted">当前快照缺少所需的预热和回测交易日。</p>
      )}
    </Card>
  );
}

function TaskResult({
  label,
  task,
  error,
  retry,
}: {
  label: string;
  task: ResearchTask | null;
  error: string | null;
  retry: () => void;
}) {
  const result = task?.result;
  const preview = result?.formula_preview;
  return (
    <Card title={label} className="formula-surface">
      <div role="status">
        {task ? <StatusTag status={task.status} /> : "正在读取任务"}
      </div>
      {error ? <ErrorState message={error} onRetry={retry} /> : null}
      {task?.error ? (
        <Alert
          type="error"
          title={task.error}
          description="可检查行情或参数后重试。"
        />
      ) : null}
      {preview ? <FormulaPreviewValues preview={preview} /> : null}
      <Flex gap={12} wrap>
        {task ? <AppLink to={paths.tasks(task.id)}>查看任务</AppLink> : null}
        {result?.backtest_run_id ? (
          <AppLink to={paths.backtest(result.backtest_run_id)}>
            查看回测
          </AppLink>
        ) : null}
        {result?.evaluation_run_id ? (
          <AppLink to={paths.evaluation(result.evaluation_run_id)}>
            查看评估
          </AppLink>
        ) : null}
      </Flex>
    </Card>
  );
}
