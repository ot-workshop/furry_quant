import { useEffect, useState } from "react";
import { Alert, Button, Descriptions } from "antd";
import {
  ALPHA_REWARD_LABELS,
  alphaModelApi,
  alphaSearchApi,
  type AlphaMode,
} from "../api/alphaSearch";
import { describeError } from "../api/http";
import { focusNavigationHeading, paths } from "../app/routes";
import { Disclosure } from "../components/Disclosure";
import { AppLink, ErrorState, Loading, PageHeader } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { AlphaRunStatus } from "./AlphaRunStatus";
import { AlphaSearchResults } from "./AlphaSearchResults";
import { trainingCandidates } from "./AlphaSeedSources";
import { ALPHA_MODES } from "./alphaModes";
import { AlphaForm } from "./AlphaSearchForm";

import "./alphaResearch.css";
export function alphaMode(value: string | null): AlphaMode | null {
  return value === "template" || value === "mutation" || value === "transformer"
    ? value
    : null;
}

export default function AlphaSearchPage({
  mode,
  modelId,
  seedRefs,
  prefilledSeeds,
  snapshotId,
  from,
}: {
  mode: AlphaMode;
  modelId: string | null;
  seedRefs: string[];
  prefilledSeeds?: string[];
  snapshotId?: string;
  from: string | null;
}) {
  const original = useApiResource(
    from ? (signal) => alphaSearchApi.task(from, signal) : null,
    [from],
  );
  const copied = original.data?.plan;
  const savedId = copied?.model_seeds?.model_id ?? modelId;
  const refs = copied?.model_seeds
    ? Object.entries(copied.model_seeds.segments).flatMap(([key, offsets]) =>
        offsets.map((index) => key + ":" + index),
      )
    : seedRefs;
  const saved = useApiResource(
    savedId ? (signal) => alphaModelApi.task(savedId, signal) : null,
    [savedId],
  );
  const model = saved.data?.result?.alpha_model;
  const chosen = model?.checkpoint_sha256
    ? trainingCandidates(model, refs)
    : [];
  const initial =
    copied ??
    (!refs.length && model?.checkpoint_sha256 && saved.data
      ? {
          ...saved.data.request.parameters,
          mode: "mutation" as const,
          model_version: model.id,
        }
      : undefined);
  return (
    <>
      <PageHeader
        title="新建筛选"
        headingRef={focusNavigationHeading}
        back={{
          to: from ? paths.alphaRun(from) : paths.alphaWorkspace(),
          label: from ? "原筛选任务" : "筛选任务",
        }}
      />
      {original.error ? (
        <ErrorState message={original.error} onRetry={original.reload} />
      ) : original.loading || saved.loading ? (
        <Loading rows={4} />
      ) : saved.error ? (
        <ErrorState message={saved.error} onRetry={saved.reload} />
      ) : refs.length > chosen.length ? (
        <Alert
          type="error"
          title="有训练候选无法读取"
          action={
            <AppLink to={paths.alphaNew()} button={{}}>
              打开空白配置
            </AppLink>
          }
        />
      ) : (
        <AlphaForm
          mode={initial?.mode ?? mode}
          initial={initial}
          preferredSnapshot={model?.snapshot_id ?? snapshotId}
          prefilledSeeds={prefilledSeeds}
          workbench
          trainingSeeds={
            model && chosen.length
              ? { modelId: model.id, candidates: chosen }
              : undefined
          }
        />
      )}
    </>
  );
}

export function AlphaTaskPage({
  id,
  search: view,
}: {
  id: string;
  search: URLSearchParams;
}) {
  const [terminal, setTerminal] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const result = useApiResource(
    (signal) => alphaSearchApi.task(id, signal),
    [id],
    {
      pollMs: terminal ? null : 1500,
      discardUnavailableData: true,
    },
  );
  const status = result.data?.task.status;
  useEffect(() => {
    if (status && status !== "queued" && status !== "running")
      setTerminal(true);
  }, [status]);
  const taskHeader = (
    <PageHeader
      title="筛选任务详情"
      subtitle={
        result.data &&
        ALPHA_MODES[result.data.plan.mode] +
          " · " +
          result.data.task.id.slice(-8)
      }
      headingRef={focusNavigationHeading}
      back={{ to: paths.alphaWorkspace(), label: "返回因子筛选" }}
      extra={
        result.data && (
          <AppLink
            to={paths.alphaNew({ from: result.data.task.id })}
            button={{}}
          >
            复制配置
          </AppLink>
        )
      }
    />
  );
  if (result.error || !result.data)
    return (
      <>
        {taskHeader}
        {result.error ? (
          <ErrorState message={result.error} onRetry={result.reload} />
        ) : (
          <Loading rows={5} />
        )}
      </>
    );
  const {
    plan,
    task,
    bindings,
    result: search,
    stop_requested: stopRequested,
  } = result.data;
  return (
    <>
      {taskHeader}
      <AlphaRunStatus
        title="搜索任务"
        task={task}
        plan={plan}
        showHorizons={!search}
        error={cancelError ?? task.error}
        actions={
          <>
            <AppLink to={paths.tasks(task.id)}>任务中心</AppLink>
            {search ? (
              <Button href={alphaSearchApi.download(task.id)}>下载结果</Button>
            ) : null}
            {!terminal ? (
              <Button
                loading={stopping}
                disabled={stopRequested}
                onClick={async () => {
                  setStopping(true);
                  setCancelError(null);
                  try {
                    await alphaSearchApi.stop(task.id);
                    result.reload();
                  } catch (failure) {
                    setCancelError(describeError(failure));
                  } finally {
                    setStopping(false);
                  }
                }}
              >
                {stopRequested ? "已请求停止" : "停止任务"}
              </Button>
            ) : null}
          </>
        }
      >
        <Disclosure label="冻结计划" className="alpha-frozen-plan">
          <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }}>
            <Descriptions.Item label="行情">
              {plan.snapshot_id}
            </Descriptions.Item>
            <Descriptions.Item label="采用快照">
              <code>{bindings.snapshot.data_version}</code>
            </Descriptions.Item>
            {bindings.financials && (
              <Descriptions.Item label="财务版本">
                <code>{bindings.financials.version}</code>
              </Descriptions.Item>
            )}
            <Descriptions.Item label="字段">
              {plan.fields.join("、")}
            </Descriptions.Item>
            <Descriptions.Item label="预算">
              每档每折 {plan.candidate_count} 条 / {plan.fold_seconds}{" "}
              秒，累计最多 {plan.total_seconds} 秒
            </Descriptions.Item>
            {plan.training && (
              <Descriptions.Item label="Transformer 训练">
                {plan.device === "cuda" ? "GPU" : "CPU"} · 每折{" "}
                {plan.training.batch_size} 条／批 ×{" "}
                {plan.training.updates_per_fold} 次{" · "}
                {ALPHA_REWARD_LABELS[plan.training.reward ?? "rank_ic"]}
              </Descriptions.Item>
            )}
          </Descriptions>
        </Disclosure>
      </AlphaRunStatus>
      {search ? (
        <AlphaSearchResults
          result={search}
          view={view}
          selectionTaskId={task.request.selection_task_id ?? task.id}
        />
      ) : task.status === "succeeded" ? (
        <ErrorState
          message="搜索已完成，结果暂不可读。"
          onRetry={result.reload}
        />
      ) : null}
    </>
  );
}
