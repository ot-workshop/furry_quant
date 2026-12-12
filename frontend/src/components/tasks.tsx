import { useEffect, useRef, useState } from "react";
import { RightOutlined } from "@ant-design/icons";
import { poolLabel } from "../utils/format";
import {
  Button,
  Descriptions,
  Flex,
  Pagination,
  Progress,
  Space,
  Steps,
  Tag,
  Typography,
} from "antd";
import {
  comparisonPrefill,
  isExperimentTask,
  isForwardTask,
  type ResearchRequest,
  type ResearchTask,
} from "../api/research";
import {
  displayStatus,
  isPaused,
  labActions,
  shortId,
  taskKind,
} from "../app/taskActions";
import { TaskControl } from "./TaskControl";
import { navigate, paths } from "../app/routes";
import {
  factorLabel,
  formatDateTime,
  formatDuration,
  REBALANCE_LABELS,
} from "../utils/format";
import { allocationFrequency } from "../research/form";
import { describeTaskFailure } from "../utils/taskFailure";
import { AppLink, EmptyState, StatusTag } from "./ui";

const RESEARCH_STAGES = [
  { key: "prepare", title: "准备数据" },
  { key: "factors", title: "计算因子" },
  { key: "backtest", title: "回测" },
  { key: "evaluation", title: "因子评估" },
];

function forwardStage(task: ResearchTask) {
  return task.forward_stage === "score" || "score_snapshot_id" in task.request
    ? "前瞻评分"
    : "到期验证";
}

function stageIndex(task: ResearchTask): number {
  if (task.status === "succeeded") return RESEARCH_STAGES.length;
  const index = RESEARCH_STAGES.findIndex((stage) => stage.key === task.stage);
  return index < 0
    ? Math.min(task.progress.completed, RESEARCH_STAGES.length - 1)
    : index;
}

function percent(task: ResearchTask) {
  const summary = task.training_summary;
  if (summary && task.status !== "succeeded")
    return Math.min(
      99,
      Math.floor(
        (100 * (summary.completed ?? 0)) / (summary.target ?? summary.updates),
      ),
    );
  const { completed, total } = task.progress;
  if (task.status === "succeeded") return 100;
  return total ? Math.round((completed / total) * 100) : 0;
}

export function TaskProgress({ task }: { task: ResearchTask }) {
  if (task.status === "queued")
    return <Typography.Text type="secondary">等待运行</Typography.Text>;
  const failed = task.status === "failed" || task.status === "interrupted";
  return (
    <Flex vertical gap={2} style={{ minWidth: 160 }}>
      <Progress
        percent={percent(task)}
        size="small"
        status={
          failed
            ? "exception"
            : task.status === "succeeded"
              ? "success"
              : "active"
        }
        showInfo={false}
      />
      <Typography.Text type="secondary" style={{ fontSize: 12 }} ellipsis>
        {task.message}
      </Typography.Text>
    </Flex>
  );
}

