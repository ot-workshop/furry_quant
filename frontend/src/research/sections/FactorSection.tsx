import { NeutralizationControls } from "./NeutralizationControls";
import { useId, useLayoutEffect, useMemo, useRef } from "react";
import type { ComponentRef, Dispatch, SetStateAction } from "react";
import {
  Alert,
  Button,
  Card,
  Flex,
  InputNumber,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import { CopyOutlined, DeleteOutlined } from "@ant-design/icons";
import { expressionText, type SavedFormula } from "../../api/formulas";
import type { ResearchOptions } from "../../api/research";
import { FactorDataHint } from "../../components/FactorDataHint";
import { FactorMissingPolicy } from "../../components/FactorMissingPolicy";
import type { ApiState } from "../../hooks/useApiResource";
import {
  addFactorInstance,
  canMixSavedFormulas,
  equalWeights,
  FAMILY_ORDER,
  FINANCIAL_VERSION_REQUIRED,
  factorAvailable,
  financialCoverage,
  removeFactorInstance,
  requiresFinancialVersion,
  savedFormulaRow,
  SAVED_FORMULA_SCOPE,
  weightTotal,
  type FormState,
} from "../form";
import type { Update } from "./types";
export function FactorSection({
  form,
  options,
  update,
  setForm,
  formulaCatalog,
  builtinsOnly = false,
}: {
  form: FormState;
  options: ResearchOptions;
  update: Update;
  setForm: Dispatch<SetStateAction<FormState>>;
  builtinsOnly?: boolean;
  formulaCatalog: ApiState<{ items: SavedFormula[] }>;
}) {
  const total = weightTotal(form);
  const financialVersionHintId = useId();
  const hasFinancialVersion = Boolean(options.financial_data?.version);
  const definitions = useMemo(
    () =>
      Object.fromEntries(options.factor_definitions.map((d) => [d.name, d])),
    [options.factor_definitions],
  );
  const coverage = financialCoverage(form, options);
  const { factor_definitions: factorDefinitions } = options;
  const groups = useMemo(() => {
    const byFamily = new Map<string, typeof factorDefinitions>();
    for (const definition of factorDefinitions) {
      const family = definition.family ?? "value";
      byFamily.set(family, [...(byFamily.get(family) ?? []), definition]);
    }
    const ordered = [...byFamily.entries()].sort(
      ([left], [right]) =>
        FAMILY_ORDER.indexOf(left as (typeof FAMILY_ORDER)[number]) -
        FAMILY_ORDER.indexOf(right as (typeof FAMILY_ORDER)[number]),
    );
    return ordered.map(([family, items]) => ({
      family,
      label: items[0]?.family_label ?? family,
      names: new Set(items.map((item) => item.name)),
    }));
  }, [factorDefinitions]);
  const setRow = (key: string, patch: Partial<FormState["factors"][number]>) =>
    update({
      factors: form.factors.map((row) =>
        row.key === key ? { ...row, ...patch } : row,
      ),
    });

  const savedRows = form.factors.filter((row) => row.savedFormula);
  const canUseSaved = canMixSavedFormulas(form, options);
  const currentFormulas = formulaCatalog.data?.items ?? [];
  const choices = currentFormulas.filter(
    (entry) =>
      !savedRows.some(
        ({ savedFormula }) =>
          savedFormula?.id === entry.id &&
          savedFormula.revision === entry.revision,
      ),
  );
  const canAddSaved =
    canUseSaved && choices.length > 0 && !formulaCatalog.error;
  const addSavedControl = useRef<ComponentRef<typeof Select>>(null);
  const savedFormulaTitle = useRef<HTMLElement>(null);
  const restoreSavedFocus = useRef(false);

  useLayoutEffect(() => {
    if (!restoreSavedFocus.current) return;
    restoreSavedFocus.current = false;
    if (canAddSaved && addSavedControl.current) addSavedControl.current.focus();
    else savedFormulaTitle.current?.focus();
  }, [form.factors, canAddSaved]);

  function removeSavedFormula(key: string) {
    restoreSavedFocus.current = true;
    update({ factors: form.factors.filter((row) => row.key !== key) });
  }

  function selectSavedFormula(id: string) {
    const entry = choices.find((candidate) => candidate.id === id);
    if (!entry) return;
    const current = savedRows.find(
      ({ savedFormula }) => savedFormula?.id === id,
    );
    const selected = savedFormulaRow(entry, current?.weight);
    update({
      factors: current
        ? form.factors.map((item) =>
            item.key === current.key ? selected : item,
          )
        : [...form.factors, selected],
    });
  }

  function weightInput(
    row: FormState["factors"][number],
    label: string,
    disabled: boolean,
  ) {
    return (
      <InputNumber
        size="small"
        min={0}
        max={100}
        step={5}
        value={row.weight}
        disabled={disabled}
        onChange={(value) => setRow(row.key, { weight: Number(value ?? 0) })}
        suffix="%"
        style={{ width: 110 }}
        aria-label={`${label}权重`}
      />
    );
  }

  function row(row: FormState["factors"][number]) {
    const definition = definitions[row.name];
    if (!definition) return null;
    const extra = row.key !== row.name;
    const label = extra ? `${definition.label} · ${row.key}` : definition.label;
    const available = factorAvailable(
      definition,
      coverage,
      hasFinancialVersion,
      builtinsOnly,
    );
    return (
      <div className="factor-row" key={row.key}>
        <Flex align="center" gap={12} wrap>
          <Switch
            size="small"
            checked={row.enabled}
            disabled={!available && !row.enabled}
            aria-label={label}
            aria-describedby={
              !hasFinancialVersion &&
              !available &&
              requiresFinancialVersion(definition)
                ? financialVersionHintId
                : undefined
            }
            onChange={(enabled) => setRow(row.key, { enabled })}
          />
          <Flex vertical style={{ flex: "0 0 230px" }}>
            <Space size={6}>
              <Typography.Text
                strong={row.enabled}
                type={
                  available
                    ? row.enabled
                      ? undefined
                      : "secondary"
                    : "secondary"
                }
              >
                {label}
              </Typography.Text>
              <FactorDataHint
                definition={definition}
                form={form}
                options={options}
                row={row}
              />
              {definition.family_label ? (
                <Tag>{definition.family_label}</Tag>
              ) : null}
            </Space>
          </Flex>
          {weightInput(row, definition.label, !row.enabled || !available)}
          {definition.default_window != null ? (
            <InputNumber
              size="small"
              min={2}
              max={252}
              value={row.window}
              disabled={!row.enabled || !available}
              onChange={(value) =>
                setRow(row.key, {
                  window: value === null ? null : Number(value),
                })
              }
              prefix="窗口"
              suffix="日"
              style={{ width: 130 }}
            />
          ) : (
            <Typography.Text
              type="secondary"
              style={{ width: 130, fontSize: 12 }}
            >
              无窗口参数
            </Typography.Text>
          )}
          {definition.default_skip != null ? (
            <Tooltip title="计算时剔除最近若干交易日，常用于避开短期反转">
              <InputNumber
                size="small"
                min={0}
                max={251}
                value={row.skip}
                disabled={!row.enabled || !available}
                onChange={(value) =>
                  setRow(row.key, {
                    skip: value === null ? null : Number(value),
                  })
                }
                prefix="剔除"
                suffix="日"
                style={{ width: 120 }}
              />
            </Tooltip>
          ) : null}
          {definition.default_baseline_window != null ? (
            <Tooltip title="与此前不重叠的基准窗口比较">
              <InputNumber
                size="small"
                min={2}
                max={252}
                value={row.baselineWindow}
                disabled={!row.enabled || !available}
                onChange={(value) =>
                  setRow(row.key, {
                    baselineWindow: value === null ? null : Number(value),
                  })
                }
                prefix="基准"
                suffix="日"
                style={{ width: 120 }}
              />
            </Tooltip>
          ) : null}
          <Space size={0}>
            {["value", "gross_margin_ttm"].includes(row.name) ? (
              <FactorMissingPolicy
                label={definition.label}
                value={row.missingPolicy}
                disabled={!row.enabled || !available}
                onChange={(missingPolicy) => setRow(row.key, { missingPolicy })}
              />
            ) : null}
            {definition.default_window != null ? (
              <Tooltip title="再添加一个不同窗口的同类因子">
                <Button
                  size="small"
                  type="text"
                  icon={<CopyOutlined />}
                  disabled={!available}
                  onClick={() =>
                    setForm((current) => addFactorInstance(current, row.key))
                  }
                />
              </Tooltip>
            ) : null}
            {extra ? (
              <Tooltip title="移除这个实例">
                <Button
                  size="small"
                  type="text"
                  danger
                  icon={<DeleteOutlined />}
                  onClick={() =>
                    setForm((current) => removeFactorInstance(current, row.key))
                  }
                />
              </Tooltip>
            ) : null}
          </Space>
        </Flex>
      </div>
    );
  }

  return (
    <Card
      title={form.dynamic ? "2. 因子与初始权重" : "2. 因子与权重"}
      extra={
        <Space>
          <Typography.Text
            type={Math.abs(total - 100) < 1e-6 ? "success" : "danger"}
          >
            合计 {total}%
          </Typography.Text>
          <Button
            size="small"
            onClick={() => setForm((current) => equalWeights(current))}
          >
            等权分配
          </Button>
        </Space>
      }
    >
      {!hasFinancialVersion ? (
        <Alert
          id={financialVersionHintId}
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          title={
            builtinsOnly
              ? "暂无财务版本。盈利收益率和毛利率可按所选策略处理缺失。"
              : FINANCIAL_VERSION_REQUIRED
          }
        />
      ) : coverage ? (
        <Alert
          type={coverage.covered >= 2 ? "success" : "warning"}
          showIcon
          style={{ marginBottom: 12 }}
          title={`财务数据覆盖当前股票池 ${coverage.covered} / ${coverage.total} 只`}
          description={
            options.financial_data
              ? `版本 ${options.financial_data.version.slice(0, 8)} · 最新报告期 ${options.financial_data.latest_report_period ?? "—"}；按公告日后下一交易日起可用，历史修订未认证。`
              : undefined
          }
        />
      ) : null}
      {groups.map((group) => {
        const rows = form.factors.filter((item) => group.names.has(item.name));
        if (!rows.length) return null;
        return (
          <div key={group.family} className="factor-group">
            <Typography.Text
              strong
              style={{ display: "block", marginBottom: 8 }}
            >
              {group.label}
            </Typography.Text>
            {rows.map(row)}
          </div>
        );
      })}
      {!builtinsOnly && (
        <>
          <div className="factor-group">
            <Flex vertical gap={8}>
              <Typography.Text strong ref={savedFormulaTitle} tabIndex={-1}>
                已保存公式
              </Typography.Text>
              {!canUseSaved ? (
                <Typography.Text type="secondary">
                  {SAVED_FORMULA_SCOPE}
                </Typography.Text>
              ) : formulaCatalog.error ? (
                <Alert
                  type="warning"
                  title="公式库暂不可读"
                  description={formulaCatalog.error}
                  action={<Button onClick={formulaCatalog.reload}>重试</Button>}
                />
              ) : (
                <Select
                  ref={addSavedControl}
                  className="saved-factor-select"
                  aria-label="添加已保存公式"
                  placeholder={
                    currentFormulas.length || formulaCatalog.loading
                      ? "添加已保存公式"
                      : "公式库暂无可选公式"
                  }
                  value={null}
                  options={choices.map((entry) => ({
                    value: entry.id,
                    label: `${entry.name} · 第 ${entry.revision} 版`,
                  }))}
                  disabled={!canAddSaved}
                  loading={formulaCatalog.loading}
                  showSearch={{ optionFilterProp: "label" }}
                  style={{ width: "min(100%, 360px)" }}
                  onChange={selectSavedFormula}
                />
              )}
            </Flex>
            {savedRows.map((row) => {
              const entry = row.savedFormula!;
              const label = `${entry.name} · 第 ${entry.revision} 版`;
              const active = currentFormulas.some(
                ({ id, revision }) =>
                  id === entry.id && revision === entry.revision,
              );
              return (
                <div className="factor-row" key={row.key}>
                  <Flex align="center" gap={12} wrap>
                    <div className="saved-factor-summary">
                      <Typography.Text strong>{label}</Typography.Text>
                      <div>
                        <Typography.Text type="secondary">
                          {entry.source === "model"
                            ? "模型草稿"
                            : entry.source === "template"
                              ? "自动生成候选"
                              : "手写"}
                          {" · "}预热 {entry.lookback} 个交易日
                        </Typography.Text>
                      </div>
                      <code>{expressionText(entry.expression)}</code>
                      {formulaCatalog.data && !active ? (
                        <div>
                          该版本已更新或移出。请选择当前版本或移除此项。
                        </div>
                      ) : null}
                    </div>
                    {weightInput(row, label, !canUseSaved)}
                    <Button
                      className="saved-factor-remove"
                      type="text"
                      danger
                      icon={<DeleteOutlined />}
                      aria-label={`移除 ${label}`}
                      onClick={() => removeSavedFormula(row.key)}
                    />
                  </Flex>
                </div>
              );
            })}
          </div>
          <NeutralizationControls
            form={form}
            options={options}
            update={update}
          />
        </>
      )}
    </Card>
  );
}
