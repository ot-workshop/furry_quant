import type { FormulaPreview } from "../api/formulas";

const REASONS: Record<string, string> = {
  warmup: "历史不足",
  window_missing: "窗口内有缺值",
  missing_input: "输入缺失",
  non_finite_input: "输入非有限",
  non_finite_result: "结果非有限",
  division_by_zero: "除零",
  suspended: "停牌",
  invalid_adjustment: "复权因子无效",
};

export function FormulaPreviewValues({ preview }: { preview: FormulaPreview }) {
  return (
    <>
      <p className="formula-muted formula-preview-meta">
        最近五个交易日 · <code>{preview.data_version}</code>
      </p>
      <p className="formula-muted formula-preview-meta">
        试算版本 <code>{preview.formula_id}</code>
      </p>
      <ul className="formula-preview">
        {preview.rows.map((row) => (
          <li key={`${row.date}:${row.instrument}`}>
            <span>{row.date}</span>
            <span>{row.instrument}</span>
            <code>
              {row.value === null
                ? (REASONS[row.reason ?? ""] ?? "缺失")
                : Number(row.value.toPrecision(10)).toString()}
            </code>
          </li>
        ))}
      </ul>
    </>
  );
}
