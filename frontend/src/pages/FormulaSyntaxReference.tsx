import { Disclosure } from "../components/Disclosure";
import { Button, Flex } from "antd";
import { formulaApi } from "../api/formulas";
import { ErrorState } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";

export function FormulaSyntaxReference({
  disabled,
  insert,
  valuationFields,
  financialAvailable,
}: {
  disabled: boolean;
  valuationFields: string[];
  financialAvailable: boolean;
  insert: (snippet: string, caretOffset?: number) => void;
}) {
  const syntax = useApiResource(formulaApi.syntax, []);

  return (
    <Disclosure className="formula-syntax-reference" label="字段与函数速查">
      {syntax.error ? (
        <ErrorState message={syntax.error} onRetry={syntax.reload} />
      ) : syntax.data ? (
        <div className="formula-syntax-content">
          <p className="formula-muted">
            选择一项插入到光标处，或替换已选中的文字。
          </p>
          <h3>可用字段</h3>
          <Flex gap={8} wrap className="formula-actions">
            {syntax.data.fields
              .filter((field) => {
                const source = syntax.data?.field_details?.[field]?.source;
                if (source === "financial") return financialAvailable;
                if (source === "valuation")
                  return valuationFields.includes(field);
                return true;
              })
              .map((field) => (
                <Button
                  key={field}
                  disabled={disabled}
                  onClick={() => insert(field)}
                >
                  <code>{field}</code>
                </Button>
              ))}
          </Flex>
          {syntax.data.field_details && !financialAvailable ? (
            <p className="formula-muted">
              选择有财报覆盖的固定行情样本后，可点选财务字段。
            </p>
          ) : null}
          <h3>函数</h3>
          <ul>
            {syntax.data.functions.map(
              ({ name, min_window, max_window, domain }) => (
                <li key={name}>
                  <Flex align="center" gap={8} wrap className="formula-actions">
                    <Button
                      disabled={disabled}
                      onClick={() => insert(`${name}()`, name.length + 1)}
                    >
                      <code>
                        {name}(表达式{min_window === undefined ? "" : ", 窗口"})
                      </code>
                    </Button>
                    {min_window !== undefined ? (
                      <span className="formula-muted">
                        窗口 {min_window}–{max_window} 个交易日
                      </span>
                    ) : domain ? (
                      <span className="formula-muted">{domain}</span>
                    ) : null}
                  </Flex>
                </li>
              ),
            )}
          </ul>
          {syntax.data.templates?.length ? (
            <>
              <h3>因子模板</h3>
              <ul className="formula-actions">
                {syntax.data.templates.map((template) => (
                  <li key={template.id}>
                    <Button
                      disabled={disabled}
                      onClick={() => insert(template.expression)}
                    >
                      {template.label}
                    </Button>{" "}
                    <span className="formula-muted">
                      {template.direction} · 预热 {template.lookback} 个交易日
                    </span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          <h3>示例</h3>
          <ul className="formula-actions">
            {syntax.data.examples.map((example) => (
              <li key={example}>
                <Button disabled={disabled} onClick={() => insert(example)}>
                  <code>{example}</code>
                </Button>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="formula-muted" role="status">
          正在读取公式语法…
        </p>
      )}
    </Disclosure>
  );
}
