import { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Descriptions,
  Drawer,
  Input,
  Pagination,
  Segmented,
  Space,
  Tag,
} from "antd";
import { ArrowRightOutlined, PlayCircleOutlined } from "@ant-design/icons";
import {
  lab,
  type LabCandidate,
  type LabGoal,
  type LabTask,
} from "../api/alphaLab";
import { formulaApi } from "../api/formulas";
import { describeError, newIdempotencyKey } from "../api/http";
import {
  focusNavigationHeading,
  paths,
  setSearch as setRouteSearch,
} from "../app/routes";
import { shortId } from "../app/taskActions";
import { useApiResource } from "../hooks/useApiResource";
import {
  AppLink,
  EmptyState,
  ErrorState,
  Loading,
  PageHeader,
  Section,
  TableScroll,
} from "../components/ui";
import AlphaLabFactorAnalysis from "./AlphaLabFactorAnalysis";
import { CandidateReport } from "./AlphaLabValidation";
import { ReselectArchive } from "./AlphaLabReview";
import { goals } from "./AlphaLabSettings";
import {
  backToFactorResearch,
  LabNavigation,
  portfolioUrl,
} from "./AlphaLabTraining";

export const pct = (value: number | null | undefined) =>
  value == null ? "—" : `${(100 * value).toFixed(2)}%`;
export const score = (value: number | null | undefined) =>
  value == null ? "—" : value.toFixed(3);
const PAGE = 15;
const runningValidation = (task?: LabTask | null) =>
  task?.status === "queued" || task?.status === "running";

