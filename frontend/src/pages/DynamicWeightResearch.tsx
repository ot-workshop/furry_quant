import {
  createContext,
  useContext,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ComponentPropsWithRef,
} from "react";
import {
  Alert,
  Button,
  Card,
  DatePicker,
  Flex,
  InputNumber,
  Typography,
} from "antd";
import dayjs from "dayjs";
import { formulaApi } from "../api/formulas";
import { navigate, paths } from "../app/routes";
import type {
  DynamicWeightRequest,
  DynamicWeightRules,
  ResearchOptions,
} from "../api/research";
import { AppLink, MonoId } from "../components/ui";
import { useApiResource } from "../hooks/useApiResource";
import {
  buildRequest,
  mergeDraft,
  defaultForm,
  earliestStart,
  equalWeights,
  formFromRequest,
  pruneFactors,
  requiredHistory,
  requiresFinancialVersion,
  tradingDates,
  type FormState,
} from "../research/form";
import {
  BacktestSection,
  CostSection,
  DataSection,
  FactorSection,
} from "../research/sections";
import "./monthlyWeightResearch.css";

export const DYNAMIC_WEIGHT_LABEL = "动态权重对照";

const HoldoutText = createContext("");

function HoldoutInput(props: ComponentPropsWithRef<"input">) {
  // The calendar can restore its committed value when Tab closes the popup.
  // Keep the same text for display and validation until a valid date is chosen.
  return <input {...props} value={useContext(HoldoutText)} />;
}

const RULE_FIELDS = [
  {
    key: "window_sessions",
    label: "训练窗口（交易日）",
    min: 2,
    max: 504,
    step: 1,
  },
  {
    key: "minimum_common_days",
    label: "最少共同有效训练日",
    min: 2,
    max: 504,
    step: 1,
  },
  {
    key: "minimum_common_stocks",
    label: "每日至少共同股票数",
    min: 2,
    max: 50,
    step: 1,
  },
  {
    key: "half_life",
    label: "衰减半衰期（交易日）",
    min: 1,
    max: 504,
    step: 1,
  },
  {
    key: "static_share",
    label: "静态先验占比（%）",
    min: 0,
    max: 100,
    step: 1,
    percent: true,
  },
  {
    key: "smoothing",
    label: "沿用上期权重的比例（%）",
    min: 0,
    max: 100,
    step: 1,
    percent: true,
  },
  {
    key: "maximum_weight",
    label: "单项上限（%）",
    min: 1,
    max: 100,
    step: 1,
    percent: true,
  },
  {
    key: "maximum_change",
    label: "单期最大变动（百分点）",
    min: 0,
    max: 100,
    step: 1,
    percent: true,
  },
] as const satisfies ReadonlyArray<{
  key: keyof DynamicWeightRules;
  label: string;
  min: number;
  max: number;
  step: number;
  percent?: boolean;
}>;

type DynamicDraft = {
  form: FormState;
  rules?: DynamicWeightRules;
  holding: number;
  holdout?: string;
};
const DATASET_DRAFT = "finance-quant-dynamic-dataset-draft";
const DATASET_PICKER = `${paths.data()}?tab=datasets&for=dynamic_weights`;

function recoveredDraft(): DynamicDraft | null {
  try {
    const raw = sessionStorage.getItem(DATASET_DRAFT);
    return raw ? (JSON.parse(raw) as DynamicDraft) : null;
  } catch {
    return null;
  }
}

function initialDraft(options: ResearchOptions, seed?: DynamicWeightRequest) {
  if (seed)
    return pruneFactors(
      formFromRequest(
        { ...seed, evaluation: options.defaults.evaluation },
        options,
      ).form,
      options,
    );
  return equalWeights({
    ...defaultForm(options),
    name: DYNAMIC_WEIGHT_LABEL,
    factors: defaultForm(options).factors.map((row) => ({
      ...row,
      enabled: row.name === "momentum" || row.name === "volatility",
    })),
  });
}

