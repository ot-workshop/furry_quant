import { useEffect, useRef, useState } from "react";
import { Alert, Button, Flex, Pagination, Segmented } from "antd";
import { describeError, newIdempotencyKey } from "../api/http";
import { formulaApi } from "../api/formulas";
import { peScreenApi, type ScreenReport } from "../api/peScreen";
import { researchApi } from "../api/research";
import { focusNavigationHeading, navigate, paths } from "../app/routes";
import {
  AppLink,
  EmptyState,
  PageHeader,
  Resource,
  Section,
  StatusTag,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { formatDateTime } from "../utils/format";
import { PeScreenForm, SCREEN_PRICE_LABELS } from "./PeScreenForm";

const PAGE_SIZE = 10;
const ACTIVE = new Set(["queued", "running"]);
const REASON_LABELS: Record<string, string> = {
  missing_session: "缺少信号日或比较日行情",
  suspended_session: "信号日或比较日停牌",
  missing_or_invalid_price_volume: "价格、复权因子或成交量缺失或无效",
  unverified_adjustment_time: "复权因子可用时点未核实",
  late_adjustment: "复权因子晚于截点",
  missing_pe: "PE 缺失",
  nonpositive_pe: "PE 非正",
  unverified_pe_time: "PE 可用时点未核实",
  pe_not_for_signal_day: "PE 对应日与信号日不同",
  late_pe: "PE 晚于信号截点",
  pe_at_or_above_limit: "PE 达到或高于上限",
  price_not_up: "收盘价未上涨",
  volume_not_up: "成交量未上涨",
};

function amount(value: number | null | undefined) {
  return value == null
    ? "—"
    : value.toLocaleString("zh-CN", { maximumSignificantDigits: 12 });
}

function ScreenReportView({ report }: { report: ScreenReport }) {
  const [filter, setFilter] = useState<"all" | "matches" | "excluded">("all");
  const [page, setPage] = useState(1);
  const rows = report.rows.filter(
    (row) => filter === "all" || row.matched === (filter === "matches"),
  );
  return (
    <>
      <Section title="运行条件">
        <dl className="pe-screen-summary">
          <div>
            <dt>信号日</dt>
            <dd>{report.signal_day}</dd>
          </div>
          <div>
            <dt>比较日</dt>
            <dd>
              {report.comparison_day} · {report.conditions.sessions}{" "}
              个开市日之前
            </dd>
          </div>
          <div>
            <dt>比较口径</dt>
            <dd>
              {SCREEN_PRICE_LABELS[report.conditions.price_basis]}
              和股数成交量同时严格上涨
            </dd>
          </div>
          <div>
            <dt>PE 条件</dt>
            <dd>大于 0 且严格低于 {report.conditions.pe_limit}</dd>
          </div>
          <div>
            <dt>截点（北京时间）</dt>
            <dd>{formatDateTime(report.cutoff, "Asia/Shanghai")}</dd>
          </div>
          <div>
            <dt>行情来源</dt>
            <dd>
              {report.source_label} · <code>{report.data_version}</code>
            </dd>
          </div>
          <div>
            <dt>清单</dt>
            <dd>
              <code>{report.manifest_sha256}</code>
            </dd>
          </div>
        </dl>
      </Section>
      <Section title="逐股筛选记录">
        <p role="status">
          命中 {report.matches.length} / {report.rows.length} 只，
          {report.comparable} 只具备全部比较数据。
        </p>
        {!report.matches.length ? (
          <Alert type="info" title="本次无股票满足全部条件。" />
        ) : null}
        <Segmented<"all" | "matches" | "excluded">
          options={[
            { label: "全部", value: "all" },
            { label: "命中", value: "matches" },
            { label: "排除", value: "excluded" },
          ]}
          value={filter}
          onChange={(value) => {
            setFilter(value);
            setPage(1);
          }}
        />
        {rows.length ? (
          <ul className="pe-screen-records" aria-label="比较结果">
            {rows.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE).map((row) => (
              <li key={row.instrument} className="pe-screen-record">
                <div>
                  <strong>{row.name}</strong> <code>{row.instrument}</code>
                  <p>
                    {row.matched
                      ? "命中"
                      : row.reasons
                          .map((reason) => REASON_LABELS[reason] ?? reason)
                          .join("、")}
                  </p>
                </div>
                <dl>
                  <div>
                    <dt>滚动市盈率</dt>
                    <dd>{amount(row.pe_ttm)}</dd>
                  </div>
                  <div>
                    <dt>PE 可用时间（北京）</dt>
                    <dd>
                      {formatDateTime(row.pe_available_at, "Asia/Shanghai")}
                    </dd>
                  </div>
                  <div>
                    <dt>
                      {SCREEN_PRICE_LABELS[report.conditions.price_basis]}
                      （比较日 → 信号日）
                    </dt>
                    <dd>
                      {amount(row.previous?.price)} →{" "}
                      {amount(row.current?.price)}
                    </dd>
                  </div>
                  <div>
                    <dt>成交量（股，比较日 → 信号日）</dt>
                    <dd>
                      {amount(row.previous?.volume)} →{" "}
                      {amount(row.current?.volume)}
                    </dd>
                  </div>
                </dl>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState
            title={filter === "matches" ? "没有命中股票" : "此视图没有记录"}
          />
        )}
        {rows.length > PAGE_SIZE ? (
          <Pagination
            current={page}
            total={rows.length}
            pageSize={PAGE_SIZE}
            showSizeChanger={false}
            onChange={setPage}
            size="small"
          />
        ) : null}
      </Section>
    </>
  );
}

export default function PeScreenPage({
  id,
  edit,
}: {
  id: string;
  edit: boolean;
}) {
  const [finished, setFinished] = useState(false);
  const resource = useApiResource(
    (signal) => researchApi.task(id, signal),
    [id],
    {
      pollMs: !edit && !finished ? 1500 : null,
      discardUnavailableData: true,
    },
  );
  const health = useApiResource(formulaApi.health, []);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busy = useRef(false);
  const retryKey = useRef<string | null>(null);
  const candidate = resource.data;
  const task =
    candidate &&
    "formula_action" in candidate.request &&
    candidate.request.formula_action === "pe_screen"
      ? { ...candidate, request: candidate.request }
      : null;
  const report =
    task?.status === "succeeded" ? task.result?.pe_screen : undefined;
  const readOnly = health.data?.read_only === true;
  useEffect(() => {
    if (candidate && !ACTIVE.has(candidate.status)) setFinished(true);
  }, [candidate]);

  async function act(cancel: boolean) {
    if (busy.current || readOnly) return;
    busy.current = true;
    setPending(true);
    setError(null);
    try {
      if (cancel) {
        await researchApi.cancel(id);
        resource.reload();
      } else {
        retryKey.current ??= newIdempotencyKey("pe-screen-retry");
        const task = await peScreenApi.retry(id, retryKey.current);
        navigate(paths.peScreen(task.id), { focusHeading: true });
      }
    } catch (failure) {
      setError(describeError(failure));
      resource.reload();
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  return (
    <div className="pe-screen-page">
      <PageHeader
        title={edit ? "修改筛选条件" : "PE 与量价筛选"}
        back={{
          to: edit ? paths.peScreen(id) : paths.formulaFromText(),
          label: edit ? "返回筛选结果" : "文字转因子",
        }}
        headingRef={focusNavigationHeading}
        extra={
          !edit ? (
            <Flex gap={8} wrap className="pe-screen-actions">
              {task ? (
                <AppLink button={{}} to={paths.peScreen(id, true)} focusHeading>
                  修改条件
                </AppLink>
              ) : null}
              {report ? (
                <Button href={peScreenApi.downloadUrl(id)} download>
                  下载完整记录
                </Button>
              ) : null}
              <Button onClick={resource.reload} loading={resource.refreshing}>
                刷新
              </Button>
            </Flex>
          ) : null
        }
      />
      <Resource state={resource}>
        {() => {
          if (!task) return <EmptyState title="找不到该筛选任务" />;
          if (edit)
            return (
              <Section>
                <PeScreenForm
                  initial={task.request.parameters.conditions}
                  selection={task.request.parameters}
                  resultId={task.id}
                  readOnly={readOnly}
                />
              </Section>
            );
          return (
            <>
              <Section>
                <Flex gap={8} wrap align="center">
                  <StatusTag status={task.status} />
                  <span role="status">{task.message}</span>
                  <code>{task.id}</code>
                </Flex>
                {task.error ? <Alert type="error" title={task.error} /> : null}
                {error ? <Alert type="error" title={error} /> : null}
                {task.status === "queued" ? (
                  <Button
                    loading={pending}
                    disabled={readOnly}
                    onClick={() => act(true)}
                  >
                    取消排队
                  </Button>
                ) : null}
                {["failed", "interrupted", "cancelled"].includes(
                  task.status,
                ) ? (
                  <Button
                    loading={pending}
                    disabled={readOnly}
                    onClick={() => act(false)}
                  >
                    按原条件重试
                  </Button>
                ) : null}
              </Section>
              {report ? <ScreenReportView report={report} /> : null}
            </>
          );
        }}
      </Resource>
    </div>
  );
}
