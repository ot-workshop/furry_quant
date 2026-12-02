import { useRef, useState } from "react";
import { Alert, Button, Flex } from "antd";
import {
  expressionText,
  formulaApi,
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
}: {
  source: FormulaSource;
  evaluationId?: string;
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
