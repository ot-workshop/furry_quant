import { PlusOutlined } from "@ant-design/icons";
import { Alert, Descriptions, Table, Tabs, type TableProps } from "antd";
import { useEffect, useRef, useState } from "react";
import {
  alphaModelApi,
  type AlphaModelJob,
  type AlphaSearchRequest,
} from "../api/alphaSearch";
import { describeError, newIdempotencyKey } from "../api/http";
import { focusNavigationHeading, navigate, paths } from "../app/routes";
import {
  AppLink,
  ErrorState,
  Loading,
  PageHeader,
  Resource,
  Section,
  StatusTag,
  TableScroll,
} from "../components/ui";
import { shortId } from "../app/taskActions";
import { useApiResource } from "../hooks/useApiResource";
import AlphaModelResults from "./AlphaModelResults";
import { AlphaRunStatus } from "./AlphaRunStatus";
import { AlphaForm } from "./AlphaSearchForm";
import { alphaReason } from "./AlphaSearchResults";
import { AlphaWorkspaceNav } from "./AlphaWorkspace";

const saved = (job: AlphaModelJob) =>
  Boolean(job.result?.alpha_model.checkpoint_sha256);

function ModelTable({
  jobs,
  checkpoints,
}: {
  jobs: AlphaModelJob[];
  checkpoints: boolean;
}) {
  const columns: TableProps<AlphaModelJob>["columns"] = [
    {
      title: checkpoints ? "模型版本" : "训练任务",
      render: (_, job) => (
        <AppLink to={paths.alphaModels(job.id)} focusHeading>
          查看 {job.id.slice(-8)}
        </AppLink>
      ),
    },
    { title: "数据集", render: (_, job) => job.request.parameters.snapshot_id },
    {
      title: "设备",
      render: (_, job) =>
        job.request.parameters.device === "cuda" ? "GPU" : "CPU",
    },
    {
      title: "状态",
      render: (_, job) => (
        <StatusTag
          status={job.status}
          label={
            saved(job) && job.status === "succeeded" ? "模型已保存" : undefined
          }
        />
      ),
    },
  ];
  if (checkpoints)
    columns.push({
      title: "操作",
      render: (_, job) => (
        <AppLink to={paths.alphaTrain(job.id)} focusHeading>
          续训
        </AppLink>
      ),
    });
  return (
    <TableScroll label={checkpoints ? "已保存模型列表" : "模型训练记录"}>
      <Table
        size="small"
        rowKey="id"
        dataSource={jobs}
        columns={columns}
        scroll={{ x: 600 }}
        pagination={
          jobs.length > 10 ? { pageSize: 10, showSizeChanger: false } : false
        }
        locale={{ emptyText: checkpoints ? "暂无已保存模型" : "暂无训练记录" }}
      />
    </TableScroll>
  );
}

export default function AlphaModelsPage({ taskId }: { taskId: string | null }) {
  if (taskId) return <ModelDetail id={taskId} />;
  return <ModelIndex />;
}

function ModelIndex() {
  const jobs = useApiResource(alphaModelApi.list, [], { pollMs: 5000 });
  return (
    <>
      <PageHeader
        title="Transformer 模型"
        headingRef={focusNavigationHeading}
        extra={
          <AppLink
            to={paths.alphaTrain()}
            button={{
              type: "primary",
              icon: <PlusOutlined aria-hidden="true" />,
            }}
            focusHeading
          >
            新建训练
          </AppLink>
        }
      />
      <AlphaWorkspaceNav active="models" />
      <Section title="模型与训练记录">
        <Resource state={jobs}>
          {({ items }) => (
            <Tabs
              items={[
                {
                  key: "checkpoints",
                  label: "已保存模型",
                  children: (
                    <ModelTable jobs={items.filter(saved)} checkpoints />
                  ),
                },
                {
                  key: "jobs",
                  label: "训练记录",
                  children: <ModelTable jobs={items} checkpoints={false} />,
                },
              ]}
            />
          )}
        </Resource>
      </Section>
    </>
  );
}

