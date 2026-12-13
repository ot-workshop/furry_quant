import { useRef, useState } from "react";
import {
  Alert,
  Button,
  Flex,
  Input,
  Modal,
  Select,
  Table,
  Tag,
  Typography,
} from "antd";
import {
  CopyOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
} from "@ant-design/icons";
import { describeError, newIdempotencyKey } from "../api/http";
import {
  strategyApi,
  type StrategyRef,
  type StrategyDetail,
  type StrategySummary,
} from "../api/strategies";
import { navigate, paths, type Route } from "../app/routes";
import { useMediaQuery } from "../app/useMediaQuery";
import {
  AppLink,
  EmptyState,
  ErrorState,
  MobileCardList,
  PageHeader,
  Resource,
  Section,
  TableScroll,
} from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { formatDateTime, REBALANCE_LABELS } from "../utils/format";
import ResearchNewPage from "./ResearchNewPage";
import StrategyConfiguration from "./StrategyConfiguration";
import StrategyRuns from "./StrategyRuns";

const poolNames = {
  snapshot: "自选快照",
  index_warehouse: "沪深300历史成分",
  market_warehouse: "全市场行情仓库",
};
function versionLink(version: StrategyRef) {
  return paths.strategy(version.id, version.revision);
}

function Library() {
  const mobile = useMediaQuery("(max-width: 767px)");
  const state = useApiResource(strategyApi.list, []);
  const [query, setQuery] = useState("");
  return (
    <>
      <PageHeader
        title="策略库"
        subtitle="从已保存的配置开始回测，或打开历史版本核对当时的参数与结果。"
        extra={
          <Button
            icon={<PlusOutlined />}
            type="primary"
            onClick={() => navigate(paths.newResearch())}
          >
            新建研究
          </Button>
        }
      />
      <Section
        title="已保存策略"
        extra={
          <Input.Search
            aria-label="搜索策略"
            placeholder="按策略名称搜索"
            autoComplete="off"
            value={query}
            allowClear
            onChange={(e) => setQuery(e.target.value)}
            style={{ width: mobile ? 146 : 244 }}
          />
        }
      >
        <Resource state={state}>
          {({ items }) => {
            const rows = items.filter((row) =>
              row.name.toLowerCase().includes(query.trim().toLowerCase()),
            );
            if (!rows.length)
              return (
                <EmptyState
                  title={items.length ? "没有匹配的策略" : "还没有保存的策略"}
                  description={
                    items.length
                      ? "换个关键词试试。"
                      : "在新建研究中配置股票池、因子和回测规则，点击「保存为策略」即可。保存不会启动回测。"
                  }
                  action={
                    !items.length ? (
                      <AppLink to={paths.newResearch()}>去配置策略</AppLink>
                    ) : undefined
                  }
                />
              );
            if (mobile)
              return (
                <MobileCardList
                  resetKey={query}
                  items={rows.map((row) => ({
                    key: row.id,
                    title: row.name,
                    badges: <Tag>第 {row.revision} 版</Tag>,
                    subBadges: (
                      <Tag>{row.dynamic ? "动态权重" : "固定权重"}</Tag>
                    ),
                    meta: [
                      poolNames[row.pool],
                      row.factor_count + " 个因子",
                      row.start + " 至 " + row.end,
                    ],
                    onClick: () => navigate(versionLink(row)),
                  }))}
                />
              );
            return (
              <TableScroll label="已保存策略">
                <Table<StrategySummary>
                  rowKey="id"
                  dataSource={rows}
                  pagination={{ pageSize: 20, hideOnSinglePage: true }}
                  columns={[
                    {
                      title: "策略名称",
                      render: (_, r) => (
                        <AppLink to={versionLink(r)}>{r.name}</AppLink>
                      ),
                    },
                    {
                      title: "当前版本",
                      render: (_, r) => <Tag>第 {r.revision} 版</Tag>,
                    },
                    { title: "股票池", render: (_, r) => poolNames[r.pool] },
                    {
                      title: "权重方式",
                      render: (_, r) => (
                        <Tag color={r.dynamic ? "blue" : undefined}>
                          {r.dynamic ? "动态" : "固定"} · {r.factor_count}{" "}
                          个因子
                        </Tag>
                      ),
                    },
                    { title: "目标持股", render: (_, r) => r.topk + " 只" },
                    {
                      title: "调仓",
                      render: (_, r) => REBALANCE_LABELS[r.frequency],
                    },
                    {
                      title: "保存区间",
                      render: (_, r) => r.start + " 至 " + r.end,
                    },
                    {
                      title: "更新时间",
                      render: (_, r) => formatDateTime(r.created_at),
                    },
                  ]}
                />
              </TableScroll>
            );
          }}
        </Resource>
      </Section>
    </>
  );
}

