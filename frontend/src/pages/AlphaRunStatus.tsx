import { Alert, Card, Flex, Progress, Tag } from "antd";
import type { ReactNode } from "react";
import type { AlphaSearchRequest } from "../api/alphaSearch";
import type { ResearchTask } from "../api/research";
import { StatusTag } from "../components/ui";
import { rollingHorizon } from "../evaluation/evaluationReports";

export function AlphaRunStatus({
  title,
  task,
  plan,
  actions,
  error,
  showHorizons = true,
  children,
}: {
  title: string;
  task: Pick<ResearchTask, "status"> &
    Partial<Pick<ResearchTask, "message" | "progress">>;
  plan: AlphaSearchRequest;
  actions?: ReactNode;
  error?: string | null;
  showHorizons?: boolean;
  children?: ReactNode;
}) {
  const running = task.status === "running";
  const progress = task.progress;
  const message = task.message?.replace(
    /\b(d1|d3|d5|w1_calendar|m1_calendar)\b(?= 第 \d+ 折)/g,
    rollingHorizon,
  );
  return (
    <Card className="alpha-run-status">
      <Flex vertical gap={14}>
        <Flex justify="space-between" align="center" gap={12} wrap>
          <Flex gap={10} align="center" wrap>
            <h2>{title}</h2>
            <StatusTag status={task.status} />
          </Flex>
          {actions && (
            <Flex gap={8} wrap>
              {actions}
            </Flex>
          )}
        </Flex>
        {message && task.status !== "succeeded" && (
          <div role="status">{message}</div>
        )}
        {running && progress && progress.total > 0 && (
          <Progress
            aria-label="任务阶段进度"
            percent={(progress.completed / progress.total) * 100}
            status="active"
            showInfo={false}
          />
        )}
        <Flex align="center" gap={8} wrap className="alpha-run-scope">
          <span>
            {plan.codes.length} 只股票 · {plan.folds.length} 折
          </span>
          {showHorizons &&
            plan.horizon_ids.map((horizon) => (
              <Tag key={horizon}>{rollingHorizon(horizon)}</Tag>
            ))}
        </Flex>
        {error && <Alert type="warning" title={error} />}
        {children}
      </Flex>
    </Card>
  );
}
