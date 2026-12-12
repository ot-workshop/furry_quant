import { App, Button, Popconfirm } from "antd";
import { lab, type LabTask } from "../api/alphaLab";
import { researchApi, type ResearchTask } from "../api/research";
import { describeError } from "../api/http";
import { taskKind } from "../app/taskActions";

export function TaskControl({
  task,
  reload,
  compact = false,
}: {
  task: ResearchTask | LabTask;
  reload: () => void;
  compact?: boolean;
}) {
  const { message } = App.useApp();
  const queued = task.status === "queued";
  const training = taskKind(task) === "conditioned_alpha_training";
  if (!queued && !(training && task.status === "running")) return null;
  async function confirm() {
    try {
      if (queued) await researchApi.cancel(task.id);
      else await lab.pause(task.id);
      message.success(queued ? "已取消排队任务" : "已请求保存并暂停");
    } catch (error) {
      message.error(describeError(error));
    } finally {
      reload();
    }
  }
  return (
    <Popconfirm
      title={queued ? "取消这个排队任务？" : "保存检查点并暂停本次训练？"}
      onConfirm={confirm}
    >
      <Button type="link" size={compact ? "small" : undefined} danger={queued}>
        {queued ? (training ? "取消排队" : "取消") : "保存并暂停"}
      </Button>
    </Popconfirm>
  );
}
