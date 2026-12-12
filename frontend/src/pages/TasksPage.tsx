import { useEffect, useMemo } from "react";
import { Alert, Button, Segmented } from "antd";
import { PlusCircleOutlined, ReloadOutlined } from "@ant-design/icons";
import { ApiError } from "../api/http";
import {
  researchApi,
  type ResearchTask,
  type TaskFilter as Filter,
} from "../api/research";
import {
  navigate,
  paths,
  useReturnFocus,
  useRoute,
  setSearch,
} from "../app/routes";
import { TaskTable, PAGE_SIZE } from "../components/tasks";
import {
  EmptyState,
  Loading,
  PageHeader,
  Resource,
  Section,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";

import { isPaused } from "../app/taskActions";
const TASK_POLL_MS = 3000;

const MATCH: Record<Filter, (task: ResearchTask) => boolean> = {
  all: () => true,
  active: (task) => task.status === "queued" || task.status === "running",
  succeeded: (task) => task.status === "succeeded",
  paused: isPaused,
  failed: (task) =>
    !isPaused(task) &&
    ["failed", "interrupted", "cancelled"].includes(task.status),
};

export default function TasksPage({ focus }: { focus: string | null }) {
  const { search } = useRoute();
  const requested = search.get("view") as Filter | null;
  const filter: Filter =
    requested && Object.hasOwn(MATCH, requested) ? requested : "all";
  const number = Number(search.get("page"));
  const page =
    Number.isSafeInteger(number) && number > 0 && number <= 1000000
      ? number
      : 1;
  const tasks = useApiResource(
    (signal) =>
      researchApi.taskPage(filter, (page - 1) * PAGE_SIZE, PAGE_SIZE, signal),
    [filter, page],
    { pollMs: TASK_POLL_MS },
  );
  useEffect(() => {
    if (tasks.data?.counts && page > 1 && !tasks.data.items.length)
      setSearch({
        page: String(Math.max(1, Math.ceil(tasks.data.total / PAGE_SIZE))),
      });
  }, [page, tasks.data]);
  function selectPage(next: number) {
    setSearch({
      view: filter === "all" ? null : filter,
      page: next === 1 ? null : String(next),
      focus: null,
    });
    document
      .querySelector(".task-filter-wrap")
      ?.scrollIntoView?.({ block: "nearest" });
  }
  const listed = tasks.data?.items.some((task) => task.id === focus);
  const lookup = focus && !listed && (tasks.data || tasks.error) ? focus : null;
  const focused = useApiResource(
    lookup
      ? async (signal) => {
          try {
            const task = await researchApi.task(lookup, signal);
            const visible =
              (!task.kind ||
                task.kind === "research" ||
                task.kind === "experiment" ||
                task.kind === "backtest_purge") &&
              (!("formula_action" in task.request) ||
                task.request.formula_action !== "formula_preview");
            return { task: visible ? task : null };
          } catch (error) {
            if (
              error instanceof ApiError &&
              (error.status === 403 || error.status === 404)
            ) {
              // Replace the cached task so a later transient failure cannot reveal it again.
              return { task: null };
            }
            throw error;
          }
        }
      : null,
    [lookup],
    { pollMs: TASK_POLL_MS },
  );
  const focusedTask = focused.data?.task;
  useReturnFocus(
    Boolean(lookup ? focusedTask : tasks.data),
    paths.tasks(focus ?? undefined),
  );
  function refresh() {
    tasks.reload();
    if (lookup) focused.reload();
  }
  const items = useMemo(
    () => (tasks.data?.items ?? []).filter(MATCH[filter]),
    [tasks.data, filter],
  );
  const counts = useMemo(() => {
    if (tasks.data?.counts) return tasks.data.counts;
    const all = tasks.data?.items ?? [];
    return Object.fromEntries(
      (Object.keys(MATCH) as Filter[]).map((key) => [
        key,
        all.filter(MATCH[key]).length,
      ]),
    ) as Record<Filter, number>;
  }, [tasks.data]);

  return (
    <>
      <PageHeader
        title="任务中心"
        subtitle="跟踪训练、筛选与回测进度，查看每次任务的独立结果。每 3 秒刷新。"
        extra={
          <>
            <Button
              icon={<ReloadOutlined />}
              loading={tasks.refreshing || focused.refreshing}
              onClick={refresh}
            >
              刷新
            </Button>
            <Button
              type="primary"
              icon={<PlusCircleOutlined />}
              onClick={() => navigate(paths.newResearch())}
            >
              新建研究
            </Button>
          </>
        }
      />
      {lookup ? (
        <Section title="指定任务">
          {focusedTask ? (
            <TaskTable
              key={focusedTask.id}
              tasks={[focusedTask]}
              onChanged={refresh}
              expandedId={focusedTask.id}
              standalone
            />
          ) : focused.data ? (
            <EmptyState title="任务不可用" />
          ) : focused.error ? (
            <Alert
              type="warning"
              title="任务加载失败"
              description={focused.error}
              action={
                <Button onClick={focused.reload} loading={focused.refreshing}>
                  重试
                </Button>
              }
            />
          ) : (
            <Loading rows={2} />
          )}
        </Section>
      ) : null}
      <Section
        extra={
          <div className="task-filter-wrap">
            <Segmented<Filter>
              value={filter}
              onChange={(value) =>
                setSearch({
                  view: value === "all" ? null : value,
                  page: null,
                  focus: null,
                })
              }
              options={[
                { value: "all", label: `全部 ${counts.all}` },
                { value: "active", label: `进行中 ${counts.active}` },
                { value: "succeeded", label: `已完成 ${counts.succeeded}` },
                { value: "paused", label: `已暂停 ${counts.paused}` },
                { value: "failed", label: `失败/中断 ${counts.failed}` },
              ]}
            />
          </div>
        }
        title="任务列表"
      >
        <Resource
          state={tasks}
          empty={(data) =>
            data.items.length ? null : (
              <EmptyState
                title={filter === "all" ? "还没有任务" : "没有符合条件的任务"}
                description="提交研究或方案比较后，进度和结果会显示在这里。"
                action={
                  <Button
                    type="primary"
                    onClick={() => navigate(paths.newResearch())}
                  >
                    新建研究
                  </Button>
                }
              />
            )
          }
        >
          {() => (
            <TaskTable
              tasks={items}
              paging={
                tasks.data?.counts
                  ? { page, total: tasks.data.total, change: selectPage }
                  : undefined
              }
              onChanged={tasks.reload}
              expandedId={focus}
              resetKey={filter}
            />
          )}
        </Resource>
      </Section>
    </>
  );
}
