import { useRef, useState } from "react";
import {
  Alert,
  Button,
  Col,
  Descriptions,
  Form,
  Modal,
  Row,
  Space,
} from "antd";
import { PlayCircleOutlined } from "@ant-design/icons";
import { TrainingReview } from "./AlphaLabReview";
import { lab, type LabPlan, type LabPreflight } from "../api/alphaLab";
import { describeError, newIdempotencyKey } from "../api/http";
import { expressionText } from "../api/formulas";
import { seedsFromText } from "./AlphaSeedSources";
import { focusNavigationHeading, navigate } from "../app/routes";
import { shortId } from "../app/taskActions";
import { useApiResource } from "../hooks/useApiResource";
import { ErrorState, Loading, PageHeader, Section } from "../components/ui";
import { TrainingFields } from "./AlphaLabSettings";
import {
  trainUrl,
  backToFactorResearch,
  LabNavigation,
} from "./AlphaLabNavigation";

type TrainingForm = LabPlan & { seed_formulas?: string };
const PRESET_KEY = "furry-alpha-lab-preset-v2";

function parameters(plan: TrainingForm, constantCount: number) {
  const { architecture, training, data } = plan;
  if (!architecture?.layers?.length || !training || !data?.fields?.length)
    return null;
  const { width, outputs, layers } = architecture;
  if (
    !width ||
    !outputs ||
    layers.some(({ heads, neurons }) => !heads || !neurons || width % heads)
  )
    return null;
  const vocab =
    21 +
    data.fields.length +
    (training.vocabulary === "constants-v1" ? constantCount : 0);
  const router = Math.floor(width / 2);
  const blocks = layers.reduce(
    (count, { heads, neurons }) =>
      count +
      4 * width * width +
      7 * width +
      width / heads +
      3 * width * neurons +
      2 * neurons,
    0,
  );
  return (
    blocks +
    width * (vocab + training.max_tokens + 1) +
    width +
    outputs * (width + 1) * vocab +
    outputs +
    (width + 1) * router +
    (router + 1) * outputs +
    width +
    1 +
    width * (5 * data.fields.length + 1 + training.context_tokens)
  );
}

