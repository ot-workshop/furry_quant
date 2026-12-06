import { useId, useState } from "react";
import { Alert, Button, Flex, Select } from "antd";
import { expressionText, formulaApi, type FormulaInput } from "../api/formulas";
import { useApiResource } from "../hooks/useApiResource";
import FormulaDraftPanel from "./FormulaDraftPanel";

export function seedLine(input: FormulaInput): string {
  return typeof input === "string"
    ? input.replace(/\r?\n/g, " ").trim()
    : JSON.stringify(input);
}

export function seedsFromText(text: string): FormulaInput[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      if (line.startsWith("[")) {
        try {
          const parsed: unknown = JSON.parse(line);
          if (Array.isArray(parsed)) return parsed;
        } catch {
          // Keep invalid input so the server can report the formula syntax error.
        }
      }
      return line;
    });
}

function missingFields(expression: unknown[], allowed: string[]) {
  const missing = new Set<string>();
  function visit(input: unknown) {
    if (!Array.isArray(input)) return;
    if (
      input[0] === "field" &&
      typeof input[1] === "string" &&
      !allowed.includes(input[1])
    ) {
      missing.add(input[1]);
    }
    input.slice(1).forEach(visit);
  }
  visit(expression);
  return [...missing];
}

export default function AlphaSeedSources({
  fields,
  seeds,
  apply,
}: {
  fields: string[];
  seeds: FormulaInput[];
  apply: (items: FormulaInput[]) => void;
}) {
  const libraryId = useId();
  const library = useApiResource(formulaApi.list, []);
  const [selection, setSelection] = useState<string | undefined>();
  const [description, setDescription] = useState("");
  const entries = library.data?.items.filter((item) => !item.removed) ?? [];
  const picked = entries.find((entry) => entry.id === selection);
  const existing = new Set(seeds.map(expressionText));
  const choices = entries.map((entry) => {
    const missing = missingFields(entry.formula_version.expression, fields);
    const added = existing.has(expressionText(entry.expression));
    return {
      label: `${entry.name} · v${entry.revision}${added ? " · 已加入" : missing.length ? ` · 缺少字段 ${missing.join("、")}` : ""}`,
      value: entry.id,
      disabled: added || missing.length > 0,
    };
  });
  return (
    <Flex vertical gap={8}>
      <label htmlFor={libraryId}>从公式库挑选种子</label>
      {library.error ? (
        <Alert
          type="warning"
          title="公式库暂不可读"
          action={<Button onClick={library.reload}>重试</Button>}
        />
      ) : null}
      <Select
        id={libraryId}
        showSearch={{ optionFilterProp: "label" }}
        value={selection}
        options={choices}
        onChange={setSelection}
        loading={library.loading}
        placeholder="选择已保存的公式"
        notFoundContent="没有可显示的公式"
        allowClear
      />
      {picked ? <code>{expressionText(picked.expression)}</code> : null}
      <Flex>
        <Button
          disabled={
            !picked ||
            choices.find((choice) => choice.value === picked.id)?.disabled
          }
          onClick={() => {
            if (!picked) return;
            apply([picked.expression]);
            setSelection(undefined);
          }}
        >
          加入所选公式
        </Button>
      </Flex>
      <details className="formula-search-evidence">
        <summary>大模型生成种子</summary>
        <FormulaDraftPanel
          editorText=""
          editorBusy={false}
          description={description}
          setDescription={setDescription}
          apply={(expression) => apply([expression])}
          applyLabel="将草稿加入种子"
          applyCheck={(draft) => {
            const missing = missingFields(
              draft.formula_version.expression,
              fields,
            );
            return missing.length
              ? `请先选中计算字段 ${missing.join("、")}`
              : undefined;
          }}
        />
      </details>
    </Flex>
  );
}