export function ResultLinks({
  task,
  actionButtons = false,
}: {
  task: ResearchTask;
  actionButtons?: boolean;
}) {
  const button = actionButtons ? ({ type: "link" } as const) : undefined;
  const actions = labActions(task);
  if (actions)
    return (
      <>
        {actions.map(({ label, to }) => (
          <AppLink key={to} button={button} to={to} focusHeading>
            {label}
          </AppLink>
        ))}
      </>
    );
  if (
    "formula_action" in task.request &&
    task.request.formula_action === "alpha_search"
  ) {
    return (
      <AppLink
        button={button}
        className="task-search-result-link"
        to={paths.alphaRun(task.id)}
        returnFocusId={`alpha-result-${task.id}`}
        focusHeading
      >
        {task.result?.alpha_search || task.status === "succeeded"
          ? "查看搜索结果"
          : "查看筛选任务"}
      </AppLink>
    );
  }
  if (
    "formula_action" in task.request &&
    task.request.formula_action === "formula_search"
  ) {
    return (
      <AppLink button={button} to={paths.formulaGenerate(task.id)}>
        查看候选任务
      </AppLink>
    );
  }
  if (task.kind === "backtest_purge" && "run_id" in task.request) {
    return (
      <AppLink button={button} to={paths.backtest(task.request.run_id)}>
        查看删除记录
      </AppLink>
    );
  }
  const result = task.result;
  if (task.status !== "succeeded" || !result) return null;
  if (result.formula_preview) {
    if (result.formula_preview.source) {
      return (
        <AppLink
          button={button}
          to={paths.formulaGenerate(
            result.formula_preview.source.search_task_id,
            task.id,
          )}
        >
          查看候选试算
        </AppLink>
      );
    }
    return (
      <Typography.Text type="secondary">
        已计算 {result.formula_preview.rows.length} 个样本值
      </Typography.Text>
    );
  }
  if (result.experiment_run_id)
    return (
      <AppLink button={button} to={paths.experiment(result.experiment_run_id)}>
        查看方案比较
      </AppLink>
    );
  const links = [
    result.backtest_run_id ? (
      <AppLink
        key="backtest"
        button={button}
        to={paths.backtest(result.backtest_run_id)}
      >
        回测
      </AppLink>
    ) : null,
    result.factor_run_id ? (
      <AppLink
        key="factors"
        button={button}
        to={paths.factors({
          run: result.factor_run_id,
          date:
            result.factor_as_of ??
            (task.request as ResearchRequest).backtest?.end,
        })}
      >
        因子评分
      </AppLink>
    ) : null,
    result.evaluation_run_id ? (
      <AppLink
        key="evaluation"
        button={button}
        to={paths.evaluation(result.evaluation_run_id)}
      >
        因子评估
      </AppLink>
    ) : null,
  ];
  if (!links.some(Boolean)) return null;
  return actionButtons ? (
    <>{links}</>
  ) : (
    <Space size={12} wrap>
      {links}
    </Space>
  );
}

