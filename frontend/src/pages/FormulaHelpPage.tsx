import { useRef, useState } from "react";
import { Button } from "antd";
import { formulaApi, type FormulaSyntax } from "../api/formulas";
import { focusNavigationHeading, paths } from "../app/routes";
import { AppLink, ErrorState, PageHeader } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import "./formulaLibrary.css";
import "./formulaHelp.css";

const CONTENTS = [
  ["start", "从哪里开始"],
  ["syntax", "字段和函数"],
  ["examples", "试算与模板"],
  ["research", "保存与研究"],
] as const;

function CopyExpression({ expression }: { expression: string }) {
  const code = useRef<HTMLElement>(null);
  const [message, setMessage] = useState("");

  async function copy() {
    try {
      await navigator.clipboard.writeText(expression);
      setMessage("已复制");
    } catch {
      const block = code.current;
      if (!block) return;
      const range = document.createRange();
      range.selectNodeContents(block);
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      setMessage("已选中公式，可手动复制");
    }
  }

  return (
    <div className="formula-help-expression">
      <pre tabIndex={0} aria-label="可复制表达式">
        <code ref={code}>{expression}</code>
      </pre>
      <div className="formula-help-copy">
        <Button onClick={() => void copy()}>复制公式</Button>
        <span role="status">{message}</span>
      </div>
    </div>
  );
}

function SyntaxCatalog({ catalog }: { catalog: FormulaSyntax }) {
  return (
    <>
      <p>
        字段按每只股票的交易日读取。普通开、高、低、收使用未复权价格。跨日期比较收益时用复权收盘价。
      </p>
      <dl className="formula-help-fields">
        {catalog.fields.map((field) => {
          const info = catalog.field_details?.[field];
          return (
            <div key={field}>
              <dt>
                <code>{field}</code>
              </dt>
              <dd>
                {info ? `${info.label} · ${info.unit}` : "日线字段"}
                {info?.source === "valuation" ? "，需要样本提供可用估值" : ""}
                {info?.source === "financial" ? "，需要冻结财务版本" : ""}
              </dd>
            </div>
          );
        })}
      </dl>
      <h3>函数与窗口</h3>
      <ul className="formula-help-functions">
        {catalog.functions.map(({ name, domain, min_window, max_window }) => (
          <li key={name}>
            <code>
              {name}({min_window === undefined ? "表达式" : "表达式, 窗口"})
            </code>
            {min_window === undefined ? (
              <span>{domain ?? "取绝对值"}</span>
            ) : (
              <span>
                窗口 {min_window}–{max_window} 个交易日
              </span>
            )}
          </li>
        ))}
      </ul>
    </>
  );
}

