import type {
  AlphaSearchRequest,
  AlphaSearchResult,
  AlphaSelection,
} from "./alphaSearch";
import type { ResearchTask } from "./research";
import { query, request } from "./http";

export interface SessionBudget {
  max_rounds: number;
  max_proposals: number;
  max_model_calls: number;
  max_search_seconds: number;
}

export interface CitationKey {
  document_id: string;
  location: string;
  version: string;
  content_sha256: string;
}

export interface Citation extends CitationKey {
  title: string;
  source: string;
  text: string;
  score: number;
}

export interface AlphaSessionInput {
  intent: string;
  autonomous: boolean;
  budget: SessionBudget;
}

interface RoundFeedback {
  text: string;
  candidate_id: string | null;
}

export interface AlphaRoundInput {
  parent_round_id: string | null;
  holdout_policy?: "seal";
  feedback: RoundFeedback;
  search: AlphaSearchRequest;
  retrieval: { query: string; items: CitationKey[] };
}

export interface AlphaRound {
  round_id: string;
  parent_round_id: string | null;
  ordinal: number;
  task_id: string;
  task: ResearchTask & { result?: { alpha_search?: AlphaSearchResult } };
  holdout_task?:
    | (ResearchTask & { result?: { alpha_search?: AlphaSearchResult } })
    | null;
  status: string;
  settled_at: string | null;
  plan: {
    feedback: RoundFeedback;
    retrieval: {
      query: string;
      items: Citation[];
      method?: "selected" | "automatic";
    } | null;
    hypothesis?: { text: string; parent_selection_sha256: string | null };
    changes: Record<string, { before: unknown; after: unknown }>;
    historical_replay: boolean;
    automatic: boolean;
    selection_only: boolean;
  };
}

export interface AlphaSession extends AlphaSessionInput {
  session_id: string;
  remaining: SessionBudget;
  current_round_id: string | null;
  cancelled_at: string | null;
}

type Seeds =
  | { kind: "clarification"; question: string }
  | {
      kind: "suggestions";
      hypothesis: string;
      seeds: { name: string; expression: string; formula_id: string }[];
    };

type Forward = Pick<AlphaSelection, "horizon_id" | "fold"> & {
  round_id: string;
  saved_formula_id: string;
  revision: number;
  dataset_id: string;
  name: string;
  signal_date: string;
};

const base = "/formulas/alpha-sessions";
const sessionPath = (id: string) => `${base}/${encodeURIComponent(id)}`;
function write<T>(path: string, body: unknown, key?: string) {
  return request<T>(path, {
    method: "POST",
    body,
    headers: key ? { "Idempotency-Key": key } : undefined,
  });
}

export const alphaSessionApi = {
  list: (signal: AbortSignal) =>
    request<{ items: AlphaSession[] }>(base, { signal }),
  create: (body: AlphaSessionInput, key: string) =>
    write<AlphaSession>(base, body, key),
  detail: (id: string, signal: AbortSignal) =>
    request<AlphaSession & { rounds: AlphaRound[] }>(sessionPath(id), {
      signal,
    }),
  references: (text: string, signal: AbortSignal) =>
    request<{ query: string; items: Citation[] }>(
      base + "/references" + query({ q: text }),
      { signal },
    ),
  seeds: (body: { intent: string; fields: string[]; autonomous: boolean }) =>
    write<Seeds>(base + "/seeds", body),
  run: (id: string, body: AlphaRoundInput, key: string) =>
    write<AlphaRound>(sessionPath(id) + "/rounds", body, key),
  holdout: (id: string, round: string, key: string) =>
    write<AlphaRound>(
      `${sessionPath(id)}/rounds/${encodeURIComponent(round)}/holdout`,
      {},
      key,
    ),
  stop: (id: string) => write<AlphaSession>(sessionPath(id) + "/cancel", {}),
  forward: (id: string, body: Forward, key: string) =>
    write<{ registration_id: string; confirmed_at: string }>(
      sessionPath(id) + "/forward",
      body,
      key,
    ),
  download: (id: string) => "/api/v1" + sessionPath(id) + "/download",
};
