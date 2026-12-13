import { useEffect, useRef, useState, type FocusEvent } from "react";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Dropdown,
  Flex,
  Statistic,
  Tabs,
  Tag,
  Typography,
} from "antd";
import { DownloadOutlined, DownOutlined } from "@ant-design/icons";
import {
  BACKTEST_STATES,
  loadBacktestLifecycle,
  type BacktestLifecycleReceipt,
} from "../api/backtestLifecycle";
import { api } from "../api/client";
import { trainingDestination } from "../research/trainingDraft";
import { describeError } from "../api/http";
import { expressionText } from "../api/formulas";
import { navigate, paths } from "../app/routes";
import { TemporalAuditPanel } from "../components/audit";
import { FormulaArtifactSource } from "../components/FormulaArtifactSource";
import { BacktestLifecyclePanel } from "../components/BacktestLifecyclePanel";
import { AllocationResult } from "../components/AllocationResult";

import { UniversePanel } from "../components/UniversePanel";
import {
  CostsPanel,
  EventsPanel,
  IndustryPanel,
  PerformancePanel,
  PositionsPanel,
  TradesPanel,
} from "../components/backtest";
import { DrawdownChart, EquityChart } from "../components/charts";
import {
  AppLink,
  EmptyState,
  ErrorState,
  Loading,
  MonoId,
  Notes,
  PageHeader,
  Section,
  StatusTag,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import type { BacktestDetail } from "../types";
import { positionDates } from "./backtestDates";
import {
  factorConfigLabel,
  formatDateTime,
  formatMetricValue,
  formatWeight,
  metricLabel,
  REBALANCE_LABELS,
  SIGNED_METRICS,
  toTextList,
} from "../utils/format";

const KPIS = [
  "total_return",
  "annualized_return",
  "excess_return",
  "max_drawdown",
  "sharpe_ratio",
  "total_cost_amount",
];

export default function BacktestDetailPage({
  id,
  tab,
}: {
  id: string;
  tab: string;
}) {
  const [transferring, setTransferring] = useState(false);
  const [transferError, setTransferError] = useState("");
  async function reuseCandidate(modelId: string, formulaId: string) {
    setTransferring(true);
    setTransferError("");
    try {
      navigate(await trainingDestination(modelId, [formulaId], "research"));
    } catch (error) {
      setTransferError(describeError(error));
    } finally {
      setTransferring(false);
    }
  }
  const lifecycle = useApiResource(
    (signal) => loadBacktestLifecycle(id, signal),
    [id],
    {
      discardUnavailableData: true,
    },
  );
  const [receipt, setReceipt] = useState<BacktestLifecycleReceipt | null>(null);
  const current = lifecycle.data;
  const record =
    current && receipt?.run_id === id && receipt.version > current.version
      ? { ...current, ...receipt, retention_elapsed: false }
      : current;
  const lifecycleReload = lifecycle.reload;
  const purging = record?.state === "purging";
  useEffect(() => {
    if (!purging) return;
    const timer = window.setInterval(lifecycleReload, 2000);
    return () => window.clearInterval(timer);
  }, [purging, lifecycleReload]);
  const hidden = Boolean(record && record.state !== "active");
  const detail = useApiResource(
    hidden ? null : (signal) => api.backtest(id, signal),
    [id, hidden],
    {
      discardUnavailableData: true,
    },
  );
  const equity = useApiResource(
    hidden ? null : (signal) => api.equity(id, signal),
    [id, hidden],
    {
      discardUnavailableData: true,
    },
  );
  const [positionDate, setPositionDate] = useState<string | null>(null);
  const heading = useRef<HTMLElement>(null);
  const pendingFocus = useRef(false);
  useEffect(() => {
    if (pendingFocus.current && heading.current) {
      pendingFocus.current = false;
      heading.current.focus();
    }
  }, [record?.state, record?.version, detail.data]);
  function reload() {
    lifecycle.reload();
    detail.reload();
    equity.reload();
  }
  const management = record ? (
    <BacktestLifecyclePanel
      key={id}
      record={record}
      refreshing={lifecycle.refreshing}
      reload={reload}
      onChanged={(next) => {
        pendingFocus.current = true;
        setReceipt(next);
        reload();
      }}
    />
  ) : null;

  if (hidden && record)
    return (
      <>
        <PageHeader
          headingRef={heading}
          title={record.name ?? id}
          back={{ to: paths.backtests("soft_deleted"), label: "已移出回测" }}
          tags={<Tag>{BACKTEST_STATES[record.state]}</Tag>}
        />
        {management}
      </>
    );

  if (detail.data === null)
    return detail.error && !lifecycle.loading ? (
      <>
        <PageHeader
          title="回测"
          back={{ to: paths.backtests(), label: "全部回测" }}
        />
        <ErrorState message={detail.error} onRetry={reload} />
      </>
    ) : (
      <Loading rows={10} />
    );

  const data = detail.data;
  const dates = positionDates(equity.data?.items ?? [], data);
  const dynamic = [
    "HistoricalIndexTopkStrategy",
    "DynamicUniverseTopkStrategy",
  ].includes(data.strategy);
  const go = (next: string) =>
    navigate(paths.backtest(id, next === "overview" ? undefined : next), {
      replace: true,
    });
  const openPositions = (date: string) => {
    setPositionDate(date);
    go("positions");
  };

  const items = [
    {
      key: "overview",
      label: "概览",
      children: (
        <Flex vertical gap={16}>
          <Section
            title="净值与回撤"
            description="期初基准点仅作起点，点击区间内日期查看当日持仓"
          >
            {equity.data === null ? (
              equity.error ? (
                <ErrorState message={equity.error} onRetry={equity.reload} />
              ) : (
                <Loading />
              )
            ) : equity.data.items.length ? (
              <>
                <EquityChart
                  items={equity.data.items}
                  group={id}
                  anchorDate={
                    equity.data.items[0]?.date < data.start_date
                      ? equity.data.items[0].date
                      : null
                  }
                  onDateClick={(date) =>
                    dates.includes(date) && openPositions(date)
                  }
                />
                <DrawdownChart items={equity.data.items} group={id} />
              </>
            ) : (
              <EmptyState title="没有净值序列" />
            )}
          </Section>
          <PerformancePanel detail={data} />
        </Flex>
      ),
    },
    {
      key: "positions",
      label: "持仓",
      children: (
        <PositionsPanel
          runId={id}
          dates={dates}
          date={positionDate}
          onDate={setPositionDate}
        />
      ),
    },
    ...(data.universe_filters
      ? [
          {
            key: "universe",
            label: "股票池筛选",
            children: <UniversePanel detail={data} />,
          },
        ]
      : []),
    {
      key: "trades",
      label: "成交",
      children: (
        <TradesPanel runId={id} costMode={data.execution_costs?.cost_mode} />
      ),
    },
    {
      key: "costs",
      label: "费用与调仓",
      children: <CostsPanel detail={data} />,
    },
    {
      key: "industry",
      label: "行业暴露",
      children: (
        <IndustryPanel kind="backtests" runId={id} date={positionDate} />
      ),
    },
    ...(dynamic
      ? [
          {
            key: "events",
            label: "执行记录",
            children: (
              <EventsPanel runId={id} summary={data.execution_summary} />
            ),
          },
        ]
      : []),
    {
      key: "settings",
      label: "参数与口径",
      children: <SettingsPanel detail={data} />,
    },
  ];

  const origin = data.formula_source;
  const saved = origin
    ? []
    : (data.provenance?.factors ?? []).flatMap((factor) =>
        factor.saved_formula ? [factor.saved_formula] : [],
      );
  const entries = saved.map((formula) => ({
    label: formula.name + " · 第 " + formula.revision + " 版",
    key: paths.formulaResearch(formula.id, formula.revision, { account: id }),
  }));
  return (
    <>
      <PageHeader
        headingRef={heading}
        back={{ to: paths.backtests(), label: "全部回测" }}
        title={data.name}
        tags={
          <>
            <StatusTag status={data.status} />
            <Tag>
              {data.universe_filters
                ? "动态条件股票池"
                : dynamic
                  ? "历史成分动态池"
                  : "固定股票池"}
            </Tag>
            {data.source_label || data.is_synthetic ? (
              <Tag color={data.is_synthetic ? "warning" : undefined}>
                {data.source_label ?? "合成样本"}
              </Tag>
            ) : null}
          </>
        }
        subtitle={`${data.start_date} ~ ${data.end_date} · ${REBALANCE_LABELS[data.rebalance_policy?.frequency ?? "daily"]}调仓 · 创建于 ${formatDateTime(data.created_at)}`}
        extra={
          <Flex gap={8} wrap>
            {origin &&
            "kind" in origin &&
            origin.kind === "candidate_validation" ? (
              <Button
                loading={transferring}
                onClick={() =>
                  void reuseCandidate(origin.model_id, origin.formula_id)
                }
              >
                保存公式并新建研究
              </Button>
            ) : (
              <AppLink to={paths.reuseAccount(id)} button={{}}>
                用此配置新建研究
              </AppLink>
            )}
            {entries.length === 1 ? (
              <AppLink to={entries[0].key} button={{}}>
                公式研究档案
              </AppLink>
            ) : entries.length > 1 ? (
              <Dropdown
                trigger={["click"]}
                menu={{ items: entries, onClick: ({ key }) => navigate(key) }}
              >
                <Button>
                  公式研究档案 <DownOutlined />
                </Button>
              </Dropdown>
            ) : null}
            <Button
              icon={<DownloadOutlined />}
              href={api.backtestDownloadUrl(id)}
              download={`backtest-${id}.json`}
            >
              下载 JSON
            </Button>
          </Flex>
        }
      />
      {transferError && <Alert type="error" title={transferError} />}
      {data.formula_source ? (
        <FormulaArtifactSource source={data.formula_source} runId={id} />
      ) : null}
      {data.allocation && <AllocationResult data={data.allocation} />}

      <Card className="kpi-card">
        <div className="kpi-grid">
          {KPIS.map((key) => {
            const value = data.metrics?.[key];
            const signed =
              SIGNED_METRICS.has(key) &&
              typeof value === "number" &&
              value !== 0;
            return (
              <Statistic
                key={key}
                title={metricLabel(key)}
                value={formatMetricValue(key, value)}
                styles={{
                  content: signed
                    ? {
                        color:
                          value > 0 ? "var(--quant-up)" : "var(--quant-down)",
                      }
                    : undefined,
                }}
              />
            );
          })}
        </div>
      </Card>
      <div
        className="result-tabs-host"
        onFocus={(event: FocusEvent<HTMLDivElement>) => {
          // Keep a keyboard-focused tab inside the scrollable strip: at 200%
          // zoom the later tabs are otherwise focused off-screen.
          const target = event.target as HTMLElement;
          if (!target.classList.contains("ant-tabs-tab-btn")) return;
          // rc-tabs also adjusts the strip while focus moves; run after it.
          requestAnimationFrame(() => {
            const strip = target.closest(".ant-tabs-nav-wrap");
            if (!strip) return;
            const tab = target.getBoundingClientRect();
            const view = strip.getBoundingClientRect();
            if (tab.left < view.left)
              strip.scrollLeft -= view.left - tab.left + 8;
            else if (tab.right > view.right)
              strip.scrollLeft += tab.right - view.right + 8;
          });
        }}
      >
        <Tabs
          className="result-tabs"
          activeKey={items.some((item) => item.key === tab) ? tab : "overview"}
          onChange={go}
          items={items}
        />
      </div>
      {management}
    </>
  );
}

function SettingsPanel({ detail }: { detail: BacktestDetail }) {
  const config = detail.config ?? {};
  const factors = detail.provenance?.factors;
  const showMix = factors?.some((factor) => factor.saved_formula);
  const limitations = [
    ...toTextList(detail.limitations),
    ...toTextList(
      (detail as unknown as { position_note?: unknown }).position_note,
    ),
  ];
  return (
    <Flex vertical gap={16}>
      <Section title="运行信息">
        <Descriptions
          size="small"
          column={{ xs: 1, md: 2 }}
          items={[
            {
              key: "id",
              label: "回测编号",
              children: <MonoId value={detail.id} />,
            },
            {
              key: "data",
              label: "数据版本",
              children: <MonoId value={detail.data_version} />,
            },
            {
              key: "dataset",
              label: "冻结数据集",
              children: <MonoId value={detail.dataset_id} />,
            },
            {
              key: "factor",
              label: "因子批次",
              children:
                showMix && typeof config.factor_run_id === "string" ? (
                  <AppLink to={paths.factors({ run: config.factor_run_id })}>
                    查看因子评分
                  </AppLink>
                ) : typeof config.factor_run_id === "string" ? (
                  <MonoId value={config.factor_run_id} />
                ) : (
                  "—"
                ),
            },
            {
              key: "engine",
              label: "引擎",
              children: `${detail.engine ?? "qlib"} ${detail.engine_version ?? ""}`,
            },
            { key: "strategy", label: "策略", children: detail.strategy },
          ]}
        />
      </Section>
      {showMix ? (
        <Section title="冻结因子配置">
          <Descriptions
            size="small"
            column={1}
            items={factors?.map((factor) => ({
              key: factor.id ?? factor.name,
              label: factorConfigLabel(factor),
              children: (
                <Flex gap={8} wrap>
                  <span>{formatWeight(factor.weight)}</span>
                  {factor.saved_formula ? (
                    <>
                      <Typography.Text code>
                        {expressionText(factor.saved_formula.expression)}
                      </Typography.Text>
                      <AppLink
                        to={paths.formulaResearch(
                          factor.saved_formula.id,
                          factor.saved_formula.revision,
                          { account: detail.id },
                        )}
                      >
                        查看研究档案
                      </AppLink>
                    </>
                  ) : null}
                </Flex>
              ),
            }))}
          />
        </Section>
      ) : null}
      <Section title="运行参数">
        <Descriptions
          size="small"
          column={{ xs: 1, md: 2 }}
          items={Object.entries(config).map(([key, value]) => ({
            key,
            label: key,
            children: (
              <Typography.Text style={{ fontSize: 12, whiteSpace: "pre-wrap" }}>
                {typeof value === "object"
                  ? JSON.stringify(value)
                  : String(value)}
              </Typography.Text>
            ),
          }))}
        />
      </Section>
      {limitations.length ? (
        <Section title="已知限制">
          <Notes defaultOpen title="展开全部限制" items={limitations} />
        </Section>
      ) : null}
      <TemporalAuditPanel audit={detail.temporal_audit} />
    </Flex>
  );
}
