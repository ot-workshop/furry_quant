import { useEffect, useRef, useState, type FormEvent } from "react";
import { Alert, Button, Flex, Select } from "antd";
import { describeError, newIdempotencyKey } from "../api/http";
import {
  peScreenApi,
  type ScreenConditions,
  type ScreenPriceBasis,
  type ScreenRequest,
} from "../api/peScreen";
import { navigate, paths } from "../app/routes";
import { ErrorState, Loading } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import "./peScreen.css";

export const SCREEN_PRICE_LABELS: Record<ScreenPriceBasis, string> = {
  adjusted_close: "复权收盘价",
  close: "原始收盘价",
};

const submissionKeys = new Map<string, string>();

function screenFingerprint(payload: ScreenRequest) {
  const { conditions } = payload;
  return JSON.stringify([
    conditions.version,
    conditions.pe_limit,
    conditions.price_basis,
    conditions.sessions,
    payload.snapshot_id,
    payload.manifest_sha256,
    payload.signal_day,
    [...payload.codes].sort(),
  ]);
}

function screenKey(payload: ScreenRequest) {
  const fingerprint = screenFingerprint(payload);
  let key = submissionKeys.get(fingerprint);
  if (!key) {
    key = newIdempotencyKey("pe-screen");
    submissionKeys.set(fingerprint, key);
    const oldest = submissionKeys.keys().next().value;
    if (oldest && submissionKeys.size > 50) submissionKeys.delete(oldest);
  }
  return key;
}

