import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Alert, Button, Card, Flex, Input } from "antd";
import type {
  AlphaCandidate,
  AlphaDiagnostics,
  AlphaFoldResult,
  AlphaHoldout,
  AlphaSearchResult,
  AlphaSelection,
} from "../api/alphaSearch";
import { expressionText, formulaApi, type SavedFormula } from "../api/formulas";
import { describeError, newIdempotencyKey } from "../api/http";
import { researchApi } from "../api/research";
import { paths } from "../app/routes";
import { AppLink, ErrorState } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { formatNumber, formatPercent } from "../utils/format";
import { FormulaPreviewValues } from "./FormulaPreviewValues";

const HORIZONS: Record<string, string> = {
  d1: "1 个交易日",
  d3: "3 个交易日",
  d5: "5 个交易日",
  w1_calendar: "自然一周",
  m1_calendar: "自然一月",
};
const STATES: Record<string, string> = {
  completed: "已完成",
  partially_completed: "部分完成",
  selected: "已选优",
  cancelled: "已停止",
  failed: "失败",
  evaluated: "已评估",
  no_qualified_candidate: "无合格候选",
  not_run: "未运行",
  rejected: "未通过",
  not_selected: "未入选",
};
const REASONS: Record<string, string> = {
  insufficient_mature_labels: "成熟标签不足",
  insufficient_training_coverage: "训练样本不足",
  insufficient_validation_coverage: "单独验证的有效 Rank IC 日期不足",
  insufficient_common_validation: "共同验证样本不足",
  no_qualified_validation_candidates: "没有候选通过单独验证",
  nonpositive_validation_rank_ic: "验证平均 Rank IC 未大于 0",
  insufficient_holdout_coverage: "留出样本不足",
  no_evaluated_candidates: "没有通过计算的候选",
  duplicate_formula: "与本折已有候选重复",
  invalid_candidate: "候选表达式无效",
  budget_exhausted: "达到折次时间预算",
  training_budget_exhausted: "Transformer 训练达到时间预算",
  total_budget_exhausted: "达到总时间预算",
  model_unavailable: "模型不可用",
  proposal_source_failed: "模型提议进程未能完成",
  held_out_execution_failed: "留出回测未能完成",
  cancelled: "用户请求停止",
};
const PHASES: Record<string, string> = {
  train: "训练",
  validation: "验证",
  test: "留出",
};
const OPERATORS: Record<string, string> = {
  seed: "种子",
  smooth_parent: "变异 · 对父式做滚动平滑",
  transformer: "Transformer 提议",
};
const metric = (value: number | null | undefined) =>
  value == null ? "未计算" : formatNumber(value, 4);

function Diagnostics({ values }: { values: AlphaDiagnostics }) {
  return (
    <span>
      ICIR {metric(values.ic.ir)} · Rank IC IR {metric(values.rank_ic.ir)} ·
      有效日 {values.rank_ic.valid_dates}
    </span>
  );
}

function Holdout({ values }: { values: AlphaHoldout }) {
  return (
    <div className="alpha-evidence-block">
      <strong>留出结果</strong>
      <p>
        <Diagnostics values={values.diagnostics} /> · 有效评分{" "}
        {values.coverage.scored_stock_days} 个股票日
      </p>
      <p>
        首次入场 {values.coverage.first_entry ?? "未记录"} · 最后退出{" "}
        {values.coverage.last_exit ?? "未记录"}
      </p>
      <p>
        观察截止 {values.coverage.observation_cutoff} · 最近标签成熟{" "}
        {values.coverage.last_maturity ?? "未记录"}
      </p>
      <p>
        净收益{" "}
        {values.metrics.total_return == null
          ? "未计算"
          : formatPercent(values.metrics.total_return)}{" "}
        · 最大回撤{" "}
        {values.metrics.max_drawdown == null
          ? "未计算"
          : formatPercent(values.metrics.max_drawdown)}{" "}
        · 成交 {values.metrics.trade_count ?? "未记录"} 笔 · 费用{" "}
        {metric(values.metrics.total_cost_amount)}
      </p>
      <Flex wrap gap={12}>
        <AppLink to={paths.evaluation(values.evaluation_id)}>查看评估</AppLink>
        <AppLink to={paths.backtest(values.backtest_id)}>
          查看净值和成交
        </AppLink>
      </Flex>
    </div>
  );
}