export function NewTraining({
  parent: explicitParent,
  seedModel,
  seedId,
  from,
}: {
  parent: string | null;
  seedModel?: string | null;
  seedId?: string | null;
  from?: string | null;
}) {
  const seed = useApiResource(
    seedModel && seedId
      ? async (signal) => {
          const [model, candidate] = await Promise.all([
            lab.model(seedModel, signal),
            lab.candidate(seedModel, seedId, signal),
          ]);
          return { ...model.plan, parent: null, seeds: [candidate.expression] };
        }
      : null,
    [seedModel, seedId],
  );
  const copied = useApiResource(
    from ? (signal) => lab.plan(from, signal) : null,
    [from],
  );
  const parent = explicitParent ?? copied.data?.parent ?? null;
  const options = useApiResource(lab.options, []);
  const original = useApiResource(
    parent ? (signal) => lab.model(parent, signal) : null,
    [parent],
  );
  const formRef = useRef<{ signature: string; key: string } | null>(null);
  const [form] = Form.useForm<TrainingForm>();
  const [presetSaved, setPresetSaved] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [review, setReview] = useState<{
    plan: LabPlan;
    key: string;
    data: LabPreflight;
  } | null>(null);
  const header = (
    <>
      <PageHeader
        title={parent ? "续训 AlphaGPT" : "新建 AlphaGPT 训练"}
        subtitle={
          from && copied.data
            ? "已载入任务 " + shortId(from) + " 的训练配置，请核对后提交。"
            : undefined
        }
        headingRef={focusNavigationHeading}
        back={backToFactorResearch}
      />
      {parent && (
        <LabNavigation
          current="continuation"
          taskId={parent}
          model={
            original.data?.status === "paused" ? undefined : original.data?.id
          }
        />
      )}
    </>
  );
  if (from && explicitParent)
    return <Alert type="error" title="请选择复用配置或续训中的一种方式" />;
  if (copied.error)
    return (
      <>
        {header}
        <ErrorState message={copied.error} onRetry={copied.reload} />
      </>
    );
  if (options.error || original.error)
    return (
      <>
        {header}
        <ErrorState
          message={options.error ?? original.error ?? ""}
          onRetry={options.error ? options.reload : original.reload}
        />
      </>
    );
  if (!options.data || (from && !copied.data) || (parent && !original.data))
    return (
      <>
        {header}
        <Loading rows={5} />
      </>
    );
  if (seedModel && (!seedId || parent || from || seed.error))
    return (
      <ErrorState
        message={seed.error ?? "请从指定候选公式重新进入新建训练。"}
      />
    );
  if (seedModel && !seed.data) return <Loading rows={5} />;
  const selected =
    seed.data ?? copied.data ?? original.data?.plan ?? options.data.defaults;
  const recordedTurnoverPenalty = selected.reward.turnover_penalty ?? 0;
  const initial: TrainingForm = {
    ...structuredClone(selected),
    training: {
      ...selected.training,
      vocabulary:
        parent || from
          ? (selected.training.vocabulary ?? "legacy")
          : options.data.defaults.training.vocabulary,
    },
    reward: {
      ...selected.reward,
      turnover_penalty:
        parent || from
          ? recordedTurnoverPenalty
          : (options.data.defaults.reward.turnover_penalty ?? 0),
    },
    parent,
    seed_formulas: selected.seeds.join("\n"),
  };
  if (parent && !from) initial.name = `${selected.name} · 续训`;
  const data = options.data;
  async function submit(values: TrainingForm) {
    const { seed_formulas, ...settings } = values;
    const plan: LabPlan = {
      ...settings,
      training: {
        ...settings.training,
        vocabulary: initial.training.vocabulary,
      },
      parent,
      seeds:
        seed_formulas === undefined
          ? selected.seeds
          : seedsFromText(seed_formulas).map(expressionText),
    };
    const signature = JSON.stringify(plan);
    const key =
      formRef.current?.signature === signature
        ? formRef.current.key
        : newIdempotencyKey("alpha-train");
    formRef.current = { signature, key };
    setBusy(true);
    setError("");
    try {
      setReview({ plan, key, data: await lab.preflight(plan) });
    } catch (reason) {
      setError(describeError(reason));
    } finally {
      setBusy(false);
    }
  }
  async function confirm() {
    if (!review || busy) return;
    setBusy(true);
    setError("");
    try {
      const task = await lab.start(review.plan, review.key);
      navigate(trainUrl(task.id), { focusHeading: true });
    } catch (reason) {
      setError(describeError(reason));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {header}
      <Modal
        title="核对训练计划"
        open={!!review}
        width={660}
        okText="确认提交训练"
        cancelText="返回修改"
        confirmLoading={busy}
        onCancel={() => setReview(null)}
        onOk={() => void confirm()}
      >
        {review && <TrainingReview review={review.data} />}
        {error && <Alert type="error" title={error} />}
      </Modal>
      <Form<TrainingForm>
        form={form}
        layout="vertical"
        autoComplete="off"
        initialValues={initial}
        onFinish={() => void submit(form.getFieldsValue(true) as TrainingForm)}
      >
        <Row gutter={[20, 20]}>
          <Col xs={24} xl={17}>
            <div className="alpha-lab-stack">
              <Form.Item
                noStyle
                shouldUpdate={(a, b) =>
                  a.data?.snapshot_id !== b.data?.snapshot_id
                }
              >
                {(form) => (
                  <TrainingFields
                    options={data}
                    locked={Boolean(parent)}
                    snapshotId={form.getFieldValue(["data", "snapshot_id"])}
                  />
                )}
              </Form.Item>
            </div>
          </Col>
          <Col xs={24} xl={7}>
            <div className="alpha-lab-sticky">
              <Section title="提交口径">
                <Form.Item noStyle shouldUpdate>
                  {(form) => {
                    const all = form.getFieldsValue(true) as TrainingForm;
                    const training = all.training;
                    const architecture = all.architecture;
                    return (
                      <Descriptions
                        column={1}
                        size="small"
                        items={[
                          {
                            key: "device",
                            label: "设备",
                            children:
                              training?.device === "cuda"
                                ? "GPU（CUDA）"
                                : "CPU",
                          },
                          {
                            key: "budget",
                            label: "抽样预算",
                            children: `${training?.batch_size ?? "—"} × ${training?.updates ?? "—"} 批`,
                          },
                          {
                            key: "architecture",
                            label: "架构",
                            children: `${architecture?.width ?? "—"} 宽 · ${architecture?.layers?.length ?? "—"} 层`,
                          },
                          {
                            key: "parameters",
                            label: "预计参数量",
                            children:
                              parameters(
                                {
                                  ...all,
                                  training: {
                                    ...all.training,
                                    vocabulary: initial.training.vocabulary,
                                  },
                                },
                                data.numeric_constants?.length ?? 0,
                              )?.toLocaleString() ?? "—",
                          },
                          {
                            key: "vocabulary",
                            label: "公式词表",
                            children:
                              initial.training.vocabulary === "constants-v1"
                                ? `行情与基本面字段 · 常数 ${(data.numeric_constants ?? []).join("、")}`
                                : "沿用原词表",
                          },
                          {
                            key: "universe",
                            label: "股票池",
                            children:
                              all.data?.codes?.length ||
                              data.snapshots.find(
                                (s) => s.id === all.data?.snapshot_id,
                              )?.codes.length ||
                              "—",
                          },
                          {
                            key: "turnover-penalty",
                            label: "日均换手率直接惩罚系数",
                            children: all.reward?.turnover_penalty ?? "—",
                          },
                          {
                            key: "accounting",
                            label: "成交",
                            children: "T 日信号 · 下一交易日开盘",
                          },
                        ]}
                      />
                    );
                  }}
                </Form.Item>
                {error && <Alert type="error" title={error} />}
                <Space wrap style={{ marginTop: 14 }}>
                  <Button
                    type="primary"
                    htmlType="submit"
                    icon={<PlayCircleOutlined />}
                    loading={busy}
                  >
                    预检并提交训练
                  </Button>
                  {!parent && (
                    <Form.Item noStyle shouldUpdate>
                      {(form) => (
                        <Button
                          onClick={() => {
                            form.resetFields();
                            form.setFieldsValue({
                              ...initial,
                              reward: {
                                ...initial.reward,
                                turnover_penalty: recordedTurnoverPenalty,
                              },
                            });
                          }}
                        >
                          恢复实验预设
                        </Button>
                      )}
                    </Form.Item>
                  )}
                </Space>
                {!parent && (
                  <Space wrap style={{ marginTop: 10 }}>
                    <Button
                      onClick={() => {
                        localStorage.setItem(
                          PRESET_KEY,
                          JSON.stringify(form.getFieldsValue(true)),
                        );
                        setPresetSaved(true);
                      }}
                    >
                      保存自定义预设
                    </Button>
                    <Button
                      onClick={() => {
                        const value = localStorage.getItem(PRESET_KEY);
                        if (value) {
                          const preset = JSON.parse(value) as TrainingForm;
                          form.setFieldsValue({
                            ...preset,
                            reward: {
                              ...preset.reward,
                              turnover_penalty:
                                preset.reward?.turnover_penalty ?? 0,
                            },
                          });
                        }
                      }}
                      disabled={
                        !presetSaved && !localStorage.getItem(PRESET_KEY)
                      }
                    >
                      载入自定义预设
                    </Button>
                  </Space>
                )}
              </Section>
            </div>
          </Col>
        </Row>
      </Form>
    </>
  );
}