export default function DynamicWeightResearch({
  options,
  seed,
  chosenSnapshot,
  onSubmit,
  submitting,
  error,
  financialVersionChanged,
  refreshingFinancials,
  refreshError,
  onRefreshFinancialVersion,
}: {
  options: ResearchOptions;
  seed?: DynamicWeightRequest;
  chosenSnapshot?: string | null;
  onSubmit: (request: DynamicWeightRequest) => void;
  submitting: boolean;
  error: string | null;
  financialVersionChanged: boolean;
  refreshingFinancials: boolean;
  refreshError: string | null;
  onRefreshFinancialVersion: (beforeRefreshCommit: () => void) => void;
}) {
  const dynamic = options.dynamic_weights;
  const fixedOptions = useMemo(
    () => ({
      ...options,
      snapshots: options.snapshots
        .filter((snapshot) => snapshot.is_synthetic)
        .map((snapshot) => ({
          ...snapshot,
          label: `合成行情 · ${snapshot.id} · ${snapshot.codes.length} 只`,
        })),
      historical_indices: [],
      market_universes: [],
    }),
    [options],
  );
  const [remembered] = useState(() =>
    chosenSnapshot ? recoveredDraft() : null,
  );
  const [form, setForm] = useState(() => {
    const defaults = initialDraft(fixedOptions, seed);
    const previous = remembered
      ? mergeDraft(defaults, remembered.form, fixedOptions)
      : defaults;
    const selected = fixedOptions.snapshots.find(
      (item) => item.id === chosenSnapshot,
    );
    if (!selected || selected.id === previous.snapshotId) return previous;
    const available = selected.codes.map(({ code }) => code);
    const shared = previous.codes.filter((code) => available.includes(code));
    const codes = shared.length >= 2 ? shared : available.slice(0, 50);
    return {
      ...previous,
      snapshotId: selected.id,
      codes,
      topk: Math.min(previous.topk, codes.length),
    };
  });
  const [rules, setRules] = useState(
    () => remembered?.rules ?? seed?.rules ?? dynamic?.rules,
  );
  const [holding, setHolding] = useState(
    () =>
      remembered?.holding ??
      seed?.holding_sessions ??
      dynamic?.holding_sessions ??
      1,
  );
  const [holdout, setHoldout] = useState(
    remembered?.holdout ?? seed?.holdout_start,
  );
  const [holdoutDraft, setHoldoutDraft] = useState<string>();
  const catalog = useApiResource(formulaApi.list, []);
  useLayoutEffect(() => {
    try {
      if (chosenSnapshot) sessionStorage.removeItem(DATASET_DRAFT);
    } catch {
      // The picker remains usable without session storage.
    }
  }, [chosenSnapshot]);
  const id = useId();
  const submitButton = useRef<HTMLButtonElement | HTMLAnchorElement>(null);
  const financialVersionStatus = useRef<HTMLSpanElement>(null);
  const restoreFocusAfterRefresh = useRef(false);
  useLayoutEffect(() => {
    if (financialVersionChanged || !restoreFocusAfterRefresh.current) return;
    restoreFocusAfterRefresh.current = false;
    if (document.activeElement !== document.body) return;
    const submit = submitButton.current;
    const target = submit?.matches("button:enabled")
      ? submit
      : financialVersionStatus.current;
    target?.focus();
  }, [financialVersionChanged]);
  const dates = tradingDates(form, fixedOptions);
  const selected = dates.filter((day) => day >= form.start && day <= form.end);
  const eligibleHoldouts = selected.slice(1);
  const suggestedHoldout =
    selected[Math.max(1, Math.floor(selected.length * 0.75))];
  const requestedHoldout = holdoutDraft ?? holdout;
  const holdoutDate = requestedHoldout ?? suggestedHoldout;
  const invalidHoldoutInput =
    holdoutDate !== undefined && !eligibleHoldouts.includes(holdoutDate);
  const calendarHoldout = invalidHoldoutInput
    ? (holdout ?? suggestedHoldout)
    : holdoutDate;
  const pickerDate = useMemo(
    () => (calendarHoldout ? dayjs(calendarHoldout) : null),
    [calendarHoldout],
  );

  if (!dynamic || !rules || !fixedOptions.snapshots.length)
    return (
      <Alert
        type="info"
        showIcon
        title="需先准备受管的合成固定股票池"
        description="请发布含交易日历、基准和可用时点记录的合成快照，再选择股票运行三组对照。"
        action={<AppLink to={DATASET_PICKER}>查看研究数据集</AppLink>}
      />
    );

  const holdoutInputError =
    "请输入回测区间内、晚于回测开始的交易日（YYYY-MM-DD），或从日历选择。";
  const chooseHoldout = (date?: string) => {
    setHoldout(date);
    setHoldoutDraft(undefined);
  };
  const patch = (change: Partial<FormState>) => {
    if (
      !holdout &&
      suggestedHoldout &&
      (change.start !== undefined ||
        change.end !== undefined ||
        change.snapshotId !== undefined)
    ) {
      setHoldout(suggestedHoldout);
    }
    setForm((current) => ({ ...current, ...change }));
  };
  const settings = buildRequest(
    { ...form, horizons: [1] },
    fixedOptions,
    catalog.data?.items ?? [],
    {
      allowFinancialScoreFill: true,
    },
  );
  const snapshot = fixedOptions.snapshots.find(
    (item) => item.id === form.snapshotId,
  );
  const enabled = form.factors.filter((row) => row.enabled);
  const usesFinancials =
    enabled.some((row) =>
      catalog.data?.items.some(
        (entry) =>
          entry.id === row.savedFormula?.id &&
          entry.revision === row.savedFormula?.revision &&
          Boolean(entry.financial_fields?.length),
      ),
    ) ||
    fixedOptions.factor_definitions.some(
      (definition) =>
        requiresFinancialVersion(definition) &&
        enabled.some((row) => row.name === definition.name),
    );
  const displayedFinancialVersion = options.financial_data?.version ?? null;
  const cap = rules.maximum_weight ?? (enabled.length <= 2 ? 0.7 : 0.35);
  const warmup = requiredHistory(form, fixedOptions.factor_definitions) ?? 1;
  const earliest = earliestStart(form, fixedOptions);
  const correctedStart =
    dates.includes(form.start) && (!earliest || form.start >= earliest)
      ? form.start
      : earliest;
  const correctedEnd =
    dates.includes(form.end) && correctedStart && form.end > correctedStart
      ? form.end
      : dates.at(-1);
  const correctedRange = dates.filter(
    (day) =>
      correctedStart &&
      correctedEnd &&
      day >= correctedStart &&
      day <= correctedEnd,
  );
  const correctedHoldout =
    requestedHoldout && correctedRange.slice(1).includes(requestedHoldout)
      ? requestedHoldout
      : correctedRange[Math.max(1, Math.floor(correctedRange.length * 0.75))];
  const moveDates = Boolean(
    correctedStart &&
      correctedEnd &&
      correctedHoldout &&
      (correctedStart !== form.start ||
        correctedEnd !== form.end ||
        (requestedHoldout !== undefined &&
          correctedHoldout !== requestedHoldout)),
  );
  const startIndex = dates.indexOf(form.start);
  const trainingStart = Math.max(
    warmup - 1,
    startIndex - 1 - rules.window_sessions,
  );
  const candidateCount = Math.max(0, startIndex - 3 - holding - trainingStart);
  const problems = [...settings.errors];
  for (const field of RULE_FIELDS) {
    const value = rules[field.key];
    const numeric =
      value == null ? null : value * ("percent" in field ? 100 : 1);
    if (numeric != null && (numeric < field.min || numeric > field.max))
      problems.push(`${field.label}须在 ${field.min} 至 ${field.max} 之间。`);
  }
  if (enabled.length < 2) problems.push("至少选择两个因子。");
  if (
    cap * enabled.length < 1 - 1e-9 ||
    enabled.some((row) => row.weight / 100 > cap + 1e-9)
  )
    problems.push("单项上限与因子数量或静态权重不相容。");
  if (rules.minimum_common_days > rules.window_sessions)
    problems.push("最少共同有效训练日不能超过训练窗口。");
  if (!Number.isInteger(holding) || holding < 1 || holding > 252)
    problems.push("标签持有期须为 1 至 252 个交易日。");
  const base = settings.request;
  const ready =
    base &&
    base.data.mode === "snapshot" &&
    selected.length >= 2 &&
    !invalidHoldoutInput &&
    !problems.length &&
    !(usesFinancials && financialVersionChanged)
      ? {
          name: base.name,
          data: base.data,
          backtest: base.backtest,
          factors: base.factors,
          ...(usesFinancials
            ? { financial_version: displayedFinancialVersion }
            : {}),
        }
      : null;

  return (
    <Flex vertical gap={16} className="dynamic-weight-study">
      <Typography.Text>
        同一股票池、区间和交易规则，比较等权、静态权重和动态权重。
      </Typography.Text>
      <Button
        type="link"
        onClick={() => {
          try {
            sessionStorage.setItem(
              DATASET_DRAFT,
              JSON.stringify({
                form,
                rules,
                holding,
                holdout: calendarHoldout,
              }),
            );
          } catch {
            /* The chosen dataset still opens when storage is unavailable. */
          }
          navigate(DATASET_PICKER, { focusHeading: true });
        }}
      >
        查看研究数据集
      </Button>
      <DataSection
        form={form}
        options={fixedOptions}
        update={patch}
        fixedOnly
        adjustDates={false}
      />
      <FactorSection
        form={form}
        options={fixedOptions}
        update={patch}
        setForm={setForm}
        formulaCatalog={catalog}
      />
      <BacktestSection
        form={form}
        options={fixedOptions}
        update={patch}
        earliest={earliest}
        fixedBenchmark={
          snapshot ? `合成基准 ${snapshot.benchmark}` : "请先选择快照"
        }
        rangeAction={
          <Typography.Text>
            因子权重每月更新。持仓调仓按下方频率独立执行。
          </Typography.Text>
        }
      />
      {moveDates ? (
        <Alert
          type="warning"
          title="日期需要确认"
          description={
            <Flex vertical gap={8} align="start">
              <span>
                建议回测 {correctedStart} 至 {correctedEnd}，留出自{" "}
                {correctedHoldout}。确认前保留原日期。
              </span>
              <Button
                onClick={() => {
                  patch({ start: correctedStart!, end: correctedEnd! });
                  chooseHoldout(correctedHoldout);
                }}
              >
                应用建议日期
              </Button>
            </Flex>
          }
        />
      ) : null}
      <CostSection form={form} update={patch} />
      <Card title="动态权重规则">
        <Flex vertical gap={12}>
          <div className="monthly-weight-controls">
            <label htmlFor={`${id}-holding`}>
              标签持有期（交易日）
              <InputNumber
                id={`${id}-holding`}
                aria-label="标签持有期（交易日）"
                min={1}
                max={252}
                precision={0}
                value={holding}
                onChange={(value) => setHolding(value ?? 0)}
              />
            </label>
            <label
              htmlFor={`${id}-holdout`}
              onChangeCapture={({ target }) => {
                if (!(target instanceof HTMLInputElement)) return;
                // The picker commits typed text on a separate keyboard action.
                // Use the trading calendar before a direct click can submit.
                if (eligibleHoldouts.includes(target.value)) {
                  chooseHoldout(target.value);
                } else {
                  setHoldoutDraft(target.value);
                }
              }}
            >
              留出起点
              <HoldoutText.Provider value={holdoutDate ?? ""}>
                <DatePicker
                  components={{ input: HoldoutInput }}
                  id={`${id}-holdout`}
                  aria-label="留出起点"
                  aria-describedby={
                    invalidHoldoutInput ? `${id}-holdout-error` : undefined
                  }
                  aria-invalid={invalidHoldoutInput}
                  status={invalidHoldoutInput ? "error" : undefined}
                  preserveInvalidOnBlur
                  value={pickerDate}
                  disabledDate={(date, info) =>
                    info.type === "date" &&
                    !eligibleHoldouts.includes(date.format("YYYY-MM-DD"))
                  }
                  onChange={(date) => chooseHoldout(date?.format("YYYY-MM-DD"))}
                  cellRender={(date, info) => {
                    // Selecting the current value does not emit onChange.
                    if (
                      invalidHoldoutInput &&
                      info.type === "date" &&
                      eligibleHoldouts.includes(calendarHoldout ?? "") &&
                      dayjs.isDayjs(date) &&
                      date.format("YYYY-MM-DD") === calendarHoldout
                    )
                      return (
                        <div onClick={() => chooseHoldout(calendarHoldout)}>
                          {info.originNode}
                        </div>
                      );
                    return info.originNode;
                  }}
                />
              </HoldoutText.Provider>
              {invalidHoldoutInput && (
                <Typography.Text
                  id={`${id}-holdout-error`}
                  type="danger"
                  role="status"
                >
                  {holdoutInputError}
                </Typography.Text>
              )}
            </label>
          </div>
          <Typography.Text type="secondary">
            首期按日历最多可用 {candidateCount}{" "}
            个成熟信号。实际共同有效样本由后台检查，证据不足时回退到静态先验。
          </Typography.Text>
          <details>
            <summary>训练、平滑与限幅</summary>
            <div className="monthly-weight-controls dynamic-weight-advanced">
              {RULE_FIELDS.map((field) => {
                const isPercent = "percent" in field;
                const value = rules[field.key];
                return (
                  <label key={field.key} htmlFor={`${id}-${field.key}`}>
                    {field.label}
                    <InputNumber
                      id={`${id}-${field.key}`}
                      aria-label={field.label}
                      min={field.min}
                      max={field.max}
                      step={field.step}
                      precision={isPercent ? 2 : 0}
                      value={
                        value == null
                          ? null
                          : Number((value * (isPercent ? 100 : 1)).toFixed(2))
                      }
                      placeholder={
                        field.key === "maximum_weight"
                          ? `默认 ${cap * 100}`
                          : undefined
                      }
                      onChange={(next) =>
                        setRules({
                          ...rules,
                          [field.key]:
                            next == null && field.key === "maximum_weight"
                              ? null
                              : (next ?? 0) / (isPercent ? 100 : 1),
                        })
                      }
                    />
                  </label>
                );
              })}
            </div>
          </details>
        </Flex>
      </Card>
      <Card title="冻结设置">
        <Flex vertical gap={8}>
          <span>
            行情 {snapshot ? <MonoId value={snapshot.id} /> : "—"} ·{" "}
            {form.codes.length} 只股票
          </span>
          <span ref={financialVersionStatus} tabIndex={-1}>
            财务{" "}
            {!usesFinancials ? (
              "未使用财报"
            ) : displayedFinancialVersion ? (
              <MonoId value={displayedFinancialVersion} />
            ) : (
              "未发布财务版本"
            )}
          </span>
          {usesFinancials && financialVersionChanged && (
            <Alert
              type="warning"
              showIcon
              title="当前财务版本已更新"
              description={
                <Flex vertical align="start" gap={8}>
                  <span>
                    {refreshError ?? "刷新后确认新版，再提交三组对照。"}
                  </span>
                  <Button
                    className="dynamic-weight-refresh"
                    loading={refreshingFinancials}
                    onClick={({ currentTarget }) =>
                      onRefreshFinancialVersion(() => {
                        restoreFocusAfterRefresh.current =
                          document.activeElement === currentTarget;
                      })
                    }
                  >
                    刷新财务版本
                  </Button>
                </Flex>
              }
            />
          )}
          <span>
            区间 {form.start || "—"} 至 {form.end || "—"}，留出自{" "}
            {invalidHoldoutInput ? "待修正" : (holdoutDate ?? "—")}
          </span>
          {problems.length > 0 && (
            <ul className="dynamic-weight-errors">
              {problems.map((problem) => (
                <li key={problem}>{problem}</li>
              ))}
            </ul>
          )}
          {error && (
            <Alert type="error" showIcon title="提交失败" description={error} />
          )}
          <Button
            type="primary"
            ref={submitButton}
            disabled={!ready}
            aria-describedby={
              invalidHoldoutInput ? `${id}-holdout-error` : undefined
            }
            loading={submitting}
            onClick={() =>
              ready &&
              onSubmit({
                ...ready,
                weight_mode: "dynamic_weights",
                rules,
                holding_sessions: holding,
                holdout_start: holdoutDate,
              })
            }
          >
            运行三组对照
          </Button>
        </Flex>
      </Card>
    </Flex>
  );
}
