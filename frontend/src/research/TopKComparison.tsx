import { useRef, useState } from "react";
import { Alert, Button, Flex, Input, Modal, Table, Typography } from "antd";
import { api } from "../api/client";
import { describeError, newIdempotencyKey } from "../api/http";
import {
  researchApi,
  type ResearchRequest,
  type ResearchTask,
} from "../api/research";
import { paths } from "../app/routes";
import { displayStatus } from "../app/taskActions";
import { AppLink, StatusTag } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import { formatMetricValue, metricLabel } from "../utils/format";
import { suggestedHoldings, parseHoldings } from "./form";

interface Entry {
  k: number;
  task?: ResearchTask;
  error?: string;
}

function Accounts({ entries }: { entries: Entry[] }) {
  const [finished, setFinished] = useState(false);
  const ids = entries.map((row) => row.task?.id);
  const accounts = useApiResource(
    async (signal) => {
      const rows = await Promise.all(
        entries.map(async (entry) => {
          if (!entry.task) return { ...entry, account: null };
          try {
            const task = await researchApi.task(entry.task.id, signal);
            if (
              task.id !== entry.task.id ||
              !("backtest" in task.request) ||
              task.request.backtest.topk !== entry.k
            )
              throw new Error("任务与目标持股数不一致。");
            const id = task.result?.backtest_run_id;
            if (task.status === "succeeded" && !id)
              throw new Error("任务缺少回测编号。");
            const account =
              task.status === "succeeded" && id
                ? await api.backtest(id, signal)
                : null;
            if (account && account.id !== id)
              throw new Error("回测与任务记录不一致。");
            return { ...entry, task, account };
          } catch (error) {
            return { ...entry, account: null, error: describeError(error) };
          }
        }),
      );
      if (!signal.aborted)
        setFinished(
          rows.every(
            (row) =>
              !row.task || !["queued", "running"].includes(row.task.status),
          ),
        );
      return rows;
    },
    [ids],
    { pollMs: finished ? null : 3000 },
  );
  const rows = accounts.data ?? [];
  const versions = new Set(
    rows
      .filter((row) => row.account)
      .map((row) => row.task?.result?.factor_run_id),
  );
  const mismatch = versions.size > 1 || versions.has(undefined);
  return (
    <Flex vertical gap={12}>
      {mismatch && (
        <Alert
          type="warning"
          showIcon
          title="各账户的评分批次不一致，已暂停并排展示。请从任务详情核对输入版本。"
        />
      )}
      <Table
        rowKey="k"
        size="small"
        scroll={{ x: 680 }}
        pagination={false}
        loading={accounts.loading}
        dataSource={rows}
        columns={[
          { title: "持股数", render: (_, r) => "Top " + r.k },
          {
            title: "任务",
            render: (_, r) => (
              <Flex vertical align="start" gap={4}>
                {r.task && (
                  <AppLink to={paths.tasks(r.task.id)}>
                    <StatusTag status={displayStatus(r.task)} />
                  </AppLink>
                )}
                {(r.error || r.task?.error) && (
                  <Typography.Text type="danger">
                    {r.error || r.task?.error}
                  </Typography.Text>
                )}
              </Flex>
            ),
          },
          ...[
            "total_return",
            "sharpe_ratio",
            "max_drawdown",
            "avg_turnover",
          ].map((key) => ({
            title: key === "total_return" ? "扣费净收益" : metricLabel(key),
            key,
            render: (_: unknown, row: (typeof rows)[number]) =>
              mismatch
                ? "—"
                : formatMetricValue(key, row.account?.metrics?.[key]),
          })),
          {
            title: "账户",
            render: (_, r) =>
              r.account ? (
                <AppLink to={paths.backtest(r.account.id)}>查看回测</AppLink>
              ) : (
                "—"
              ),
          },
        ]}
      />
      <Flex justify="space-between" align="center">
        <Typography.Text type="secondary">
          关闭后仍可在任务中心查看各账户。
        </Typography.Text>
        <Button size="small" onClick={() => accounts.reload()}>
          刷新结果
        </Button>
      </Flex>
    </Flex>
  );
}

