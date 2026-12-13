import { Space } from "antd";
import { PlusOutlined } from "@ant-design/icons";
import { lab } from "../api/alphaLab";
import { focusNavigationHeading, paths } from "../app/routes";
import {
  displayStatus,
  labActions,
  shortId,
  trainingLinks,
} from "../app/taskActions";
import { useApiResource } from "../hooks/useApiResource";
import {
  AppLink,
  EmptyState,
  ErrorState,
  Loading,
  PageHeader,
  Section,
  StatusTag,
  TableScroll,
} from "../components/ui";
import { TaskControl } from "../components/TaskControl";
import {
  trainUrl,
  candidatesUrl,
  portfolioUrl,
  LabNavigation,
} from "./AlphaLabNavigation";

export function TrainingHome() {
  const models = useApiResource(lab.models, [], { pollMs: 5000 });
  const published = models.data?.items ?? [];
  const active = models.data?.tasks.filter(
    (row) => !models.data?.items.some((item) => item.id === row.id),
  );
  return (
    <>
      <PageHeader
        title="因子筛选"
        subtitle="训练公式策略，验证候选并比较组合在留出期的表现。"
        headingRef={focusNavigationHeading}
        extra={
          <Space wrap>
            <AppLink to="/factor-research/legacy">历史任务与种子研究</AppLink>
            <AppLink
              to={trainUrl("new")}
              button={{ type: "primary", icon: <PlusOutlined /> }}
              focusHeading
            >
              新建训练
            </AppLink>
          </Space>
        }
      />
      <LabNavigation current="training" />
      {models.error && (
        <ErrorState message={models.error} onRetry={models.reload} />
      )}
      {models.loading && <Loading rows={4} />}
      {models.data && (
        <div className="alpha-lab-metrics alpha-lab-home-stats">
          <div>
            <span>已完成模型</span>
            <strong>
              {published.filter((model) => model.status !== "paused").length}
            </strong>
          </div>
          <div>
            <span>已暂停</span>
            <strong>
              {published.filter((model) => model.status === "paused").length}
            </strong>
          </div>
          <div>
            <span>训练或回测中</span>
            <strong>
              {active?.filter((task) => task.status === "running").length ?? 0}
            </strong>
          </div>
          <div>
            <span>排队中</span>
            <strong>
              {active?.filter((task) => task.status === "queued").length ?? 0}
            </strong>
          </div>
        </div>
      )}
      <Section
        title="模型与任务"
        extra={<AppLink to={paths.tasks()}>全部任务</AppLink>}
      >
        {!models.loading && !published.length && !active?.length ? (
          <EmptyState title="还没有模型" />
        ) : (
          <TableScroll label="训练与组合任务">
            <table className="data-table alpha-lab-table">
              <thead>
                <tr>
                  <th>名称</th>
                  <th>进度</th>
                  <th>候选</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {active?.map((task) => (
                  <tr key={task.id}>
                    <td>
                      {task.request.name ?? task.id}
                      <div className="muted">{shortId(task.id)}</div>
                    </td>
                    <td>
                      <StatusTag status={displayStatus(task)} />
                      {task.message}
                    </td>
                    <td>
                      {task.training_summary?.candidate_count?.toLocaleString() ??
                        "—"}
                    </td>
                    <td>
                      <Space wrap>
                        <TaskControl task={task} reload={models.reload} />
                        {labActions(task)?.map((link) => (
                          <AppLink focusHeading key={link.to} to={link.to}>
                            {link.label}
                          </AppLink>
                        ))}
                      </Space>
                    </td>
                  </tr>
                ))}
                {published.map((model) => {
                  const paused = model.status === "paused";
                  const links =
                    model.source === "reselected"
                      ? [
                          { label: "查看重选", to: trainUrl(model.id) },
                          { label: "查看候选", to: candidatesUrl(model.id) },
                        ]
                      : trainingLinks(
                          model.id,
                          !!model.checkpoint_sha256,
                          !paused && !!model.candidate_count,
                        );
                  return (
                    <tr key={model.id}>
                      <td>
                        <AppLink to={trainUrl(model.id)} focusHeading>
                          {model.name}
                        </AppLink>
                        <div className="muted" title={model.id}>
                          {model.source === "trained"
                            ? shortId(model.id)
                            : model.id}
                        </div>
                      </td>
                      <td>
                        <StatusTag status={paused ? "paused" : "succeeded"} />
                        {model.source === "reselected" ? (
                          <span>
                            训练段重选
                            <div className="muted">
                              最低仓位{" "}
                              {(
                                (model.plan.selection.minimum_invested ?? 0) *
                                100
                              ).toFixed(0)}
                              % · 净收益{" "}
                              {model.plan.selection.minimum_net == null
                                ? "不限"
                                : "≥ " +
                                  (
                                    model.plan.selection.minimum_net * 100
                                  ).toFixed(1) +
                                  "%"}
                            </div>
                          </span>
                        ) : model.source === "imported" ? (
                          "已导入"
                        ) : (
                          model.runtime.updates + " 次更新"
                        )}
                      </td>
                      <td>
                        {model.candidate_count.toLocaleString()} 条
                        {!paused && ` · 入池 ${model.selected_ids.length}`}
                      </td>
                      <td>
                        <Space wrap>
                          {links.map((link) => (
                            <AppLink focusHeading key={link.to} to={link.to}>
                              {link.label}
                            </AppLink>
                          ))}
                          {!paused &&
                            (model.selected_ids.length >= 2 ||
                              model.portfolio_years.length > 0) && (
                              <AppLink to={portfolioUrl(model.id)}>
                                组合回测
                              </AppLink>
                            )}
                        </Space>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </TableScroll>
        )}
      </Section>
    </>
  );
}
