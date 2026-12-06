import { lazy, Suspense, useState } from "react";
import { AppShell } from "./app/AppShell";
import { useRoute, type Route } from "./app/routes";
import { Loading } from "./components/ui";

const DashboardPage = lazy(() => import("./pages/DashboardPage"));
const ResearchNewPage = lazy(() => import("./pages/ResearchNewPage"));
const FormulaLibraryPage = lazy(() => import("./pages/FormulaLibraryPage"));
const FormulaHelpPage = lazy(() => import("./pages/FormulaHelpPage"));
const PeScreenPage = lazy(() => import("./pages/PeScreenPage"));
const FormulaSearchPage = lazy(() => import("./pages/FormulaSearchPage"));
const ForwardRegistrationNewPage = lazy(
  () => import("./pages/ForwardRegistrationNewPage"),
);
const ForwardRegistrationsPage = lazy(
  () => import("./pages/ForwardRegistrationsPage"),
);
const TasksPage = lazy(() => import("./pages/TasksPage"));
const BacktestListPage = lazy(() => import("./pages/BacktestListPage"));
const BacktestDetailPage = lazy(() => import("./pages/BacktestDetailPage"));
const FactorsPage = lazy(() => import("./pages/FactorsPage"));
const EvaluationListPage = lazy(() => import("./pages/EvaluationListPage"));
const EvaluationDetailPage = lazy(() => import("./pages/EvaluationDetailPage"));
const ExperimentListPage = lazy(() => import("./pages/ExperimentListPage"));
const ExperimentDetailPage = lazy(() => import("./pages/ExperimentDetailPage"));
const ExperimentNewPage = lazy(() => import("./pages/ExperimentNewPage"));
const BacktestComparisonPage = lazy(
  () => import("./pages/BacktestComparisonPage"),
);
const DataPage = lazy(() => import("./pages/DataPage"));

function Page({
  route,
  description,
  setDescription,
}: {
  route: Route;
  description: string;
  setDescription: (description: string) => void;
}) {
  const [first, second] = route.params;
  switch (route.section) {
    case "research":
      return (
        <ResearchNewPage
          fromTask={route.search.get("from")}
          marketVersion={route.search.get("market")}
          dynamicSnapshot={route.search.get("dynamic_snapshot")}
        />
      );
    case "tasks":
      return <TasksPage focus={route.search.get("focus")} />;
    case "formula-help":
      return <FormulaHelpPage />;
    case "formulas":
    case "formula-from-text": {
      if (route.section === "formula-from-text") {
        const edit = route.search.get("screenEdit");
        const screen = edit ?? route.search.get("screen");
        if (screen)
          return <PeScreenPage key={screen} id={screen} edit={Boolean(edit)} />;
      }
      return (
        <FormulaLibraryPage
          id={route.section === "formulas" ? first : undefined}
          revision={route.search.get("revision")}
          draft={
            route.section === "formula-from-text"
              ? { description, setDescription }
              : undefined
          }
        />
      );
    }
    case "forward-registrations":
      if (first === "new") return <ForwardRegistrationNewPage />;
      return (
        <ForwardRegistrationsPage id={first} page={route.search.get("page")} />
      );
    case "formula-generate":
      return (
        <FormulaSearchPage
          taskId={route.search.get("task")}
          previewId={route.search.get("preview")}
          sessionId={route.search.get("session")}
          searchMode={route.search.get("mode")}
        />
      );
    case "backtests":
      return first ? (
        <BacktestDetailPage key={first} id={first} tab={second ?? "overview"} />
      ) : (
        <BacktestListPage
          removed={route.search.get("state") === "soft_deleted"}
        />
      );
    case "factors":
      return <FactorsPage search={route.search} />;
    case "evaluations":
      return first ? (
        <EvaluationDetailPage id={first} />
      ) : (
        <EvaluationListPage />
      );
    case "experiments":
      if (first === "new")
        return <ExperimentNewPage selection={route.search.get("selection")} />;
      return first ? (
        <ExperimentDetailPage id={first} />
      ) : (
        <ExperimentListPage />
      );
    case "data":
      return (
        <DataPage
          tab={route.search.get("tab")}
          chooseForDynamic={route.search.get("for") === "dynamic_weights"}
        />
      );
    case "compare":
      return <BacktestComparisonPage />;
    default:
      return <DashboardPage />;
  }
}

export default function App() {
  const route = useRoute();
  // Keep the original text for this tab when moving between the editor and other pages.
  const [description, setDescription] = useState("");
  return (
    <AppShell>
      <Suspense fallback={<Loading rows={8} />}>
        <Page
          route={route}
          description={description}
          setDescription={setDescription}
        />
      </Suspense>
    </AppShell>
  );
}