function RequestSummary({ task }: { task: ResearchTask }) {
  if (task.kind === "backtest_purge" && "run_id" in task.request) {
    return (
      <AppLink to={paths.backtest(task.request.run_id)}>
        查看回测删除状态
      </AppLink>
    );
  }
  if ("formula_action" in task.request) {
    const req = task.request;
    if (
      req.formula_action === "conditioned_alpha_training" ||
      req.formula_action === "conditioned_alpha_reselect" ||
      req.formula_action === "conditioned_alpha_validation" ||
      req.formula_action === "conditioned_alpha_portfolio"
    ) {
      const meta = task.training_summary;
      const pairs: [string, string][] = [["任务编号", task.id]];
      if (req.model_id) pairs.push(["所属模型", req.model_id]);
      if (meta) {
        pairs.push(
          ["行情快照", meta.snapshot_id],
          ["训练期", meta.train.join(" 至 ")],
          ["验证期", meta.validation.join(" 至 ")],
          ["留出期", meta.holdout.join(" 至 ")],
          [
            "公式词表",
            meta.vocabulary === "constants-v1" ? "含数值常数" : "原始词表",
          ],
        );
        if (meta.parent) pairs.push(["父模型", meta.parent]);
      }
      const portfolio = task.portfolio_summary;
      if (portfolio)
        pairs.push(
          ["回测期", portfolio.dates.join(" 至 ")],
          [
            "调权方案",
            portfolio.variants
              .map(
                (v) =>
                  ({ fixed: "固定", weekly: "按周", monthly: "按月" })[v] ?? v,
              )
              .join("、"),
          ],
        );
      return (
        <>
          <Descriptions
            size="small"
            column={{ xs: 1, lg: 2 }}
            items={pairs.map(([label, children]) => ({
              key: label,
              label,
              children,
            }))}
          />
          {req.candidate_ids?.map((formula, i) => {
            const run = task.result?.validation_runs?.[formula];
            return (
              <Space key={formula} wrap>
                <span title={formula}>
                  公式 {i + 1} · {shortId(formula)}
                </span>
                {run ? (
                  <AppLink to={paths.backtest(run)}>{run}</AppLink>
                ) : (
                  (task.result?.validation_failures?.[formula] ??
                  "暂无本次结果")
                )}
              </Space>
            );
          })}
        </>
      );
    }
    if (
      !("parameters" in task.request) ||
      task.request.formula_action === "formula_search"
    )
      return null;
    if (
      task.request.formula_action === "alpha_search" ||
      task.request.formula_action === "alpha_model_training"
    ) {
      return (
        <Typography.Text>
          行情快照 {task.request.parameters.snapshot_id}
        </Typography.Text>
      );
    }
    const { formula_entry, parameters } = task.request;
    if (parameters.search_task_id) {
      return (
        <AppLink to={paths.formulaGenerate(parameters.search_task_id)}>
          查看原始候选任务
        </AppLink>
      );
    }
    return (
      <Flex gap={12} wrap>
        {formula_entry ? (
          <AppLink to={paths.formulas(formula_entry)}>查看公式</AppLink>
        ) : (
          <AppLink to={paths.formulas()}>公式库</AppLink>
        )}
        {parameters.snapshot_id ? (
          <Typography.Text>行情快照 {parameters.snapshot_id}</Typography.Text>
        ) : null}
        {parameters.evaluation_id ? (
          <AppLink to={paths.evaluation(parameters.evaluation_id)}>
            原始评估
          </AppLink>
        ) : null}
      </Flex>
    );
  }
  if (isForwardTask(task)) {
    const request = task.request;
    return (
      <Descriptions
        size="small"
        className="forward-task-summary"
        column={{ xs: 1, md: 2 }}
        items={[
          { key: "stage", label: "阶段", children: forwardStage(task) },
          { key: "task", label: "任务标识", children: task.id },
          {
            key: "registration",
            label: "登记标识",
            children: (
              <AppLink to={paths.forwardRegistration(request.registration_id)}>
                {request.registration_id}
              </AppLink>
            ),
          },
          {
            key: "attempt",
            label: "尝试标识",
            children: task.forward_attempt_id ?? "无关联尝试",
          },
          "score_snapshot_id" in request
            ? {
                key: "input",
                label: "评分快照",
                children: request.score_snapshot_id,
              }
            : {
                key: "input",
                label: "封存评分尝试",
                children: request.score_attempt_id,
              },
        ]}
      />
    );
  }
  if (isExperimentTask(task)) {
    const request = task.request;
    return (
      <Descriptions
        size="small"
        column={{ xs: 1, md: 2 }}
        items={[
          {
            key: "codes",
            label: "股票池",
            children: poolLabel(request.data),
          },
          {
            key: "periods",
            label: request.plan.comparison ? "对照区间" : "分段",
            children: Object.values(request.plan.periods)
              .map((period) => `${period.start} ~ ${period.end}`)
              .join(" / "),
          },
          {
            key: "candidates",
            label: "候选方案",
            children: request.plan.candidates.map((c) => c.name).join("、"),
          },
          {
            key: "topk",
            label: "目标持股",
            children: `${request.backtest.topk} 只`,
          },
        ]}
      />
    );
  }
  if (
    "weight_mode" in task.request &&
    task.request.weight_mode === "dynamic_weights"
  ) {
    const request = task.request;
    return (
      <Descriptions
        size="small"
        column={{ xs: 1, md: 2 }}
        items={[
          { key: "mode", label: "权重模式", children: "动态权重三组对照" },
          {
            key: "snapshot",
            label: "合成快照",
            children: `${request.data.snapshot_id} · ${request.data.codes.length} 只`,
          },
          {
            key: "dates",
            label: "回测区间",
            children: `${request.backtest.start} 至 ${request.backtest.end}`,
          },
          {
            key: "rebalances",
            label: "持仓调仓",
            children:
              REBALANCE_LABELS[request.backtest.rebalance_frequency ?? "daily"],
          },
        ]}
      />
    );
  }
  if ("weight_mode" in task.request) {
    return (
      <Descriptions
        size="small"
        column={{ xs: 1, md: 2 }}
        items={[
          {
            key: "mode",
            label: "权重模式",
            children: "月度动态权重（合成试验）",
          },
          {
            key: "sample",
            label: "冻结样例",
            children: task.request.sample_id,
          },
        ]}
      />
    );
  }
  const request = task.request as ResearchRequest;
  return (
    <Descriptions
      size="small"
      column={{ xs: 1, md: 2 }}
      items={[
        {
          key: "data",
          label: "数据",
          children:
            request.data.mode === "market_warehouse"
              ? request.data.codes
                ? `自选股票 · ${request.data.codes.length} 只`
                : "全市场（使用所选数据集覆盖范围）"
              : request.data.mode === "index_warehouse"
                ? "沪深300历史成分（动态股票池）"
                : `快照 ${request.data.snapshot_id ?? "—"} · ${request.data.codes.length} 只`,
        },
        {
          key: "filters",
          label: "条件筛选",
          children: request.data.filters
            ? `开启 · 排除ST${request.data.filters.exclude_st ? "开启" : "关闭"} · 上市满${request.data.filters.min_listing_days}天`
            : "关闭",
        },
        {
          key: "range",
          label: "回测区间",
          children: `${request.backtest.start} ~ ${request.backtest.end}`,
        },
        {
          key: "allocation",
          label: "权重方式",
          children: request.allocation
            ? "动态权重 · " + allocationFrequency(request.allocation) + "调权"
            : "固定权重",
        },
        {
          key: "factors",
          label: request.allocation ? "初始权重" : "因子",
          children: request.factors
            .map(
              (f) =>
                `${f.saved_formula?.name ?? factorLabel(f.name)}${f.window ? `(${f.window}日)` : ""} ${(f.weight * 100).toFixed(0)}%`,
            )
            .join("，"),
        },
        {
          key: "portfolio",
          label: "组合",
          children: `持股 ${request.backtest.topk} 只 · ${REBALANCE_LABELS[request.backtest.rebalance_frequency ?? "daily"]}调仓 · 资金 ${request.backtest.initial_cash.toLocaleString("zh-CN")} 元`,
        },
        {
          key: "neutral",
          label: "行业中性化",
          children:
            request.neutralization?.mode === "industry" ? "开启" : "关闭",
        },
        {
          key: "benchmark",
          label: "评价基准",
          children: request.backtest.benchmark ?? "沿用数据集基准",
        },
      ]}
    />
  );
}