export default function FormulaHelpPage() {
  const syntax = useApiResource(formulaApi.syntax, []);
  const catalog = syntax.data;
  return (
    <>
      <PageHeader
        title="公式库使用说明"
        headingRef={focusNavigationHeading}
        extra={
          <div className="formula-header-actions">
            <AppLink to={paths.formulas()} focusHeading button={{}}>
              返回公式库
            </AppLink>
          </div>
        }
      />
      <div className="formula-help">
        <nav aria-label="使用说明目录" className="formula-help-contents">
          <ul>
            {CONTENTS.map(([id, label]) => (
              <li key={id}>
                <a href={`#formula-help-${id}`}>{label}</a>
              </li>
            ))}
          </ul>
        </nav>
        <article className="formula-help-article">
          <section aria-labelledby="formula-help-start">
            <h2 id="formula-help-start" tabIndex={-1}>
              从哪里开始
            </h2>
            <ul className="formula-help-entry-points">
              <li>
                <AppLink to={paths.formulas()} focusHeading>
                  手写公式
                </AppLink>
                ，在编辑器写表达式，或从字段与函数速查插入。
              </li>
              <li>
                <AppLink to={paths.formulaFromText()} focusHeading>
                  文字转因子
                </AppLink>
                ，用自然语言描述想法，生成可编辑的草稿。推理不可用时可回公式库手写。
              </li>
              <li>
                <AppLink to={paths.formulaGenerate()} focusHeading>
                  自动生成候选
                </AppLink>
                ，在页面列出的合成样例上试算候选。
              </li>
            </ul>
            <ol>
              <li>点击「校验表达式」，核对语法、函数参数和所需历史。</li>
              <li>选择一个固定行情样本，点击「试算」，核对数值和空值原因。</li>
              <li>填入可辨认的名称，点击「保存公式」，创建第 1 版。</li>
            </ol>
          </section>
          <section aria-labelledby="formula-help-syntax">
            <h2 id="formula-help-syntax" tabIndex={-1}>
              字段和函数
            </h2>
            {catalog ? <SyntaxCatalog catalog={catalog} /> : null}
            {syntax.error ? (
              <ErrorState message={syntax.error} onRetry={syntax.reload} />
            ) : null}
            {syntax.loading && !catalog ? (
              <p role="status">正在读取可执行目录…</p>
            ) : null}
          </section>
          <section aria-labelledby="formula-help-examples">
            <h2 id="formula-help-examples" tabIndex={-1}>
              试算与模板
            </h2>
            <p>
              试算显示各股最近五个交易日的表达式原值。窗口还需要前面的交易日。出现「历史不足」可缩短窗口或换更长的样本。遇到缺字段、停牌或运算无效，先读对应行的原因。
            </p>
            {catalog?.examples[0] ? (
              <>
                <h3>上一交易日至当日的复权收益率</h3>
                <CopyExpression expression={catalog.examples[0]} />
              </>
            ) : null}
            {catalog?.examples[1] ? (
              <>
                <h3>滚动平均成交量</h3>
                <p>成交量以股计，输出与原成交量同单位。</p>
                <CopyExpression expression={catalog.examples[1]} />
              </>
            ) : null}
            {catalog?.templates?.length ? (
              <>
                <h3>内置因子的常用模板</h3>
                <p>
                  在连续有效行情下，模板与对应内置因子的排序一致。停牌或缺行情会影响覆盖。下面的预热是信号日前需要的交易日。
                </p>
                {catalog.templates.map((template) => (
                  <div className="formula-help-template" key={template.id}>
                    <h4>{template.label}</h4>
                    <p>
                      {template.direction}。预热 {template.lookback} 个交易日。
                    </p>
                    <CopyExpression expression={template.expression} />
                  </div>
                ))}
              </>
            ) : null}
            {catalog?.financial_example ? (
              <>
                <h3>使用财报计算盈利收益率</h3>
                <p>
                  选择有财报覆盖和总市值的固定行情样本。冻结版本按信号日 15:00
                  已可用的财报取值。TTM
                  归母净利润和市值都按人民币元计，零利润会给出
                  0。总市值须为正，缺少当日可用财务值会显示空值。
                </p>
                <CopyExpression
                  expression={catalog.financial_example.expression}
                />
              </>
            ) : null}
          </section>
          <section aria-labelledby="formula-help-research">
            <h2 id="formula-help-research" tabIndex={-1}>
              保存与研究
            </h2>
            <p>
              保存后的修改会创建新版本。历史研究使用提交时绑定的公式版本、行情和所需财务版本。可直接用固定快照试算，也可把已保存公式带入新建研究、方案比较和收益来源对照。支持固定快照、沪深300历史成分及全市场行情仓库，可按日筛选或在全市场中自选股票。
            </p>
            <p>
              历史指数按当时已知且在执行日生效的名单评分。调入前的公开行情可用于预热，调出后按实际交易限制退出。不同股票的原值按当日横截面转为百分位分数，组合按权重加权并可调仓。试算原值、评分和回测收益各有自己的口径。
            </p>
            <AppLink
              to={paths.formulas()}
              button={{ type: "primary" }}
              focusHeading
              className="formula-help-go"
            >
              回公式库试算
            </AppLink>
          </section>
        </article>
      </div>
    </>
  );
}
