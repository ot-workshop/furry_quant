import { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Col,
  Descriptions,
  Form,
  Modal,
  Progress,
  Row,
  Space,
  Tag,
} from "antd";
import { PlayCircleOutlined, PlusOutlined } from "@ant-design/icons";
import { TrainingReview } from "./AlphaLabReview";
import {
  lab,
  type LabModel,
  type LabPlan,
  type LabPreflight,
} from "../api/alphaLab";
import { describeError, newIdempotencyKey, query } from "../api/http";
import { expressionText } from "../api/formulas";
import { seedsFromText } from "./AlphaSeedSources";
import { focusNavigationHeading, navigate, paths } from "../app/routes";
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
import { Disclosure } from "../components/Disclosure";
import { TrainingFields } from "./AlphaLabSettings";

export const trainUrl = paths.alphaLabTraining;
export const candidatesUrl = paths.alphaCandidates;
export const portfolioUrl = paths.alphaPortfolio;
export const backToFactorResearch = {
  to: paths.alphaWorkspace(),
  label: "返回因子筛选",
};

export function LabNavigation({
  current,
  taskId,
  model,
}: {
  current: "training" | "continuation" | "candidates" | "portfolio";
  taskId?: string;
  model?: string;
}) {
  const target = (view: "candidates" | "portfolios", fallback: string) => {
    if (typeof window === "undefined") return fallback;
    const page = window.location.pathname + window.location.search;
    if (
      page.startsWith(fallback + "?") &&
      (new URLSearchParams(window.location.search).has("run") ||
        new URLSearchParams(window.location.search).has("validation"))
    )
      return page;
    const previous = window.history.state?.labTabs?.[view];
    return previous?.startsWith(fallback + "?") ? previous : fallback;
  };
  return (
    <nav className="alpha-lab-nav" aria-label="因子工作台流程">
      <AppLink
        to={trainUrl(taskId)}
        aria-current={
          current === "training"
            ? "page"
            : current === "continuation"
              ? "location"
              : undefined
        }
        focusHeading
      >
        训练与模型
      </AppLink>
      {model ? (
        <AppLink
          to={target("candidates", candidatesUrl(model))}
          aria-current={current === "candidates" ? "page" : undefined}
        >
          候选公式
        </AppLink>
      ) : (
        <span>候选公式</span>
      )}
      {model ? (
        <AppLink
          to={target("portfolios", portfolioUrl(model))}
          aria-current={current === "portfolio" ? "page" : undefined}
        >
          组合回测
        </AppLink>
      ) : (
        <span>组合回测</span>
      )}
    </nav>
  );
}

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
  const live = taskStatus === "queued" || taskStatus === "running";
  useEffect(() => {
    if (taskStatus && !live && !terminal) {
      setTerminal(true);
      if (task.data?.result?.alpha_lab_model === id) {
        model.reload();
        progress.reload();
      }
    }
  }, [
    id,
    taskStatus,
    live,
    terminal,
    task.data,
    model.reload,
    progress.reload,
  ]);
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

type TrainingForm = LabPlan & { seed_formulas?: string };
const PRESET_KEY = "furry-alpha-lab-preset-v1";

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
  from,
}: {
  parent: string | null;
  from?: string | null;
}) {
  const copied = useApiResource(
    from ? (signal) => lab.plan(from, signal) : null,
    [from],
  );
  const parent = explicitParent ?? copied.data?.parent ?? null;
  const options = useApiResource(lab.options, []);
  const models = useApiResource(lab.models, []);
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
  if (
    !options.data ||
    models.loading ||
    (from && !copied.data) ||
    (parent && !original.data)
  )
    return (
      <>
        {header}
        <Loading rows={5} />
      </>
    );
  const archived = models.data?.items.find(
    (item) => item.source === "imported",
  )?.plan;
  const selected =
    copied.data ?? original.data?.plan ?? archived ?? options.data.defaults;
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
