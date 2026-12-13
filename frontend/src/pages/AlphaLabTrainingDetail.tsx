import { useEffect, useState } from "react";
import { Alert, Descriptions, Progress, Space, Tag } from "antd";
import { TrainingReview } from "./AlphaLabReview";
import { lab, type LabModel } from "../api/alphaLab";
import { query } from "../api/http";
import { focusNavigationHeading, paths } from "../app/routes";
import { displayStatus, shortId } from "../app/taskActions";
import { useApiResource } from "../hooks/useApiResource";
import {
  AppLink,
  ErrorState,
  PageHeader,
  Section,
  StatusTag,
  TableScroll,
} from "../components/ui";
import { TaskControl } from "../components/TaskControl";
import { Disclosure } from "../components/Disclosure";
import {
  trainUrl,
  candidatesUrl,
  backToFactorResearch,
  LabNavigation,
} from "./AlphaLabNavigation";

const dateRange = (days: readonly string[]) => days.join(" 至 ");

function ModelFacts({ model }: { model: LabModel }) {
  const plan = model.plan;
  return (
    <Descriptions
      size="small"
      column={{ xs: 1, sm: 2, lg: 3 }}
      items={[
        { key: "snapshot", label: "行情快照", children: plan.data.snapshot_id },
        {
          key: "finance",
          label: "财务版本",
          children: plan.data.financial_version ?? "—",
        },
        {
          key: "network",
          label: "模型",
          children: `宽度 ${plan.architecture.width} · ${plan.architecture.layers.length} 层 · ${model.runtime.parameters.toLocaleString()} 参数`,
        },
        {
          key: "train",
          label: "训练期",
          children: dateRange(plan.periods.train),
        },
        {
          key: "valid",
          label: "验证期",
          children: dateRange(plan.periods.validation),
        },
        {
          key: "test",
          label: "留出期",
          children: dateRange(plan.periods.holdout),
        },
      ]}
    />
  );
}
export function TrainingDetail({ id }: { id: string }) {
  const [terminal, setTerminal] = useState(false);
  const model = useApiResource((signal) => lab.model(id, signal), [id], {
    retryOnErrorMs: terminal ? null : 5000,
  });
  const progress = useApiResource((signal) => lab.progress(id, signal), [id], {
    pollMs: model.data || terminal ? null : 3000,
  });
  const task = useApiResource(
    model.data?.source === "imported" || model.data?.source === "reselected"
      ? null
      : (signal) => lab.task(id, signal),
    [id, model.data?.source],
    { pollMs: model.data || terminal ? null : 3000 },
  );
  const done = model.data?.runtime.updates ?? progress.data?.updates ?? 0;
  const target =
    progress.data?.target ?? task.data?.training_summary?.updates ?? done;
  const current = model.data;
  const reselected = current?.source === "reselected";
  const replayJob =
    task.data?.request.formula_action === "conditioned_alpha_reselect";
  const timings = current?.reselection_runtime ?? current?.runtime;
  const taskStatus = task.data?.status;
  const reloadModel = model.reload;
  const reloadProgress = progress.reload;
  const live = taskStatus === "queued" || taskStatus === "running";
  useEffect(() => {
    if (taskStatus && !live && !terminal) {
      setTerminal(true);
      if (task.data?.result?.alpha_lab_model === id) {
        reloadModel();
        reloadProgress();
      }
    }
  }, [id, taskStatus, live, terminal, task.data, reloadModel, reloadProgress]);
  if (
    (current && current.id !== id) ||
    (task.data &&
      (task.data.id !== id ||
        (!replayJob &&
          task.data.request.formula_action !== "conditioned_alpha_training")))
  )
    return (
      <>
        <PageHeader title="训练详情" back={backToFactorResearch} />
        <Alert
          type="error"
          title="链接与训练任务不匹配，请从任务中心重新打开。"
        />
      </>
    );
  const paused =
    current?.status === "paused" ||
    (task.data && displayStatus(task.data) === "paused");
  const meta = task.data?.training_summary;
  return (
    <>
      <PageHeader
        title={
          current?.name ?? task.data?.request.name ?? "Transformer 训练详情"
        }
        subtitle={
          <span title={id}>
            {reselected || replayJob ? "归档重选" : "联合训练"} ·{" "}
            {id.startsWith("task-") ? shortId(id) : id}
          </span>
        }
        headingRef={focusNavigationHeading}
        back={backToFactorResearch}
        extra={
          <Space wrap>
            {live && !current && !replayJob && task.data && (
              <TaskControl task={task.data} reload={task.reload} />
            )}
            {current?.checkpoint_sha256 && (
              <AppLink
                to={trainUrl("new") + query({ parent: id })}
                button={{ type: "default" }}
              >
                续训
              </AppLink>
            )}
            {!live &&
              !replayJob &&
              task.data &&
              !current &&
              !task.data.result?.alpha_lab_model && (
                <AppLink to={paths.reuseTraining(id)} button={{}}>
                  复用配置
                </AppLink>
              )}
            {!paused && current?.candidate_count ? (
              <AppLink to={candidatesUrl(id)} button={{ type: "primary" }}>
                查看候选
              </AppLink>
            ) : null}
          </Space>
        }
      />
      <LabNavigation
        current="training"
        taskId={id}
        model={paused ? undefined : current?.id}
      />
      {paused && (
        <Alert
          type="info"
          showIcon
          title={
            current?.checkpoint_sha256
              ? "训练已暂停，检查点已保存。续训完成选优后可查看入池公式。"
              : "训练已暂停，尚未生成可续训的检查点。"
          }
        />
      )}
      {task.data?.error && (
        <Alert type="error" title={task.data.error} showIcon />
      )}
      {!current && !task.data && task.error && !task.loading && (
        <ErrorState message={task.error} onRetry={task.reload} />
      )}
      {!current && task.data?.result?.alpha_lab_model === id && model.error && (
        <ErrorState message={model.error} onRetry={model.reload} />
      )}
      <Section
        title={
          reselected ? "归档重选结果" : replayJob ? "重选进度" : "训练进度"
        }
        extra={
          current?.source === "imported" ? (
            <Tag color="blue">已导入实测</Tag>
          ) : (
            task.data && <StatusTag status={displayStatus(task.data)} />
          )
        }
      >
        {replayJob && !current ? (
          <p role="status">{task.data?.message || "等待重选"}</p>
        ) : reselected ? (
          <>
            <p>
              复用 {current.candidate_count.toLocaleString()} 条归档公式 · 冻结{" "}
              {current.selected_ids.length} 条 · 验证报告{" "}
              {Object.keys(current.validation_runs ?? {}).length} 份
            </p>
            <p>
              训练段通过初筛{" "}
              {current.selection_eligible?.toLocaleString() ?? "—"} 条 ·
              最低仓位{" "}
              {((current.plan.selection.minimum_invested ?? 0) * 100).toFixed(
                0,
              )}
              % · 最低扣费净收益{" "}
              {current.plan.selection.minimum_net == null
                ? "不限"
                : (current.plan.selection.minimum_net * 100).toFixed(1) + "%"}
            </p>
            {current.selection_source && (
              <AppLink to={trainUrl(current.selection_source)}>
                查看来源档案
              </AppLink>
            )}
          </>
        ) : (
          <>
            <Progress
              percent={target ? Math.round((100 * done) / target) : 0}
            />
            {live && task.data?.message && (
              <p role="status">{task.data.message}</p>
            )}
            <p>
              {done} / {target || "—"} 批 ·{" "}
              {current?.candidate_count ?? progress.data?.candidate_count ?? 0}{" "}
              条有效去重公式
            </p>
          </>
        )}
        {timings?.total_seconds !== undefined && (
          <Descriptions
            size="small"
            column={{ xs: 1, sm: 2, lg: 4 }}
            items={[
              {
                key: "prepare",
                label: "准备",
                children: timings.preparation_seconds?.toFixed(1) + " 秒",
              },
              ...(!reselected && current?.runtime.model_seconds != null
                ? [
                    {
                      key: "model",
                      label: "模型批次与种子",
                      children:
                        current.runtime.model_seconds.toFixed(1) + " 秒",
                    },
                  ]
                : []),
              {
                key: "select",
                label: "训练段选优",
                children: timings.selection_seconds?.toFixed(1) + " 秒",
              },
              {
                key: "validation",
                label: "冻结后验证",
                children: timings.validation_seconds?.toFixed(1) + " 秒",
              },
            ]}
          />
        )}
        {current?.preflight && (
          <Disclosure label="训练前检查">
            <TrainingReview review={current.preflight} />
          </Disclosure>
        )}
        {current && !reselected && (
          <>
            <ModelFacts model={current} />
            <p>
              {current.runtime.gpu ?? current.runtime.device} ·{" "}
              {timings?.total_seconds != null ? "总耗时 " : "历史训练及评估 "}
              {Math.round(
                timings?.total_seconds ?? current.runtime.training_seconds,
              )}{" "}
              秒
            </p>
            <Disclosure label="冻结参数与检查点">
              <pre className="alpha-lab-json">
                {JSON.stringify(
                  {
                    upstream: current.upstream,
                    checkpoint_sha256: current.checkpoint_sha256,
                    reward: current.plan.reward,
                    architecture: current.plan.architecture,
                    training: current.plan.training,
                    backtest: current.plan.backtest,
                  },
                  null,
                  2,
                )}
              </pre>
            </Disclosure>
          </>
        )}
        {!current && meta && (
          <Descriptions
            size="small"
            column={{ xs: 1, md: 2 }}
            items={[
              {
                key: "snapshot",
                label: "股票池",
                children: meta.snapshot_id + " · " + meta.stock_count + " 只",
              },
              {
                key: "batch",
                label: "预算",
                children:
                  (meta.device === "cuda" ? "GPU" : "CPU") +
                  " · " +
                  meta.batch_size +
                  " 条 × " +
                  meta.updates +
                  " 批",
              },
              {
                key: "train",
                label: "训练期",
                children: meta.train.join(" 至 "),
              },
              {
                key: "validation",
                label: "验证期",
                children: meta.validation.join(" 至 "),
              },
            ]}
          />
        )}
        {!current && !live && task.data?.message && <p>{task.data.message}</p>}
      </Section>
      {progress.data?.batches.length ? (
        <Section title="GPU／CPU 更新记录">
          <TableScroll label="批次更新记录">
            <table className="data-table alpha-lab-table">
              <thead>
                <tr>
                  <th>批次</th>
                  <th>策略损失</th>
                  <th>公式熵</th>
                  <th>去重抽样</th>
                </tr>
              </thead>
              <tbody>
                {progress.data.batches
                  .slice(-5)
                  .reverse()
                  .map((row, index) => (
                    <tr key={row.updates ?? index}>
                      <td>{row.updates ?? "—"}</td>
                      <td>{row.loss?.toFixed(4) ?? "—"}</td>
                      <td>
                        {(row.entropy ?? row.mean_formula_entropy)?.toFixed(
                          4,
                        ) ?? "—"}
                      </td>
                      <td>{row.unique_token_rows ?? "—"}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </TableScroll>
        </Section>
      ) : null}
    </>
  );
}
