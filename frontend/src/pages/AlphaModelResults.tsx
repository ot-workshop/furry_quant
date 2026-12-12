import { useId, useState } from "react";
import { ArrowRightOutlined, SearchOutlined } from "@ant-design/icons";
import {
  Alert,
  Badge,
  Button,
  Card,
  Input,
  Table,
  Tabs,
  Typography,
  type TableColumnsType,
} from "antd";
import { ALPHA_REWARD_LABELS, alphaModelApi } from "../api/alphaSearch";
import { expressionText } from "../api/formulas";
import { navigate, paths } from "../app/routes";
import { AppLink } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { rollingHorizon } from "../evaluation/evaluationReports";
import { formatPercent } from "../utils/format";
import { alphaReason } from "./AlphaSearchResults";
import { type AlphaModel } from "./AlphaSeedSources";
import "./alphaModelResults.css";

interface Candidate {
  key: string;
  label: string;
  formula: string;
  rankIc: number | null;
  netReturn: number | null;
}

const columns: TableColumnsType<Candidate> = [
  {
    title: "公式",
    dataIndex: "formula",
    render: (formula: string) => (
      <div className="alpha-candidate-formula">
        <code>{formula}</code>
        <Typography.Text
          copyable={{ text: formula, tooltips: ["复制公式", "已复制"] }}
        />
      </div>
    ),
  },
  {
    title: "训练 Rank IC",
    dataIndex: "rankIc",
    width: 116,
    align: "right",
    sorter: (a, b) => (a.rankIc ?? -Infinity) - (b.rankIc ?? -Infinity) || 0,
    defaultSortOrder: "descend",
    sortDirections: ["descend", "ascend", "descend"],
    showSorterTooltip: false,
    render: (rankIc: number | null) => (
      <span
        className="alpha-candidate-score"
        data-negative={rankIc !== null && rankIc < 0}
      >
        {rankIc === null ? "—" : rankIc.toFixed(4)}
      </span>
    ),
  },
];

