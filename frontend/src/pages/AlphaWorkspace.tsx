import { DownOutlined, PlusOutlined } from "@ant-design/icons";
import {
  Button,
  Dropdown,
  Flex,
  Pagination,
  Select,
  Table,
  Tag,
  Typography,
} from "antd";
import { alphaSearchApi, type AlphaSearchJob } from "../api/alphaSearch";
import {
  focusNavigationHeading,
  paths,
  setSearch,
  useReturnFocus,
} from "../app/routes";
import {
  AppLink,
  EmptyState,
  PageHeader,
  Resource,
  Section,
  StatusTag,
  TableScroll,
} from "../components/ui";
import { useMediaQuery } from "../app/useMediaQuery";
import { rollingHorizon } from "../evaluation/evaluationReports";
import { useApiResource } from "../hooks/useApiResource";
import { formatDateTime } from "../utils/format";
import { ALPHA_MODES } from "./AlphaSearchPage";

export function AlphaWorkspaceNav({ active }: { active: "runs" | "models" }) {
  return (
    <Flex gap={8} wrap aria-label="因子筛选导航">
      <AppLink
        to={paths.alphaWorkspace()}
        button={{ type: active === "runs" ? "primary" : "default" }}
        aria-current={active === "runs" ? "page" : undefined}
        focusHeading
      >
        筛选任务
      </AppLink>
      <AppLink
        to={paths.alphaModels()}
        button={{ type: active === "models" ? "primary" : "default" }}
        aria-current={active === "models" ? "page" : undefined}
        focusHeading
      >
        Transformer 模型
      </AppLink>
      <Dropdown
        trigger={["click"]}
        menu={{
          items: [
            {
              key: "sessions",
              label: (
                <AppLink to={paths.alphaSession()} focusHeading>
                  多轮研究会话
                </AppLink>
              ),
            },
            {
              key: "samples",
              label: (
                <AppLink to={paths.formulaGenerate()} focusHeading>
                  历史合成样例
                </AppLink>
              ),
            },
          ],
        }}
      >
        <Button icon={<DownOutlined />} iconPlacement="end">
          更多
        </Button>
      </Dropdown>
    </Flex>
  );
}

const PAGE_SIZE = 15;
const statuses = [
  { value: "all", label: "全部状态" },
  { value: "queued", label: "排队中" },
  { value: "running", label: "运行中" },
  { value: "succeeded", label: "已完成" },
  { value: "failed", label: "失败" },
  { value: "interrupted", label: "已中断" },
  { value: "cancelled", label: "已停止" },
] as const;

function RunLink({ job }: { job: AlphaSearchJob }) {
  return (
    <AppLink
      to={paths.alphaRun(job.id)}
      returnFocusId={"alpha-workspace-" + job.id}
      focusHeading
    >
      {ALPHA_MODES[job.mode]} · {job.id.slice(-8)}
    </AppLink>
  );
}

function RunHorizons({ job }: { job: AlphaSearchJob }) {
  return (
    <Flex wrap gap={4}>
      {job.horizon_ids.map((id) => (
        <Tag key={id}>{rollingHorizon(id)}</Tag>
      ))}
    </Flex>
  );
}

function runCoverage(job: AlphaSearchJob) {
  if (job.holdout_state === "sealed") return "已封存";
  return job.backtested_folds === null
    ? "—"
    : job.backtested_folds +
        " / " +
        job.fold_count * job.horizon_ids.length +
        " 折";
}

