import { useRef, useState } from "react";
import { Alert, Button, Descriptions, Form, Modal, Space, Tag } from "antd";
import { RedoOutlined } from "@ant-design/icons";
import {
  lab,
  type LabPlan,
  type LabModel,
  type LabPreflight,
} from "../api/alphaLab";
import { describeError, newIdempotencyKey } from "../api/http";
import { navigate, paths } from "../app/routes";
import { SelectionFields } from "./AlphaLabSettings";

export function ReselectArchive({ model }: { model: LabModel }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<{ signature: string; key: string } | null>(null);
  const [form] = Form.useForm<Pick<LabPlan, "selection">>();
  async function run({ selection }: Pick<LabPlan, "selection">) {
    if (busy) return;
    const signature = JSON.stringify([model.id, selection]);
    if (pending.current?.signature !== signature)
      pending.current = { signature, key: newIdempotencyKey("alpha-reselect") };
    setBusy(true);
    setError("");
    try {
      const task = await lab.reselect(model.id, selection, pending.current.key);
      pending.current = null;
      setOpen(false);
      navigate(paths.alphaLabTraining(task.id), { focusHeading: true });
    } catch (reason) {
      setError(describeError(reason));
    } finally {
      setBusy(false);
    }
  }
  const selection = model.plan.selection;
  return (
    <>
      <Button
        icon={<RedoOutlined />}
        onClick={() => {
          setError("");
          setOpen(true);
        }}
      >
        从档案重选
      </Button>
      <Modal
        open={open}
        title="从候选档案重新选优"
        width={740}
        destroyOnHidden
        onCancel={() => setOpen(false)}
        okText="新建重选任务"
        cancelText="取消"
        onOk={() => form.submit()}
        confirmLoading={busy}
      >
        <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
          <Alert
            showIcon
            type="info"
            title={
              model.candidate_count.toLocaleString() +
              " 条候选 · 不更新模型权重"
            }
            description={`沿用原股票池和费率。只用 ${model.plan.periods.train.join(" 至 ")} 的数据选优。冻结后逐条验证，失败不补位。另存结果，保留原档案。`}
          />
          <Form
            form={form}
            layout="vertical"
            preserve={false}
            autoComplete="off"
            initialValues={{
              selection: {
                ...selection,
                picks: Object.assign(
                  { sharpe: 0, volatility: 0, drawdown: 0 },
                  selection.picks,
                ),
              },
            }}
            onFinish={run}
          >
            <SelectionFields />
          </Form>
          {error && <Alert type="error" showIcon title={error} />}
        </Space>
      </Modal>
    </>
  );
}

export function TrainingReview({ review }: { review: LabPreflight }) {
  const names = { train: "训练", validation: "验证", holdout: "留出" } as const;
  return (
    <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
      <Descriptions
        size="small"
        column={1}
        items={[
          {
            key: "runtime",
            label: "运行环境",
            children: `${review.device} · PyTorch ${review.torch_version} · ${review.parameters.toLocaleString()} 参数 · 已有 ${review.updates} 次更新`,
          },
          {
            key: "budget",
            label: "预计采样",
            children: `${review.samples.toLocaleString()} 条 · ${review.anchors} 个锚点 · 约 ${review.stock_days.toLocaleString()} 个股交易日`,
          },
          {
            key: "account",
            label: "训练评分",
            children: review.fast_account
              ? "快速扣费账户，入选后用 Qlib 复核"
              : "标准账户，逐条评估可能较慢",
          },
          {
            key: "history",
            label: "预热历史",
            children: `已有 ${review.history} 日 · 上下文及种子需要 ${review.required_history} 日`,
          },
          ...Object.entries(review.periods).map(([key, range]) => ({
            key,
            label: names[key as keyof typeof names],
            children: `${range.first} 至 ${range.last} · ${range.days} 个交易日`,
          })),
        ]}
      />
      <div>训练段字段覆盖 · {review.stock_count} 只股票</div>
      <Space wrap>
        {Object.entries(review.fields).map(([name, ratio]) => (
          <Tag key={name}>
            {name} · {(ratio * 100).toFixed(1)}%
          </Tag>
        ))}
      </Space>
      {review.notices.length > 0 && (
        <Alert
          showIcon
          type="warning"
          title="请核对奖励和筛选条件"
          description={
            <ul>
              {review.notices.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          }
        />
      )}
    </Space>
  );
}
