import { paths } from "../app/routes";
import { AppLink } from "../components/ui";

export const trainUrl = paths.alphaLabTraining;
export const candidatesUrl = paths.alphaCandidates;
export const portfolioUrl = paths.alphaPortfolio;
export const backToFactorResearch = {
  to: paths.alphaWorkspace(),
  label: "返回因子筛选",
};

export function LabNavigation({
  current,
  taskId,
  model,
}: {
  current: "training" | "continuation" | "candidates" | "portfolio";
  taskId?: string;
  model?: string;
}) {
  const target = (view: "candidates" | "portfolios", fallback: string) => {
    if (typeof window === "undefined") return fallback;
    const page = window.location.pathname + window.location.search;
    if (
      page.startsWith(fallback + "?") &&
      (new URLSearchParams(window.location.search).has("run") ||
        new URLSearchParams(window.location.search).has("validation"))
    )
      return page;
    const previous = window.history.state?.labTabs?.[view];
    return previous?.startsWith(fallback + "?") ? previous : fallback;
  };
  return (
    <nav className="alpha-lab-nav" aria-label="因子工作台流程">
      <AppLink
        to={trainUrl(taskId)}
        aria-current={
          current === "training"
            ? "page"
            : current === "continuation"
              ? "location"
              : undefined
        }
        focusHeading
      >
        训练与模型
      </AppLink>
      {model ? (
        <AppLink
          to={target("candidates", candidatesUrl(model))}
          aria-current={current === "candidates" ? "page" : undefined}
        >
          候选公式
        </AppLink>
      ) : (
        <span>候选公式</span>
      )}
      {model ? (
        <AppLink
          to={target("portfolios", portfolioUrl(model))}
          aria-current={current === "portfolio" ? "page" : undefined}
        >
          组合回测
        </AppLink>
      ) : (
        <span>组合回测</span>
      )}
    </nav>
  );
}
