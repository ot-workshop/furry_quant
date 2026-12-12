import { useEffect, useRef, useState } from "react";
import { ExperimentOutlined } from "@ant-design/icons";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Space,
  Tag,
  Typography,
} from "antd";
import {
  lab,
  type CandidateFeasibility,
  type FactorAnalysis,
} from "../api/alphaLab";
import { describeError, isAbortError } from "../api/http";
import { Disclosure } from "../components/Disclosure";
import { useApiResource } from "../hooks/useApiResource";

const dimensionLabels = {
  data: "数据可用性",
  signal: "截面信号",
  execution: "成交可行性",
  robustness: "窗口扰动稳健性",
};

function Feasibility({ report }: { report: CandidateFeasibility }) {
  return (
    <div>
      <Space wrap>
        <Typography.Text strong>回测可行性</Typography.Text>
        <Tag
          color={
            report.status === "blocked"
              ? "red"
              : report.score === null
                ? "gold"
                : "blue"
          }
        >
          {report.status === "blocked"
            ? "存在阻断项"
            : report.score === null
              ? "待核验"
              : `${report.score} / 100`}
        </Tag>
        {report.status === "pending" && report.checked_maximum > 0 && (
          <Typography.Text type="secondary">
            已核验 {report.checked_points} / {report.checked_maximum} 分
          </Typography.Text>
        )}
      </Space>
      {report.blockers.length > 0 && (
        <Alert
          type="warning"
          showIcon
          description={report.blockers.join("。 ")}
          style={{ marginTop: 8 }}
        />
      )}
      <Typography.Paragraph type="secondary" style={{ margin: "8px 0" }}>
        {report.effect_evidence}
      </Typography.Paragraph>
      <Disclosure label="查看评分依据">
        <Descriptions
          column={1}
          size="small"
          items={report.dimensions.map((item) => ({
            key: item.id,
            label: dimensionLabels[item.id],
            children: (
              <div>
                <Typography.Text strong>
                  {item.points === null
                    ? `待核验 · ${item.maximum} 分`
                    : `${item.points} / ${item.maximum} 分`}
                </Typography.Text>
                {item.evidence.map((line) => (
                  <div key={line}>{line}</div>
                ))}
              </div>
            ),
          }))}
        />
      </Disclosure>
    </div>
  );
}

export default function AlphaLabFactorAnalysis({
  modelId,
  formulaId,
  runId,
}: {
  modelId: string;
  formulaId: string;
  runId?: string;
}) {
  const status = useApiResource(lab.analysisStatus, []);
  const feasibility = useApiResource(
    (signal) => lab.feasibility(modelId, formulaId, signal, runId),
    [modelId, formulaId, runId],
  );
  const active = useRef<AbortController | null>(null);
  const [result, setResult] = useState<FactorAnalysis | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => () => active.current?.abort(), []);

  async function analyze() {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setError("");
    try {
      const next = await lab.analyzeCandidate(
        modelId,
        formulaId,
        controller.signal,
        runId,
      );
      if (!controller.signal.aborted) setResult(next);
    } catch (failure) {
      if (!controller.signal.aborted && !isAbortError(failure))
        setError(describeError(failure));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
      active.current = null;
    }
  }

  return (
    <Card
      size="small"
      title="大模型分析"
      style={{ margin: "18px 0" }}
      extra={result ? <Tag>{result.model}</Tag> : undefined}
    >
      <Space orientation="vertical" size={12} style={{ width: "100%" }}>
        {feasibility.loading && (
          <Typography.Text type="secondary">
            正在核验回测可行性…
          </Typography.Text>
        )}
        {feasibility.data && <Feasibility report={feasibility.data} />}
        {feasibility.error && (
          <Alert
            showIcon
            type="warning"
            title="暂时无法读取回测可行性"
            action={
              <Button type="link" size="small" onClick={feasibility.reload}>
                重试
              </Button>
            }
          />
        )}
        <Typography.Text type="secondary">
          模型会结合公式、验证摘要和评分依据解释可行性。
        </Typography.Text>
        {status.error && (
          <Alert
            type="warning"
            showIcon
            title={status.error}
            action={
              <Button type="link" size="small" onClick={status.reload}>
                检查配置
              </Button>
            }
          />
        )}
        {status.data?.available === false && (
          <Alert
            type="info"
            showIcon
            title="大模型服务未配置"
            description="在服务端配置模型地址、名称和 API Key，重启后刷新本页。"
          />
        )}
        {status.data?.available && (
          <Button
            onClick={() => void analyze()}
            loading={busy}
            icon={<ExperimentOutlined aria-hidden />}
            disabled={busy}
          >
            {result ? "重新分析" : "分析这条因子"}
          </Button>
        )}
        {error && <Alert showIcon type="error" title={error} />}
        {result && (
          <div aria-live="polite">
            <Typography.Title level={5}>公式解释</Typography.Title>
            <Typography.Paragraph>{result.explanation}</Typography.Paragraph>
            <Typography.Title level={5}>可行性</Typography.Title>
            <Typography.Paragraph>{result.feasibility}</Typography.Paragraph>
            <Typography.Title level={5}>风险</Typography.Title>
            <ul>
              {result.risks.map((item, index) => (
                <li key={index}>{item}</li>
              ))}
            </ul>
            <Typography.Title level={5}>建议验证</Typography.Title>
            <ul>
              {result.checks.map((item, index) => (
                <li key={index}>{item}</li>
              ))}
            </ul>
            <Typography.Text type="secondary">
              模型解读基于当前归档。留出期表现以 Qlib 的独立验证结果为准。
            </Typography.Text>
          </div>
        )}
      </Space>
    </Card>
  );
}
