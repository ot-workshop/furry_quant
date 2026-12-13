import {
  Alert,
  Button,
  Card,
  Empty,
  Flex,
  Select,
  Tag,
  Typography,
} from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import {
  formulaApi,
  expressionText,
  formulaOrigin,
  type FormulaResearch,
} from "../api/formulas";
import { navigate, paths, setSearch } from "../app/routes";
import {
  AppLink,
  ErrorState,
  Loading,
  MonoId,
  PageHeader,
  StatusTag,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { formatDateTime } from "../utils/format";
import FormulaResults from "./FormulaResults";
import FormulaTrainingEvidence from "./FormulaTrainingEvidence";
import "./formulaResearch.css";

const sourceNames = { price: "日线", valuation: "估值", financial: "财报" };

export default function FormulaResearchPage({
  id,
  search,
}: {
  id: string;
  search: URLSearchParams;
}) {
  const revision = Number(search.get("revision"));
  const health = useApiResource(formulaApi.health, []);
  const archive = useApiResource(
    async (signal) => {
      if (!Number.isSafeInteger(revision) || revision < 1)
        throw new Error("请选择有效的公式版本。");
      const [{ versions }, report] = await Promise.all([
        formulaApi.history(id, signal),
        formulaApi.research(id, revision, signal),
      ]);
      const entry = versions.find(
        (v) => v.id === id && v.revision === revision && !v.removed,
      );
      if (
        !entry ||
        report.id !== id ||
        report.revision !== revision ||
        report.formula_id !== entry.formula_id
      )
        throw new Error("无法核对公式版本，请返回公式库重新选择。");
      return { entry, versions, report };
    },
    [id, revision],
    { discardUnavailableData: true },
  );
  const back = { to: paths.formulas(id, revision), label: "返回公式" };
  if (archive.error)
    return (
      <>
        <PageHeader
          title="研究档案"
          back={{ to: paths.formulas(), label: "返回公式库" }}
        />
        <ErrorState message={archive.error} onRetry={archive.reload} />
      </>
    );
  if (!archive.data) return <Loading rows={8} />;
  const { entry, versions, report } = archive.data;
  const latest = versions[0];
  const origins = [entry, ...(entry.discoveries ?? [])].flatMap((item) =>
    item.training_source && item.formula_id === entry.formula_id
      ? [item.training_source]
      : [],
  );
  const active = latest?.revision === revision && !latest.removed;
  return (
    <div className="formula-research" key={id + "." + revision}>
      <PageHeader
        title={entry.name}
        subtitle="公式研究档案"
        back={back}
        tags={
          <>
            <Tag color="blue">{formulaOrigin(entry)}</Tag>
            {!active && <Tag>历史版本</Tag>}
          </>
        }
        extra={
          <Flex align="center" gap={8} wrap>
            <Select
              aria-label="档案版本"
              value={revision}
              virtual={false}
              options={versions
                .filter((v) => !v.removed)
                .map((v) => ({
                  value: v.revision,
                  label: `第 ${v.revision} 版`,
                }))}
              onChange={(value) => navigate(paths.formulaResearch(id, value))}
            />
            <Button
              icon={<ReloadOutlined />}
              loading={archive.loading}
              onClick={archive.reload}
            >
              刷新
            </Button>
            {active && health.data && !health.data.read_only && (
              <AppLink
                to={paths.researchFromFormula(id, revision)}
                button={{ type: "primary" }}
              >
                用此公式新建研究
              </AppLink>
            )}
          </Flex>
        }
      />
      <Card>
        <Flex vertical gap={12}>
          <Flex gap={12} align="center" wrap>
            <code className="formula-research-expression">
              {expressionText(entry.expression)}
            </code>
            <Tag>预热 {entry.lookback} 个交易日</Tag>
          </Flex>
          <Typography.Text>{report.meaning}</Typography.Text>
          <Flex wrap gap={6}>
            {report.fields.map((field) => (
              <Tag key={field.field}>
                {sourceNames[field.source]} · {field.label}（{field.unit}）
                <code>{field.field}</code>
              </Tag>
            ))}
          </Flex>
          <Typography.Text type="secondary">
            公式标识 <MonoId value={entry.formula_id} />
          </Typography.Text>
        </Flex>
      </Card>
      {report.unavailable > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`${report.unavailable} 份评估的版本信息不完整，已排除。`}
        />
      )}
      <FormulaResults report={report} search={search} />
      {origins.length > 0 && (
        <FormulaTrainingEvidence
          origins={origins}
          report={report}
          search={search}
        />
      )}
      <TaskHistory report={report} />
    </div>
  );
}

function TaskHistory({ report }: { report: FormulaResearch }) {
  return (
    <Card title={`使用记录 · ${report.tasks.length}`}>
      {!report.tasks.length && (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="该版本还没有研究或比较任务"
        />
      )}
      {report.tasks.map((task) => {
        const records = report.evaluations.filter((r) =>
          r.uses.some((u) => u.task_id === task.id),
        );
        return (
          <div className="formula-research-row" key={task.id}>
            <div>
              <Flex gap={6} align="center" wrap>
                <StatusTag status={task.status} />
                <AppLink to={paths.tasks(task.id)}>{task.name}</AppLink>
              </Flex>
              <Typography.Text type="secondary">
                {formatDateTime(task.created_at)} · {task.id}
              </Typography.Text>
            </div>
            <Flex gap={8} wrap>
              {records.map((record) => (
                <Button
                  key={record.id}
                  size="small"
                  onClick={() => {
                    setSearch({
                      evaluation: record.id,
                      horizon: null,
                      account: null,
                    });
                    document
                      .getElementById("formula-results")
                      ?.scrollIntoView({ block: "start" });
                  }}
                >
                  {record.single ? "单因子" : "组合"} · {record.start} 至{" "}
                  {record.end} · {record.id.slice(-8)}
                </Button>
              ))}
              {task.experiment_id && (
                <AppLink to={paths.experiment(task.experiment_id)}>
                  查看比较
                </AppLink>
              )}
            </Flex>
          </div>
        );
      })}
    </Card>
  );
}
