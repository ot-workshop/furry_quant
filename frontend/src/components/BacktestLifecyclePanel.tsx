import { Disclosure } from "./Disclosure";
import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type ComponentRef,
} from "react";
import { Alert, Button, Flex, Input, Modal, Typography } from "antd";
import {
  changeBacktestLifecycle,
  loadBacktestLifecycle,
  type BacktestAction,
  type BacktestLifecycle,
  type BacktestLifecycleReceipt,
} from "../api/backtestLifecycle";
import { ApiError, describeError } from "../api/http";
import { paths } from "../app/routes";
import { formatDateTime } from "../utils/format";
import { AppLink, MonoId, Section } from "./ui";
import "./backtestLifecycle.css";

interface Reference {
  model_id?: string;
  owner?: string;
  validation_kind?: string;
  formula_id?: string;
  id: string;
  name: string;
}

function referenceTarget(item: Reference) {
  if (!item.model_id) return paths.experiment(item.id);
  if (item.validation_kind === "portfolio")
    return paths.alphaPortfolio(item.model_id, item.owner);
  return paths.alphaCandidates(
    item.model_id,
    item.formula_id,
    item.validation_kind === "backfill" && item.owner
      ? { validation: item.owner }
      : undefined,
  );
}

function referencesFrom(error: unknown): Reference[] {
  if (!(error instanceof ApiError) || error.code !== "referenced") return [];
  const payload = error.payload as { references?: unknown } | undefined;
  if (!Array.isArray(payload?.references)) return [];
  return payload.references.filter(
    (item): item is Reference =>
      item && typeof item.id === "string" && typeof item.name === "string",
  );
}

const ACTIONS: Record<string, string> = {
  hide: "移出列表",
  restore: "恢复",
  purge: "彻底删除",
  purge_seal: "封存工件清单",
  purge_intent: "记录删除意图",
  purge_file: "处理工件",
  purge_failed: "删除失败可重试",
  purge_complete: "已彻底删除",
};

const OUTCOMES: Record<string, string> = {
  idempotent: "重复请求",
  referenced: "有引用",
  stale_state: "版本已变化",
  ownership_conflict: "工件归属冲突",
  publication_busy: "同编号仍在处理",
  invalid_state: "状态不允许",
  queue_rejected: "未入队",
  purge_unavailable: "环境不支持",
  purge_in_progress: "已进入删除流程",
  already_purged: "已彻底删除",
  not_found: "记录不存在",
  failed: "失败",
  interrupted: "中断",
  cancelled: "已取消",
  paused: "已暂停",
  deleted: "已删除",
  recovered_absent: "恢复时已缺失",
};