function ModelDetail({ id }: { id: string }) {
  const [terminal, setTerminal] = useState(false);
  const detail = useApiResource(
    (signal) => alphaModelApi.task(id, signal),
    [id],
    { pollMs: terminal ? null : 1800 },
  );
  const task = detail.data;
  useEffect(() => {
    if (task && task.status !== "queued" && task.status !== "running")
      setTerminal(true);
  }, [task]);
  const model = task?.result?.alpha_model;
  return (
    <>
      <PageHeader
        title={model?.checkpoint_sha256 ? "模型详情" : "Transformer 训练详情"}
        subtitle={<span title={id}>分折训练 · {shortId(id)}</span>}
        headingRef={focusNavigationHeading}
        back={{ to: paths.alphaWorkspace(), label: "返回因子筛选" }}
        extra={
          <>
            <AppLink to={paths.alphaModels()} focusHeading>
              历史模型列表
            </AppLink>
            {model?.checkpoint_sha256 && (
              <AppLink to={paths.alphaTrain(model.id)} button={{}} focusHeading>
                续训此模型
              </AppLink>
            )}
          </>
        }
      />
      {model?.checkpoint_sha256 ? (
        <AlphaModelResults model={model} error={task?.error} />
      ) : detail.error ? (
        <ErrorState message={detail.error} onRetry={detail.reload} />
      ) : task ? (
        <AlphaRunStatus
          title="训练任务"
          task={task}
          plan={task.request.parameters}
          error={task.error}
          actions={
            <AppLink to={paths.tasks(task.id)} button={{}}>
              任务中心
            </AppLink>
          }
        >
          <Descriptions size="small" column={{ xs: 1, sm: 2, md: 3 }}>
            <Descriptions.Item label="行情">
              {task.request.parameters.snapshot_id}
            </Descriptions.Item>
            <Descriptions.Item label="设备">
              {task.request.parameters.device === "cuda" ? "GPU" : "CPU"}
            </Descriptions.Item>
            {task.request.parameters.training && (
              <Descriptions.Item label="每折训练">
                {task.request.parameters.training.batch_size} 条／批 ×{" "}
                {task.request.parameters.training.updates_per_fold} 次{" · "}
                {task.request.parameters.training.reward === "net_return"
                  ? "扣费净收益"
                  : "Rank IC"}
              </Descriptions.Item>
            )}
          </Descriptions>
          {model &&
            Object.entries(model.skipped).map(([slot, reason]) => (
              <Alert key={slot} type="warning" title={alphaReason(reason)} />
            ))}
        </AlphaRunStatus>
      ) : (
        <Loading rows={3} />
      )}
    </>
  );
}

export function AlphaTrainingPage({ parentId }: { parentId: string | null }) {
  const parent = useApiResource(
    parentId ? (signal) => alphaModelApi.task(parentId, signal) : null,
    [parentId],
  );
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string>();
  const pending = useRef(false);
  const submission = useRef<{ body: string; key: string } | undefined>(
    undefined,
  );
  const task = parent.data;
  const canResume = !parentId || task?.result?.alpha_model.checkpoint_sha256;

  async function start(search: AlphaSearchRequest) {
    if (pending.current || !canResume) return;
    pending.current = true;
    setSubmitting(true);
    setError(undefined);
    const body = JSON.stringify(search);
    if (submission.current?.body !== body)
      submission.current = { body, key: newIdempotencyKey("alpha-model") };
    try {
      const queued = await alphaModelApi.start(
        search,
        parentId ?? undefined,
        submission.current.key,
      );
      navigate(paths.alphaModels(queued.id), { focusHeading: true });
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      pending.current = false;
      setSubmitting(false);
    }
  }

  return (
    <>
      <PageHeader
        title={parentId ? "续训 Transformer" : "新建 Transformer 训练"}
        back={{
          to: parentId ? paths.alphaModels(parentId) : paths.alphaModels(),
          label: parentId ? "父模型详情" : "Transformer 模型",
        }}
        headingRef={focusNavigationHeading}
      />
      {task && canResume && (
        <Alert
          type="info"
          title={"父模型 " + task.id.slice(-8)}
          description="本次训练从该模型的检查点继续，完成后保存新版本。"
        />
      )}
      {error && <Alert type="error" title={error} />}
      {parent.loading ? (
        <Loading rows={4} />
      ) : parent.error ? (
        <ErrorState message={parent.error} onRetry={parent.reload} />
      ) : canResume ? (
        <AlphaForm
          mode="transformer"
          trainingOnly
          workbench
          submitting={submitting}
          initial={task?.request.parameters}
          onSubmit={(request) => void start(request)}
        />
      ) : (
        <Alert type="error" title="这个任务没有可续训的模型检查点" />
      )}
    </>
  );
}
