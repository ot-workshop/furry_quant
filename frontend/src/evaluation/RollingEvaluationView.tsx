import { Button, Descriptions, Table, Tag, Typography } from "antd";
import { DownloadOutlined, FileTextOutlined } from "@ant-design/icons";
import { api } from "../api/client";
import { expressionText } from "../api/formulas";
import { paths } from "../app/routes";
import { ICSeriesChart } from "../components/research-charts";
import { MonoId, PageHeader, Section, TableScroll } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import {
  formatDateTime,
  formatNumber,
  formatPercent,
  isFiniteNumber,
} from "../utils/format";
import {
  frozenExpression,
  rollingCoverage,
  rollingHorizon,
  type RollingEvaluation,
} from "./evaluationReports";

export function RollingEvaluationView({
  result,
}: {
  result: RollingEvaluation;
}) {
  const { metadata, rank_ic: diagnostics } = result;
  const { summary, groups, daily } = diagnostics;
  const coverage = rollingCoverage(result.rows);
  const factorRun =
    typeof metadata.factor_run_id === "string" ? metadata.factor_run_id : "";
  const score = useApiResource(
    factorRun
      ? (signal) => api.factorScores(factorRun, { limit: 1 }, signal)
      : null,
    [factorRun],
  );
  const expression = frozenExpression(
    score.data?.metadata,
    factorRun,
    metadata.formula_id,
  );
  const cutoff =
    typeof metadata.report_cutoff === "string"
      ? formatDateTime(metadata.report_cutoff)
      : "未记录";

  return (
    <>
      <PageHeader
        back={{ to: paths.evaluations(), label: "全部评估" }}
        title={metadata.name}
        subtitle={`第 ${metadata.fold} 折 · ${metadata.id}`}
        tags={
          <>
            <Tag>滚动留出</Tag>
            {metadata.is_synthetic === true ? (
              <Tag color="warning">合成样本</Tag>
            ) : null}
          </>
        }
        extra={
          <>
            <Button
              icon={<FileTextOutlined />}
              href={api.evaluationReportUrl(metadata.id)}
            >
              Markdown 报告
            </Button>
            <Button
              icon={<DownloadOutlined />}
              href={api.evaluationDownloadUrl(metadata.id)}
            >
              JSON
            </Button>
          </>
        }
      />
      <Section
        title="留出设置"
        description="按本折已封存的因子，在留出样本上读取原始评估诊断。"
      >
        <Descriptions column={{ xs: 1, sm: 1, md: 2 }} size="small">
          <Descriptions.Item label="预测期">
            {rollingHorizon(metadata.horizon_id)}
          </Descriptions.Item>
          <Descriptions.Item label="标签观察截止">{cutoff}</Descriptions.Item>
          {coverage && (
            <Descriptions.Item label="评分日期">
              {coverage.start} ~ {coverage.end}
            </Descriptions.Item>
          )}
          {coverage && (
            <Descriptions.Item label="报告覆盖股票">
              {coverage.stocks} 只
            </Descriptions.Item>
          )}
          <Descriptions.Item label="公式版本" span={2}>
            <MonoId value={metadata.formula_id} />
          </Descriptions.Item>
          <Descriptions.Item label="冻结公式" span={2}>
            {expression !== null ? (
              <Typography.Text style={{ overflowWrap: "anywhere" }}>
                {expressionText(expression)}
              </Typography.Text>
            ) : score.loading ? (
              <span role="status">正在读取公式</span>
            ) : (
              <span>
                暂无法核对公式正文
                {factorRun && (
                  <Button type="link" size="small" onClick={score.reload}>
                    重试读取公式
                  </Button>
                )}
              </span>
            )}
          </Descriptions.Item>
        </Descriptions>
      </Section>
      <Section title="留出诊断">
        <Descriptions column={{ xs: 1, sm: 2, md: 3 }} size="small">
          <Descriptions.Item label="IC 均值">
            {formatNumber(summary.ic?.mean, 4)}
          </Descriptions.Item>
          <Descriptions.Item label="Rank IC 均值">
            {formatNumber(summary.rank_ic?.mean, 4)}
          </Descriptions.Item>
          <Descriptions.Item label="有效股票日">
            {formatNumber(summary.label_observations, 0)}
          </Descriptions.Item>
          <Descriptions.Item label="IC IR">
            {formatNumber(summary.ic?.ir, 4)}
          </Descriptions.Item>
          <Descriptions.Item label="Rank IC IR">
            {formatNumber(summary.rank_ic?.ir, 4)}
          </Descriptions.Item>
          <Descriptions.Item label="有效 Rank IC 日期">
            {formatNumber(summary.rank_ic?.valid_dates, 0)}
          </Descriptions.Item>
          <Descriptions.Item label="高组减低组平均收益">
            {formatPercent(summary.mean_high_minus_low, 4)}
          </Descriptions.Item>
        </Descriptions>
      </Section>
      <Section
        title="留出分组收益"
        description="按已存的标签收益分组，组合净值和成交见同折回测。"
      >
        <TableScroll label="留出分组收益">
          <Table
            size="small"
            rowKey="group"
            dataSource={groups}
            pagination={false}
            locale={{ emptyText: "报告未记录分组收益" }}
            columns={[
              {
                title: "分组",
                dataIndex: "group",
                render: (group: number) => `第 ${group} 组`,
              },
              {
                title: "平均收益",
                dataIndex: "mean_return",
                align: "right",
                render: (value: number | null) => formatPercent(value, 4),
              },
              {
                title: "有效日期",
                dataIndex: "dates",
                align: "right",
                render: (value: number) => formatNumber(value, 0),
              },
              {
                title: "标签观察数",
                dataIndex: "observations",
                align: "right",
                render: (value: number) => formatNumber(value, 0),
              },
            ]}
          />
        </TableScroll>
      </Section>
      <Section title="逐日诊断">
        {daily.some((point) => isFiniteNumber(point.rank_ic)) && (
          <ICSeriesChart
            points={daily}
            metric="daily"
            group={"rolling-" + metadata.id}
          />
        )}
        <TableScroll label="留出逐日诊断">
          <Table
            size="small"
            rowKey="date"
            dataSource={daily}
            pagination={{ pageSize: 10, hideOnSinglePage: true }}
            locale={{ emptyText: "报告未记录逐日诊断" }}
            columns={[
              { title: "评分日", dataIndex: "date" },
              {
                title: "IC",
                dataIndex: "ic",
                align: "right",
                render: (value: number | null) => formatNumber(value, 4),
              },
              {
                title: "Rank IC",
                dataIndex: "rank_ic",
                align: "right",
                render: (value: number | null) => formatNumber(value, 4),
              },
              {
                title: "标签观察数",
                dataIndex: "observations",
                align: "right",
                render: (value: number) => formatNumber(value, 0),
              },
            ]}
          />
        </TableScroll>
      </Section>
    </>
  );
}
