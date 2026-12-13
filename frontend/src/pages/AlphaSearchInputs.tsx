import { Alert, Flex, Input, Select } from "antd";
import { type AlphaSnapshot } from "../api/alphaSearch";
import type { Dispatch, SetStateAction } from "react";
import type { AlphaFold } from "../api/alphaSearch";

const PERIODS = [
  ["train", "训练"],
  ["validation", "验证"],
  ["test", "留出"],
] as const;
export function AlphaFoldFields({
  snapshot,
  folds,
  setFolds,
}: {
  snapshot: AlphaSnapshot;
  folds: AlphaFold[];
  setFolds: Dispatch<SetStateAction<AlphaFold[]>>;
}) {
  function updatePeriod(
    index: number,
    phase: (typeof PERIODS)[number][0],
    side: 0 | 1,
    value: string,
  ) {
    setFolds((current) =>
      current.map((fold, i) =>
        i === index
          ? {
              ...fold,
              [phase]:
                side === 0 ? [value, fold[phase][1]] : [fold[phase][0], value],
            }
          : fold,
      ),
    );
  }
  return (
    <>
      {" "}
      {folds.map((fold, i) => (
        <fieldset className="alpha-search-fold" key={i}>
          <legend>第 {i + 1} 折</legend>
          {PERIODS.map(([phase, label]) => (
            <div key={phase} className="alpha-search-period">
              <label>
                {label}起始
                <Input
                  type="date"
                  required
                  min={snapshot.start}
                  max={snapshot.end}
                  value={fold[phase][0]}
                  onChange={(event) =>
                    updatePeriod(i, phase, 0, event.target.value)
                  }
                />
              </label>
              <label>
                {label}结束
                <Input
                  type="date"
                  required
                  min={fold[phase][0] || snapshot.start}
                  max={snapshot.end}
                  value={fold[phase][1]}
                  onChange={(event) =>
                    updatePeriod(i, phase, 1, event.target.value)
                  }
                />
              </label>
            </div>
          ))}
          <label>
            观察截止
            <Input
              type="date"
              required
              min={fold.test[1] || snapshot.start}
              max={snapshot.end}
              value={fold.observation_end}
              onChange={(event) =>
                setFolds((current) =>
                  current.map((row, index) =>
                    index === i
                      ? { ...row, observation_end: event.target.value }
                      : row,
                  ),
                )
              }
            />
          </label>
        </fieldset>
      ))}
    </>
  );
}
export function AlphaSnapshotFields({
  snapshot,
  minCodes,
  codes,
  fields,
  setCodes,
  setFields,
}: {
  snapshot: AlphaSnapshot;
  minCodes: number;
  codes: string[];
  fields: string[];
  setCodes: (items: string[]) => void;
  setFields: (items: string[]) => void;
}) {
  return (
    <>
      {" "}
      <div className="alpha-dataset-meta">
        <span>
          {snapshot.start} 至 {snapshot.end} · {snapshot.codes.length} 只股票 ·{" "}
          {snapshot.sessions} 个交易日
        </span>
        <span>
          行情版本 <code>{snapshot.version}</code>
          {snapshot.financial_version ? (
            <>
              {" "}
              · 财务版本 <code>{snapshot.financial_version}</code>
            </>
          ) : null}
        </span>
      </div>
      {snapshot.is_synthetic === false ? (
        <Alert
          type="info"
          title="历史行情可用时点未认证"
          description="研究按交易日 18:00 估计当日行情可用。历史供应商修订和原始发布时间未认证。"
        />
      ) : null}
      <div className="alpha-data-fields">
        <Flex vertical gap={6}>
          <label htmlFor="alpha-codes">
            股票池（{minCodes}–{snapshot.codes.length} 只）
          </label>
          <Select
            mode="multiple"
            id="alpha-codes"
            value={codes}
            options={snapshot.codes.map((code) => ({
              label: code,
              value: code,
            }))}
            onChange={setCodes}
            maxCount={snapshot.codes.length}
            maxTagCount="responsive"
          />
          <p className="formula-muted" aria-live="polite">
            已选 {codes.length} 只股票
          </p>
        </Flex>
        <Flex vertical gap={6}>
          <label htmlFor="alpha-fields">计算字段</label>
          <Select
            mode="multiple"
            id="alpha-fields"
            value={fields}
            options={snapshot.fields.map((field) => ({
              label: field,
              value: field,
            }))}
            onChange={setFields}
            maxTagCount="responsive"
          />
        </Flex>
      </div>
    </>
  );
}