export function PeScreenForm({
  initial,
  selection,
  resultId,
  readOnly = false,
}: {
  initial: ScreenConditions;
  selection?: ScreenRequest;
  resultId?: string;
  readOnly?: boolean;
}) {
  const options = useApiResource(peScreenApi.options, []);
  const [snapshotId, setSnapshotId] = useState(selection?.snapshot_id);
  const [basis, setBasis] = useState(initial.price_basis);
  const [limit, setLimit] = useState(String(initial.pe_limit));
  const [sessions, setSessions] = useState(String(initial.sessions));
  const [day, setDay] = useState(selection?.signal_day);
  const [codes, setCodes] = useState<string[] | undefined>(selection?.codes);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const mounted = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const isNew = !selection;
  useEffect(() => {
    mounted.current = true;
    if (isNew) heading.current?.focus({ preventScroll: true });
    return () => {
      mounted.current = false;
    };
  }, [isNew]);
  const snapshots = options.data?.snapshots ?? [];
  const maxCodes = options.data?.max_codes ?? 50;
  const maxSessions = options.data?.max_sessions ?? 252;
  const dataset = snapshotId
    ? snapshots.find((item) => item.id === snapshotId)
    : (snapshots.find((item) => !item.unavailable[basis]) ?? snapshots[0]);
  const allDays = dataset?.trading_dates ?? [];
  const latest = allDays.at(-1);
  const signalDay = day ?? latest;
  const selected =
    codes ?? dataset?.codes.slice(0, maxCodes).map((item) => item.code) ?? [];
  const window = Number(sessions);
  const peLimit = Number(limit);
  const validWindow =
    Number.isInteger(window) && window >= 1 && window <= maxSessions;
  const validLimit = Number.isFinite(peLimit) && peLimit > 0;
  const dateIndex = allDays.indexOf(signalDay ?? "");
  const prior =
    validWindow && dateIndex >= window ? allDays[dateIndex - window] : null;
  const unavailable = dataset?.unavailable[basis];
  const sourceChanged =
    selection?.snapshot_id === dataset?.id &&
    selection?.manifest_sha256 !== dataset?.manifest_sha256;

  function changeSnapshot(id: string) {
    setSnapshotId(id);
    setDay(undefined);
    setCodes(undefined);
    setError(null);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (
      inFlight.current ||
      readOnly ||
      options.refreshing ||
      !dataset ||
      unavailable ||
      !signalDay ||
      !prior ||
      !validLimit ||
      selected.length === 0 ||
      selected.length > maxCodes
    )
      return;
    const body: ScreenRequest = {
      conditions: {
        ...initial,
        pe_limit: peLimit,
        price_basis: basis,
        sessions: window,
      },
      snapshot_id: dataset.id,
      manifest_sha256: dataset.manifest_sha256,
      signal_day: signalDay,
      codes: [...selected].sort(),
    };
    if (
      resultId &&
      selection &&
      screenFingerprint(body) === screenFingerprint(selection)
    ) {
      navigate(paths.peScreen(resultId), { focusHeading: true });
      return;
    }
    const key = screenKey(body);
    inFlight.current = true;
    setPending(true);
    setError(null);
    try {
      const task = await peScreenApi.submit(body, key);
      if (mounted.current)
        navigate(paths.peScreen(task.id), { focusHeading: true });
    } catch (failure) {
      if (mounted.current) setError(describeError(failure));
    } finally {
      inFlight.current = false;
      if (mounted.current) setPending(false);
    }
  }

  return (
    <form
      onSubmit={submit}
      className="pe-screen-form"
      aria-labelledby="pe-screen-conditions"
    >
      <h3 id="pe-screen-conditions" ref={heading} tabIndex={-1}>
        确认筛选条件
      </h3>
      <p>
        同时满足三项才命中。PE 必须大于 0
        并严格低于上限，收盘价和成交量均须严格上涨。
      </p>
      <div className="pe-screen-fields">
        <label>
          滚动市盈率上限
          <input
            type="number"
            value={limit}
            min={0}
            step="any"
            required
            disabled={pending}
            aria-invalid={!validLimit}
            aria-describedby={validLimit ? undefined : "pe-screen-limit-help"}
            onChange={(event) => setLimit(event.target.value)}
          />
          {!validLimit ? (
            <small id="pe-screen-limit-help">请输入大于 0 的有限数字。</small>
          ) : null}
        </label>
        <div>
          <label htmlFor="pe-screen-price">价格口径</label>
          <Select
            id="pe-screen-price"
            value={basis}
            disabled={pending}
            onChange={setBasis}
            options={Object.entries(SCREEN_PRICE_LABELS).map(
              ([value, label]) => ({ value, label }),
            )}
          />
        </div>
        <label>
          比较窗口（开市日）
          <input
            type="number"
            value={sessions}
            min={1}
            max={maxSessions}
            step={1}
            required
            disabled={pending}
            aria-invalid={!validWindow}
            onChange={(event) => setSessions(event.target.value)}
          />
          {!validWindow ? (
            <small>请输入 1 至 {maxSessions} 之间的整数。</small>
          ) : null}
        </label>
        <div>
          <label htmlFor="pe-screen-snapshot">行情快照</label>
          <Select
            id="pe-screen-snapshot"
            value={dataset?.id}
            disabled={pending || !snapshots.length}
            placeholder="选择受管行情快照"
            onChange={changeSnapshot}
            options={snapshots.map((item) => ({
              value: item.id,
              label: `${item.name} · ${item.source_label}`,
            }))}
          />
        </div>
        <label>
          信号日
          <input
            type="date"
            value={signalDay ?? ""}
            required
            disabled={pending || !dataset}
            min={allDays[validWindow ? window : 1]}
            max={latest}
            aria-describedby="pe-screen-day-help"
            aria-invalid={Boolean(signalDay && !prior)}
            onChange={(event) => setDay(event.target.value)}
          />
          <small id="pe-screen-day-help">
            {latest
              ? `覆盖 ${allDays[0]} 至 ${latest}。最新完整日 ${latest}。`
              : "等待行情覆盖。"}
          </small>
        </label>
        <div>
          <label htmlFor="pe-screen-codes">股票范围</label>
          <Select
            id="pe-screen-codes"
            mode="multiple"
            maxTagCount={2}
            maxCount={maxCodes}
            value={selected}
            disabled={pending || !dataset}
            onChange={setCodes}
            optionFilterProp="label"
            options={dataset?.codes.map(({ code, name }) => ({
              value: code,
              label: name.includes(code) ? name : `${name} ${code}`,
            }))}
          />
          <small>
            已选 {selected.length} 只，最多 {maxCodes} 只。
          </small>
        </div>
      </div>
      {dataset ? (
        <p className="pe-screen-version">
          快照版本 <code>{dataset.id}</code> · 清单{" "}
          <code>{dataset.manifest_sha256.slice(0, 12)}</code>
        </p>
      ) : null}
      <p className="pe-screen-note">
        {prior ? `比较 ${signalDay} 和 ${prior} 的` : "比较两端开市日的"}
        {SCREEN_PRICE_LABELS[basis]}与股数成交量。PE 使用信号日北京时间 18:00
        前已可用的数据，含 18:00。
        筛选在收盘后计算，最早可在下一可交易时点使用。
      </p>
      {options.loading ? <Loading rows={2} /> : null}
      {options.error ? (
        <ErrorState message={options.error} onRetry={options.reload} />
      ) : null}
      {!options.loading && !options.error && !dataset ? (
        <Alert
          type="warning"
          title={
            snapshotId ? "原快照已不可用，请重新选择" : "没有可选的受管行情快照"
          }
        />
      ) : null}
      {sourceChanged && dataset ? (
        <Alert
          type="warning"
          title="快照清单已变化，请核对当前版本后再提交。"
        />
      ) : null}
      {unavailable ? <Alert type="warning" title={unavailable} /> : null}
      {signalDay && validWindow && !prior ? (
        <Alert type="warning" title="请选择覆盖内且有足够预热的开市日。" />
      ) : null}
      {error ? <Alert type="error" title={error} /> : null}
      <Flex wrap gap={8} className="pe-screen-actions">
        <Button
          htmlType="submit"
          type="primary"
          loading={pending}
          disabled={
            readOnly ||
            options.refreshing ||
            !dataset ||
            !prior ||
            !validLimit ||
            Boolean(unavailable || options.error) ||
            selected.length === 0 ||
            selected.length > maxCodes
          }
        >
          确认并运行筛选
        </Button>
        <Button
          disabled={pending}
          loading={options.refreshing}
          onClick={options.reload}
        >
          刷新快照
        </Button>
      </Flex>
    </form>
  );
}
