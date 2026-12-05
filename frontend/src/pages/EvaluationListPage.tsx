import { Table, Tag } from "antd";
import { api } from "../api/client";
import { navigate, paths } from "../app/routes";
import { useMediaQuery } from "../app/useMediaQuery";
import {
  CollapsibleTagList,
  EmptyState,
  MobileCardList,
  PageHeader,
  Resource,
  Section,
  TableScroll,
} from "../components/ui";
import {
  isResultRowBackground,
  ResultDateRange,
  ResultTitle,
} from "../components/resultList";
import {
  isRollingMetadata,
  isStandardMetadata,
  record,
  rollingHorizon,
} from "../evaluation/evaluationReports";
import { useApiResource } from "../hooks/useApiResource";
import { factorConfigLabel, formatDateTime } from "../utils/format";

interface EvaluationRow {
  key: string;
  id?: string;
  name: string;
  createdAt?: string;
  range?: { start: string; end: string };
  badge: string;
  stockCount: string;
  period: string;
  factors: { key: string; label: string }[];
}

function evaluationRow(value: unknown, index: number): EvaluationRow {
  if (isRollingMetadata(value)) {
    return {
      key: value.id,
      id: value.id,
      name: value.name,
      createdAt: value.created_at,
      badge: `留出第 ${value.fold} 折`,
      stockCount: "未记录",
      period: `预测期 ${rollingHorizon(value.horizon_id)}`,
      factors: [{ key: value.formula_id, label: value.formula_id }],
    };
  }
  if (isStandardMetadata(value)) {
    const stockCount = `${value.sample_size} 只`;
    return {
      key: value.id,
      id: value.id,
      name: value.name,
      createdAt: value.created_at,
      range: { start: value.start, end: value.end },
      badge: stockCount,
      stockCount,
      period: `持有期 ${value.evaluation.horizons.map((h) => `${h}日`).join("、")}`,
      factors: value.factor_config.map((factor, i) => ({
        key: factor.id ?? `${factor.name}-${i}`,
        label: factorConfigLabel(factor),
      })),
    };
  }
  const id =
    record(value) && typeof value.id === "string" && value.id
      ? value.id
      : undefined;
  return {
    key: id ?? `unknown-${index}`,
    id,
    name:
      record(value) && typeof value.name === "string" ? value.name : "评估记录",
    badge: "格式异常",
    stockCount: "未记录",
    period: "未记录",
    factors: [],
  };
}

export default function EvaluationListPage() {
  const isMobile = useMediaQuery("(max-width: 767px)");
  const narrowDesktop = useMediaQuery(
    "(min-width: 1024px) and (max-width: 1199px)",
  );
  const list = useApiResource(async (signal) => {
    const data = await api.evaluations(signal);
    if (!Array.isArray(data?.items))
      throw new Error("评估列表格式异常，请重试。");
    const unavailable = Array.isArray(data.unavailable) ? data.unavailable : [];
    return {
      ...data,
      items: data.items.concat(unavailable).map(evaluationRow),
    };
  }, []);
  return (
    <>
      <PageHeader
        title="因子评估"
        subtitle="IC、Rank IC、分组收益与因子相关性；点击查看详情"
      />
      <Section title={`全部评估${list.data ? `（${list.data.total}）` : ""}`}>
        <Resource
          state={list}
          empty={(data) =>
            data.items.length ? null : <EmptyState title="暂无因子评估" />
          }
        >
          {(data) =>
            isMobile ? (
              <MobileCardList
                items={data.items.map((row) => ({
                  key: row.key,
                  title: row.name,
                  badges: <Tag className="numeric-token">{row.badge}</Tag>,
                  meta: [
                    row.range && <ResultDateRange key="range" {...row.range} />,
                    <span key="period">{row.period}</span>,
                    <span key="created" className="numeric-token">
                      {formatDateTime(row.createdAt)}
                    </span>,
                  ],
                  tags: <CollapsibleTagList tags={row.factors} />,
                  onClick: row.id
                    ? () => navigate(paths.evaluation(row.id!))
                    : undefined,
                }))}
              />
            ) : (
              <TableScroll label="因子评估列表">
                <Table<EvaluationRow>
                  rowKey="key"
                  className="result-list-table"
                  tableLayout="fixed"
                  dataSource={data.items}
                  pagination={{ pageSize: 20, hideOnSinglePage: true }}
                  rowClassName={(row) => (row.id ? "clickable-row" : "")}
                  onRow={(row) => ({
                    onClick: (event) => {
                      if (row.id && isResultRowBackground(event))
                        navigate(paths.evaluation(row.id));
                    },
                  })}
                  columns={[
                    {
                      title: "评估",
                      render: (_, row) =>
                        row.id ? (
                          <ResultTitle
                            to={paths.evaluation(row.id)}
                            name={row.name}
                            meta={
                              <>
                                <span className="result-list-id" title={row.id}>
                                  {row.id}
                                </span>
                                {!row.range && <Tag>{row.badge}</Tag>}
                              </>
                            }
                          />
                        ) : (
                          <span>
                            {row.name} · {row.badge}
                          </span>
                        ),
                    },
                    {
                      title: "因子",
                      width: narrowDesktop ? 172 : 224,
                      render: (_, row) =>
                        row.factors.length ? (
                          <CollapsibleTagList desktop tags={row.factors} />
                        ) : (
                          "未记录"
                        ),
                    },
                    {
                      title: "区间",
                      width: 176,
                      align: "right",
                      hidden: narrowDesktop,
                      render: (_, row) =>
                        row.range ? (
                          <ResultDateRange {...row.range} />
                        ) : (
                          "未记录"
                        ),
                    },
                    {
                      title: "股票数",
                      width: 74,
                      align: "right",
                      dataIndex: "stockCount",
                      className: "result-list-number",
                    },
                    {
                      title: "周期",
                      width: narrowDesktop ? 96 : 110,
                      render: (_, row) => (
                        <span className="result-list-horizons result-list-number">
                          {row.period}
                        </span>
                      ),
                    },
                    {
                      title: narrowDesktop ? "区间 / 创建时间" : "创建时间",
                      width: narrowDesktop ? 139 : 136,
                      align: "right",
                      render: (_, row) => (
                        <div className="result-list-dates">
                          {narrowDesktop && row.range ? (
                            <ResultDateRange {...row.range} />
                          ) : null}
                          <span className="result-list-secondary result-list-number">
                            {formatDateTime(row.createdAt)}
                          </span>
                        </div>
                      ),
                    },
                  ]}
                />
              </TableScroll>
            )
          }
        </Resource>
      </Section>
    </>
  );
}