export function AlphaSearchResults({
  result,
  selectionTaskId,
  renderSaved,
}: {
  result: AlphaSearchResult;
  selectionTaskId: string;
  renderSaved?: (saved: SavedFormula, selection: AlphaSelection) => ReactNode;
}) {
  return (
    <>
      <p role="status">
        提议 {result.usage.proposals} 次 · 模型提议 {result.usage.model_calls}{" "}
        次 · 搜索 {result.usage.search_seconds} 秒。
        {result.holdout_state === "sealed" ? "本轮留出已封存。" : null}
      </p>
      {result.horizons.map((horizon) => (
        <Card
          key={horizon.horizon_id}
          title={HORIZONS[horizon.horizon_id] ?? horizon.horizon_id}
          extra={STATES[horizon.status]}
        >
          {horizon.reason ? (
            <p>{REASONS[horizon.reason] ?? horizon.reason}</p>
          ) : null}
          {horizon.folds.map((fold) => {
            const sealed = result.holdout_state === "sealed";
            const holdout = sealed ? null : fold.holdout;
            return (
              <div className="alpha-fold" key={fold.fold}>
                <FoldSummary fold={fold} holdout={holdout} sealed={sealed} />
                {fold.training ? (
                  <p>
                    {fold.training.device_name ??
                      fold.training.parameter_device}{" "}
                    · 抽样 {fold.training.samples.toLocaleString("zh-CN")} 条 ·
                    更新 {fold.training.optimizer_steps} /{" "}
                    {fold.training.updates_per_fold} 次 · 训练{" "}
                    {formatNumber(fold.training.elapsed_seconds, 2)} 秒
                    {fold.training.gradient_device
                      ? ` · 梯度设备 ${fold.training.gradient_device}`
                      : ""}
                  </p>
                ) : null}
                <details className="formula-search-evidence">
                  <summary>第 {fold.fold} 折详情</summary>
                  <FoldEvidence fold={fold} />
                  {fold.training?.seeds?.length ? (
                    <details>
                      <summary>种子参与训练记录</summary>
                      <ul>
                        {fold.training.seeds.map((seed, index) => {
                          const expression = fold.attempts?.find(
                            (candidate) =>
                              candidate.formula_id === seed.formula_id,
                          )?.expression;
                          return (
                            <li key={index}>
                              <code>
                                {expression
                                  ? expressionText(expression)
                                  : seed.formula_id}
                              </code>
                              {" · "}训练 Rank IC {metric(seed.training_reward)}
                              {" · "}被{" "}
                              {seed.used_in_samples.toLocaleString("zh-CN")}{" "}
                              条采样公式使用
                            </li>
                          );
                        })}
                      </ul>
                    </details>
                  ) : null}
                  {fold.attempts?.map((candidate) => {
                    const selection = candidate.formula_id
                      ? {
                          alpha_task_id: selectionTaskId,
                          horizon_id: horizon.horizon_id,
                          fold: fold.fold,
                          formula_id: candidate.formula_id,
                        }
                      : null;
                    return (
                      <div
                        key={candidate.slot}
                        className="alpha-evidence-block"
                      >
                        <strong>
                          候选 {candidate.slot} ·{" "}
                          {
                            STATES[
                              candidate.selection_status ?? candidate.status
                            ]
                          }
                        </strong>
                        {candidate.expression ? (
                          <pre className="formula-search-expression">
                            {expressionText(candidate.expression)}
                          </pre>
                        ) : null}
                        {candidate.operator ? (
                          <p>
                            {OPERATORS[candidate.operator] ??
                              candidate.operator}
                          </p>
                        ) : null}
                        {candidate.parent_id ? (
                          <p>
                            父式版本 <code>{candidate.parent_id}</code>
                          </p>
                        ) : null}
                        {candidate.model_evidence ? (
                          <details>
                            <summary>模型提议证据</summary>
                            <p>
                              令牌 {candidate.model_evidence.tokens.join("、")}
                            </p>
                            {candidate.model_evidence.batch ? (
                              <p>
                                来自第 {candidate.model_evidence.batch} 批 ·
                                训练奖励{" "}
                                {metric(
                                  candidate.model_evidence.training_reward,
                                )}
                              </p>
                            ) : null}
                            {candidate.model_evidence.updates_before !==
                            undefined ? (
                              <p>
                                本次提议使用已更新{" "}
                                {candidate.model_evidence.updates_before}{" "}
                                次的权重
                                {candidate.model_evidence.feedback
                                  ? `，反馈后累计更新 ${candidate.model_evidence.feedback.updates} 次`
                                  : ""}
                              </p>
                            ) : null}
                            {candidate.model_evidence.feedback ? (
                              <p>
                                训练奖励{" "}
                                {candidate.model_evidence.feedback.reward ===
                                null
                                  ? "无有效训练奖励，施加惩罚"
                                  : metric(
                                      candidate.model_evidence.feedback.reward,
                                    )}
                                {" · "}策略梯度系数{" "}
                                {metric(
                                  candidate.model_evidence.feedback.advantage,
                                )}
                              </p>
                            ) : null}
                            <p>
                              响应摘要{" "}
                              <code>
                                {candidate.model_evidence.response_sha256}
                              </code>
                            </p>
                          </details>
                        ) : null}
                        {candidate.reason ? (
                          <p>{REASONS[candidate.reason] ?? candidate.reason}</p>
                        ) : null}
                        {candidate.message ? <p>{candidate.message}</p> : null}
                        {candidate.training ? (
                          <p>
                            训练 <Diagnostics values={candidate.training} />
                          </p>
                        ) : null}
                        {candidate.validation_individual ? (
                          <p>
                            单独验证{" "}
                            <Diagnostics
                              values={candidate.validation_individual}
                            />
                          </p>
                        ) : null}
                        {candidate.formula_id &&
                        fold.validation?.[candidate.formula_id] ? (
                          <p>
                            {candidate.validation_individual
                              ? "共同样本验证"
                              : "验证"}{" "}
                            <Diagnostics
                              values={fold.validation[candidate.formula_id]}
                            />
                          </p>
                        ) : null}
                        {selection && candidate.can_preview ? (
                          <CandidateActions
                            candidate={candidate}
                            selection={selection}
                            renderSaved={renderSaved}
                          />
                        ) : null}
                      </div>
                    );
                  })}
                  {holdout ? <Holdout values={holdout} /> : null}
                </details>
              </div>
            );
          })}
        </Card>
      ))}
      {result.horizons.length > 1 && result.cross_horizon.length ? (
        <Card title="固定因子跨周期对照">
          {result.cross_horizon.map((fold) => (
            <details key={fold.fold} className="formula-search-evidence">
              <summary>第 {fold.fold} 折 · 相同股票日</summary>
              {fold.candidates.map(({ formula_id: id, expression }) => (
                <div key={id} className="alpha-evidence-block">
                  <pre className="formula-search-expression">
                    {expressionText(expression)}
                  </pre>
                  {Object.entries(fold.on_common_rows).map(
                    ([horizon, candidates]) =>
                      candidates[id] ? (
                        <p key={horizon}>
                          {HORIZONS[horizon] ?? horizon} ·{" "}
                          <Diagnostics values={candidates[id]} />
                        </p>
                      ) : null,
                  )}
                </div>
              ))}
            </details>
          ))}
        </Card>
      ) : null}
    </>
  );
}

