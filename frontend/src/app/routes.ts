import { useEffect, useSyncExternalStore } from "react";

export type Section =
  | "dashboard"
  | "research"
  | "formulas"
  | "formula-help"
  | "formula-from-text"
  | "formula-generate"
  | "factor-research"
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
  "factor-research": "factor-research",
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
  const origin = window.history.state;
  const inTasks = window.location.pathname === "/tasks";
  const depth = inTasks && origin?.returnFocus ? 0 : origin?.taskDepth;
  const keep =
    typeof depth === "number" &&
    /^\/(factor-research|backtests|evaluations|factors|experiments|research|formulas|forward-registrations)(\/|\?|$)/.test(
      path,
    );
  // Keep scoped subpages only across tabs of this model, never across independent task entries.
  const source = parseRoute(snapshot());
  const destination = parseRoute(path);
  const owner = source.params[1];
  const sameModel =
    owner &&
    owner !== "new" &&
    source.section === "factor-research" &&
    destination.section === "factor-research" &&
    owner === destination.params[1] &&
    [source.params[0], destination.params[0]].every((key) =>
      ["training", "candidates", "portfolios"].includes(key),
    );
  const tabs = sameModel ? { ...origin?.labTabs } : undefined;
  if (tabs && source.params[0] !== destination.params[0]) {
    if (source.params[0] === "portfolios" && source.search.has("run"))
      tabs.portfolios = snapshot();
    if (
      source.params[0] === "candidates" &&
      (source.search.has("validation") || source.search.has("run"))
    )
      tabs.candidates = snapshot();
  }
  const state = {
    ...(replace ? origin : {}),
    ...(tabs && Object.keys(tabs).length ? { labTabs: tabs } : {}),
    ...(focusHeading ? { focusHeading: true } : {}),
    ...(keep
      ? {
          taskDepth: depth + (replace ? 0 : 1),
          taskOrigin: inTasks ? snapshot() : origin.taskOrigin,
        }
      : {}),
  };
  window.history[replace ? "replaceState" : "pushState"](
    Object.keys(state).length ? state : null,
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
const factorResearchHome = "/factor-research";

export const paths = {
  dashboard: () => "/",
  newResearch: (fromTask?: string) =>
    `/research/new${fromTask ? `?from=${encode(fromTask)}` : ""}`,
  formulas: (id?: string, revision?: number) =>
    `/formulas${id ? `/${encode(id)}` : ""}${revision ? `?revision=${revision}` : ""}`,
  formulaHelp: () => "/formulas/help",
  alphaWorkspace: () => factorResearchHome,
  alphaLabTraining: (id?: string) =>
    id ? `${factorResearchHome}/training/${encode(id)}` : factorResearchHome,
  alphaCandidates: (
    modelId: string,
    formulaId?: string,
    source?: { validation: string } | { run: string },
  ) => {
    const query = new URLSearchParams();
    if (formulaId) query.set("candidate", formulaId);
    if (source && "validation" in source)
      query.set("validation", source.validation);
    if (source && "run" in source) query.set("run", source.run);
    return `/factor-research/candidates/${encode(modelId)}${query.size ? "?" + query : ""}`;
  },
  alphaPortfolio: (model: string, run?: string) =>
    `/factor-research/portfolios/${encode(model)}${run ? "?run=" + encode(run) : ""}`,
  reuseTraining: (id: string) =>
    `/factor-research/training/new?from=${encode(id)}`,
  alphaSession: (id?: string) =>
    `/factor-research/sessions${id ? "/" + encode(id) : ""}`,
  formulaFromText: () => "/factor-build/from-text",
  formulaGenerate: (task?: string, preview?: string) => {
    const query = new URLSearchParams();
    if (task) query.set("task", task);
    if (preview) query.set("preview", preview);
    return `/factor-research/samples${query.size ? `?${query}` : ""}`;
  },
  alphaSearch: (
    mode: "template" | "mutation" | "transformer",
    task?: string,
    model?: string,
    seeds?: readonly string[],
  ) => {
    return task ? alphaRun(task) : alphaNew({ mode, model, seeds });
  },
  alphaRun,
  alphaNew,
  alphaModels: (task?: string) =>
    `/factor-research/models${task ? "/" + encode(task) : ""}`,
  alphaTrain: (parent?: string) =>
    `/factor-research/models/new${parent ? "?parent=" + encode(parent) : ""}`,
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

function alphaRun(task: string) {
  return "/factor-research/runs/" + encode(task);
}

function alphaNew({
  mode,
  model,
  seeds,
  from,
}: {
  mode?: "template" | "mutation" | "transformer";
  model?: string;
  seeds?: readonly string[];
  from?: string;
} = {}) {
  const query = new URLSearchParams();
  if (mode && mode !== "mutation") query.set("mode", mode);
  if (model) query.set("model", model);
  seeds?.forEach((seed) => query.append("seed", seed));
  if (from) query.set("from", from);
  return "/factor-research/new" + (query.size ? "?" + query : "");
}