export function BacktestLifecyclePanel({
  record,
  onChanged,
  reload,
  refreshing,
}: {
  record: BacktestLifecycle;
  onChanged: (receipt: BacktestLifecycleReceipt) => void;
  reload: () => void;
  refreshing: boolean;
}) {
  const [confirmation, setConfirmation] = useState<{
    action: BacktestAction;
    version: number;
  } | null>(null);
  const [pending, setPending] = useState(false);
  const [confirmedId, setConfirmedId] = useState("");
  const submitted = useRef(false);
  const [older, setOlder] = useState<{
    audit: BacktestLifecycle["audit"];
    next: number | null;
  } | null>(null);
  const [loadingAudit, setLoadingAudit] = useState(false);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [problem, setProblem] = useState<{
    message: string;
    stale: boolean;
    references: Reference[];
  } | null>(null);
  const cancelRef = useRef<ComponentRef<typeof Button>>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  const refreshRef = useRef<ComponentRef<typeof Button>>(null);
  const retryRef = useRef<ComponentRef<typeof Button>>(null);
  const settledStatusRef = useRef<HTMLDivElement>(null);
  const removedFocusedRefresh = useRef(false);
  const bindRefresh = useCallback(
    (button: ComponentRef<typeof Button> | null) => {
      // The ref detaches before React removes the DOM node.
      if (!button && refreshRef.current === document.activeElement) {
        removedFocusedRefresh.current = true;
      }
      refreshRef.current = button;
    },
    [],
  );
  const removed = record.state === "soft_deleted";
  const failed = record.state === "purge_failed";
  useLayoutEffect(() => {
    if (!removedFocusedRefresh.current) return;
    removedFocusedRefresh.current = false;
    if (document.activeElement !== document.body) return;

    const retry = failed && !refreshing ? retryRef.current : null;
    (retry ?? settledStatusRef.current)?.focus();
  }, [record.state, failed, refreshing]);
  const purge = record.purge;
  const permanent = confirmation?.action === "purge";
  const confirmationLabel = confirmation ? ACTIONS[confirmation.action] : "";
  const nextAudit = older ? older.next : record.next_audit_before;
  const history = Array.from(
    new Map(
      [...record.audit, ...(older?.audit ?? [])].map((entry) => [
        entry.request_id,
        entry,
      ]),
    ).values(),
  );

  function confirm(action: BacktestAction) {
    submitted.current = false;
    setProblem(null);
    setConfirmedId("");
    setConfirmation({ action, version: record.version });
  }

  async function loadOlder() {
    if (!nextAudit || loadingAudit) return;
    setLoadingAudit(true);
    setAuditError(null);
    try {
      const page = await loadBacktestLifecycle(
        record.run_id,
        undefined,
        nextAudit,
      );
      setOlder({
        audit: [...(older?.audit ?? []), ...page.audit],
        next: page.next_audit_before ?? null,
      });
    } catch (error) {
      setAuditError(describeError(error));
    } finally {
      setLoadingAudit(false);
    }
  }

  async function submit() {
    if (
      !confirmation ||
      pending ||
      (permanent && confirmedId !== record.run_id)
    )
      return;
    setPending(true);
    setProblem(null);
    try {
      const receipt = await changeBacktestLifecycle(
        record.run_id,
        confirmation.version,
        confirmation.action,
      );
      submitted.current = true;
      setConfirmation(null);
      onChanged(receipt);
    } catch (error) {
      setProblem({
        message: describeError(error),
        stale: error instanceof ApiError && error.code === "stale_state",
        references: referencesFrom(error),
      });
      requestAnimationFrame(() => errorRef.current?.focus());
    } finally {
      setPending(false);
    }
  }

  return (
    <Section title="回测管理">
      <Flex vertical gap={12} align="start">
        {record.state === "purged" ? (
          <div ref={settledStatusRef} tabIndex={-1}>
            <Typography.Text>
              此回测已彻底删除。
              {purge?.purged_at ? formatDateTime(purge.purged_at) : ""}
            </Typography.Text>
          </div>
        ) : null}
        {record.state === "active" || removed ? (
          <Button
            autoInsertSpace={false}
            disabled={refreshing}
            style={{ minHeight: 44 }}
            onClick={() => confirm(removed ? "restore" : "hide")}
          >
            {removed ? "恢复" : "移出列表"}
          </Button>
        ) : null}
        {(removed || failed) && record.purge_available ? (
          <Button
            ref={failed ? retryRef : undefined}
            type="primary"
            danger
            className="backtest-purge-action"
            autoInsertSpace={false}
            disabled={refreshing}
            style={{ minHeight: 44 }}
            onClick={() => confirm("purge")}
          >
            {failed ? "重试彻底删除" : "彻底删除"}
          </Button>
        ) : null}
        {(removed || failed) && record.purge_available === false ? (
          <Typography.Text type="secondary">
            当前环境无法彻底删除回测。
          </Typography.Text>
        ) : null}
        {failed && purge?.error ? (
          <div ref={settledStatusRef} tabIndex={-1}>
            <Alert type="warning" title={purge.error} showIcon />
          </div>
        ) : null}
        {purge ? (
          <Flex vertical gap={8}>
            {record.state !== "purged" ? (
              <Typography.Text role="status">
                第 {purge.attempt} 次尝试
                {purge.total > 0
                  ? ` · 工件已处理 ${purge.items.filter((item) => item.state === "done").length}/${purge.total}`
                  : " · 无持仓文件"}
              </Typography.Text>
            ) : null}
            <AppLink to={paths.tasks(purge.task_id)}>查看删除任务</AppLink>
            {record.state === "purging" ? (
              <Button
                ref={bindRefresh}
                autoInsertSpace={false}
                style={{ minHeight: 44 }}
                loading={refreshing}
                onClick={reload}
              >
                刷新状态
              </Button>
            ) : null}
          </Flex>
        ) : null}
        {removed && record.retain_until ? (
          <div role="status">
            <div>保留至 {formatDateTime(record.retain_until)}</div>
            {record.retention_elapsed ? <div>保留期已到，仍可恢复</div> : null}
          </div>
        ) : null}
        {history.length ? (
          <Disclosure label="操作记录">
            <ul>
              {history.map((entry) => (
                <li key={entry.request_id}>
                  {formatDateTime(entry.occurred_at)} ·{" "}
                  {ACTIONS[entry.action] ?? entry.action} ·{" "}
                  {entry.actor === "unauthenticated"
                    ? "未认证操作者"
                    : entry.actor === "system"
                      ? "系统"
                      : entry.actor}
                  {OUTCOMES[entry.outcome]
                    ? ` · ${OUTCOMES[entry.outcome]}`
                    : ""}
                  {entry.details?.relative_path ? (
                    <MonoId value={entry.details.relative_path} />
                  ) : null}
                  {entry.details?.detail ? (
                    <div>{entry.details.detail}</div>
                  ) : null}
                </li>
              ))}
            </ul>
            {nextAudit ? (
              <Button loading={loadingAudit} onClick={loadOlder}>
                查看更早记录
              </Button>
            ) : null}
            {auditError ? <Alert type="error" title={auditError} /> : null}
          </Disclosure>
        ) : null}
      </Flex>
      <Modal
        open={confirmation !== null}
        title={confirmationLabel}
        destroyOnHidden
        centered
        focusable={{ focusTriggerAfterClose: !submitted.current }}
        mask={{ closable: false }}
        keyboard={!pending}
        closable={!pending}
        onCancel={() => !pending && setConfirmation(null)}
        afterOpenChange={(open) => {
          if (!open) return;
          const cancel = cancelRef.current;
          const dialog = cancel?.closest('[role="dialog"]');
          const active = document.activeElement;
          // A response or keyboard navigation can move focus before opening finishes.
          if (dialog && (active === dialog || !dialog.contains(active))) {
            cancel?.focus();
          }
        }}
        styles={{
          body: {
            maxHeight: "min(50dvh, 360px)",
            overflowY: "auto",
            overflowWrap: "anywhere",
          },
        }}
        footer={
          <Flex wrap gap={8} justify="end">
            <Button
              ref={cancelRef}
              autoFocus
              autoInsertSpace={false}
              disabled={pending}
              style={{ minHeight: 44 }}
              onClick={() => setConfirmation(null)}
            >
              取消
            </Button>
            <Button
              type="primary"
              danger={permanent}
              className={permanent ? "backtest-purge-confirm" : undefined}
              autoInsertSpace={false}
              loading={pending}
              aria-busy={pending || undefined}
              disabled={
                problem?.stale ||
                Boolean(problem?.references.length) ||
                (permanent && confirmedId !== record.run_id)
              }
              style={{ minHeight: 44 }}
              onClick={submit}
            >
              {confirmationLabel}
            </Button>
          </Flex>
        }
      >
        <Flex vertical gap={12}>
          {record.name && record.name !== record.run_id ? (
            <Typography.Text strong>{record.name}</Typography.Text>
          ) : null}
          <MonoId value={record.run_id} />
          <Typography.Text>
            {permanent
              ? "此操作会永久删除该次回测的结果、净值、持仓和成交，下载入口也将失效。此操作不可恢复。旧备份按备份时的状态恢复，删除前的备份仍含原结果。"
              : confirmation?.action === "restore"
                ? "此回测会重新出现在活动列表，可再次打开原结果。"
                : "此回测将从活动列表和比较候选中移出，结果文件会保留。你可以在已移出列表中恢复它。从备份恢复时，回测按备份时的状态显示。"}
          </Typography.Text>
          {permanent ? (
            <Flex vertical gap={4}>
              <label htmlFor="backtest-purge-id">输入完整回测编号确认</label>
              <Input
                id="backtest-purge-id"
                value={confirmedId}
                disabled={pending}
                autoComplete="off"
                onChange={(event) => setConfirmedId(event.target.value)}
              />
            </Flex>
          ) : null}
          {problem ? (
            <div ref={errorRef} tabIndex={-1}>
              <Alert
                type="error"
                showIcon
                title={problem.message}
                description={
                  problem.references.length ? (
                    <ul>
                      {problem.references.map((reference) => (
                        <li key={reference.id}>
                          <AppLink to={referenceTarget(reference)}>
                            {reference.name}
                          </AppLink>
                        </li>
                      ))}
                    </ul>
                  ) : problem.stale ? (
                    <Button
                      onClick={() => {
                        setConfirmation(null);
                        reload();
                      }}
                    >
                      刷新状态
                    </Button>
                  ) : undefined
                }
              />
            </div>
          ) : null}
        </Flex>
      </Modal>
    </Section>
  );
}
