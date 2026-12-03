import { useId, useMemo, type ReactNode, type Ref } from "react";
import {
  Button,
  Card,
  DatePicker,
  Form,
  InputNumber,
  Segmented,
  Select,
  Space,
} from "antd";
import dayjs, { type Dayjs } from "dayjs";
import { useMediaQuery } from "../../app/useMediaQuery";
import type { ResearchOptions } from "../../api/research";
import { dataRange, tradingDates, type FormState } from "../form";
import type { comparisonAdvice } from "../comparisonForm";
import type { Update } from "./types";
export function BacktestSection({
  form,
  options,
  update,
  earliest,
  comparison,
  dateGuideRef,
  rangeAction,
  fixedBenchmark,
}: {
  form: FormState;
  options: ResearchOptions;
  update: Update;
  earliest: string | null;
  comparison?: ReturnType<typeof comparisonAdvice>;
  dateGuideRef?: Ref<HTMLHeadingElement>;
  rangeAction?: ReactNode;
  fixedBenchmark?: string;
}) {
  const rangeId = useId();
  const narrow = useMediaQuery("(max-width: 767px)");
  const dates = useMemo(
    () => new Set(tradingDates(form, options)),
    [form, options],
  );
  const range = dataRange(form, options);
  const disabledDate = (day: Dayjs) => {
    const text = day.format("YYYY-MM-DD");
    if (range && (text < range.start || text > range.end)) return true;
    return dates.size > 0 && !dates.has(text);
  };
  const benchmarks = options.comparison_benchmarks ?? options.benchmarks;
  return (
    <Card title="3. 回测设置">
      <Form layout="vertical">
        <Form.Item
          label="回测区间"
          extra={
            earliest ? (
              <Space size={4}>
                <span>
                  按当前因子窗口，最早可从 {earliest}{" "}
                  开始（之前的数据用于预热）。
                </span>
                {form.start !== earliest ? (
                  <Button
                    size="small"
                    type="link"
                    onClick={() => update({ start: earliest })}
                  >
                    使用该日期
                  </Button>
                ) : null}
              </Space>
            ) : (
              "只能选择数据集内的交易日。"
            )
          }
          validateStatus={comparison?.dateIssues.length ? "error" : undefined}
          help={
            comparison ? (
              <div id={`${rangeId}-hint`}>
                {comparison.dateLimit !== undefined ? (
                  <div>
                    {comparison.mode === "split" ? "分段比较" : "当前配置"}最多{" "}
                    {comparison.dateLimit} 个自然日。
                  </div>
                ) : null}
                {comparison.mode === "split" && rangeAction ? (
                  <div>符合条件的多年收益对比可在「收益来源对照」中运行。</div>
                ) : null}
                {comparison.sessions !== null ? (
                  <div>
                    已选 {comparison.sessions} 个交易日
                    {comparison.warmup === null
                      ? ""
                      : `，预热需要 ${comparison.warmup} 个交易日`}
                    。
                  </div>
                ) : null}
                {comparison.dateIssues.length ? (
                  <div role="status">{comparison.dateIssues.join(" ")}</div>
                ) : null}
              </div>
            ) : undefined
          }
        >
          {(comparison || fixedBenchmark !== undefined) && narrow ? (
            <Space vertical style={{ width: "100%" }}>
              {(
                [
                  ["start", "回测开始日期"],
                  ["end", "回测结束日期"],
                ] as const
              ).map(([field, label]) => (
                <div key={field}>
                  <label htmlFor={`${rangeId}-${field}`}>{label}</label>
                  <DatePicker
                    id={`${rangeId}-${field}`}
                    aria-describedby={
                      comparison ? `${rangeId}-hint` : undefined
                    }
                    value={form[field] ? dayjs(form[field]) : null}
                    defaultPickerValue={
                      range
                        ? dayjs(field === "start" ? range.start : range.end)
                        : undefined
                    }
                    minDate={range ? dayjs(range.start) : undefined}
                    maxDate={range ? dayjs(range.end) : undefined}
                    disabledDate={(day, info) =>
                      info.type === "date" && disabledDate(day)
                    }
                    allowClear={false}
                    popupAlign={{
                      offset: [0, 0],
                      overflow: {
                        adjustX: false,
                        shiftX: true,
                        adjustY: true,
                        shiftY: true,
                      },
                    }}
                    onChange={(day) =>
                      update({ [field]: day?.format("YYYY-MM-DD") ?? "" })
                    }
                    style={{ width: "100%" }}
                  />
                </div>
              ))}
            </Space>
          ) : (
            <>
              <label className="sr-only" htmlFor={`${rangeId}-start`}>
                回测开始日期
              </label>
              <label className="sr-only" htmlFor={`${rangeId}-end`}>
                回测结束日期
              </label>
              <DatePicker.RangePicker
                id={{ start: `${rangeId}-start`, end: `${rangeId}-end` }}
                aria-describedby={comparison ? `${rangeId}-hint` : undefined}
                value={[
                  form.start ? dayjs(form.start) : null,
                  form.end ? dayjs(form.end) : null,
                ]}
                disabledDate={disabledDate}
                allowClear={false}
                onChange={(values) =>
                  update({
                    start: values?.[0]?.format("YYYY-MM-DD") ?? "",
                    end: values?.[1]?.format("YYYY-MM-DD") ?? "",
                  })
                }
              />
            </>
          )}
        </Form.Item>
        {comparison?.longRange || rangeAction ? (
          <div className="comparison-range-guide">
            {comparison?.longRange ? (
              <>
                <h3 ref={dateGuideRef} tabIndex={-1}>
                  多年区间
                </h3>
                {comparison.longRange.issues.length ? (
                  <>
                    <p>要使用多年区间，请先完成以下配置。</p>
                    <ul>
                      {comparison.longRange.issues.map((issue, index) => (
                        <li key={index}>{issue}</li>
                      ))}
                    </ul>
                  </>
                ) : (
                  <p>
                    当前配置可使用多年区间，最多{" "}
                    {comparison.longRange.maxCalendarDays} 个自然日、
                    {comparison.longRange.maxSessions}{" "}
                    个含预热交易日。后台会检查所选行情和有效样本。
                  </p>
                )}
              </>
            ) : null}
            {rangeAction}
          </div>
        ) : null}
        <div className="grid-3">
          <Form.Item
            label="目标持股数量"
            validateStatus={comparison?.holdingIssue ? "error" : undefined}
            help={
              comparison?.holdingIssue ? (
                <span id={`${rangeId}-holding`}>{comparison.holdingIssue}</span>
              ) : undefined
            }
          >
            <InputNumber
              aria-label="目标持股数量"
              aria-describedby={
                comparison?.holdingIssue ? `${rangeId}-holding` : undefined
              }
              min={1}
              max={300}
              value={form.topk}
              onChange={(v) => update({ topk: Number(v ?? 1) })}
              style={{ width: "100%" }}
              suffix="只"
            />
          </Form.Item>
          <Form.Item label="初始资金">
            <InputNumber
              min={1}
              step={10000}
              value={form.initialCash}
              onChange={(v) => update({ initialCash: Number(v ?? 0) })}
              style={{ width: "100%" }}
              suffix="元"
            />
          </Form.Item>
          <Form.Item
            label="评价基准"
            tooltip="只影响基准与相对绩效，不影响选股与成交"
          >
            {fixedBenchmark !== undefined ? (
              <span>{fixedBenchmark}</span>
            ) : (
              <Select
                value={form.benchmark}
                onChange={(benchmark: string) => update({ benchmark })}
                options={[
                  { value: "", label: "沿用数据集基准" },
                  ...benchmarks.map((item) => ({
                    value: item.code,
                    label: `${item.name}（${item.code}）`,
                  })),
                ]}
              />
            )}
          </Form.Item>
        </div>
        <div className="grid-3">
          <Form.Item
            label={fixedBenchmark !== undefined ? "持仓调仓" : "调仓频率"}
            tooltip="调仓日使用前一交易日收盘后的评分，次日开盘成交"
          >
            <Segmented
              block
              aria-label={fixedBenchmark !== undefined ? "持仓调仓" : undefined}
              value={form.rebalanceFrequency}
              onChange={(value) =>
                update({
                  rebalanceFrequency: value as FormState["rebalanceFrequency"],
                })
              }
              options={[
                { value: "daily", label: "每日" },
                { value: "weekly", label: "每周" },
                { value: "monthly", label: "每月" },
              ]}
            />
          </Form.Item>
          <Form.Item
            label="每次最多替换"
            tooltip="每个调仓日最多卖出并替换的持仓数量"
          >
            <InputNumber
              min={0}
              max={form.topk}
              value={form.nDrop}
              onChange={(v) => update({ nDrop: Number(v ?? 0) })}
              style={{ width: "100%" }}
              suffix="只"
            />
          </Form.Item>
          <Form.Item
            label="股票仓位"
            tooltip="可用资金中投入股票的比例，其余保留现金"
          >
            <InputNumber
              min={1}
              max={100}
              value={form.riskDegree}
              onChange={(v) => update({ riskDegree: Number(v ?? 0) })}
              style={{ width: "100%" }}
              suffix="%"
            />
          </Form.Item>
        </div>
      </Form>
    </Card>
  );
}
