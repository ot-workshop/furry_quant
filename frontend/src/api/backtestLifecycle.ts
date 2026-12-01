import { request } from "./http";

export interface BacktestLifecycleReceipt {
  run_id: string;
  state: "active" | "soft_deleted" | "purged";
  version: number;
  hidden_at: string | null;
  retain_until: string | null;
  idempotent: boolean;
}

export interface BacktestLifecycle
  extends Omit<BacktestLifecycleReceipt, "idempotent"> {
  name: string | null;
  retention_elapsed: boolean;
  audit: {
    request_id: string;
    actor: string;
    action: "hide" | "restore";
    outcome: string;
    occurred_at: string;
  }[];
}

export function loadBacktestLifecycle(runId: string, signal?: AbortSignal) {
  return request<BacktestLifecycle>(
    `/backtests/${encodeURIComponent(runId)}/lifecycle?audit_actions_only=true`,
    { signal },
  );
}

export function changeBacktestLifecycle(
  runId: string,
  version: number,
  action: "hide" | "restore",
) {
  return request<BacktestLifecycleReceipt>(
    `/backtests/${encodeURIComponent(runId)}/${action}`,
    {
      method: "POST",
      body: { run_id: runId, version },
    },
  );
}
