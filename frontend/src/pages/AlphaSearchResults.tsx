import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  Alert,
  Button,
  Descriptions,
  Flex,
  Input,
  Table,
  Tabs,
  Tag,
  type TableProps,
} from "antd";
import type {
  AlphaCandidate,
  AlphaDiagnostics,
  AlphaFoldResult,
  AlphaHorizonResult,
  AlphaSearchResult,
  AlphaSelection,
} from "../api/alphaSearch";
import { expressionText, formulaApi, type SavedFormula } from "../api/formulas";
import { describeError, newIdempotencyKey } from "../api/http";
import { researchApi } from "../api/research";
import { paths, setSearch } from "../app/routes";
import { Disclosure } from "../components/Disclosure";
import {
  AppLink,
  EmptyState,
  ErrorState,
  Section,
  Signed,
  TableScroll,
} from "../components/ui";
import { rollingHorizon } from "../evaluation/evaluationReports";
import { useApiResource } from "../hooks/useApiResource";
import { formatNumber, formatPercent, REBALANCE_LABELS } from "../utils/format";
import { AlphaHoldoutCharts } from "./AlphaHoldoutCharts";
import { FormulaPreviewValues } from "./FormulaPreviewValues";
import "./alphaResearch.css";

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
const OPERATORS: Record<string, string> = {
  seed: "种子",
  smooth_parent: "变异 · 对父式做滚动平滑",
  replace_window: "变异 · 替换窗口",
  replace_operator: "变异 · 替换滚动算子",
  negate: "变异 · 反转方向",
  combine: "变异 · 组合父式",
  saved_transformer: "已训练 Transformer",
  transformer: "Transformer 提议",
};
const metric = (value: number | null | undefined) =>
  value == null ? "未计算" : formatNumber(value, 4);

const PHASES: Record<string, string> = {
  train: "训练",
  validation: "验证",
  test: "留出",
};

type SavedAction = (
  saved: SavedFormula,
  selection: AlphaSelection,
) => ReactNode;

export const alphaReason = (reason: string) => REASONS[reason] ?? reason;

function Outcome({ value }: { value: string }) {
  const color =
    value === "completed" || value === "selected"
      ? "success"
      : value === "failed"
        ? "error"
        : value === "partially_completed" || value === "no_qualified_candidate"
          ? "warning"
          : "default";
  return (
    <Tag variant="filled" color={color}>
      {STATES[value] ?? value}
    </Tag>
  );
}

function Diagnostics({ values }: { values: AlphaDiagnostics }) {
  return (
    <span>
      平均 Rank IC {metric(values.rank_ic.mean)} · IC {metric(values.ic.mean)} ·
      Rank IC IR {metric(values.rank_ic.ir)} · 有效日{" "}
      {values.rank_ic.valid_dates}
    </span>
  );
}

function validation(fold: AlphaFoldResult, id: string | null | undefined) {
  return id ? fold.validation?.[id] : undefined;
}

function score(value: number | null | undefined) {
  return <Signed value={value} format={(number) => number.toFixed(4)} />;
}