export function TaskDetail({
  task,
  hideHeading = false,
}: {
  task: ResearchTask;
  hideHeading?: boolean;
}) {
  const failed = task.status === "failed" || task.status === "interrupted";
  const failure = isPaused(task) ? null : describeTaskFailure(task);
  const missing = failure ? task.error_details?.missing_scores : undefined;
  return (
    <Flex vertical gap={12} className="task-detail-panel">
      {!hideHeading && (
        <div className="task-detail-header">
          <Typography.Text strong className="task-detail-title">
            {task.name}
          </Typography.Text>
        </div>
      )}
      {task.kind !== "backtest_purge" &&
      !isExperimentTask(task) &&
      !isForwardTask(task) &&
      !("formula_action" in task.request) &&
      task.status !== "queued" &&
      task.status !== "cancelled" ? (
        <div className="task-detail-steps">
          <Steps
            size="small"
            current={stageIndex(task)}
            status={
              failed
                ? "error"
                : task.status === "succeeded"
                  ? "finish"
                  : "process"
            }
            items={RESEARCH_STAGES.map((stage) => ({ title: stage.title }))}
          />
        </div>
      ) : null}
      {isExperimentTask(task) ? (
        <div className="sr-only" role="status">
          {missing ? failure?.fullText : null}
        </div>
      ) : null}
      {missing ? (
        <div className="task-detail-reason">
          <Typography.Text strong>
            {failure?.stageLabel ?? "方案比较失败"} · {missing.candidate_name}
            缺少评分
          </Typography.Text>
          <ul className="task-missing-scores">
            {missing.stocks.map((stock) => (
              <li key={stock.code}>
                <span className="numeric-token">{stock.code}</span>
                <span>
                  <span className="numeric-token">{stock.first_date}</span>
                  {" 至 "}
                  <span className="numeric-token">{stock.last_date}</span>
                </span>
                <span>{stock.missing_days} 个决策日无评分</span>
                {stock.reasons.map((reason) => (
                  <span key={reason.factor}>
                    {reason.factor} · {reason.message}
                  </span>
                ))}
              </li>
            ))}
          </ul>
          <Typography.Text>
            请检查上述股票的数据，或从各方案共用的股票池移除缺分股票，再重新比较。
          </Typography.Text>
        </div>
      ) : failure ? (
        <Typography.Text
          type={failure.tone === "neutral" ? "secondary" : undefined}
          className="task-detail-reason"
        >
          <span className="task-reason-label">
            {task.status === "interrupted" ? "已中断" : "失败原因"}
            <span className="sr-only">：</span>
          </span>{" "}
          {failure.fullText}
        </Typography.Text>
      ) : null}
      {task.error_details?.trace?.length ? (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          失败位置：
          {task.error_details.trace
            .slice(-3)
            .map((frame) => `${frame.file}:${frame.line} ${frame.function}`)
            .join(" → ")}
        </Typography.Text>
      ) : null}
      <RequestSummary task={task} />
    </Flex>
  );
}

