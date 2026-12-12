import { Tabs } from "antd";
import type { AlphaHoldout } from "../api/alphaSearch";
import { api } from "../api/client";
import { paths } from "../app/routes";
import { ICSeriesChart } from "../components/research-charts";
import { StoredBacktestCharts } from "../components/StoredBacktestCharts";
import {
  AppLink,
  EmptyState,
  ErrorState,
  Loading,
  Section,
} from "../components/ui";
import { isRollingEvaluation } from "../evaluation/evaluationReports";
import { useApiResource } from "../hooks/useApiResource";

function RankIcChart({ id }: { id: string }) {
  const report = useApiResource((signal) => api.evaluation(id, signal), [id], {
    discardUnavailableData: true,
  });
  if (report.error)
    return <ErrorState message={report.error} onRetry={report.reload} />;
  if (report.loading) return <Loading rows={4} />;
  if (!isRollingEvaluation(report.data) || report.data.metadata.id !== id)
    return (
      <ErrorState
        message="暂时无法读取这折的留出评估。"
        onRetry={report.reload}
      />
    );
  const points = report.data.rank_ic.daily;
  return points.some(
    (day) => typeof day.rank_ic === "number" && Number.isFinite(day.rank_ic),
  ) ? (
    <ICSeriesChart points={points} metric="daily" group={`alpha-ic-${id}`} />
  ) : (
    <EmptyState title="这折没有有效的逐日 Rank IC" />
  );
}

export function AlphaHoldoutCharts({
  holdout,
  visible,
  activeKey,
  onChange,
}: {
  holdout: AlphaHoldout;
  visible: boolean;
  activeKey?: "equity" | "rank-ic";
  onChange?: (chart: string) => void;
}) {
  const { backtest_id: backtest, evaluation_id: evaluation } = holdout;
  return (
    <Section title="留出回测与因子评估">
      <Tabs
        size="small"
        activeKey={activeKey}
        onChange={onChange}
        items={[
          {
            key: "equity",
            label: "净值与回撤",
            children: (
              <>
                <AppLink
                  to={paths.backtest(backtest)}
                  className="alpha-chart-link"
                >
                  查看完整回测与成交
                </AppLink>
                {visible && (
                  <StoredBacktestCharts
                    id={backtest}
                    group={`alpha-backtest-${evaluation}`}
                  />
                )}
              </>
            ),
          },
          {
            key: "rank-ic",
            label: "逐日 IC / Rank IC",
            children: (
              <>
                <AppLink
                  to={paths.evaluation(evaluation)}
                  className="alpha-chart-link"
                >
                  查看完整因子评估
                </AppLink>
                {visible && <RankIcChart id={evaluation} />}
              </>
            ),
          },
        ]}
      />
    </Section>
  );
}
