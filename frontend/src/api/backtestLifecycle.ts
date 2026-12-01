import { request } from "./http";

export const BACKTEST_STATES = {
  active: "活动",
  soft_deleted: "已移出",
  purging: "删除中",
  purged: "已彻底删除",
  purge_failed: "删除失败可重试",
};

export type BacktestState = keyof typeof BACKTEST_STATES;
export type BacktestAction = "hide" | "restore" | "purge";

interface PurgeProgress {
  purge_id: string;
  task_id: string;
  attempt: number;
  error: string | null;
  purged_at: string | null;
  total: number;
  items: { state: "pending" | "removing" | "done" }[];
}

export interface BacktestLifecycleReceipt {
  run_id: string;
  state: BacktestState;
  version: number;
  hidden_at: string | null;
  retain_until: string | null;
  idempotent: boolean;
  purge?: PurgeProgress | null;
}

export interface BacktestLifecycle
  extends Omit<BacktestLifecycleReceipt, "idempotent"> {
  name: string | null;
  retention_elapsed: boolean;
  purge_available?: boolean;
  audit: {
    request_id: string;
    version: number | null;
    actor: string;
    action: string;
    outcome: string;
    occurred_at: string;
    details?: { relative_path?: string; detail?: string; attempt?: number };
  }[];
  next_audit_before?: number | null;
}

export function loadBacktestLifecycle(
  runId: string,
  signal?: AbortSignal,
  auditBefore?: number,
) {
  const query = auditBefore ? `?audit_before=${auditBefore}` : "";
  return request<BacktestLifecycle>(
    `/backtests/${encodeURIComponent(runId)}/lifecycle${query}`,
    { signal },
  );
}

export function changeBacktestLifecycle(
  runId: string,
  version: number,
  action: BacktestAction,
) {
  return request<BacktestLifecycleReceipt>(
    `/backtests/${encodeURIComponent(runId)}/${action}`,
    {
      method: "POST",
      body: { run_id: runId, version },
    },
  );
}