export default function AlphaWorkspace({
  search,
}: {
  search: URLSearchParams;
}) {
  const compact = useMediaQuery("(max-width: 767px)");
  const requestedPage = Number(search.get("page"));
  const page =
    Number.isSafeInteger(requestedPage) && requestedPage > 0
      ? requestedPage
      : 1;
  const status =
    statuses.find((item) => item.value === search.get("status"))?.value ??
    "all";
  const jobs = useApiResource(
    (signal) =>
      alphaSearchApi.list(
        (page - 1) * PAGE_SIZE,
        PAGE_SIZE,
        status === "all" ? undefined : status,
        signal,
      ),
    [page, status],
    { pollMs: 5000 },
  );
  useReturnFocus(Boolean(jobs.data), paths.alphaWorkspace());
  const pagination = {
    current: page,
    pageSize: PAGE_SIZE,
    hideOnSinglePage: true,
    showSizeChanger: false,
    onChange: (next: number) =>
      setSearch({ page: next === 1 ? null : String(next) }),
  };
  return (
    <>
      <PageHeader
        title="因子筛选"
        headingRef={focusNavigationHeading}
        extra={
          <AppLink
            to={paths.alphaNew()}
            button={{
              type: "primary",
              icon: <PlusOutlined aria-hidden="true" />,
            }}
            focusHeading
          >
            新建筛选
          </AppLink>
        }
      />
      <AlphaWorkspaceNav active="runs" />
      <Section
        title="筛选任务"
        extra={
          <Flex gap={8} wrap>
            <Select
              aria-label="筛选任务状态"
              value={status}
              options={[...statuses]}
              onChange={(value) => {
                setSearch({
                  status: value === "all" ? null : value,
                  page: null,
                });
              }}
            />
            <Button onClick={jobs.reload}>刷新</Button>
          </Flex>
        }
      >
        <Resource
          state={jobs}
          empty={(data) =>
            data.items.length ? null : (
              <EmptyState
                title={
                  status === "all" ? "暂无筛选任务" : "没有这个状态的筛选任务"
                }
              />
            )
          }
        >
          {(data) =>
            compact ? (
              <section aria-label="筛选任务列表">
                {data.items.map((job) => (
                  <article className="alpha-task-mobile" key={job.id}>
                    <Flex justify="space-between" align="center" gap={8}>
                      <RunLink job={job} />
                      <StatusTag status={job.status} />
                    </Flex>
                    <span>{job.snapshot_id}</span>
                    <Typography.Text type="secondary">
                      {job.stock_count} 只股票
                      {job.certification === "synthetic"
                        ? " · 合成样本"
                        : ""} · {formatDateTime(job.created_at)}
                    </Typography.Text>
                    <RunHorizons job={job} />
                    <span>
                      {job.backtested_folds !== null || job.holdout_state
                        ? "留出回测 " + runCoverage(job)
                        : job.message}
                    </span>
                  </article>
                ))}
                <Pagination size="small" {...pagination} total={data.total} />
              </section>
            ) : (
              <TableScroll label="筛选任务列表">
                <Table<AlphaSearchJob>
                  rowKey="id"
                  size="small"
                  dataSource={data.items}
                  scroll={{ x: 790 }}
                  pagination={{ ...pagination, total: data.total }}
                  columns={[
                    {
                      title: "任务",
                      render: (_, row) => (
                        <Flex vertical gap={2}>
                          <RunLink job={row} />
                          <Typography.Text type="secondary">
                            {formatDateTime(row.created_at)}
                          </Typography.Text>
                        </Flex>
                      ),
                    },
                    {
                      title: "数据",
                      render: (_, row) => (
                        <Flex vertical gap={2}>
                          <span>{row.snapshot_id}</span>
                          <Typography.Text type="secondary">
                            {row.stock_count} 只股票
                            {row.certification === "synthetic"
                              ? " · 合成样本"
                              : ""}
                          </Typography.Text>
                        </Flex>
                      ),
                    },
                    {
                      title: "预测周期",
                      render: (_, row) => <RunHorizons job={row} />,
                    },
                    {
                      title: "状态",
                      render: (_, row) => (
                        <Flex vertical align="start" gap={2}>
                          <StatusTag status={row.status} />
                          {(row.status === "running" ||
                            row.status === "failed" ||
                            row.status === "interrupted") && (
                            <Typography.Text type="secondary">
                              {row.message}
                            </Typography.Text>
                          )}
                        </Flex>
                      ),
                    },
                    {
                      title: "留出回测",
                      render: (_, row) => runCoverage(row),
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
