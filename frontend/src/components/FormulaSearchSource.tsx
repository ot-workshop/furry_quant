import { Tag } from "antd";
import type { SearchSource } from "../api/formulas";
import { paths } from "../app/routes";
import { AppLink } from "./ui";

export function FormulaSearchSource({
  source,
  previewId,
}: {
  source: SearchSource;
  previewId?: string;
}) {
  if (!source.sample.is_synthetic) return null;
  return (
    <div className="formula-fields">
      <p className="formula-muted">
        <Tag>合成样例</Tag>
        {source.sample.data_version} · 预算版本 {source.budget.version} ·{" "}
        {source.budget.trial_limit} 个验证名额
      </p>
      <AppLink to={paths.formulaGenerate(source.search_task_id, previewId)}>
        查看原始候选任务
      </AppLink>
      <details className="formula-search-evidence">
        <summary>公式来源摘要</summary>
        <ul>
          <li>
            快照 <code>{source.sample.snapshot_sha256}</code>
          </li>
          <li>
            可用时间证据 <code>{source.sample.evidence_sha256}</code>
          </li>
          <li>
            滚动验证 <code>{source.rolling_id}</code>
          </li>
          <li>
            试验账本 <code>{source.trials_sha256}</code>
          </li>
        </ul>
      </details>
    </div>
  );
}
