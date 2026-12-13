import { comparisonSplitDates } from "../research/comparisonForm";
import { buildExperiment } from "../research/experiments";
import { useId } from "react";
import { Card, DatePicker, Form, Space, Typography } from "antd";
import dayjs from "dayjs";
import { type ResearchOptions } from "../api/research";
import { type FormState } from "../research/form";
import type { Dispatch, SetStateAction } from "react";

type Splits = { validation: string; trainEnd?: string };
export function ExperimentSplitFields({
  form,
  options,
  splits,
  setSplits,
  built,
}: {
  form: FormState;
  options: ResearchOptions;
  splits: Splits;
  setSplits: Dispatch<SetStateAction<Splits>>;
  built: ReturnType<typeof buildExperiment>;
}) {
  const splitHint = useId();
  const dates = comparisonSplitDates(form, options);
  const longest = Math.max(0, ...form.horizons);
  const minDays = Math.max(2, longest + 1);
  const available = dates.filter(
    (_, i) => i >= minDays && i <= dates.length - minDays,
  );
  const first = available[0];
  const last = available.at(-1);
  return (
    <Card title="分段">
      <Typography.Paragraph id={splitHint} type="secondary">
        训练与验证依次使用互不重叠的交易日。每段须超过最长评估持有期（
        {longest} 日），至少 {minDays} 个交易日。总区间之前的预热不计入分段。
      </Typography.Paragraph>
      <Space size={24} wrap>
        {splits.trainEnd && (
          <Form.Item
            label="训练段结束"
            htmlFor={splitHint + "-train-end"}
            style={{ marginBottom: 0 }}
          >
            <DatePicker
              id={splitHint + "-train-end"}
              value={dayjs(splits.trainEnd)}
              disabledDate={(day, info) =>
                info.type === "date" &&
                !dates.includes(day.format("YYYY-MM-DD"))
              }
              allowClear={false}
              onChange={(day) =>
                setSplits((current) => ({
                  ...current,
                  trainEnd: day?.format("YYYY-MM-DD"),
                }))
              }
            />
          </Form.Item>
        )}
        <Form.Item
          label="验证段开始"
          htmlFor={`${splitHint}-validation`}
          style={{ marginBottom: 0 }}
        >
          <DatePicker
            id={`${splitHint}-validation`}
            aria-describedby={splitHint}
            popupAlign={{
              offset: [0, 0],
              overflow: {
                adjustX: false,
                shiftX: true,
                adjustY: true,
                shiftY: true,
              },
            }}
            value={splits.validation ? dayjs(splits.validation) : null}
            defaultPickerValue={first ? dayjs(first) : undefined}
            minDate={first ? dayjs(first) : undefined}
            maxDate={last ? dayjs(last) : undefined}
            disabled={!first && !splits.validation}
            disabledDate={(day, info) =>
              info.type === "date" &&
              !available.includes(day.format("YYYY-MM-DD"))
            }
            onChange={(day) =>
              setSplits((current) => ({
                ...current,
                validation: day?.format("YYYY-MM-DD") ?? "",
              }))
            }
          />
        </Form.Item>
      </Space>
      {!available.length ? (
        <Typography.Paragraph type="secondary" style={{ marginTop: 12 }}>
          当前区间没有可选的分段起点。请扩大总区间、缩短最长持有期或清除已选分段日期。
        </Typography.Paragraph>
      ) : null}
      {built.segments.map((period) => (
        <Typography.Paragraph
          key={period.name}
          style={{ marginTop: 8, marginBottom: 0 }}
        >
          {period.name} {period.start} 至 {period.end || "未确定"} ·{" "}
          {period.count} 个交易日
        </Typography.Paragraph>
      ))}
      {splits.validation && built.periodIssues.length ? (
        <Typography.Paragraph
          type="danger"
          role="status"
          style={{ marginTop: 8, marginBottom: 0 }}
        >
          {built.periodIssues.join(" ")}
        </Typography.Paragraph>
      ) : null}
    </Card>
  );
}