export function AlphaSearchResults({
  result,
  selectionTaskId,
  renderSaved,
  view,
}: {
  result: AlphaSearchResult;
  selectionTaskId: string;
  renderSaved?: SavedAction;
  view?: URLSearchParams;
}) {
  const [selection, setSelection] = useState(result.horizons[0]?.horizon_id);
  const requested = view ? (view.get("horizon") ?? "overview") : selection;
  const overview = result.horizons.length > 1;
  const active =
    result.horizons.some((horizon) => horizon.horizon_id === requested) ||
    (overview && requested === "overview")
      ? requested
      : result.horizons[0]?.horizon_id;
  const [openFold, setOpenFold] = useState<{ id: string; fold: number }>();

  function selectHorizon(id: string, fold?: number) {
    if (view) {
      setSearch({
        horizon: id === "overview" ? null : id,
        fold: fold ? String(fold) : null,
        view: null,
      });
    } else {
      setSelection(id);
      setOpenFold(fold ? { id, fold } : undefined);
    }
  }
  const sealed = result.holdout_state === "sealed";
  const appearances = new Map<string, Set<string>>();
  if (!sealed) {
    for (const horizon of result.horizons) {
      for (const fold of horizon.folds) {
        const id = fold.holdout?.backtest_id;
        if (!id) continue;
        const periods = appearances.get(id) ?? new Set();
        periods.add(horizon.horizon_id);
        appearances.set(id, periods);
      }
    }
  }
  const frequency = result.plan?.portfolio?.rebalance_frequency;
  return (
    <section aria-label="周期与折次结果" className="alpha-results">
      <Section
        title="周期与折次结果"
        extra={
          result.plan?.certification === "synthetic" ? (
            <Tag color="gold">合成样本</Tag>
          ) : undefined
        }
      >
        {result.plan?.certification === "unverified" && (
          <Alert type="info" title="历史行情可用时点未认证" />
        )}
        <Flex wrap gap="4px 16px" className="alpha-run-meta">
          <span>搜索 {formatNumber(result.usage.search_seconds, 1)} 秒</span>
          <span>提议 {result.usage.proposals} 次</span>
          {result.usage.model_calls > 0 && (
            <span>模型调用 {result.usage.model_calls} 次</span>
          )}
          {result.plan?.model_version && (
            <AppLink to={paths.alphaModels(result.plan.model_version)}>
              查看搜索模型
            </AppLink>
          )}
          {sealed && <Tag>留出已封存</Tag>}
        </Flex>
        {frequency && result.horizons.length > 1 && (
          <p className="formula-muted">
            周期用于计算预测标签。组合回测按冻结方案
            {REBALANCE_LABELS[frequency] ?? frequency}调仓。
          </p>
        )}
        <Tabs
          size="small"
          tabBarGutter={20}
          activeKey={active}
          onChange={(id) => selectHorizon(id)}
          items={[
            ...(overview
              ? [
                  {
                    key: "overview",
                    label: "周期总览",
                    children: (
                      <HorizonOverview result={result} open={selectHorizon} />
                    ),
                  },
                ]
              : []),
            ...result.horizons.map((horizon) => ({
              key: horizon.horizon_id,
              label: rollingHorizon(horizon.horizon_id),
              children: (
                <HorizonView
                  horizon={horizon}
                  visible={active === horizon.horizon_id}
                  sealed={sealed}
                  selectionTaskId={selectionTaskId}
                  renderSaved={renderSaved}
                  folds={result.plan?.folds}
                  appearances={appearances}
                  requestedFold={
                    view && active === horizon.horizon_id
                      ? view.get("fold")
                      : openFold?.id === horizon.horizon_id
                        ? String(openFold.fold)
                        : undefined
                  }
                  chart={
                    view && active === horizon.horizon_id
                      ? view.get("view") === "rank-ic"
                        ? "rank-ic"
                        : "equity"
                      : undefined
                  }
                  onFoldChange={
                    view
                      ? (fold) =>
                          setSearch({
                            horizon: horizon.horizon_id,
                            fold,
                            view: null,
                          })
                      : undefined
                  }
                  onChartChange={
                    view
                      ? (chart) =>
                          setSearch({ view: chart === "equity" ? null : chart })
                      : undefined
                  }
                />
              ),
            })),
          ]}
        />
      </Section>
      {result.cross_horizon?.length > 0 && (
        <CommonSampleResults result={result} />
      )}
    </section>
  );
}

