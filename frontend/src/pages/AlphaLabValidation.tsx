import { useEffect, useState } from "react";
import { Alert, Drawer, Space, Tabs, Tag } from "antd";
import { lab, type LabBacktest } from "../api/alphaLab";
import { api } from "../api/client";
import { paths, focusNavigationHeading, setSearch } from "../app/routes";
import {
  AppLink,
  ErrorState,
  Loading,
  PageHeader,
  Section,
  StatusTag,
  TableScroll,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { StoredBacktestCharts } from "../components/StoredBacktestCharts";
import { TradesPanel } from "../components/backtest";
import { backToFactorResearch, LabNavigation } from "./AlphaLabNavigation";
import { displayStatus, shortId } from "../app/taskActions";

export function CandidateReport({
  run,
  formula,
  costMode,
}: {
  run: string;
  formula: string;
  costMode?: LabBacktest["cost_mode"];
}) {
  return (
    <Tabs
      key={run}
      items={[
        {
          key: "charts",
          label: "回测图",
          children: (
            <StoredBacktestCharts id={run} group={`candidate-${formula}`} />
          ),
        },
        {
          key: "orders",
          label: "委托",
          children: (
            <TradesPanel runId={run} kind="orders" costMode={costMode} />
          ),
        },
        {
          key: "trades",
          label: "成交",
          children: <TradesPanel runId={run} costMode={costMode} />,
        },
      ]}
    />
  );
}

// A task receipt is immutable. Never resolve a historical link via the model's latest backfill.
export default function AlphaLabValidation({
  id,
  validation,
  run,
  formula,
}: {
  id: string;
  validation: string | null;
  run: string | null;
  formula: string | null;
}) {
  const [poll, setPoll] = useState(false);
  const receipt = useApiResource(
    async (signal) => {
      if (validation !== null) {
        if (!validation || run !== null) throw Error("补跑链接无效");
        const task = await lab.task(validation, signal);
        if (
          task.id !== validation ||
          task.request.formula_action !== "conditioned_alpha_validation" ||
          task.request.model_id !== id ||
          (task.result?.alpha_lab_model && task.result.alpha_lab_model !== id)
        )
          throw Error("补跑任务与模型不匹配");
        return {
          task,
          ids: task.request.candidate_ids ?? [],
          runs: task.result?.validation_runs ?? {},
          failures: task.result?.validation_failures ?? {},
        };
      }
      if (!run || !formula) throw Error("回测链接缺少原始公式或回测编号");
      const report = await api.backtest(run, signal);
      const source = report.formula_source;
      if (
        report.id !== run ||
        !source ||
        !("kind" in source) ||
        source.kind !== "candidate_validation" ||
        source.model_id !== id ||
        source.formula_id !== formula
      )
        throw Error("回测与原始候选公式不匹配");
      return {
        task: null,
        ids: [formula],
        runs: { [formula]: run },
        failures: {} as Record<string, string>,
      };
    },
    [id, validation, run, run ? formula : null],
    { pollMs: poll ? 2500 : null, discardUnavailableData: true },
  );
  const data = receipt.data;
  const task = data?.task;
  const active = task?.status === "running" || task?.status === "queued";
  useEffect(() => setPoll(active), [active]);
  const model = useApiResource((signal) => lab.model(id, signal), [id]);
  const selected = formula && data?.ids.includes(formula) ? formula : null;
  const candidate = useApiResource(
    selected ? (signal) => lab.candidate(id, selected, signal) : null,
    [id, selected],
  );
  const actual = selected ? data?.runs[selected] : undefined;
  const close = () =>
    validation
      ? setSearch({ candidate: null })
      : setSearch({ run: null, candidate: null });
  return (
    <>
      <PageHeader
        title={validation ? "单因子补跑结果" : "单因子回测"}
        headingRef={focusNavigationHeading}
        back={backToFactorResearch}
        subtitle={`${model.data?.name ?? "模型"} · ${shortId(id)}${validation ? " · 任务 " + shortId(validation) : ""}`}
        extra={
          validation && <AppLink to={paths.tasks(validation)}>任务详情</AppLink>
        }
      />
      <LabNavigation current="candidates" taskId={id} model={id} />
      {receipt.error ? (
        <ErrorState message={receipt.error} onRetry={receipt.reload} />
      ) : !data ? (
        <Loading rows={3} />
      ) : (
        <>
          <Section
            title={`本次结果 · ${data.ids.filter((key) => data.runs[key]).length} / ${data.ids.length} 条已关联`}
            extra={task && <StatusTag status={displayStatus(task)} />}
          >
            {task?.error && <Alert type="error" title={task.error} />}
            {active && <p role="status">{task.message}</p>}
            <TableScroll label="本次单因子回测">
              <table className="data-table alpha-lab-table validation-table">
                <thead>
                  <tr>
                    <th>公式</th>
                    <th>本次回测</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.ids.map((key, i) => (
                    <tr key={key}>
                      <td title={key}>
                        {i + 1} · {task?.expressions?.[key] ?? shortId(key)}
                      </td>
                      <td>
                        {data.runs[key] ??
                          data.failures[key] ??
                          (active ? "等待结果" : "本次无回测记录")}
                      </td>
                      <td>
                        <Space wrap={false}>
                          <AppLink
                            to={paths.alphaCandidates(
                              id,
                              key,
                              validation ? { validation } : { run: run! },
                            )}
                          >
                            公式详情
                          </AppLink>
                          {data.runs[key] && (
                            <AppLink to={paths.backtest(data.runs[key])}>
                              打开回测
                            </AppLink>
                          )}
                        </Space>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableScroll>
          </Section>
          {formula !== null && !selected && (
            <Alert type="error" title="该公式不属于本次回测" />
          )}
          <Drawer
            open={Boolean(selected)}
            title="公式详情"
            onClose={close}
            size="large"
            destroyOnHidden
          >
            {selected && (
              <>
                {candidate.error ? (
                  <ErrorState
                    message={candidate.error}
                    onRetry={candidate.reload}
                  />
                ) : candidate.data ? (
                  <pre className="alpha-lab-json">
                    {candidate.data.expression}
                  </pre>
                ) : (
                  <Loading rows={1} />
                )}
                <Space wrap>
                  <Tag>
                    {validation ? "补跑 " + shortId(validation) : "原始回测"}
                  </Tag>
                  {validation && (
                    <AppLink to={paths.tasks(validation)}>本次任务详情</AppLink>
                  )}
                  <AppLink to={paths.alphaCandidates(id, selected)}>
                    查看模型中的公式
                  </AppLink>
                </Space>
                {actual ? (
                  <>
                    <p>
                      <AppLink to={paths.backtest(actual)}>
                        查看完整回测
                      </AppLink>{" "}
                      · {actual}
                    </p>
                    <CandidateReport
                      run={actual}
                      formula={selected}
                      costMode={model.data?.plan.backtest.cost_mode}
                    />
                  </>
                ) : (
                  <p>
                    {data.failures[selected] ??
                      task?.error ??
                      (active ? task.message : "本次没有生成回测")}
                  </p>
                )}
              </>
            )}
          </Drawer>
        </>
      )}
    </>
  );
}
