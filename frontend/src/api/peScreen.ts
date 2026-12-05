import { API_BASE, request } from "./http";
import type { ResearchTask } from "./research";

export type ScreenPriceBasis = "adjusted_close" | "close";

export interface ScreenConditions {
  version: "pe-volume-price-v1";
  pe_limit: number;
  price_basis: ScreenPriceBasis;
  sessions: number;
}

export interface ScreenRequest {
  conditions: ScreenConditions;
  snapshot_id: string;
  manifest_sha256: string;
  signal_day: string;
  codes: string[];
}

interface ScreenOptions {
  snapshots: {
    id: string;
    name: string;
    manifest_sha256: string;
    source_label: string;
    is_synthetic: boolean;
    trading_dates: string[];
    codes: { code: string; name: string }[];
    unavailable: Record<ScreenPriceBasis, string | null>;
  }[];
  max_codes: number;
  max_sessions: number;
}

export interface ScreenQuote {
  close: number | null;
  adj_factor: number | null;
  adjustment_available_at: string | null;
  price: number | null;
  volume: number | null;
  is_suspended: boolean | null;
}

export interface ScreenReport {
  conditions: ScreenConditions;
  data_version: string;
  manifest_sha256: string;
  source_label: string;
  is_synthetic: boolean;
  signal_day: string;
  comparison_day: string;
  cutoff: string;
  adjustment_source: "observed_timestamp" | "synthetic_session" | null;
  matches: string[];
  comparable: number;
  rows: {
    instrument: string;
    code: string;
    name: string;
    matched: boolean;
    reasons: string[];
    pe_ttm: number | null;
    pe_asof: string | null;
    pe_available_at: string | null;
    current: ScreenQuote | null;
    previous: ScreenQuote | null;
  }[];
}

const SCREEN_PATH = "/formulas/pe-screen";

function post(path: string, body: unknown, key: string) {
  return request<ResearchTask>(path, {
    method: "POST",
    body,
    headers: { "Idempotency-Key": key },
  });
}

export const peScreenApi = {
  options: (signal: AbortSignal) =>
    request<ScreenOptions>(SCREEN_PATH + "/options", { signal }),
  submit: (body: ScreenRequest, key: string) => post(SCREEN_PATH, body, key),
  retry: (id: string, key: string) =>
    post(SCREEN_PATH + "/" + encodeURIComponent(id) + "/retry", {}, key),
  downloadUrl: (id: string) =>
    API_BASE + SCREEN_PATH + "/" + encodeURIComponent(id) + "/download",
};