export function TopKComparison({
  request,
  size,
}: {
  request: ResearchRequest | null;
  size: number;
}) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [entries, setEntries] = useState<Entry[]>([]);
  const batch = useRef("");
  const frozen = useRef<ResearchRequest | null>(null);
  const maximum =
    request?.data.mode === "snapshot" ? size : Math.min(300, size);
  const minimum = Math.max(1, request?.backtest.n_drop ?? 1);
  const choices = parseHoldings(text);
  const valid =
    choices.length >= 2 &&
    choices.every(
      (k) => Number.isSafeInteger(k) && k >= minimum && k <= maximum,
    );
  function reset() {
    setEntries([]);
    setText(
      suggestedHoldings(minimum, maximum, request?.backtest.topk ?? 1).join(
        ", ",
      ),
    );
    frozen.current = request;
    batch.current = newIdempotencyKey("holdings");
  }
  async function run() {
    const original = frozen.current;
    if (!original || (!entries.length && !valid) || busy) return;
    setBusy(true);
    const rows: Entry[] = [];
    try {
      for (const k of choices) {
        const previous = entries.find((row) => row.k === k);
        if (previous?.task) {
          rows.push(previous);
          continue;
        }
        const suffix = " · Top " + k;
        const body = {
          ...original,
          name:
            Array.from(original.name)
              .slice(0, 80 - suffix.length)
              .join("") + suffix,
          backtest: { ...original.backtest, topk: k },
        };
        try {
          const task = await researchApi.submit(body, batch.current + "-" + k);
          rows.push({ k, task });
        } catch (error) {
          rows.push({ k, error: describeError(error) });
        }
      }
      setEntries(rows);
    } finally {
      setBusy(false);
    }
  }
  const ready = entries.length > 0;
  return (
    <>
      <Button
        block
        style={{ marginTop: 8 }}
        disabled={!request && !ready}
        onClick={() => {
          if (!ready) reset();
          setOpen(true);
        }}
      >
        对照不同持股数
      </Button>
      <Modal
        open={open}
        title="持股数对照 · Qlib"
        width={860}
        onCancel={() => setOpen(false)}
        closable={!busy}
        mask={{ closable: !busy }}
        keyboard={!busy}
        footer={null}
      >
        <Flex vertical gap={16}>
          <Typography.Text>
            每个持股数独立提交一次研究，沿用当前股票池、因子权重、区间、调仓和扣费规则。结果来自各自的
            Qlib 账户。
          </Typography.Text>
          {ready ? (
            <>
              <Accounts
                key={entries.map((r) => r.task?.id ?? "-").join(",")}
                entries={entries}
              />
              <Flex gap={8} justify="end">
                <Button onClick={reset} disabled={busy || !request}>
                  按当前配置新建对照
                </Button>
                {entries.some((e) => !e.task) && (
                  <Button
                    onClick={() => void run()}
                    disabled={!request}
                    loading={busy}
                  >
                    重试未提交项
                  </Button>
                )}
              </Flex>
            </>
          ) : (
            <>
              <Input
                aria-label="目标持股数序列"
                autoComplete="off"
                value={text}
                disabled={busy}
                onChange={(e) => setText(e.target.value)}
              />
              <Typography.Text type={valid ? "secondary" : "warning"}>
                至少填写两种持股数，范围 {minimum}–{maximum}
                ，用逗号分隔。原单次换出上限保持不变。
              </Typography.Text>
              <Button
                type="primary"
                disabled={!valid || !request}
                loading={busy}
                onClick={() => void run()}
              >
                提交 {choices.length} 个独立账户
              </Button>
            </>
          )}
        </Flex>
      </Modal>
    </>
  );
}