export default function AlphaLabCandidates({
  id,
  candidateId,
}: {
  id: string;
  candidateId?: string | null;
}) {
  const [view, setView] = useState<LabGoal | "net" | "selected">("selected");
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [chosen, setChosen] = useState<string[] | null>(null);
  const [message, setMessage] = useState<{
    type: "success" | "error";
    text: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [submittingValidation, setSubmittingValidation] = useState(false);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [submittedValidation, setSubmittedValidation] =
    useState<LabTask | null>(null);
  const [pollValidations, setPollValidations] = useState(false);
  const submission = useRef<{ signature: string; key: string } | null>(null);
  const validationJobs = useApiResource(
    (signal) => lab.validationTasks(id, signal),
    [id],
    {
      pollMs: pollValidations ? 2500 : null,
    },
  );
  const model = useApiResource((signal) => lab.model(id, signal), [id]);
  const rows = useApiResource(
    (signal) =>
      lab.candidates(
        id,
        {
          goal: view === "selected" ? "net" : view,
          selected: view === "selected",
          offset: (page - 1) * PAGE,
          limit: PAGE,
          search,
        },
        signal,
      ),
    [id, view, page, search],
  );
  const selected = chosen ?? model.data?.selected_ids ?? [];
  const selectedWinners = selected.filter((formulaId) =>
    model.data?.selected_ids.includes(formulaId),
  );
  const jobs = validationJobs.data?.items ?? [];
  const latestJob =
    submittedValidation &&
    (!candidateId ||
      submittedValidation.request.candidate_ids?.includes(candidateId))
      ? (jobs.find((job) => job.id === submittedValidation.id) ??
        submittedValidation)
      : jobs.find(
          (job) =>
            !candidateId || job.request.candidate_ids?.includes(candidateId),
        );
  const validationActive =
    runningValidation(latestJob) || jobs.some(runningValidation);
  const finishedJobs = jobs
    .filter((job) => !runningValidation(job))
    .map((job) => job.id)
    .join(",");
  const detailJob =
    candidateId && latestJob?.request.candidate_ids?.includes(candidateId)
      ? latestJob
      : null;
  const requestedRun = candidateId
    ? detailJob?.result?.validation_runs?.[candidateId]
    : undefined;
  const linked = useApiResource(
    candidateId
      ? (signal) => lab.candidate(id, candidateId, signal, requestedRun)
      : null,
    [id, candidateId, requestedRun],
  );
  const detail = linked.data;
  const previousRun = detail
    ? (detail.validation_run_id ??
      model.data?.validation_runs?.[detail.formula_id])
    : undefined;
  const detailRun = detailJob ? requestedRun : previousRun;
  const detailValidationError =
    detail &&
    (latestJob?.result?.validation_failures?.[detail.formula_id] ??
      (!detailRun
        ? model.data?.validation_failures?.[detail.formula_id]
        : undefined));
  useEffect(() => setPollValidations(validationActive), [validationActive]);
  const { reload: reloadModel } = model;
  const { reload: reloadRows } = rows;
  useEffect(() => {
    if (finishedJobs) {
      reloadModel();
      reloadRows();
    }
  }, [finishedJobs, reloadModel, reloadRows]);
  const next =
    portfolioUrl(id) +
    "?" +
    new URLSearchParams([
      ["configure", "1"],
      ...(chosen ?? []).map((item) => ["factor", item]),
    ]).toString();
  const ready = model.data;
  const trainSelection = ready?.selection_policy === "train-only-v1";
  const detailCanValidate = !trainSelection || Boolean(detail?.selected_goal);
  const showTrainingMetrics = trainSelection && view !== "selected";

  async function startValidation(formulaIds: string[]) {
    if (submittingValidation || validationActive || !formulaIds.length) return;
    const orderedIds = [...formulaIds].sort();
    const signature = JSON.stringify([id, orderedIds]);
    if (submission.current?.signature !== signature) {
      submission.current = {
        signature,
        key: newIdempotencyKey("candidate-validation"),
      };
    }
    setSubmittingValidation(true);
    setValidationError(null);
    try {
      const task = await lab.validateCandidates(
        id,
        orderedIds,
        submission.current.key,
      );
      submission.current = null;
      setSubmittedValidation(task);
      validationJobs.reload();
    } catch (reason) {
      setValidationError(describeError(reason));
    } finally {
      setSubmittingValidation(false);
    }
  }

  const validationStatus = latestJob ? (
    <Alert
      showIcon
      type={
        latestJob.status === "succeeded"
          ? Object.keys(latestJob.result?.validation_failures ?? {}).length
            ? "warning"
            : "success"
          : latestJob.error
            ? "warning"
            : "info"
      }
      title={
        latestJob.status === "succeeded"
          ? `最近补跑 · 已关联 ${Object.keys(latestJob.result?.validation_runs ?? {}).length} / ${latestJob.request.candidate_ids?.length ?? 0} 条 Qlib 回测`
          : (latestJob.error ?? latestJob.message)
      }
      action={
        <AppLink
          to={paths.alphaCandidates(id, undefined, {
            validation: latestJob.id,
          })}
        >
          查看本批结果
        </AppLink>
      }
    />
  ) : null;
  async function save(row: LabCandidate) {
    setBusy(true);
    setMessage(null);
    try {
      const result = await formulaApi.save(
        {
          name: `AlphaGPT · ${row.selected_goal ? goals[row.selected_goal] : "候选"} · ${row.formula_id.slice(-6)}`,
          expression: row.expression,
        },
        newIdempotencyKey("alpha-candidate"),
      );
      setMessage({ type: "success", text: `已保存到公式库 · ${result.name}` });
    } catch (reason) {
      setMessage({ type: "error", text: describeError(reason) });
    } finally {
      setBusy(false);
    }
  }
  if (ready?.status === "paused")
    return (
      <>
        <PageHeader title="候选公式" back={backToFactorResearch} />
        <LabNavigation current="candidates" taskId={id} />
        <Alert
          type="info"
          title="训练已暂停，尚未完成选优。"
          action={<AppLink to={paths.alphaLabTraining(id)}>查看训练</AppLink>}
        />
      </>
    );
  return (
    <>
      <PageHeader
        title="候选公式"
        subtitle={
          ready
            ? `${ready.name} · ${shortId(id)} · 验证期 ${ready.plan.periods.validation.join(" 至 ")}`
            : undefined
        }
        back={backToFactorResearch}
        headingRef={focusNavigationHeading}
        extra={
          <Space wrap>
            {ready &&
              ["succeeded", "published"].includes(ready.status) &&
              ready.candidate_count > 0 && (
                <ReselectArchive model={ready} key={id} />
              )}
            {selected.length >= 2 && (
              <AppLink
                to={next}
                button={{ type: "primary", icon: <ArrowRightOutlined /> }}
                focusHeading
              >
                建立组合 · {selected.length} 条
              </AppLink>
            )}
          </Space>
        }
      />
      <LabNavigation current="candidates" taskId={id} model={id} />
      {model.error && (
        <ErrorState message={model.error} onRetry={model.reload} />
      )}
      {ready && (
        <div className="alpha-lab-metrics alpha-lab-candidate-stats">
          <div>
            <span>累计有效去重</span>
            <strong>{ready.candidate_count.toLocaleString()}</strong>
          </div>
          <div>
            <span>{trainSelection ? "训练段冻结" : "验证期入选"}</span>
            <strong>{ready.selected_ids.length}</strong>
          </div>
          <div>
            <span>本次选中</span>
            <strong>{selected.length}</strong>
          </div>
        </div>
      )}
      <Section
        title={trainSelection ? "训练段选优与验证结果" : "验证期公式榜单"}
        description={
          trainSelection
            ? "名单在训练段确定。验证段只测试冻结名单，验证失败的公式保留原位。"
            : "按指定风险指标排序。Rank IC 单列显示，选池规则使用验证期数据。"
        }
      >
        <div className="alpha-lab-toolbar">
          <Segmented
            value={view}
            onChange={(key) => {
              setView(key as typeof view);
              setPage(1);
            }}
            options={[
              { value: "selected", label: "已入池" },
              { value: "sharpe", label: "夏普" },
              { value: "volatility", label: "低波动" },
              { value: "drawdown", label: "低回撤" },
              { value: "net", label: "扣费净收益" },
            ]}
            aria-label="候选榜单"
          />
          <Input.Search
            aria-label="搜索公式"
            placeholder="搜索字段或公式"
            autoComplete="off"
            allowClear
            onSearch={(value) => {
              setSearch(value);
              setPage(1);
            }}
          />
          {view === "selected" && (
            <Button
              icon={<PlayCircleOutlined aria-hidden />}
              loading={submittingValidation}
              disabled={!selectedWinners.length || validationActive}
              onClick={() => void startValidation(selectedWinners)}
            >
              批量补跑单因子 Qlib · {selectedWinners.length} 条
            </Button>
          )}
        </div>
        {validationError && (
          <Alert showIcon type="error" title={validationError} />
        )}
        {validationJobs.error && (
          <ErrorState
            message={validationJobs.error}
            onRetry={validationJobs.reload}
          />
        )}
        {validationStatus}
        {rows.error && (
          <ErrorState message={rows.error} onRetry={rows.reload} />
        )}
        {rows.loading && <Loading rows={6} />}
        {rows.data && !rows.data.total && (
          <EmptyState title="此榜单没有符合条件的公式" />
        )}
        {rows.data && rows.data.total > 0 && (
          <>
            <TableScroll label="AlphaGPT 候选公式">
              <table className="data-table alpha-lab-table alpha-lab-formulas">
                <thead>
                  <tr>
                    <th>选中</th>
                    <th>公式</th>
                    <th>训练 Rank IC</th>
                    <th>验证 Rank IC</th>
                    <th>
                      {showTrainingMetrics
                        ? "训练扣费净收益"
                        : "验证扣费净收益"}
                    </th>
                    <th>{showTrainingMetrics ? "训练夏普" : "验证夏普"}</th>
                    <th>
                      {showTrainingMetrics ? "训练年化波动" : "验证年化波动"}
                    </th>
                    <th>
                      {showTrainingMetrics ? "训练最大回撤" : "验证最大回撤"}
                    </th>
                    {showTrainingMetrics ? null : <th>验证日均换手</th>}
                  </tr>
                </thead>
                <tbody>
                  {rows.data.items.map((item, index) => (
                    <tr key={item.formula_id}>
                      <td>
                        <Checkbox
                          aria-label={`选择公式 ${(page - 1) * PAGE + index + 1}`}
                          checked={selected.includes(item.formula_id)}
                          disabled={trainSelection && !item.selected_goal}
                          onChange={(event) =>
                            setChosen(
                              event.target.checked
                                ? [...selected, item.formula_id]
                                : selected.filter(
                                    (key) => key !== item.formula_id,
                                  ),
                            )
                          }
                        />
                      </td>
                      <td>
                        <button
                          type="button"
                          className="alpha-lab-expression"
                          onClick={() => {
                            setMessage(null);
                            setRouteSearch({ candidate: item.formula_id });
                          }}
                        >
                          <code>{item.expression}</code>
                        </button>
                        {item.selected_goal && (
                          <Tag>{goals[item.selected_goal]}</Tag>
                        )}
                        {!ready?.validation_runs?.[item.formula_id] &&
                          ready?.validation_failures?.[item.formula_id] && (
                            <Tag color="warning">验证未完成</Tag>
                          )}
                      </td>
                      <td>{score(item.training_rank_ic)}</td>
                      <td>{score(item.validation_rank_ic)}</td>
                      <td>
                        {pct(
                          showTrainingMetrics
                            ? item.selection_net
                            : item.validation_net,
                        )}
                      </td>
                      <td>
                        {score(
                          showTrainingMetrics
                            ? item.selection_sharpe
                            : item.sharpe,
                        )}
                      </td>
                      <td>
                        {pct(
                          showTrainingMetrics
                            ? item.selection_volatility
                            : item.volatility,
                        )}
                      </td>
                      <td>
                        {pct(
                          showTrainingMetrics
                            ? item.selection_drawdown
                            : item.drawdown,
                        )}
                      </td>
                      {showTrainingMetrics ? null : (
                        <td>{pct(item.turnover)}</td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableScroll>
            <div className="alpha-lab-pagination">
              <Pagination
                size="small"
                current={page}
                pageSize={PAGE}
                total={rows.data.total}
                showSizeChanger={false}
                onChange={setPage}
                showTotal={(total) => `${total.toLocaleString()} 条`}
              />
            </div>
          </>
        )}
        {ready?.source === "imported" && (
          <p className="alpha-lab-note">
            历史排序结果来自已保存的验证归档。— 表示该指标尚无可用记录。
          </p>
        )}
      </Section>
      <Drawer
        title="公式详情"
        open={Boolean(candidateId)}
        onClose={() => {
          setRouteSearch({ candidate: null });
        }}
        size="large"
      >
        {!detail && linked.error && (
          <ErrorState message={linked.error} onRetry={linked.reload} />
        )}
        {!detail && linked.loading && <Loading rows={4} />}
        {detail && (
          <>
            <pre className="alpha-lab-json">{detail.expression}</pre>
            <Descriptions
              size="small"
              items={[
                {
                  key: "first",
                  label: "首次出现",
                  children: detail.first_batch ?? "—",
                },
                {
                  key: "samples",
                  label: "累计抽样",
                  children: detail.sample_count,
                },
                {
                  key: "train",
                  label: "训练 Rank IC",
                  children: score(detail.training_rank_ic),
                },
                {
                  key: "valid",
                  label: "验证 Rank IC",
                  children: score(detail.validation_rank_ic),
                },
                {
                  key: "invested",
                  label: "验证平均持仓",
                  children: pct(detail.average_invested),
                },
                {
                  key: "net",
                  label: "验证扣费净收益",
                  children: pct(detail.validation_net),
                },
                {
                  key: "turnover",
                  label: "验证日均换手",
                  children: pct(detail.turnover),
                },
              ]}
            />
            {detail.original_validation && (
              <Space wrap size={12} className="alpha-lab-note">
                <Tag color="blue">单因子补跑</Tag>
                {detail.original_validation.failure ? (
                  <span>
                    原验证未完成 · {detail.original_validation.failure}
                  </span>
                ) : (
                  <span>
                    原验证净收益{" "}
                    {pct(detail.original_validation.validation_net)} · 日均换手{" "}
                    {pct(detail.original_validation.turnover)}
                  </span>
                )}
                {detail.original_validation.run_id &&
                  detail.original_validation.run_id !== detailRun && (
                    <AppLink
                      to={paths.backtest(detail.original_validation.run_id)}
                    >
                      原验证回测
                    </AppLink>
                  )}
              </Space>
            )}
            <Space
              orientation="vertical"
              size={8}
              style={{ marginTop: 12, width: "100%" }}
            >
              <Space wrap>
                <Button
                  icon={<PlayCircleOutlined aria-hidden />}
                  loading={submittingValidation}
                  disabled={!ready || validationActive || !detailCanValidate}
                  onClick={() => void startValidation([detail.formula_id])}
                >
                  补跑单因子 Qlib 回测
                </Button>
                {detailRun && (
                  <AppLink to={paths.backtest(detailRun)}>查看完整回测</AppLink>
                )}
                {previousRun && !detailRun && (
                  <AppLink to={paths.backtest(previousRun)}>
                    查看上次成功回测
                  </AppLink>
                )}
              </Space>
              {validationError && (
                <Alert showIcon type="error" title={validationError} />
              )}
              {detailValidationError && (
                <Alert showIcon type="warning" title={detailValidationError} />
              )}
              {latestJob?.request.candidate_ids?.includes(detail.formula_id) &&
                validationStatus}
            </Space>
            {previousRun && !detailRun ? (
              <p className="alpha-lab-note">
                本次尚无可用的成交记录，完成补跑后再核验可行性。
              </p>
            ) : detailCanValidate ? (
              <AlphaLabFactorAnalysis
                key={`${detail.formula_id}:${detailRun ?? "pending"}`}
                modelId={id}
                formulaId={detail.formula_id}
                runId={detailRun}
              />
            ) : (
              <p className="alpha-lab-note">
                该公式未进入冻结名单，验证段未运行。
              </p>
            )}
            {detailRun ? (
              <CandidateReport
                run={detailRun}
                formula={detail.formula_id}
                costMode={ready?.plan.backtest.cost_mode}
              />
            ) : (
              <p className="alpha-lab-note">
                补跑完成后，这里会显示该公式的净值、回撤、委托和成交。
              </p>
            )}
            <Space wrap>
              <Button loading={busy} onClick={() => void save(detail)}>
                保存到公式库
              </Button>
              <AppLink
                to={
                  "/factor-research/new?" +
                  new URLSearchParams({
                    mode: "mutation",
                    formula: detail.expression,
                    snapshot: ready?.plan.data.snapshot_id ?? "",
                  }).toString()
                }
              >
                带入因子研究
              </AppLink>
            </Space>
            {message && (
              <Alert
                showIcon
                type={message.type}
                title={message.text}
                style={{ marginTop: 16 }}
              />
            )}
          </>
        )}
      </Drawer>
    </>
  );
}
