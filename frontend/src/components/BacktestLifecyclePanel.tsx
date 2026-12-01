import { useRef, useState, type ComponentRef } from "react";
import { Alert, Button, Flex, Modal, Typography } from "antd";
import {
  changeBacktestLifecycle,
  type BacktestLifecycle,
  type BacktestLifecycleReceipt,
} from "../api/backtestLifecycle";
import { ApiError, describeError } from "../api/http";
import { paths } from "../app/routes";
import { formatDateTime } from "../utils/format";
import { AppLink, MonoId, Section } from "./ui";

interface Reference {
  id: string;
  name: string;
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
    action: "hide" | "restore";
    version: number;
  } | null>(null);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<{
    message: string;
    stale: boolean;
    references: Reference[];
  } | null>(null);
  const cancelRef = useRef<ComponentRef<typeof Button>>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  const removed = record.state === "soft_deleted";
  const action = removed ? "restore" : "hide";
  const label = action === "hide" ? "移出列表" : "恢复";
  const confirmationLabel =
    confirmation?.action === "restore" ? "恢复" : "移出列表";
  const history = record.audit.filter((entry) => entry.outcome === "applied");

  async function submit() {
    if (!confirmation || pending) return;
    setPending(true);
    setProblem(null);
    try {
      const receipt = await changeBacktestLifecycle(
        record.run_id,
        confirmation.version,
        confirmation.action,
      );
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
          <Typography.Text>此回测已清理。</Typography.Text>
        ) : (
          <Button
            autoInsertSpace={false}
            disabled={refreshing}
            style={{ minHeight: 44 }}
            onClick={() => {
              setProblem(null);
              setConfirmation({ action, version: record.version });
            }}
          >
            {label}
          </Button>
        )}
        {removed && record.retain_until ? (
          <div role="status">
            <div>保留至 {formatDateTime(record.retain_until)}</div>
            {record.retention_elapsed ? <div>保留期已到，仍可恢复</div> : null}
          </div>
        ) : null}
        {history.length ? (
          <details>
            <summary>操作记录</summary>
            <ul>
              {history.map((entry) => (
                <li key={entry.request_id}>
                  {formatDateTime(entry.occurred_at)} ·{" "}
                  {entry.action === "hide" ? "移出列表" : "恢复"} ·{" "}
                  {entry.actor === "unauthenticated"
                    ? "未认证操作者"
                    : entry.actor}
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </Flex>
      <Modal
        open={confirmation !== null}
        title={confirmationLabel}
        destroyOnHidden
        centered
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
              autoInsertSpace={false}
              loading={pending}
              aria-busy={pending || undefined}
              disabled={problem?.stale || Boolean(problem?.references.length)}
              style={{ minHeight: 44 }}
              onClick={submit}
            >
              {confirmationLabel}
            </Button>
          </Flex>
        }
      >
        <Flex vertical gap={12}>
          <Typography.Text strong>
            {record.name ?? record.run_id}
          </Typography.Text>
          <MonoId value={record.run_id} />
          <Typography.Text>
            {confirmation?.action === "restore"
              ? "此回测会重新出现在活动列表，可再次打开原结果。"
              : "此回测将从活动列表和比较候选中移出，结果文件会保留。你可以在已移出列表中恢复它。从备份恢复时，回测按备份时的状态显示。"}
          </Typography.Text>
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
                          <AppLink to={paths.experiment(reference.id)}>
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
