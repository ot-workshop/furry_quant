import { focusNavigationHeading, paths, type Route } from "../app/routes";
import { EmptyState, PageHeader, AppLink } from "../components/ui";

import AlphaLabValidation from "./AlphaLabValidation";
import AlphaLabCandidates from "./AlphaLabCandidates";
import { TrainingHome } from "./AlphaLabTraining";
import { TrainingDetail } from "./AlphaLabTrainingDetail";
import { NewTraining } from "./AlphaLabNewTraining";
import "./alphaLab.css";
import FormulaSearchPage from "./FormulaSearchPage";

export default function FactorResearchPage({ route }: { route: Route }) {
  const { search, params } = route;
  const [view, id] = params;

  if ((!view || view === "training") && params.length <= 2)
    return (
      <div className="alpha-lab">
        {id === "new" ? (
          <NewTraining
            key={search.toString()}
            from={search.get("from")}
            parent={search.get("parent")}
            seedModel={search.get("seedModel")}
            seedId={search.get("seed")}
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
