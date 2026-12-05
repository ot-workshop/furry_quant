import { useEffect, useSyncExternalStore } from "react";

export type Section =
  | "dashboard"
  | "research"
  | "formulas"
  | "formula-help"
  | "formula-from-text"
  | "formula-generate"
  | "forward-registrations"
  | "tasks"
  | "backtests"
  | "factors"
  | "evaluations"
  | "experiments"
  | "compare"
  | "data";

export interface Route {
  section: Section;
  /** Path segments after the section, decoded. */
  params: string[];
  search: URLSearchParams;
}

const SECTIONS: Record<string, Section> = {
  "": "dashboard",
  research: "research",
  formulas: "formulas",
  "forward-registrations": "forward-registrations",
  tasks: "tasks",
  backtests: "backtests",
  factors: "factors",
  evaluations: "evaluations",
  experiments: "experiments",
  compare: "compare",
  data: "data",
};
const FACTOR_PATHS: Partial<Record<string, Section>> = {
  "/factor-build/from-text": "formula-from-text",
  "/factor-build/generate": "formula-generate",
};

const EVENT = "quant-route";

function subscribe(callback: () => void) {
  window.addEventListener("popstate", callback);
  window.addEventListener(EVENT, callback);
  return () => {
    window.removeEventListener("popstate", callback);
    window.removeEventListener(EVENT, callback);
  };
}

function snapshot() {
  return window.location.pathname + window.location.search;
}

export function parseRoute(path: string): Route {
  const url = new URL(path, "http://workspace.local");
  const [head = "", ...rest] = url.pathname.split("/").filter(Boolean);
  if (head === "formulas" && rest.length === 1 && rest[0] === "help") {
    return { section: "formula-help", params: [], search: url.searchParams };
  }
  const params: string[] = [];
  for (const part of rest) {
    try {
      params.push(decodeURIComponent(part));
    } catch {
      break; // A malformed deep link falls back to the section root.
    }
  }
  return {
    section: FACTOR_PATHS[url.pathname] ?? SECTIONS[head] ?? "dashboard",
    params,
    search: url.searchParams,
  };
}

/** Consume the heading focus request after the lazy page has rendered. */
export function focusNavigationHeading(heading: HTMLElement | null) {
  if (!heading || !window.history.state?.focusHeading) return;
  const state = { ...window.history.state };
  delete state.focusHeading;
  window.history.replaceState(state, "");
  heading.focus({ preventScroll: true });
}

export function useRoute(): Route {
  return parseRoute(useSyncExternalStore(subscribe, snapshot));
}

export function navigate(
  path: string,
  {
    replace = false,
    returnFocusId,
    focusHeading = false,
  }: { replace?: boolean; returnFocusId?: string; focusHeading?: boolean } = {},
) {
  if (path === snapshot()) return;
  if (returnFocusId && !replace) {
    window.history.replaceState(
      {
        ...window.history.state,
        returnFocus: { id: returnFocusId, scrollY: window.scrollY },
      },
      "",
    );
  }
  window.history[replace ? "replaceState" : "pushState"](
    focusHeading ? { focusHeading: true } : null,
    "",
    path,
  );
  window.dispatchEvent(new Event(EVENT));
  if (!replace) window.scrollTo?.({ top: 0 });
}

/** Restore the return link once its on-demand data is rendered, then consume the marker. */
export function useReturnFocus(
  ready: boolean,
  path: string,
  fallback?: (id: string) => HTMLElement | null,
) {
  useEffect(() => {
    const target = window.history.state?.returnFocus;
    if (!ready || !target) return;
    const frame = requestAnimationFrame(() => {
      const entry = window.history.state;
      if (entry?.returnFocus !== target) return;
      const link = document.getElementById(target.id) ?? fallback?.(target.id);
      if (!link) return;
      const remaining = { ...entry };
      delete remaining.returnFocus;
      window.history.replaceState(remaining, "");
      window.scrollTo({ top: target.scrollY });
      link.focus({ preventScroll: true });
      link.scrollIntoView({ block: "nearest" });
    });
    return () => cancelAnimationFrame(frame);
  }, [ready, path, fallback]);
}

/** Update query parameters of the current URL without adding history entries. */
export function setSearch(changes: Record<string, string | null | undefined>) {
  const url = new URL(window.location.href);
  for (const [key, value] of Object.entries(changes)) {
    if (value === null || value === undefined || value === "")
      url.searchParams.delete(key);
    else url.searchParams.set(key, value);
  }
  navigate(url.pathname + url.search, { replace: true });
}

const encode = encodeURIComponent;

export const paths = {
  dashboard: () => "/",
  newResearch: (fromTask?: string) =>
    `/research/new${fromTask ? `?from=${encode(fromTask)}` : ""}`,
  formulas: (id?: string, revision?: number) =>
    `/formulas${id ? `/${encode(id)}` : ""}${revision ? `?revision=${revision}` : ""}`,
  formulaHelp: () => "/formulas/help",
  alphaSession: (id?: string) =>
    `/factor-build/generate?session=${id ? encode(id) : "new"}`,
  formulaFromText: () => "/factor-build/from-text",
  peScreen: (task: string, edit = false) =>
    `/factor-build/from-text?${edit ? "screenEdit" : "screen"}=${encode(task)}`,
  formulaGenerate: (task?: string, preview?: string) => {
    const query = new URLSearchParams();
    if (task) query.set("task", task);
    if (preview) query.set("preview", preview);
    return `/factor-build/generate${query.size ? `?${query}` : ""}`;
  },
  alphaSearch: (
    mode: "template" | "mutation" | "transformer",
    task?: string,
  ) => {
    const query = new URLSearchParams({ mode });
    if (task) query.set("task", task);
    return `/factor-build/generate?${query}`;
  },
  forwardRegistrations: () => "/forward-registrations",
  newForwardRegistration: () => "/forward-registrations/new",
  forwardRegistration: (id: string) => `/forward-registrations/${encode(id)}`,
  tasks: (focus?: string) => `/tasks${focus ? `?focus=${encode(focus)}` : ""}`,
  backtests: (state?: "soft_deleted") =>
    state ? "/backtests?state=soft_deleted" : "/backtests",
  backtest: (id: string, tab?: string) =>
    `/backtests/${encode(id)}${tab ? `/${encode(tab)}` : ""}`,
  factors: (
    params: {
      run?: string;
      date?: string;
      instrument?: string;
      tab?: string;
    } = {},
  ) => {
    const search = new URLSearchParams(
      Object.entries(params).filter((entry): entry is [string, string] =>
        Boolean(entry[1]),
      ),
    ).toString();
    return `/factors${search ? `?${search}` : ""}`;
  },
  evaluations: () => "/evaluations",
  evaluation: (id: string) => `/evaluations/${encode(id)}`,
  experiments: () => "/experiments",
  newExperiment: (selection?: string) =>
    `/experiments/new${selection ? `?selection=${encode(selection)}` : ""}`,
  newReturnComparison: (fromTask?: string) =>
    `/experiments/new?mode=comparison${fromTask ? `&from=${encode(fromTask)}` : ""}`,
  experiment: (id: string) => `/experiments/${encode(id)}`,
  compare: () => "/compare",
  data: (tab?: string) => `/data${tab ? `?tab=${encode(tab)}` : ""}`,
};