function CopyVersion({ strategy }: { strategy: StrategyDetail }) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const key = useRef("");
  async function copy() {
    if (saving || !name.trim()) return;
    setSaving(true);
    try {
      const next = await strategyApi.copy(strategy, name.trim(), key.current);
      navigate(versionLink(next));
    } catch (e) {
      setError(describeError(e));
    } finally {
      setSaving(false);
    }
  }
  return (
    <>
      <Button
        icon={<CopyOutlined />}
        onClick={() => {
          key.current = newIdempotencyKey("copy");
          setName(strategy.name.slice(0, 75) + " · 副本");
          setOpen(true);
          setError("");
        }}
      >
        复制策略
      </Button>
      <Modal
        title={`复制第 ${strategy.revision} 版`}
        open={open}
        confirmLoading={saving}
        onOk={() => void copy()}
        okText="创建副本"
        okButtonProps={{ disabled: !name.trim() }}
        onCancel={() => {
          if (!saving) setOpen(false);
        }}
      >
        <Typography.Paragraph>
          副本从第 1 版开始，沿用当前版本的配置。运行记录留在原策略下。
        </Typography.Paragraph>
        <Input
          autoComplete="off"
          aria-label="副本名称"
          maxLength={80}
          value={name}
          onChange={(e) => {
            setName(e.target.value);
            setError("");
            key.current = newIdempotencyKey("copy");
          }}
        />
        {error && <Alert type="error" showIcon title={error} />}
      </Modal>
    </>
  );
}

function Detail({
  strategy,
  reload,
  refreshing,
}: {
  strategy: StrategyDetail;
  reload: () => void;
  refreshing: boolean;
}) {
  const latest = strategy.history[0].revision === strategy.revision;
  return (
    <>
      <PageHeader
        title={strategy.name}
        back={{ to: paths.strategies(), label: "返回策略库" }}
        subtitle={`保存于 ${formatDateTime(strategy.created_at)}`}
        tags={
          <Tag color={latest ? "blue" : "default"}>
            {latest ? "当前版本" : "历史版本"}
          </Tag>
        }
        extra={
          <>
            <Select
              aria-label="策略版本"
              value={strategy.revision}
              style={{ width: 132 }}
              popupMatchSelectWidth={260}
              options={strategy.history.map((s) => ({
                value: s.revision,
                label: "第 " + s.revision + " 版",
                title: s.name + " · " + formatDateTime(s.created_at),
              }))}
              optionRender={(option) => (
                <Flex vertical>
                  <strong>{option.label}</strong>
                  <Typography.Text type="secondary">
                    {option.data.title}
                  </Typography.Text>
                </Flex>
              )}
              onChange={(rev) => navigate(paths.strategy(strategy.id, rev))}
            />
            <CopyVersion strategy={strategy} />
            {latest && (
              <Button
                icon={<EditOutlined />}
                onClick={() =>
                  navigate(paths.editStrategy(strategy.id, strategy.revision))
                }
              >
                编辑为新版本
              </Button>
            )}
          </>
        }
      />
      {strategy.origin && strategy.origin.id !== strategy.id && (
        <Typography.Paragraph type="secondary">
          复制自{" "}
          <AppLink to={versionLink(strategy.origin)}>
            原策略第 {strategy.origin.revision} 版
          </AppLink>
        </Typography.Paragraph>
      )}
      <StrategyConfiguration strategy={strategy} latest={latest} />
      <Section
        title="此版本的运行记录"
        extra={
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={refreshing}
            onClick={reload}
          >
            刷新
          </Button>
        }
      >
        <StrategyRuns rows={strategy.runs} />
      </Section>
    </>
  );
}

function VersionPage({
  version,
  editing,
  dynamic,
}: {
  version: StrategyRef;
  editing: boolean;
  dynamic: boolean;
}) {
  const state = useApiResource(
    (signal) => strategyApi.read(version, signal),
    [version.id, version.revision],
  );
  return (
    <Resource state={state}>
      {(data) =>
        editing ? (
          data.history[0].revision !== data.revision ? (
            <Alert
              type="warning"
              showIcon
              title="该策略已有更新版本"
              action={
                <AppLink to={versionLink(data)}>查看此版本或创建副本</AppLink>
              }
            />
          ) : (
            <ResearchNewPage
              fromTask={null}
              strategy={data}
              enableDynamic={dynamic}
            />
          )
        ) : (
          <Detail
            strategy={data}
            reload={state.reload}
            refreshing={state.refreshing}
          />
        )
      }
    </Resource>
  );
}

export default function StrategiesPage({ route }: { route: Route }) {
  const [id, revision, action] = route.params;
  if (!id) return <Library />;
  if (
    !/^[1-9]\d*$/.test(revision ?? "") ||
    !Number.isSafeInteger(Number(revision)) ||
    route.params.length > 3 ||
    (action && action !== "edit")
  )
    return <ErrorState message="策略链接缺少有效的版本号或操作。" />;
  return (
    <VersionPage
      key={route.params.join("/")}
      version={{ id, revision: Number(revision) }}
      editing={action === "edit"}
      dynamic={route.search.get("weights") === "dynamic"}
    />
  );
}
