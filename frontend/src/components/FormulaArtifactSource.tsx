import { useRef, useState } from "react";
import { Alert, Button, Flex } from "antd";
import {
  expressionText,
  formulaApi,
  type ArtifactFormulaSource,
  type FormulaSource,
} from "../api/formulas";
import { describeError, newIdempotencyKey } from "../api/http";
import { navigate, paths } from "../app/routes";
import { useApiResource } from "../hooks/useApiResource";
import { FormulaSearchSource } from "./FormulaSearchSource";
import { AppLink, Section } from "./ui";

export function FormulaArtifactSource({
  source,
  evaluationId,
  runId,
  horizon,
}: {
  source: ArtifactFormulaSource;
  evaluationId?: string;
  runId?: string;
  horizon?: string;
}) {
  if (typeof source === "object" && source !== null) {
    if (
      "kind" in source &&
      source.kind === "candidate_validation" &&
      typeof source.model_id === "string" &&
      typeof source.formula_id === "string"
    ) {
      const validation =
        source.task_id && source.task_id !== source.model_id
          ? source.task_id
          : undefined;
      return (
        <Section title="研究使用的公式">
          <Flex vertical gap={8}>
            <AppLink
              to={paths.alphaCandidates(
                source.model_id,
                source.formula_id,
                validation
                  ? { validation }
                  : runId
                    ? { run: runId }
                    : undefined,
              )}
            >
              查看原候选公式
            </AppLink>
            {typeof source.task_id === "string" && (
              <AppLink to={paths.tasks(source.task_id)}>
                {validation ? "查看单因子补跑任务" : "查看原训练任务"}
              </AppLink>
            )}
          </Flex>
        </Section>
      );
    }
    if (
      "id" in source &&
      typeof source.id === "string" &&
      typeof source.name === "string" &&
      Number.isInteger(source.revision) &&
      (typeof source.expression === "string" ||
        Array.isArray(source.expression))
    ) {
      return (
        <SavedFormulaArtifactSource
          source={source}
          evaluationId={evaluationId}
          runId={runId}
          horizon={horizon}
        />
      );
    }
  }
  return <Section title="研究使用的公式">该回测的公式来源暂不可查看。</Section>;
}

function SavedFormulaArtifactSource({
  source,
  evaluationId,
  runId,
  horizon,
}: {
  source: FormulaSource;
  evaluationId?: string;
  runId?: string;
  horizon?: string;
}) {
  const health = useApiResource(evaluationId ? formulaApi.health : null, [
    evaluationId,
  ]);
  const key = useRef<string | null>(null);
  const inFlight = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function replay() {
    if (inFlight.current || !evaluationId) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      key.current ??= newIdempotencyKey("formula-replay");
      const task = await formulaApi.replay(evaluationId, key.current);
      navigate(paths.tasks(task.id));
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  return (
    <Section title="研究使用的公式">
      <Flex vertical gap={8}>
        <AppLink to={paths.formulas(source.id, source.revision)}>
          {source.name}（第 {source.revision} 版）
        </AppLink>
        <AppLink
          to={paths.formulaResearch(source.id, source.revision, {
            evaluation: evaluationId,
            horizon,
            account: runId,
          })}
        >
          查看研究档案
        </AppLink>
        <code style={{ overflowWrap: "anywhere" }}>
          {expressionText(source.expression)}
        </code>
        <code style={{ overflowWrap: "anywhere" }}>{source.formula_id}</code>
        {source.template_source ? (
          <FormulaSearchSource
            source={source.template_source}
            previewId={source.template_source.preview_task_id}
          />
        ) : null}
        {evaluationId ? (
          <div>
            <Button
              loading={busy}
              disabled={health.data?.read_only === true}
              onClick={replay}
            >
              按冻结输入重放
            </Button>
          </div>
        ) : null}
        {error ? <Alert type="error" title={error} /> : null}
      </Flex>
    </Section>
  );
}