function FoldSummary({
  fold,
  holdout,
  sealed,
}: {
  fold: AlphaFoldResult;
  holdout: AlphaHoldout | null | undefined;
  sealed: boolean;
}) {
  const winner = fold.winner
    ? fold.attempts?.find(
        (candidate) =>
          candidate.formula_id === fold.winner && candidate.expression,
      )?.expression
    : undefined;
  return (
    <Flex vertical gap={4}>
      <strong>
        第 {fold.fold} 折 · {STATES[fold.status] ?? fold.status}
      </strong>
      {fold.winner ? (
        <div>
          入选公式 {winner ? <code>{expressionText(winner)}</code> : "暂不可读"}
        </div>
      ) : null}
      {fold.reason ? <div>{REASONS[fold.reason] ?? fold.reason}</div> : null}
      {holdout ? (
        <Flex gap="4px 12px" wrap>
          <span>
            留出净收益{" "}
            {holdout.metrics.total_return == null
              ? "未计算"
              : formatPercent(holdout.metrics.total_return)}
          </span>
          <span>
            有效股票日 {formatNumber(holdout.coverage.scored_stock_days, 0)}
          </span>
        </Flex>
      ) : sealed && fold.winner ? (
        <div>留出尚未评估</div>
      ) : null}
    </Flex>
  );
}

