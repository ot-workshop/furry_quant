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
  invalid_log_domain: "对数参数须大于 0",
  invalid_sqrt_domain: "平方根参数须大于或等于 0",
  missing_financial_input: "当日财务字段缺失",
  nonpositive_valuation: "估值须大于 0",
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
      {preview.financial_version ? (
        <p className="formula-muted formula-preview-meta">
          冻结财务版本 <code>{preview.financial_version}</code>
        </p>
      ) : null}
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
            {row.financial_inputs ? (
              <small className="formula-preview-financial formula-muted">
                当日可见报告期 {row.financial_inputs.report_period ?? "未记录"}{" "}
                · 可用时间 {row.financial_inputs.available_at ?? "未记录"} ·{" "}
                {Object.entries(row.financial_inputs.values)
                  .map(
                    ([field, value]) =>
                      `${field} ${value ?? "缺失"}${field === "ttm_net_profit" ? " 元" : ""}`,
                  )
                  .join(" · ")}
              </small>
            ) : null}
          </li>
        ))}
      </ul>
    </>
  );
}