function HorizonOverview({
  result,
  open,
}: {
  result: AlphaSearchResult;
  open: (id: string, fold: number) => void;
}) {
  const rows = result.horizons.flatMap((horizon) =>
    horizon.folds.map((fold) => ({ id: horizon.horizon_id, fold })),
  );
  const sealed = result.holdout_state === "sealed";
  return (
    <TableScroll label="各周期折次表现">
      <Table
        size="small"
        rowKey={({ id, fold }) => id + ":" + fold.fold}
        pagination={false}
        dataSource={rows}
        columns={[
          {
            title: "周期",
            render: (_, row) => (
              <Button
                type="link"
                size="small"
                aria-label={
                  rollingHorizon(row.id) + " · 第 " + row.fold.fold + " 折"
                }
                onClick={() => open(row.id, row.fold.fold)}
              >
                {rollingHorizon(row.id)}
              </Button>
            ),
          },
          { title: "折次", render: (_, row) => "第 " + row.fold.fold + " 折" },
          {
            title: "状态",
            render: (_, row) => <Outcome value={row.fold.status} />,
          },
          {
            title: "训练 Rank IC",
            align: "right",
            render: (_, row) =>
              score(
                row.fold.winner
                  ? row.fold.attempts?.find(
                      (candidate) => candidate.formula_id === row.fold.winner,
                    )?.training?.rank_ic.mean
                  : null,
              ),
          },
          {
            title: "验证 Rank IC",
            align: "right",
            render: (_, row) =>
              score(validation(row.fold, row.fold.winner)?.rank_ic.mean),
          },
          {
            title: "留出 Rank IC",
            align: "right",
            render: (_, row) =>
              score(sealed ? null : row.fold.holdout?.diagnostics.rank_ic.mean),
          },
          {
            title: "留出净收益",
            align: "right",
            render: (_, row) => (
              <Signed
                value={sealed ? null : row.fold.holdout?.metrics.total_return}
                format={formatPercent}
              />
            ),
          },
          {
            title: "留出日均换手",
            align: "right",
            render: (_, row) =>
              formatPercent(
                sealed ? null : row.fold.holdout?.metrics.avg_turnover,
              ),
          },
          {
            title: "最大回撤",
            align: "right",
            render: (_, row) =>
              formatPercent(
                sealed ? null : row.fold.holdout?.metrics.max_drawdown,
              ),
          },
          {
            title: "说明",
            render: (_, row) =>
              row.fold.reason ? alphaReason(row.fold.reason) : "—",
          },
        ]}
      />
    </TableScroll>
  );
}

function HorizonView({
  horizon,
  visible,
  sealed,
  selectionTaskId,
  renderSaved,
  folds,
  appearances,
  requestedFold,
  chart,
  onFoldChange,
  onChartChange,
}: {
  horizon: AlphaHorizonResult;
  visible: boolean;
  sealed: boolean;
  selectionTaskId: string;
  renderSaved?: SavedAction;
  folds: NonNullable<AlphaSearchResult["plan"]>["folds"];
  appearances: Map<string, Set<string>>;
  requestedFold?: string | null;
  chart?: "equity" | "rank-ic";
  onFoldChange?: (fold: string) => void;
  onChartChange?: (chart: string) => void;
}) {
  const [localFold, setSelected] = useState(
    String(horizon.folds[0]?.fold ?? ""),
  );
  const desired = requestedFold ?? localFold;
  const selected = horizon.folds.some((fold) => String(fold.fold) === desired)
    ? desired
    : String(horizon.folds[0]?.fold ?? "");
  return (
    <Flex vertical gap={12}>
      {(horizon.status !== "completed" || horizon.reason) && (
        <Flex align="center" wrap gap={8}>
          <Outcome value={horizon.status} />
          {horizon.reason && (
            <span className="formula-muted">{alphaReason(horizon.reason)}</span>
          )}
        </Flex>
      )}
      <Tabs
        size="small"
        className="alpha-fold-tabs"
        activeKey={selected}
        onChange={onFoldChange ?? setSelected}
        items={horizon.folds.map((fold) => ({
          key: String(fold.fold),
          label: "第 " + fold.fold + " 折",
          children: (
            <FoldResult
              fold={fold}
              window={folds?.[fold.fold - 1]}
              horizon={horizon.horizon_id}
              visible={visible && selected === String(fold.fold)}
              selectionTaskId={selectionTaskId}
              sealed={sealed}
              renderSaved={renderSaved}
              chart={selected === String(fold.fold) ? chart : undefined}
              onChartChange={onChartChange}
              sharedBacktests={[
                ...(appearances.get(fold.holdout?.backtest_id ?? "") ?? []),
              ].filter((item) => item !== horizon.horizon_id)}
            />
          ),
        }))}
      />
    </Flex>
  );
}