function TaskFacts({ task }: { task: ResearchTask }) {
  const meta = task.training_summary;
  const req = task.request;
  let facts: string[] = [];
  if (meta) {
    facts = [
      meta.stock_count + " 只股票",
      meta.device === "cuda" ? "GPU" : "CPU",
      meta.batch_size.toLocaleString() +
        " 条 × " +
        meta.updates.toLocaleString() +
        " 批",
    ];
    if (meta.completed != null)
      facts.push(
        `已更新 ${meta.completed} / ${(meta.target ?? meta.updates).toLocaleString()} 批`,
      );
    if (meta.candidate_count != null)
      facts.push("去重 " + meta.candidate_count.toLocaleString() + " 条");
    if (meta.selected_count != null && !isPaused(task))
      facts.push("入池 " + meta.selected_count + " 条");
  } else if ("formula_action" in req) {
    if (req.formula_action === "conditioned_alpha_validation") {
      const success = Object.keys(task.result?.validation_runs ?? {}).length;
      const failures = Object.keys(
        task.result?.validation_failures ?? {},
      ).length;
      facts = [
        `本批 ${req.candidate_ids?.length ?? 0} 条`,
        `成功 ${success}`,
        `失败 ${failures}`,
      ];
    }
    if (req.formula_action === "alpha_model_training") {
      const { device, training } = req.parameters;
      facts = [device === "cuda" ? "GPU" : "CPU", req.parameters.snapshot_id];
      if (training)
        facts.push(
          `每折 ${training.batch_size} 条 × ${training.updates_per_fold} 批`,
        );
    }
    if (task.portfolio_summary)
      facts.push(
        task.portfolio_summary.count + " 条公式",
        task.portfolio_summary.dates.join(" 至 "),
      );
    if ("model_id" in req && req.model_id)
      facts.push(
        "模型 " +
          (req.model_id.startsWith("task-")
            ? shortId(req.model_id)
            : req.model_id),
      );
  }
  if (!facts.length) return null;
  return (
    <div className="task-facts">
      {facts.map((fact, i) => (
        <span key={i}>{fact}</span>
      ))}
    </div>
  );
}

export const PAGE_SIZE = 20;