function FoldEvidence({ fold }: { fold: AlphaFoldResult }) {
  return (
    <>
      {Object.entries(fold.coverage ?? {}).map(([phase, coverage]) => (
        <p key={phase}>
          {PHASES[phase] ?? phase} · {coverage.valid_signal_days} 个有效日 ·{" "}
          {coverage.retained}/{coverage.rows} 个有效股票日
        </p>
      ))}
    </>
  );
}

function CandidateActions({
  selection,
  candidate,
  renderSaved,
}: {
  selection: AlphaSelection;
  candidate: AlphaCandidate;
  renderSaved?: (saved: SavedFormula, selection: AlphaSelection) => ReactNode;
}) {
  const inputId = useId();
  const [previewId, setPreviewId] = useState<string>();
  const [name, setName] = useState(
    `自动因子 ${HORIZONS[selection.horizon_id] ?? selection.horizon_id} · 第 ${selection.fold} 折候选 ${candidate.slot}`,
  );
  const [saved, setSaved] = useState<SavedFormula>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const [terminal, setTerminal] = useState(false);
  const previewKey = useRef(newIdempotencyKey("alpha-preview"));
  const saveKey = useRef<{ body: string; key: string } | undefined>(undefined);
  const preview = useApiResource(
    previewId ? (signal) => researchApi.task(previewId, signal) : null,
    [previewId],
    { pollMs: terminal ? null : 1200 },
  );
  const task = preview.data;
  useEffect(() => {
    if (task && task.status !== "queued" && task.status !== "running")
      setTerminal(true);
  }, [task]);
  const values =
    task?.status === "succeeded" ? task.result?.formula_preview : undefined;

  async function run() {
    setPending(true);
    setError(undefined);
    if (terminal) previewKey.current = newIdempotencyKey("alpha-preview");
    try {
      const queued = await formulaApi.preview(selection, previewKey.current);
      setTerminal(false);
      setPreviewId(queued.id);
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      setPending(false);
    }
  }

  async function save() {
    if (!task || !values || !name.trim()) return;
    setPending(true);
    setError(undefined);
    const body = { ...selection, name, preview_task_id: task.id };
    const serial = JSON.stringify(body);
    if (saveKey.current?.body !== serial)
      saveKey.current = { body: serial, key: newIdempotencyKey("alpha-save") };
    try {
      setSaved(await formulaApi.save(body, saveKey.current.key));
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      setPending(false);
    }
  }

  return (
    <Flex vertical gap={8}>
      {!values ? (
        <Flex wrap gap={8}>
          <Button
            loading={pending}
            disabled={Boolean(previewId && !terminal)}
            onClick={() => void run()}
          >
            {previewId && terminal ? "重新试算" : "试算候选"}
          </Button>
        </Flex>
      ) : null}
      {preview.error ? (
        <ErrorState message={preview.error} onRetry={preview.reload} />
      ) : null}
      {task && !values ? (
        <p role="status">{task.error ?? task.message}</p>
      ) : null}
      {values ? (
        <>
          <FormulaPreviewValues preview={values} />
          {saved ? (
            <>
              <AppLink to={paths.formulas(saved.id, saved.revision)}>
                打开已保存公式
              </AppLink>
              {renderSaved?.(saved, selection)}
            </>
          ) : (
            <>
              <label htmlFor={inputId}>公式名称</label>
              <Input
                id={inputId}
                value={name}
                maxLength={80}
                onChange={(event) => setName(event.target.value)}
              />
              <Flex wrap gap={8}>
                <Button
                  type="primary"
                  loading={pending}
                  disabled={!name.trim()}
                  onClick={() => void save()}
                >
                  保存公式
                </Button>
              </Flex>
            </>
          )}
        </>
      ) : null}
      {error ? <Alert type="error" title={error} /> : null}
    </Flex>
  );
}