export default function AlphaModelResults({
  model,
  error,
  onImport,
  initialRefs,
}: {
  model: AlphaModel;
  error?: string | null;
  onImport?: (refs: string[]) => void;
  initialRefs?: string[];
}) {
  const segments = Object.entries(model.segments).sort(([a], [b]) =>
    a.localeCompare(b),
  );
  const [active, setActive] = useState(segments[0]?.[0]);
  const [selected, setSelected] = useState<string[]>(initialRefs ?? []);
  const [search, setSearch] = useState("");
  const headingId = useId();
  const scores = useApiResource(
    (signal) => alphaModelApi.candidateScores(model.id, signal),
    [model.id, model.checkpoint_sha256],
  );
  const horizonCount = new Set(
    [...segments.map(([key]) => key), ...Object.keys(model.skipped)].map(
      (key) => key.split(":")[0],
    ),
  ).size;
  const samples = segments.reduce((sum, [, row]) => sum + row.samples, 0);
  const candidates = segments.reduce(
    (sum, [, row]) => sum + (row.candidates?.length ?? 0),
    0,
  );
  const current = active ? model.segments[active] : undefined;
  const currentScores = active ? scores.data?.segments[active] : undefined;
  const usesNetReturn = model.reward_metric === "net_return";
  const candidateColumns: TableColumnsType<Candidate> = usesNetReturn
    ? [
        ...columns.map((column) => ({
          ...column,
          defaultSortOrder: undefined,
        })),
        {
          title: "训练扣费净收益",
          dataIndex: "netReturn",
          width: 136,
          align: "right",
          sorter: (a, b) =>
            (a.netReturn ?? -Infinity) - (b.netReturn ?? -Infinity) || 0,
          defaultSortOrder: "descend",
          showSorterTooltip: false,
          render: (value: number | null) => formatPercent(value),
        },
      ]
    : columns;
  const scopeLabel = (key: string) => {
    const [horizon, fold] = key.split(":");
    return horizonCount > 1
      ? `${rollingHorizon(horizon)} · 第 ${fold} 折`
      : `第 ${fold} 折`;
  };
  const rows: Candidate[] = (current?.candidates ?? []).map(
    (expression, index) => ({
      key: `${active}:${index}`,
      label: `选用 ${active} 第 ${index + 1} 条候选`,
      formula: expressionText(expression),
      rankIc: currentScores?.values[index] ?? null,
      netReturn: currentScores?.net_returns?.[index] ?? null,
    }),
  );
  const query = search.trim().toLowerCase();
  const filtered = query
    ? rows.filter((row) => row.formula.toLowerCase().includes(query))
    : rows;

  const candidatePanel = (
    <>
      {current ? (
        <div className="alpha-candidate-scope">
          <span>训练 {current.train.join(" 至 ")}</span>
          <span>
            奖励 {ALPHA_REWARD_LABELS[model.reward_metric ?? "rank_ic"]}
          </span>
          <span>
            本轮更新 {current.optimizer_steps} 次 · 累计{" "}
            {current.total_optimizer_steps} 次
          </span>
          {current.gradient_device ? (
            <span>梯度设备 {current.gradient_device.toUpperCase()}</span>
          ) : null}
        </div>
      ) : null}
      <div className="alpha-candidate-toolbar">
        <Input
          prefix={<SearchOutlined />}
          aria-label="搜索公式"
          placeholder="搜索公式或字段"
          allowClear
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <div className="alpha-candidate-actions">
          {selected.length ? (
            <Button type="text" onClick={() => setSelected([])}>
              清空选择
            </Button>
          ) : null}
          <Button
            type="primary"
            icon={<ArrowRightOutlined />}
            iconPlacement="end"
            disabled={!selected.length}
            onClick={() => {
              if (onImport) onImport(selected);
              else
                navigate(paths.alphaNew({ model: model.id, seeds: selected }), {
                  focusHeading: true,
                });
            }}
          >
            加入筛选草稿{selected.length ? `（${selected.length} 条）` : ""}
          </Button>
        </div>
      </div>

      {scores.error ? (
        <Alert
          type="warning"
          title={scores.error}
          className="alpha-candidate-score-alert"
        />
      ) : null}
      <Table<Candidate>
        className="alpha-candidate-table"
        columns={candidateColumns}
        dataSource={filtered}
        tableLayout="fixed"
        pagination={false}
        size="middle"
        locale={{
          emptyText: query ? "没有匹配的公式" : "该折没有保存候选公式",
        }}
        rowSelection={{
          columnWidth: 48,
          selectedRowKeys: selected,
          preserveSelectedRowKeys: true,
          getCheckboxProps: (row) => ({ "aria-label": row.label }),
          onChange: (keys) => setSelected(keys.map(String)),
        }}
      />
      <footer className="alpha-candidate-footnote">
        <span>{filtered.length} 条公式 · 所选候选按原折次带入研究</span>
        {scores.loading ? <span role="status">正在读取训练评分</span> : null}
        {currentScores?.source === "replayed" ? (
          <span>Rank IC 按原冻结训练数据复算</span>
        ) : null}
      </footer>
    </>
  );

  return (
    <div className="alpha-model-results">
      {error ? <Alert title={error} type="warning" /> : null}
      {!onImport && (
        <Card className="alpha-model-summary">
          <div className="alpha-model-overview">
            <div className="alpha-model-identity">
              <Badge status="success" text="模型已保存" />
              <h2>
                模型{" "}
                <Typography.Text
                  title={model.id}
                  copyable={{
                    text: model.id,
                    tooltips: ["复制完整模型编号", "已复制"],
                  }}
                >
                  <code>{model.id.slice(-8)}</code>
                </Typography.Text>
              </h2>
              <div className="alpha-model-identity-meta">
                <span>{model.snapshot_id}</span>
                {model.parent_id ? (
                  <span>
                    父模型{" "}
                    <AppLink to={paths.alphaModels(model.parent_id)}>
                      {model.parent_id.slice(-8)}
                    </AppLink>
                  </span>
                ) : null}
              </div>
            </div>
            <dl className="alpha-model-totals">
              <div>
                <dt>训练抽样</dt>
                <dd>{samples.toLocaleString("zh-CN")}</dd>
              </div>
              <div>
                <dt>保留候选</dt>
                <dd>{candidates.toLocaleString("zh-CN")}</dd>
              </div>
            </dl>
            <AppLink to={paths.alphaNew({ model: model.id })} button={{}}>
              用此模型新建筛选
            </AppLink>
          </div>
        </Card>
      )}

      <section className="alpha-candidate-panel" aria-labelledby={headingId}>
        <h2 id={headingId} className="alpha-candidate-heading">
          训练生成的候选因子
        </h2>
        <Tabs
          className="alpha-candidate-tabs"
          activeKey={active}
          onChange={setActive}
          items={segments.map(([key, row]) => ({
            key,
            label: (
              <span className="alpha-candidate-tab">
                {scopeLabel(key)} <span>{row.candidates?.length ?? 0}</span>
              </span>
            ),
            children: key === active ? candidatePanel : undefined,
          }))}
        />
      </section>
      {Object.entries(model.skipped).map(([key, reason]) => (
        <Alert
          key={key}
          type="warning"
          title={`${scopeLabel(key)} · ${alphaReason(reason)}`}
        />
      ))}
    </div>
  );
}