function FoldResult({
  fold,
  horizon,
  window,
  visible,
  selectionTaskId,
  sealed,
  renderSaved,
  sharedBacktests,
  chart,
  onChartChange,
}: {
  fold: AlphaFoldResult;
  horizon: string;
  window?: NonNullable<NonNullable<AlphaSearchResult["plan"]>["folds"]>[number];
  visible: boolean;
  selectionTaskId: string;
  sealed: boolean;
  renderSaved?: SavedAction;
  sharedBacktests: string[];
  chart?: "equity" | "rank-ic";
  onChartChange?: (chart: string) => void;
}) {
  const winner = fold.winner
    ? fold.attempts?.find((item) => item.formula_id === fold.winner)
    : undefined;
  const holdout = sealed ? null : fold.holdout;
  const periods = [
    { name: "训练", range: window?.train, diagnostics: winner?.training },
    {
      name: "验证",
      range: window?.validation,
      diagnostics: validation(fold, fold.winner),
    },
    { name: "留出", range: window?.test, diagnostics: holdout?.diagnostics },
  ];
  return (
    <Flex vertical gap={16} className="alpha-fold">
      <div className="alpha-fold-overview">
        <Flex justify="space-between" align="center" gap={8} wrap>
          <strong>{winner ? "入选公式" : "本折结果"}</strong>
          {fold.status !== "completed" && <Outcome value={fold.status} />}
        </Flex>
        {winner?.expression !== undefined && (
          <div className="alpha-winning-formula">
            <code>{expressionText(winner.expression)}</code>
          </div>
        )}
        <div className="alpha-rank-grid">
          {periods.map(({ name, range, diagnostics }) => (
            <div
              key={name}
              className="alpha-rank-stat"
              aria-label={name + "平均 Rank IC"}
            >
              <span>{name}平均 Rank IC</span>
              <strong>{score(diagnostics?.rank_ic.mean)}</strong>
              {diagnostics && (
                <small>
                  有效 {diagnostics.rank_ic.valid_dates} 日 · IR{" "}
                  {metric(diagnostics.rank_ic.ir)}
                </small>
              )}
              {range && <small>{range.join(" 至 ")}</small>}
            </div>
          ))}
        </div>
        {holdout && (
          <Descriptions
            size="small"
            column={{ xs: 1, sm: 2, md: 3 }}
            items={[
              {
                key: "return",
                label: "留出净收益",
                children: (
                  <Signed
                    value={holdout.metrics.total_return}
                    format={formatPercent}
                  />
                ),
              },
              {
                key: "drawdown",
                label: "最大回撤",
                children: formatPercent(holdout.metrics.max_drawdown),
              },
              {
                key: "trades",
                label: "成交笔数",
                children: formatNumber(holdout.metrics.trade_count, 0),
              },
              {
                key: "turnover",
                label: "日均换手",
                children: formatPercent(holdout.metrics.avg_turnover),
              },
            ]}
          />
        )}
        {fold.reason && (
          <p className="formula-muted">{alphaReason(fold.reason)}</p>
        )}
        {fold.message && <Alert type="warning" title={fold.message} />}
      </div>
      {holdout ? (
        <>
          {sharedBacktests.length > 0 && (
            <p className="formula-muted">
              与{sharedBacktests.map(rollingHorizon).join("、")}
              共用同一回测产物。各周期的 Rank IC 按各自标签计算。
            </p>
          )}
          <AlphaHoldoutCharts
            visible={visible}
            holdout={holdout}
            activeKey={chart}
            onChange={onChartChange}
          />
        </>
      ) : (
        <Alert
          type="info"
          title={sealed ? "留出已封存" : "本折没有留出回测"}
          description={
            sealed
              ? "在研究会话中评价封存区间后可查看曲线。"
              : fold.reason
                ? alphaReason(fold.reason)
                : undefined
          }
        />
      )}
      <Disclosure label="折次覆盖与训练记录">
        <FoldEvidence fold={fold} />
        {holdout && (
          <p>
            留出有效评分 {holdout.coverage.scored_stock_days} 个股票日 ·
            观察截止 {holdout.coverage.observation_cutoff}
          </p>
        )}
      </Disclosure>
      <CandidateTable {...{ fold, horizon, selectionTaskId, renderSaved }} />
    </Flex>
  );
}