export function TaskTable({
  tasks,
  onChanged,
  compact = false,
  expandedId,
  resetKey,
  paging,
  standalone = false,
}: {
  tasks: ResearchTask[];
  onChanged: () => void;
  compact?: boolean;
  expandedId?: string | null;
  resetKey?: string;
  paging?: { page: number; total: number; change: (page: number) => void };
  standalone?: boolean;
}) {
  const [page, setPage] = useState(1);
  const focusedIndex = expandedId
    ? tasks.findIndex((task) => task.id === expandedId)
    : -1;
  const lastResetKey = useRef(resetKey);
  const locatedFocus = useRef({ id: expandedId, positioned: false });
  const maxPage = Math.max(1, Math.ceil(tasks.length / PAGE_SIZE));
  const [expandedDetails, setExpandedDetails] = useState<
    Record<string, boolean>
  >(() => {
    const saved =
      !compact && !standalone && typeof window !== "undefined"
        ? window.history.state?.taskExpanded
        : null;
    return saved ?? (expandedId ? { [expandedId]: true } : {});
  });
  const [expandedReasons, setExpandedReasons] = useState<
    Record<string, boolean>
  >({});

  useEffect(() => {
    if (lastResetKey.current !== resetKey) {
      lastResetKey.current = resetKey;
      setPage(1);
    }
  }, [resetKey]);

  useEffect(() => {
    if (page > maxPage) setPage(maxPage);
  }, [page, maxPage]);

  useEffect(() => {
    // A new target can move the page. Polling an already located target cannot.
    if (locatedFocus.current.id !== expandedId) {
      locatedFocus.current = { id: expandedId, positioned: false };
    }
    if (focusedIndex >= 0 && !locatedFocus.current.positioned) {
      locatedFocus.current.positioned = true;
      setPage(Math.floor(focusedIndex / PAGE_SIZE) + 1);
    }
  }, [expandedId, focusedIndex]);

  useEffect(() => {
    if (expandedId) {
      setExpandedDetails((prev) =>
        prev[expandedId] ? prev : { ...prev, [expandedId]: true },
      );
    }
  }, [expandedId]);

  if (!tasks.length) {
    return (
      <EmptyState
        title="没有符合条件的任务"
        description="切换筛选条件或新建研究后，任务会显示在这里。"
      />
    );
  }

  const activePage = paging?.page ?? Math.min(page, maxPage);
  const visibleTasks =
    compact || paging
      ? tasks
      : tasks.slice((activePage - 1) * PAGE_SIZE, activePage * PAGE_SIZE);

  function toggleDetail(taskId: string) {
    setExpandedDetails((prev) => ({
      ...prev,
      [taskId]: !prev[taskId],
    }));
  }

  return (
    <div className="task-list-wrap">
      <div className="task-list" role="list">
        {visibleTasks.map((task) => {
          const kind = taskKind(task);
          const category =
            kind &&
            (
              {
                conditioned_alpha_training: "联合训练",
                conditioned_alpha_reselect: "归档重选",
                alpha_model_training: "分折训练",
                conditioned_alpha_validation: "单因子回测",
                conditioned_alpha_portfolio: "组合回测",
                alpha_search: "因子搜索",
              } as Record<string, string>
            )[kind];
          const failure = isPaused(task) ? null : describeTaskFailure(task);
          const duration = formatDuration(task.started_at, task.finished_at);
          const detailOpen = !compact && Boolean(expandedDetails[task.id]);
          const reasonOpen = Boolean(expandedReasons[task.id]);
          const isFailureAccent =
            task.status === "failed" && failure?.tone !== "neutral";
          const isActive =
            task.status === "queued" || task.status === "running";
          const detailId = `task-detail-${task.id}`;
          const control = (
            <TaskControl task={task} reload={onChanged} compact={compact} />
          );
          return (
            <div
              key={task.id}
              role="listitem"
              data-task-id={task.id}
              id={compact ? undefined : `task-row-${task.id}`}
              onClickCapture={
                compact
                  ? undefined
                  : (event) => {
                      const link = (event.target as HTMLElement)?.closest(
                        "a,button[data-navigate]",
                      );
                      if (
                        !link ||
                        event.metaKey ||
                        event.ctrlKey ||
                        event.shiftKey ||
                        event.altKey
                      )
                        return;
                      window.history.replaceState(
                        {
                          ...window.history.state,
                          ...(!standalone
                            ? { taskExpanded: expandedDetails }
                            : {}),
                          returnFocus: {
                            id: `task-row-${task.id}`,
                            scrollY: window.scrollY,
                          },
                        },
                        "",
                      );
                    }
              }
              tabIndex={compact ? undefined : 0}
              className={`task-row${compact ? "" : " task-row-interactive"}${isFailureAccent ? " task-row-failed" : ""}${detailOpen ? " task-row-open" : ""}`}
              onClick={
                compact
                  ? undefined
                  : (event) => {
                      const target = event.target as HTMLElement | null;
                      if (target?.closest("a,button,input,.task-row-detail")) {
                        return;
                      }
                      toggleDetail(task.id);
                    }
              }
              onKeyDown={
                compact
                  ? undefined
                  : (event) => {
                      if (event.target !== event.currentTarget) return;
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        toggleDetail(task.id);
                      } else if (event.key === "Escape" && detailOpen) {
                        event.preventDefault();
                        setExpandedDetails((prev) => ({
                          ...prev,
                          [task.id]: false,
                        }));
                      }
                    }
              }
            >
              <div className="task-row-main">
                <div className="task-row-summary">
                  <div className="task-row-top">
                    <div className="task-row-head">
                      {!compact ? (
                        <button
                          type="button"
                          className={`task-row-expand-btn${detailOpen ? " is-open" : ""}`}
                          aria-expanded={detailOpen}
                          aria-controls={detailId}
                          aria-label={
                            detailOpen
                              ? `收起任务 ${task.name} 详情`
                              : `展开任务 ${task.name} 详情`
                          }
                          onClick={(event) => {
                            event.stopPropagation();
                            toggleDetail(task.id);
                          }}
                        >
                          <span
                            className="task-row-expand-circle"
                            aria-hidden="true"
                          >
                            <RightOutlined />
                          </span>
                        </button>
                      ) : null}
                      <div className="task-row-title-wrap">
                        <Typography.Text
                          strong
                          className="task-row-title"
                          title={task.name}
                        >
                          {task.name}
                        </Typography.Text>
                      </div>
                      <span className="task-row-badges">
                        <StatusTag status={displayStatus(task)} />
                        {category && !compact && <Tag>{category}</Tag>}
                        {isExperimentTask(task) ? <Tag>方案比较</Tag> : null}
                        {"formula_action" in task.request &&
                        task.request.formula_action !== "alpha_search" &&
                        task.request.formula_action !==
                          "alpha_model_training" &&
                        "parameters" in task.request &&
                        (task.request.formula_action === "formula_search" ||
                          task.request.parameters.search_task_id) ? (
                          <Tag>合成样例</Tag>
                        ) : null}
                        {!standalone && isForwardTask(task) ? (
                          <Tag>{forwardStage(task)}</Tag>
                        ) : null}
                      </span>
                    </div>
                    {compact ? (
                      <div className="task-row-actions">{control}</div>
                    ) : null}
                    <div className="task-row-spacer" aria-hidden="true" />
                  </div>
                  <div
                    className={
                      compact
                        ? "task-row-sub"
                        : "task-row-sub task-row-sub-indented"
                    }
                  >
                    {!compact && <TaskFacts task={task} />}
                    {failure ? (
                      <div className="task-row-reason">
                        <div
                          className={`task-reason-content${failure.isLong && !reasonOpen ? " task-reason-clamped" : ""}${failure.tone === "neutral" ? " task-reason-neutral" : ""}`}
                        >
                          <span className="task-reason-label">
                            原因<span className="sr-only">：</span>
                          </span>
                          {failure.isEmpty ? (
                            <span className="task-reason-empty">
                              {failure.fullText}
                            </span>
                          ) : (
                            <>
                              <span>{failure.headline}</span>
                              {failure.exitCodeText ? (
                                <>
                                  <span aria-hidden="true"> · </span>
                                  <span className="sr-only">，</span>
                                  <span className="task-reason-code numeric-token">
                                    {failure.exitCodeText}
                                  </span>
                                </>
                              ) : null}
                            </>
                          )}
                        </div>
                        {failure.isLong ? (
                          <button
                            type="button"
                            className="task-reason-toggle"
                            aria-expanded={reasonOpen}
                            onClick={(event) => {
                              event.stopPropagation();
                              setExpandedReasons((prev) => ({
                                ...prev,
                                [task.id]: !prev[task.id],
                              }));
                            }}
                          >
                            {reasonOpen ? "收起原因" : "查看完整原因"}
                          </button>
                        ) : null}
                      </div>
                    ) : null}
                    <div className="task-row-meta">
                      <code title={task.id} className="task-short-id">
                        {shortId(task.id)}
                      </code>
                      <span className="numeric-token">
                        {formatDateTime(task.created_at)}
                      </span>
                      {!compact && duration !== "—" ? (
                        <span>
                          耗时 <span className="numeric-token">{duration}</span>
                        </span>
                      ) : null}
                      {!task.training_summary &&
                      (task.status === "failed" ||
                        task.status === "interrupted") ? (
                        <span className="numeric-token">
                          进度 {task.progress.completed}/{task.progress.total}
                        </span>
                      ) : null}
                      {task.status === "cancelled" ? (
                        <span>{task.message}</span>
                      ) : null}
                      {compact ? (
                        <div className="task-row-results">
                          <ResultLinks task={task} />
                        </div>
                      ) : null}
                    </div>
                    {isActive ? (
                      <div className="task-row-progress">
                        <TaskProgress task={task} />
                      </div>
                    ) : null}
                  </div>
                </div>
                {!compact ? (
                  <div className="task-row-actions">
                    {control}

                    {task.kind !== "backtest_purge" &&
                    !isExperimentTask(task) &&
                    !isForwardTask(task) &&
                    !("weight_mode" in task.request) &&
                    !("formula_action" in task.request) ? (
                      <Button
                        type="link"
                        data-navigate="true"
                        onClick={(event) => {
                          event.stopPropagation();
                          navigate(paths.newResearch(task.id));
                        }}
                      >
                        复用配置
                      </Button>
                    ) : null}
                    {comparisonPrefill(task).request ? (
                      <Button
                        type="link"
                        data-navigate="true"
                        onClick={(event) => {
                          event.stopPropagation();
                          navigate(paths.newReturnComparison(task.id));
                        }}
                      >
                        用此配置新建对照
                      </Button>
                    ) : null}
                    <Button
                      type="link"
                      aria-expanded={detailOpen}
                      aria-controls={detailId}
                      onClick={(event) => {
                        event.stopPropagation();
                        toggleDetail(task.id);
                      }}
                    >
                      {detailOpen ? "收起详情" : "详情"}
                    </Button>
                    <ResultLinks task={task} actionButtons />
                  </div>
                ) : null}
              </div>
              {detailOpen ? (
                <div
                  id={detailId}
                  className={`task-row-detail${isFailureAccent ? " task-row-detail-failed" : ""}`}
                  onClick={(event) => event.stopPropagation()}
                >
                  <TaskDetail task={task} hideHeading={standalone} />
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
      {!compact && (paging?.total ?? tasks.length) > PAGE_SIZE ? (
        <Flex justify="end" style={{ marginTop: 12 }}>
          <Pagination
            current={activePage}
            pageSize={PAGE_SIZE}
            total={paging?.total ?? tasks.length}
            onChange={paging?.change ?? setPage}
            showSizeChanger={false}
          />
        </Flex>
      ) : null}
    </div>
  );
}
