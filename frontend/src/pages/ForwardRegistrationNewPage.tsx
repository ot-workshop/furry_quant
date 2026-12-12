import { Disclosure } from "../components/Disclosure";
import { Button, DatePicker, Input, Select } from "antd";
import dayjs from "dayjs";
import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  FORWARD_SOURCE_PAGE_SIZE,
  forwardRegistrationsApi,
  type ForwardRegistrationRequest,
  type ForwardSource,
} from "../api/forwardRegistrations";
import { navigate, paths } from "../app/routes";
import { AppLink, PageHeader, Section } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { useForwardRegistrationSubmission } from "../hooks/useForwardRegistrationSubmission";
import "./forwardRegistration.css";
import "./forwardRegistrationCreate.css";

const STOCK_LIMIT = 50;
const STOCK_CODE = /^[0-9]{6}\.(?:SH|SZ|BJ)$/;

type FieldName =
  | "source"
  | "name"
  | "signal"
  | "pool"
  | "window"
  | "topK"
  | "direction";
type Problems = Partial<Record<FieldName, string>>;

function rejectedField(detail: string): FieldName | undefined {
  if (detail.includes("来源数据集")) return "source";
  if (/信号日|交易日历|00:00/.test(detail)) return "signal";
  if (detail.includes("股票池")) return "pool";
  if (/前 K|前K/.test(detail)) return "topK";
  if (detail.includes("动量窗口")) return "window";
  if (detail.includes("登记名称")) return "name";
}

function Field({
  field,
  label,
  problem,
  hint,
  children,
}: {
  field: FieldName;
  label: string;
  problem?: string;
  hint?: string;
  children: (props: {
    id: string;
    "aria-invalid": boolean;
    "aria-describedby"?: string;
  }) => ReactNode;
}) {
  const id = "forward-create-" + field;
  return (
    <div className="forward-create-field">
      <label htmlFor={id}>{label}</label>
      {children({
        id,
        "aria-invalid": Boolean(problem),
        "aria-describedby":
          [hint ? id + "-hint" : "", problem ? id + "-error" : ""]
            .filter(Boolean)
            .join(" ") || undefined,
      })}
      {hint && (
        <p id={id + "-hint"} className="forward-create-hint">
          {hint}
        </p>
      )}
      {problem && (
        <p id={id + "-error"} className="forward-create-error">
          {problem}
        </p>
      )}
    </div>
  );
}

