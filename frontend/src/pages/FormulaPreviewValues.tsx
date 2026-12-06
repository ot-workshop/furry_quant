import type { FormulaPreview } from "../api/formulas";
import { formatDateTime } from "../utils/format";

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
  missing_pe: "PE 缺失",
  nonpositive_pe: "PE 非正",
  unverified_pe_time: "PE 可用时点未核实",
  pe_not_for_signal_day: "PE 对应日与信号日不同",
  late_pe: "PE 晚于信号截点",
  missing_valuation: "估值缺失",
  unverified_valuation_time: "估值可用时点未核实",
  valuation_not_for_signal_day: "估值对应日与信号日不同",
  late_valuation: "估值晚于信号截点",
};

function displayValue(value: number, unit: FormulaPreview["value_unit"]) {
  if (unit === "ratio") return `${Number((value * 100).toPrecision(8))}%`;
  if (unit === "cny") return `${Number((value / 1e8).toPrecision(10))} 亿元`;
  return Number(value.toPrecision(10)).toString();
}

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
                : displayValue(row.value, preview.value_unit)}
            </code>
            {row.valuation_inputs ? (
              <small className="formula-preview-financial formula-muted">
                {Object.entries(row.valuation_inputs).map(([field, input]) => (
                  <span key={field}>
                    {field} {input.value ?? "缺失"}
                    {field === "total_mv" ? " 元" : ""} · 对应日{" "}
                    {input.asof?.slice(0, 10) ?? "未记录"} · 可用时间（北京）{" "}
                    {formatDateTime(input.available_at, "Asia/Shanghai")}
                    {input.eligible ? "" : " · 未采用"}{" "}
                  </span>
                ))}
              </small>
            ) : null}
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
