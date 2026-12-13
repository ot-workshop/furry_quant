import { request } from "./http";
import {
  submittedFactors,
  type ResearchRequest,
  type ResearchTask,
  type TaskStatus,
  type SourceMode,
} from "./research";

export interface StrategyRef {
  id: string;
  revision: number;
}
export interface StrategyVersion extends StrategyRef {
  name: string;
  created_at: string;
}
export interface StrategySummary extends StrategyVersion {
  factor_count: number;
  dynamic: boolean;
  frequency: string;
  topk: number;
  start: string;
  end: string;
  pool: SourceMode;
}
export interface StrategyRun {
  task_id: string;
  start: string;
  end: string;
  created_at: string;
  comparison: boolean;
  status: TaskStatus;
  experiment_run_id: string | null;
  backtest_run_id: string | null;
  metrics: import("../types").BacktestMetrics | null;
}
export interface StrategyDetail extends StrategyVersion {
  request: ResearchRequest;
  origin: StrategyRef | null;
  history: StrategyVersion[];
  runs: StrategyRun[];
}
export type RunChoice = {
  mode: "single" | "comparison";
  start: string;
  end: string;
};

const root = "/research/strategies";
const ref = ({ id, revision }: StrategyRef) => ({ id, revision });
const endpoint = ({ id, revision }: StrategyRef) =>
  `${root}/${encodeURIComponent(id)}/revisions/${revision}`;
function post<T>(url: string, body: unknown, key: string) {
  return request<T>(url, {
    method: "POST",
    body,
    headers: { "Idempotency-Key": key },
  });
}
export const strategyApi = {
  list: (signal: AbortSignal) =>
    request<{ items: StrategySummary[] }>(root, { signal }),
  read: async (version: StrategyRef, signal: AbortSignal) => {
    const result = await request<StrategyDetail>(endpoint(version), { signal });
    if (result.id !== version.id || result.revision !== version.revision)
      throw new Error("策略版本与请求不一致。");
    return result;
  },
  save: (body: ResearchRequest, key: string, base?: StrategyRef) =>
    post<StrategyVersion>(
      root,
      {
        request: { ...body, factors: submittedFactors(body.factors) },
        ...(base ? { base: ref(base) } : {}),
      },
      key,
    ),
  copy: (base: StrategyRef, name: string, key: string) =>
    post<StrategyVersion>(root, { copy: ref(base), name }, key),
  run: (version: StrategyRef, choice: RunChoice, key: string) =>
    post<ResearchTask>(endpoint(version) + "/runs", choice, key),
};
