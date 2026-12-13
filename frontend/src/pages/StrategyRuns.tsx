import { Flex, Table } from "antd";
import type { StrategyRun } from "../api/strategies";
import { paths } from "../app/routes";
import { useMediaQuery } from "../app/useMediaQuery";
import {
  AppLink,
  EmptyState,
  MobileCardList,
  StatusTag,
  TableScroll,
} from "../components/ui";
import { formatDateTime, formatPercent } from "../utils/format";

function RunLinks({ row }: { row: StrategyRun }) {
  return (
    <Flex gap={12} wrap>
      <AppLink to={paths.tasks(row.task_id)}>查看任务</AppLink>
      {row.status === "succeeded" &&
        !row.comparison &&
        !row.backtest_run_id &&
        "回测已不可用"}
      {row.status === "succeeded" &&
        (row.comparison
          ? row.experiment_run_id && (
              <AppLink to={paths.experiment(row.experiment_run_id)}>
                查看比较
              </AppLink>
            )
          : row.backtest_run_id && (
              <AppLink to={paths.backtest(row.backtest_run_id)}>
                查看回测
              </AppLink>
            ))}
    </Flex>
  );
}

export default function StrategyRuns({ rows }: { rows: StrategyRun[] }) {
  const mobile = useMediaQuery("(max-width: 767px)");
  const kind = (r: StrategyRun) =>
    r.comparison ? "固定与动态权重对照" : "策略回测";
  if (!rows.length)
    return (
      <EmptyState
        title="此版本还没有运行记录"
        description="提交后，可在这里按运行区间查看任务和结果。"
      />
    );
  if (mobile)
    return (
      <MobileCardList
        items={rows.map((row) => ({
          key: row.task_id,
          title: kind(row),
          badges: <StatusTag status={row.status} />,
          meta: [
            row.start + " 至 " + row.end,
            formatDateTime(row.created_at),
            row.metrics &&
              "扣费收益 " + formatPercent(row.metrics.total_return),
          ],
          tags: <RunLinks row={row} />,
        }))}
      />
    );
  return (
    <TableScroll label="策略运行记录">
      <Table<StrategyRun>
        rowKey="task_id"
        dataSource={rows}
        pagination={{ pageSize: 10, hideOnSinglePage: true }}
        columns={[
          { title: "类型", render: (_, r) => kind(r) },
          { title: "回测区间", render: (_, r) => r.start + " 至 " + r.end },
          { title: "状态", render: (_, r) => <StatusTag status={r.status} /> },
          {
            title: "扣费净收益",
            render: (_, r) => formatPercent(r.metrics?.total_return),
          },
          {
            title: "最大回撤",
            render: (_, r) => formatPercent(r.metrics?.max_drawdown),
          },
          {
            title: "日均换手",
            render: (_, r) => formatPercent(r.metrics?.avg_turnover),
          },
          { title: "提交时间", render: (_, r) => formatDateTime(r.created_at) },
          { title: "操作", render: (_, r) => <RunLinks row={r} /> },
        ]}
      />
    </TableScroll>
  );
}
