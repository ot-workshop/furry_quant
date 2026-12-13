import { useEffect } from "react";
import {
  focusNavigationHeading,
  navigate,
  paths,
  type Route,
} from "../app/routes";
import { EmptyState, Loading, PageHeader, AppLink } from "../components/ui";
import AlphaModelsPage, { AlphaTrainingPage } from "./AlphaModelsPage";
import AlphaSearchPage, { alphaMode, AlphaTaskPage } from "./AlphaSearchPage";
import AlphaSessionPage from "./AlphaSessionPage";
import AlphaWorkspace from "./AlphaWorkspace";
import AlphaLabValidation from "./AlphaLabValidation";
import AlphaLabCandidates from "./AlphaLabCandidates";
import AlphaLabPortfolio from "./AlphaLabPortfolio";
import { TrainingHome } from "./AlphaLabTraining";
import { TrainingDetail } from "./AlphaLabTrainingDetail";
import { NewTraining } from "./AlphaLabNewTraining";
import "./alphaLab.css";
import FormulaSearchPage from "./FormulaSearchPage";

function Redirect({ to }: { to: string }) {
  useEffect(() => {
    navigate(to, { replace: true, focusHeading: true });
  }, [to]);
  return <Loading rows={3} />;
}

function LegacyFactorRoute({ search }: { search: URLSearchParams }) {
  const session = search.get("session");
  const task = search.get("task");
  const mode = search.get("mode");
  if (session)
    return (
      <Redirect
        to={paths.alphaSession(session === "new" ? undefined : session)}
      />
    );
  if (mode === "training")
    return (
      <Redirect to={task ? paths.alphaModels(task) : paths.alphaTrain()} />
    );
  const searchMode = alphaMode(mode);
  if (searchMode) {
    if (task) {
      const view = new URLSearchParams();
      for (const key of ["horizon", "fold", "view"]) {
        const value = search.get(key);
        if (value) view.set(key, value);
      }
      return (
        <Redirect to={paths.alphaRun(task) + (view.size ? "?" + view : "")} />
      );
    }
    return (
      <Redirect
        to={paths.alphaNew({
          mode: searchMode,
          model: search.get("model") ?? undefined,
          seeds: search.getAll("seed"),
        })}
      />
    );
  }
  if (task)
    return (
      <Redirect
        to={paths.formulaGenerate(task, search.get("preview") ?? undefined)}
      />
    );
  return <Redirect to={paths.alphaWorkspace()} />;
}

export default function FactorResearchPage({ route }: { route: Route }) {
  const { search, params } = route;
  const [view, id] = params;
  if (route.section === "formula-generate")
    return <LegacyFactorRoute search={search} />;
  if (view === "legacy" || (!view && search.has("status")))
    return <AlphaWorkspace search={search} />;
  if ((!view || view === "training") && params.length <= 2)
    return (
      <div className="alpha-lab">
        {id === "new" ? (
          <NewTraining
            key={search.toString()}
            from={search.get("from")}
            parent={search.get("parent")}
          />
        ) : id ? (
          <TrainingDetail key={id} id={id} />
        ) : (
          <TrainingHome />
        )}
      </div>
    );
  if (
    view === "candidates" &&
    id &&
    params.length === 2 &&
    (search.has("validation") || search.has("run"))
  )
    return (
      <div className="alpha-lab">
        <AlphaLabValidation
          key={JSON.stringify([
            id,
            search.get("validation"),
            search.get("run"),
          ])}
          id={id}
          validation={search.get("validation")}
          run={search.get("run")}
          formula={search.get("candidate")}
        />
      </div>
    );
  if (view === "candidates" && id && params.length === 2)
    return (
      <div className="alpha-lab">
        <AlphaLabCandidates
          key={id}
          id={id}
          candidateId={search.get("candidate")}
        />
      </div>
    );
  if (view === "portfolios" && id && params.length === 2)
    return (
      <div className="alpha-lab">
        <AlphaLabPortfolio
          key={JSON.stringify([id, search.toString()])}
          id={id}
          search={search}
        />
      </div>
    );
  if (view === "new" && !id) {
    return (
      <AlphaSearchPage
        key={search.toString()}
        mode={alphaMode(search.get("mode")) ?? "mutation"}
        modelId={search.get("model")}
        seedRefs={search.getAll("seed")}
        prefilledSeeds={search.getAll("formula")}
        snapshotId={search.get("snapshot") ?? undefined}
        from={search.get("from")}
      />
    );
  }
  if (view === "runs" && id && params.length === 2)
    return <AlphaTaskPage key={id} id={id} search={search} />;
  if (view === "models" && params.length <= 2) {
    if (id === "new")
      return (
        <AlphaTrainingPage
          key={search.get("parent") ?? "new"}
          parentId={search.get("parent")}
        />
      );
    return <AlphaModelsPage key={id ?? "models"} taskId={id ?? null} />;
  }
  if (view === "sessions" && params.length <= 2)
    return <AlphaSessionPage key={id ?? "sessions"} id={id} />;
  if (view === "samples" && !id)
    return (
      <FormulaSearchPage
        taskId={search.get("task")}
        previewId={search.get("preview")}
      />
    );
  return (
    <>
      <PageHeader title="因子筛选" headingRef={focusNavigationHeading} />
      <EmptyState
        title="没有找到这个因子筛选页面"
        action={<AppLink to={paths.alphaWorkspace()}>返回筛选任务</AppLink>}
      />
    </>
  );
}