export default function ForwardRegistrationNewPage() {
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
  const [chosen, setChosen] = useState<ForwardSource>();
  const selection = useApiResource(
    chosen
      ? (signal) => forwardRegistrationsApi.source(chosen.id, signal)
      : null,
    [chosen?.id],
  );
  const [name, setName] = useState("");
  const [signalDate, setSignalDate] = useState("");
  const [pool, setPool] = useState("");
  const [window, setWindow] = useState("20");
  const [topK, setTopK] = useState("1");
  const [direction, setDirection] =
    useState<ForwardRegistrationRequest["factor_direction"]>("high");
  const [checked, setChecked] = useState(false);
  const heading = useRef<HTMLElement>(null);
  const message = useRef<HTMLDivElement>(null);
  const sourceControls = useRef<HTMLDivElement>(null);
  const sourceOptions = useRef<HTMLFieldSetElement>(null);
  const sourceRefreshRequested = useRef(false);
  const { state, submit, retry, clearRejection } =
    useForwardRegistrationSubmission((id) =>
      navigate(paths.forwardRegistration(id), {
        replace: true,
        focusHeading: true,
      }),
    );
  const waiting = state.kind === "waiting";
  const confirmLabel = waiting ? "正在确认登记" : "确认登记";
  const unconfirmed = state.kind === "unconfirmed";
  const locked = waiting || unconfirmed;

  const items = sources.data?.items;
  const sourceLost = selection.errorStatus === 404;
  const selectedVisible = items?.some((item) => item.id === chosen?.id);
  const selectedOption = selection.data ?? chosen;
  const sourceNotice = sourceLost
    ? locked
      ? "原受管来源已不可用，仍保留原参数供重试。"
      : "所选来源已不可用，请重新选择。"
    : selection.error && !sources.error
      ? "暂时无法复核所选来源。" + selection.error
      : null;
  const sourcesRefreshing = sources.refreshing || selection.refreshing;
  const canChooseAnotherSource =
    sourceLost &&
    !locked &&
    !sources.error &&
    items?.some((item) => item.id !== chosen?.id);
  const entries = pool
    .split(/[\s,，;；、]+/)
    .filter(Boolean)
    .map((code) => code.toUpperCase());
  const valid = entries.filter((code) => STOCK_CODE.test(code));
  const unique = [...new Set(valid)].sort();
  const duplicateCount = valid.length - unique.length;
  const invalidCount = entries.length - valid.length;
  const issues: Problems = {};
  if (!chosen || sourceLost) issues.source = "请选择可用受管来源。";
  if (!name.trim()) issues.name = "请输入登记名称。";
  if (
    !/^\d{4}-\d{2}-\d{2}$/.test(signalDate) ||
    signalDate.startsWith("0000")
  ) {
    issues.signal = "请输入有效的信号日。";
  }
  if (
    duplicateCount ||
    invalidCount ||
    unique.length < 2 ||
    unique.length > STOCK_LIMIT
  ) {
    issues.pool = "请输入 2–50 只有效且不重复的 A 股代码。";
  }
  if (
    !/^\d+$/.test(topK) ||
    Number(topK) < 1 ||
    Number(topK) >= unique.length
  ) {
    issues.topK = "前 K 必须是大于 0 且小于有效股票数的整数。";
  }
  if (!/^\d+$/.test(window) || Number(window) < 2 || Number(window) > 252) {
    issues.window = "动量窗口必须是 2–252 的整数。";
  }
  const localError = checked && Object.keys(issues).length > 0;
  const rejection = state.kind === "rejected" ? state.detail : undefined;
  const problemField = rejection && rejectedField(rejection);
  const canConfirm =
    !sources.loading &&
    !sources.refreshing &&
    !sources.error &&
    (chosen
      ? selection.data?.id === chosen.id &&
        !selection.error &&
        !selection.refreshing
      : Boolean(items?.length));

  useEffect(() => {
    heading.current?.focus();
  }, []);
  useEffect(() => {
    if (unconfirmed || rejection || localError) message.current?.focus();
  }, [unconfirmed, rejection, localError]);

  useEffect(() => {
    if (!sourceRefreshRequested.current || sourcesRefreshing) return;
    sourceRefreshRequested.current = false;
    const controls = sourceControls.current;
    const active = document.activeElement;
    if (
      controls &&
      (sources.error || sourceNotice) &&
      (active === document.body || controls.contains(active))
    ) {
      // Keep the result and its actions together in view without moving focus.
      controls.scrollIntoView({ block: "nearest" });
    }
  }, [sourcesRefreshing, sources.error, sourceNotice]);

  function formSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (locked || !canConfirm) return;
    if (Object.keys(issues).length || !chosen) {
      if (checked) message.current?.focus();
      setChecked(true);
      return;
    }
    setChecked(false);
    submit({
      name: name.trim(),
      signal_date: signalDate,
      pool_codes: unique,
      top_k: Number(topK),
      factor_window: Number(window),
      factor_direction: direction,
      dataset_id: chosen.id,
    });
  }

  function problem(field: FieldName) {
    return field === problemField
      ? rejection
      : checked
        ? issues[field]
        : undefined;
  }

  function refreshSources() {
    sourceRefreshRequested.current = true;
    sources.reload();
    if (chosen) selection.reload();
  }

  function changeSourcePage(offset: number) {
    setSourceOffset(offset);
    if (chosen) selection.reload();
  }

  function revealSourceOptions() {
    const firstOption = sourceOptions.current?.querySelector<HTMLInputElement>(
      'input[type="radio"]:enabled',
    );
    firstOption?.focus({ preventScroll: true });
    firstOption?.scrollIntoView({ block: "nearest" });
  }

  function removeStock(position: number) {
    setPool(entries.filter((_, index) => index !== position).join(" "));
    document.getElementById("forward-create-pool")?.focus();
    clearRejection();
  }

  return (
    <div className="forward-page forward-create">
      <PageHeader
        title="新建前瞻登记"
        headingRef={heading}
        back={{ to: paths.forwardRegistrations(), label: "返回登记列表" }}
      />
      <form
        noValidate
        onSubmit={formSubmit}
        onChange={clearRejection}
        onKeyDown={(event) => {
          // The picker handles Enter to accept a date. Do not submit the registration too.
          if (
            event.key === "Enter" &&
            event.target instanceof HTMLInputElement &&
            event.target.id === "forward-create-signal"
          ) {
            event.preventDefault();
          }
        }}
      >
        {(waiting || unconfirmed || rejection || localError) && (
          <div
            ref={message}
            tabIndex={-1}
            className="forward-create-feedback"
            role={waiting ? "status" : "alert"}
          >
            {waiting ? (
              <strong>正在确认登记</strong>
            ) : unconfirmed ? (
              <>
                <p>尚未确认登记是否成功。原参数已保留，可按原参数重试。</p>
                {state.detail && <p>{state.detail}</p>}
                <Button type="primary" onClick={retry}>
                  按原参数重试
                </Button>
              </>
            ) : (
              <>
                <strong>
                  {rejection ? "登记被拒绝" : "请检查表单中的字段"}
                </strong>
                {rejection && <p>{rejection}</p>}
              </>
            )}
          </div>
        )}

        <Section title={<h2 id="forward-source-title">受管来源</h2>}>
          <p className="forward-create-hint">
            从已就绪、通过清单校验的受管行情快照选择。提交时还会复核交易日历和预热。
          </p>
          {sources.loading ? (
            <p role="status">正在加载受管来源</p>
          ) : !sources.error && items?.length === 0 && !chosen ? (
            sources.data?.has_more || sourceOffset > 0 ? (
              <p role="status">本页暂无可用受管来源</p>
            ) : (
              <div className="forward-source-help">
                <p role="status">暂无可用受管来源</p>
                <p className="forward-create-hint">
                  请先在数据管理发布自选行情，再用该固定行情快照完成一次研究。研究完成后回来刷新来源。
                </p>
                <div className="forward-create-tools">
                  <AppLink to={paths.data("datasets")}>查看研究数据集</AppLink>
                  <AppLink to={paths.newResearch()}>新建研究</AppLink>
                </div>
              </div>
            )
          ) : null}
          {selectedOption && (!selectedVisible || sourceLost) && (
            <p>
              已选来源 {selectedOption.name} · 尾号{" "}
              {selectedOption.id.slice(-8)}
            </p>
          )}
          {problem("source") && (
            <p id="forward-source-error" className="forward-create-error">
              {problem("source")}
            </p>
          )}
          {items && items.length > 0 && (
            <fieldset
              ref={sourceOptions}
              disabled={locked || Boolean(sources.error) || sources.refreshing}
              aria-labelledby="forward-source-title"
              aria-describedby={
                problem("source") ? "forward-source-error" : undefined
              }
            >
              <ul className="forward-source-list">
                {items.map((source) => (
                  <li key={source.id}>
                    <label>
                      <input
                        type="radio"
                        name="source"
                        checked={!sourceLost && chosen?.id === source.id}
                        disabled={sourceLost && chosen?.id === source.id}
                        onChange={() => setChosen(source)}
                      />
                      <span>
                        <strong>{source.name}</strong>
                        <span>
                          {source.start && source.end
                            ? `行情 ${source.start} 至 ${source.end}`
                            : "行情覆盖未记录"}
                          {" · "}尾号 {source.id.slice(-8)}
                        </span>
                      </span>
                    </label>
                    <Disclosure label="完整标识">
                      <code>{source.id}</code>
                    </Disclosure>
                  </li>
                ))}
              </ul>
            </fieldset>
          )}
          <div ref={sourceControls} className="forward-source-controls">
            {sources.error && (
              <p role="alert">受管来源读取失败。{sources.error}</p>
            )}
            {sourceNotice && (
              <p role={sourceLost && locked ? "status" : "alert"}>
                {sourceNotice}
              </p>
            )}
            <div className="forward-create-tools">
              <Button onClick={refreshSources} loading={sourcesRefreshing}>
                {sources.error || (selection.error && !sourceLost)
                  ? "重试加载来源"
                  : "刷新来源"}
              </Button>
              {canChooseAnotherSource && (
                <Button
                  disabled={sourcesRefreshing}
                  onClick={revealSourceOptions}
                >
                  重新选择来源
                </Button>
              )}
              {sourceOffset > 0 && (
                <Button
                  onClick={() =>
                    changeSourcePage(sourceOffset - FORWARD_SOURCE_PAGE_SIZE)
                  }
                >
                  上一页来源
                </Button>
              )}
              {sources.data?.has_more && (
                <Button
                  onClick={() =>
                    changeSourcePage(sourceOffset + FORWARD_SOURCE_PAGE_SIZE)
                  }
                >
                  下一页来源
                </Button>
              )}
            </div>
          </div>
        </Section>

        <Section title={<h2 id="forward-pool-title">信号日与固定股票池</h2>}>
          <fieldset
            className="forward-create-fields"
            disabled={locked}
            aria-labelledby="forward-pool-title"
          >
            <Field field="name" label="登记名称" problem={problem("name")}>
              {(props) => (
                <Input
                  {...props}
                  required
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                />
              )}
            </Field>
            <Field
              field="signal"
              label="信号日"
              problem={problem("signal")}
              hint="须在信号日北京时间 00:00 前完成确认。入场日、退出日和日历版本由服务端冻结，登记后可在详情查看。"
            >
              {(props) => (
                <DatePicker
                  {...props}
                  disabled={locked}
                  status={props["aria-invalid"] ? "error" : undefined}
                  value={signalDate ? dayjs(signalDate) : null}
                  format="YYYY-MM-DD"
                  placeholder="选择信号日"
                  onChange={(value) => {
                    clearRejection();
                    setSignalDate(value?.format("YYYY-MM-DD") ?? "");
                  }}
                />
              )}
            </Field>
            <div className="forward-create-pool">
              <Field
                field="pool"
                label="固定股票池"
                problem={problem("pool")}
                hint="粘贴 2–50 只 A 股代码，例如 600000.SH、000001.SZ。空格、逗号和换行均可分隔。"
              >
                {(props) => (
                  <Input.TextArea
                    {...props}
                    required
                    rows={3}
                    value={pool}
                    onChange={(event) => setPool(event.target.value)}
                  />
                )}
              </Field>
              <p aria-live="polite">
                {unique.length} 只有效股票
                {duplicateCount > 0 && `，${duplicateCount} 项重复`}
                {invalidCount > 0 && `，${invalidCount} 项格式无效`}
              </p>
              {entries.length > 0 && (
                <ul className="forward-stock-list" aria-label="已输入股票代码">
                  {entries.slice(0, STOCK_LIMIT + 1).map((code, index) => (
                    <li key={index}>
                      <button
                        type="button"
                        aria-label={`移除 ${code}（第 ${index + 1} 项）`}
                        onClick={() => removeStock(index)}
                      >
                        {code} <span aria-hidden="true">×</span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {entries.length > STOCK_LIMIT + 1 && (
                <p>其余代码可在输入框内编辑。</p>
              )}
            </div>
          </fieldset>
        </Section>

        <Section title={<h2 id="forward-momentum-title">动量参数</h2>}>
          <fieldset
            className="forward-create-fields"
            disabled={locked}
            aria-labelledby="forward-momentum-title"
          >
            <Field
              field="window"
              label="动量窗口（交易日）"
              problem={problem("window")}
              hint="2–252，填写整数。"
            >
              {(props) => (
                <Input
                  {...props}
                  required
                  inputMode="numeric"
                  value={window}
                  onChange={(event) => setWindow(event.target.value)}
                />
              )}
            </Field>
            <Field
              field="topK"
              label="前 K 只股票"
              problem={problem("topK")}
              hint="至少 1 只，且少于固定池股票数。"
            >
              {(props) => (
                <Input
                  {...props}
                  required
                  inputMode="numeric"
                  value={topK}
                  onChange={(event) => setTopK(event.target.value)}
                />
              )}
            </Field>
            <Field
              field="direction"
              label="动量方向"
              problem={problem("direction")}
            >
              {(props) => (
                <Select<ForwardRegistrationRequest["factor_direction"]>
                  {...props}
                  disabled={locked}
                  status={props["aria-invalid"] ? "error" : undefined}
                  value={direction}
                  options={[
                    { value: "high", label: "高值优先" },
                    { value: "low", label: "低值优先" },
                  ]}
                  onChange={(value) => {
                    clearRejection();
                    setDirection(value);
                  }}
                />
              )}
            </Field>
          </fieldset>
        </Section>

        <div className="forward-create-submit">
          <Section>
            <p>按动量排序，持有 1 个交易日，比较前 K 等权与登记全池等权。</p>
            <p>
              确认后，本条登记的来源、日历、信号日、股票池和动量参数将冻结。
            </p>
            <div>
              <Button
                type="primary"
                htmlType="submit"
                aria-label={confirmLabel}
                loading={waiting}
                disabled={locked || !canConfirm}
              >
                {confirmLabel}
              </Button>
            </div>
          </Section>
        </div>
      </form>
    </div>
  );
}
