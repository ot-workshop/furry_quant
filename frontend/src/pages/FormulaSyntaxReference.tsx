import { Button, Flex } from "antd";
import { formulaApi } from "../api/formulas";
import { ErrorState } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";

export function FormulaSyntaxReference({
  disabled,
  insert,
}: {
  disabled: boolean;
  insert: (snippet: string, caretOffset?: number) => void;
}) {
  const syntax = useApiResource(formulaApi.syntax, []);

  return (
    <details className="formula-syntax-reference">
      <summary>字段与函数速查</summary>
      {syntax.error ? (
        <ErrorState message={syntax.error} onRetry={syntax.reload} />
      ) : syntax.data ? (
        <div className="formula-syntax-content">
          <p className="formula-muted">
            选择一项插入到光标处，或替换已选中的文字。
          </p>
          <h3>日线字段</h3>
          <Flex gap={8} wrap className="formula-actions">
            {syntax.data.fields.map((field) => (
              <Button
                key={field}
                disabled={disabled}
                onClick={() => insert(field)}
              >
                <code>{field}</code>
              </Button>
            ))}
          </Flex>
          <h3>函数</h3>
          <ul>
            {syntax.data.functions.map(({ name, min_window, max_window }) => (
              <li key={name}>
                <Flex align="center" gap={8} wrap className="formula-actions">
                  <Button
                    disabled={disabled}
                    onClick={() => insert(`${name}()`, name.length + 1)}
                  >
                    <code>{name}(表达式, 窗口)</code>
                  </Button>
                  <span className="formula-muted">
                    窗口 {min_window}–{max_window} 个交易日
                  </span>
                </Flex>
              </li>
            ))}
          </ul>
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
    </details>
  );
}