function FoldEvidence({ fold }: { fold: AlphaFoldResult }) {
  const training = fold.training;
  return (
    <>
      {Object.entries(fold.coverage ?? {}).map(([phase, coverage]) => (
        <p key={phase}>
          {PHASES[phase] ?? phase} · {coverage.valid_signal_days} 个有效日 ·{" "}
          {coverage.retained}/{coverage.rows} 个有效股票日
        </p>
      ))}
      {training && (
        <p>
          {training.device_name ?? training.parameter_device} · 抽样{" "}
          {training.samples.toLocaleString("zh-CN")} 条 · 更新{" "}
          {training.optimizer_steps} / {training.updates_per_fold} 次 ·{" "}
          {training.reward_metric === "net_return"
            ? "扣费净收益奖励"
            : "Rank IC 奖励"}{" "}
          · 训练 {formatNumber(training.elapsed_seconds, 2)} 秒
          {training.gradient_device &&
            " · 梯度设备 " + training.gradient_device}
        </p>
      )}
      {training?.seeds && training.seeds.length > 0 && (
        <ul>
          {training.seeds.map((seed) => {
            const expression = fold.attempts?.find(
              (item) => item.formula_id === seed.formula_id,
            )?.expression;
            return (
              <li key={seed.formula_id}>
                <code>
                  {expression !== undefined
                    ? expressionText(expression)
                    : seed.formula_id}
                </code>
                {" · "}
                {training.reward_metric === "net_return"
                  ? `训练净收益 ${formatPercent(seed.training_reward)}`
                  : `训练 Rank IC ${metric(seed.training_reward)}`}{" "}
                · 被 {seed.used_in_samples.toLocaleString("zh-CN")}{" "}
                条采样公式使用
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}

function CandidateTable({
  fold,
  horizon,
  selectionTaskId,
  renderSaved,
}: {
  fold: AlphaFoldResult;
  horizon: string;
  selectionTaskId: string;
  renderSaved?: SavedAction;
}) {
  const candidates = fold.attempts ?? [];
  const rankColumn = (
    title: string,
    key: string,
    read: (item: AlphaCandidate) => AlphaDiagnostics | undefined,
  ) => ({
    title,
    key,
    align: "right" as const,
    width: 119,
    sorter: (a: AlphaCandidate, b: AlphaCandidate) =>
      (read(a)?.rank_ic.mean ?? -Infinity) -
        (read(b)?.rank_ic.mean ?? -Infinity) || 0,
    render: (_: unknown, item: AlphaCandidate) =>
      score(read(item)?.rank_ic.mean),
  });
  const columns: TableProps<AlphaCandidate>["columns"] = [
    {
      title: "公式",
      render: (_, item) =>
        item.expression === undefined ? (
          "—"
        ) : (
          <code className="alpha-result-expression">
            {expressionText(item.expression)}
          </code>
        ),
    },
    {
      title: "来源",
      width: 110,
      render: (_, item) =>
        item.operator ? (OPERATORS[item.operator] ?? item.operator) : "—",
    },
    {
      title: "状态",
      width: 104,
      render: (_, item) => (
        <Outcome
          value={
            item.formula_id && item.formula_id === fold.winner
              ? "selected"
              : (item.selection_status ?? item.status)
          }
        />
      ),
    },
    rankColumn("训练 Rank IC", "training", (item) => item.training),
    rankColumn("单独验证", "individual", (item) => item.validation_individual),
    fold.validation_metric === "net_return"
      ? {
          title: "验证扣费净收益",
          key: "validation-net-return",
          align: "right",
          width: 135,
          sorter: (a, b) =>
            (a.validation_net_return ?? -Infinity) -
              (b.validation_net_return ?? -Infinity) || 0,
          render: (_, item) => formatPercent(item.validation_net_return),
        }
      : rankColumn("共同样本验证", "validation", (item) =>
          validation(fold, item.formula_id),
        ),
  ];
  return (
    <Section title="候选公式与 Rank IC">
      {candidates.length ? (
        <TableScroll label="候选公式与 Rank IC">
          <Table
            size="small"
            rowKey="slot"
            tableLayout="fixed"
            scroll={{ x: 790 }}
            dataSource={candidates}
            pagination={
              candidates.length > 12
                ? { pageSize: 12, showSizeChanger: false }
                : false
            }
            columns={columns}
            expandable={{
              expandedRowRender: (candidate) => (
                <CandidateDetails
                  {...{ candidate, fold, renderSaved }}
                  selection={
                    candidate.formula_id
                      ? {
                          alpha_task_id: selectionTaskId,
                          horizon_id: horizon,
                          fold: fold.fold,
                          formula_id: candidate.formula_id,
                        }
                      : null
                  }
                />
              ),
              expandIcon: ({ expanded, onExpand, record }) => (
                <Button
                  type="link"
                  size="small"
                  aria-expanded={expanded}
                  aria-label={
                    (expanded ? "收起" : "展开") + "候选 " + record.slot
                  }
                  onClick={(event) => onExpand(record, event)}
                >
                  {expanded ? "收起" : "详情"}
                </Button>
              ),
            }}
          />
        </TableScroll>
      ) : (
        <EmptyState title="本折没有已评分候选" />
      )}
    </Section>
  );
}

function CandidateDetails({
  candidate,
  fold,
  selection,
  renderSaved,
}: {
  candidate: AlphaCandidate;
  fold: AlphaFoldResult;
  selection: AlphaSelection | null;
  renderSaved?: SavedAction;
}) {
  const evidence = candidate.model_evidence;
  const common = validation(fold, candidate.formula_id);
  return (
    <Flex vertical gap={8} className="alpha-candidate-evidence">
      <strong>候选 {candidate.slot}</strong>
      {candidate.reason && <span>{alphaReason(candidate.reason)}</span>}
      {candidate.message && <span>{candidate.message}</span>}
      {candidate.parent_id && (
        <span>
          父式版本 <code>{candidate.parent_id}</code>
        </span>
      )}
      {candidate.training && (
        <span>
          训练 · <Diagnostics values={candidate.training} />
        </span>
      )}
      {candidate.validation_individual && (
        <span>
          单独验证 · <Diagnostics values={candidate.validation_individual} />
        </span>
      )}
      {candidate.validation_net_return !== undefined && (
        <span>
          验证扣费净收益 {formatPercent(candidate.validation_net_return)}
        </span>
      )}
      {common && candidate.validation_net_return === undefined && (
        <span>
          共同样本验证 · <Diagnostics values={common} />
        </span>
      )}
      {evidence && (
        <Disclosure label="模型提议证据">
          <p>令牌 {evidence.tokens.join("、")}</p>
          {evidence.batch !== undefined && (
            <p>
              第 {evidence.batch} 批 · 训练奖励{" "}
              {evidence.reward_metric === "net_return"
                ? formatPercent(evidence.training_reward)
                : metric(evidence.training_reward)}
            </p>
          )}
          {evidence.updates_before !== undefined && (
            <p>提议前更新 {evidence.updates_before} 次</p>
          )}
          {evidence.feedback && (
            <p>
              训练奖励{" "}
              {evidence.feedback.reward === null
                ? "无有效奖励，施加惩罚"
                : metric(evidence.feedback.reward)}
              {" · "}策略梯度系数 {metric(evidence.feedback.advantage)}
              {" · "}反馈后累计更新 {evidence.feedback.updates} 次
            </p>
          )}
          <p>
            响应摘要 <code>{evidence.response_sha256}</code>
          </p>
        </Disclosure>
      )}
      {selection && candidate.can_preview && (
        <CandidateActions {...{ candidate, selection, renderSaved }} />
      )}
    </Flex>
  );
}

function CommonSampleResults({ result }: { result: AlphaSearchResult }) {
  return (
    <Section
      title="固定因子跨周期对照"
      description="同一折内按相同股票日计算平均 Rank IC"
    >
      <Tabs
        size="small"
        items={result.cross_horizon.map((fold) => ({
          key: String(fold.fold),
          label: "第 " + fold.fold + " 折",
          children: (
            <TableScroll label="相同股票日平均 Rank IC">
              <Table
                size="small"
                rowKey="formula_id"
                pagination={false}
                scroll={{ x: 640 }}
                dataSource={fold.candidates}
                columns={[
                  {
                    title: "公式",
                    render: (_, item) => (
                      <code className="alpha-result-expression">
                        {expressionText(item.expression)}
                      </code>
                    ),
                  },
                  ...Object.entries(fold.on_common_rows).map(
                    ([horizon, values]) => ({
                      title: rollingHorizon(horizon),
                      key: horizon,
                      align: "right" as const,
                      render: (
                        _: unknown,
                        item: (typeof fold.candidates)[number],
                      ) => score(values[item.formula_id]?.rank_ic.mean),
                    }),
                  ),
                ]}
              />
            </TableScroll>
          ),
        }))}
      />
    </Section>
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
    `自动因子 ${rollingHorizon(selection.horizon_id)} · 第 ${selection.fold} 折候选 ${candidate.slot}`,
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
