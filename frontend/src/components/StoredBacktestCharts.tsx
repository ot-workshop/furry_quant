import { api } from "../api/client";
import { useApiResource } from "../hooks/useApiResource";
import { DrawdownChart, EquityChart } from "./charts";
import { EmptyState, ErrorState, Loading } from "./ui";

export function StoredBacktestCharts({
  id,
  group,
}: {
  id: string;
  group: string;
}) {
  const detail = useApiResource((signal) => api.backtest(id, signal), [id], {
    discardUnavailableData: true,
  });
  const equity = useApiResource((signal) => api.equity(id, signal), [id], {
    discardUnavailableData: true,
  });
  const error = detail.error ?? equity.error;
  if (error)
    return (
      <ErrorState
        message={error}
        onRetry={() => {
          detail.reload();
          equity.reload();
        }}
      />
    );
  if (!detail.data || !equity.data) return <Loading rows={4} />;
  const points = equity.data.items;
  if (!points.length) return <EmptyState title="回测未保存净值序列" />;
  const first = points[0].date;
  return (
    <>
      <EquityChart
        items={points}
        group={group}
        anchorDate={first < detail.data.start_date ? first : null}
      />
      <DrawdownChart items={points} group={group} />
    </>
  );
}
