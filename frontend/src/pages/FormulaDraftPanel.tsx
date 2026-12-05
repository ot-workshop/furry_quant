import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Alert, Button, Flex, Input, type GetRef } from "antd";
import { formulaApi, type DraftResult } from "../api/formulas";
import { describeError } from "../api/http";
import { AppLink } from "../components/ui";
import { paths } from "../app/routes";
import { useApiResource } from "../hooks/useApiResource";
import { PeScreenForm } from "./PeScreenForm";

const WINDOW_LABELS: Record<string, string> = {
  lag: "滞后",
  rolling_mean: "滚动均值",
  rolling_std: "滚动波动率",
};

export default function FormulaDraftPanel({
  editorText,
  editorBusy,
  readOnly,
  description,
  setDescription,
  apply,
}: {
  editorText: string;
  editorBusy: boolean;
  readOnly: boolean;
  description: string;
  setDescription: (description: string) => void;
  apply: (expression: string) => void;
}) {
  const capability = useApiResource(formulaApi.draftStatus, []);
  const available = capability.data?.available === true && !capability.error;
  const [pending, setPending] = useState(false);
  const [recheckRequested, setRecheckRequested] = useState(false);
  const [configurationRecovered, setConfigurationRecovered] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<DraftResult | null>(null);
  const active = useRef<AbortController | null>(null);
  const descriptionInput = useRef<GetRef<typeof Input.TextArea>>(null);
  const generateButton = useRef<HTMLButtonElement | HTMLAnchorElement>(null);
  const recheckButton = useRef<HTMLButtonElement | HTMLAnchorElement>(null);

  function reset() {
    active.current?.abort();
    active.current = null;
    setPending(false);
    setResult(null);
    setError(null);
  }

  useEffect(
    () => () => {
      active.current?.abort();
      active.current = null;
    },
    [],
  );
  useEffect(reset, [editorText, editorBusy]);
  useLayoutEffect(() => {
    if (!recheckRequested || !available || capability.refreshing) return;
    // Keep the recheck button mounted until we can inspect its focus.
    if (document.activeElement === recheckButton.current) {
      const generate = generateButton.current;
      if (generate?.matches(":enabled")) generate.focus();
      else descriptionInput.current?.focus();
    }
    setRecheckRequested(false);
    setConfigurationRecovered(true);
  }, [recheckRequested, available, capability.refreshing]);

  async function generate() {
    if (
      active.current ||
      !available ||
      capability.refreshing ||
      !description.trim() ||
      editorBusy
    )
      return;
    reset();
    setConfigurationRecovered(false);
    const controller = new AbortController();
    active.current = controller;
    setPending(true);
    try {
      const next = await formulaApi.generateDraft(
        description.trim(),
        controller.signal,
      );
      if (active.current === controller) setResult(next);
    } catch (failure) {
      if (active.current === controller) setError(describeError(failure));
    } finally {
      if (active.current === controller) {
        active.current = null;
        setPending(false);
      }
    }
  }

  return (
    <section className="formula-draft-body" aria-label="生成公式草稿">
      <label htmlFor="formula-idea">研究想法</label>
      <Input.TextArea
        ref={descriptionInput}
        id="formula-idea"
        rows={3}
        maxLength={1000}
        value={description}
        placeholder="例如，最近三个交易日的收盘均价越低越优先。"
        aria-describedby="formula-idea-help"
        onChange={(event) => {
          reset();
          setDescription(event.target.value);
        }}
      />
      <p id="formula-idea-help" className="formula-muted">
        生成时会将这段想法发送给已配置的模型。生成后请核对公式或筛选条件。
      </p>
      {capability.loading ? <p role="status">正在检查推理配置…</p> : null}
      {capability.error ? (
        <Alert type="info" title="暂时无法确认推理配置，可以继续手写公式。" />
      ) : null}
      {!capability.loading && !capability.error && !available ? (
        <Alert
          type="info"
          title="当前未配置推理服务。可以手写公式，或请管理员配置后重新检查。"
        />
      ) : null}
      {recheckRequested && capability.refreshing ? (
        <p className="formula-muted" role="status">
          正在重新检查推理配置…
        </p>
      ) : null}
      {configurationRecovered ? (
        <p className="formula-muted" role="status">
          推理配置已恢复，可以生成草稿。
        </p>
      ) : null}
      {available ? (
        <Flex gap={8} wrap className="formula-actions">
          <Button
            ref={generateButton}
            type="primary"
            aria-label={error ? "重试生成草稿" : "生成草稿"}
            disabled={
              pending ||
              editorBusy ||
              capability.refreshing ||
              !description.trim()
            }
            onClick={generate}
          >
            {error ? "重试生成草稿" : "生成草稿"}
          </Button>
          {pending ? (
            <Button
              onClick={() => {
                reset();
                requestAnimationFrame(() => generateButton.current?.focus());
              }}
            >
              停止等待
            </Button>
          ) : null}
        </Flex>
      ) : null}
      {pending ? (
        <p className="formula-muted" role="status">
          {capability.data?.thinking_requested
            ? "已请求思考模式，正在生成草稿…"
            : "正在生成草稿…"}
        </p>
      ) : null}
      {error ? <Alert type="error" title={error} /> : null}
      {(!capability.loading && !available) ||
      recheckRequested ||
      configurationRecovered ||
      error ? (
        <Flex gap={8} wrap align="center" className="formula-actions">
          <AppLink
            to={paths.formulas()}
            button={{ type: "default" }}
            focusHeading
          >
            手写公式
          </AppLink>
          {!available || recheckRequested ? (
            <Button
              ref={recheckButton}
              aria-label="重新检查配置"
              aria-disabled={capability.refreshing}
              onClick={() => {
                if (capability.refreshing) return;
                setRecheckRequested(true);
                capability.reload();
              }}
            >
              重新检查配置
            </Button>
          ) : null}
        </Flex>
      ) : null}
      {result?.kind === "clarification" ? (
        <Alert
          type="warning"
          title="请补充研究想法"
          description={result.question}
        />
      ) : null}
      {result?.kind === "screen" ? (
        <PeScreenForm initial={result.conditions} readOnly={readOnly} />
      ) : null}
      {result?.kind === "draft" ? (
        <div className="formula-draft-review">
          <p role="status">草稿已生成</p>
          <code>{result.expression}</code>
          <dl>
            <div>
              <dt>字段依赖</dt>
              <dd>{result.fields.join("、") || "无"}</dd>
            </div>
            {result.fundamental_fields?.length ? (
              <div>
                <dt>基本面口径</dt>
                <dd>
                  {result.fundamental_fields.map(({ field, label, unit }) => (
                    <div key={field}>
                      {label}（{unit}）
                    </div>
                  ))}
                </dd>
              </div>
            ) : null}
            <div>
              <dt>窗口</dt>
              <dd>
                {result.windows
                  .map(
                    ({ operator, sessions }) =>
                      `${WINDOW_LABELS[operator]} ${sessions} 日`,
                  )
                  .join("、") || "无"}
              </dd>
            </div>
            <div>
              <dt>原始方向</dt>
              <dd>
                {result.direction === "lower"
                  ? "越低越优先，公式已取负"
                  : result.direction === "higher"
                    ? "越高越优先"
                    : "保留原始数值"}
              </dd>
            </div>
            <div>
              <dt>预热</dt>
              <dd>{result.lookback} 个交易日</dd>
            </div>
          </dl>
          <Button
            disabled={editorBusy}
            onClick={() => {
              apply(result.expression);
              reset();
            }}
          >
            使用此草稿
          </Button>
        </div>
      ) : null}
    </section>
  );
}
