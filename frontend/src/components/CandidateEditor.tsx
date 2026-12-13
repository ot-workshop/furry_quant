import { useId, useMemo, useState } from "react";
import {
  Button,
  Card,
  Flex,
  Input,
  InputNumber,
  Select,
  Space,
  Typography,
} from "antd";
import {
  AllocationSection,
  WeightMode,
} from "../research/sections/AllocationSection";
import { CopyOutlined, DeleteOutlined } from "@ant-design/icons";
import { FactorDataHint } from "./FactorDataHint";
import { FactorMissingPolicy } from "./FactorMissingPolicy";
import type {
  FactorDefinition,
  FinancialCoverage,
  ResearchOptions,
  SavedResearchFormula,
} from "../api/research";
import {
  FAMILY_ORDER,
  FINANCIAL_VERSION_REQUIRED,
  factorAvailable,
  savedFormulaRow,
  canMixSavedFormulas,
  equalWeights,
  type FactorRow,
  type FormState,
  weightTotal,
} from "../research/form";
import type { ExperimentCandidateDraft as Candidate } from "../research/experiments";
import { NeutralizationControls } from "../research/sections/NeutralizationControls";

export function CandidateEditor({
  value,
  definitions,
  form,
  options,
  coverage,
  removable,
  onChange,
  onRemove,
  individualIndustry = false,
  formulas,
  split = false,
  onCopy,
}: {
  value: Candidate;
  definitions: FactorDefinition[];
  form: FormState;
  options: ResearchOptions;
  coverage: FinancialCoverage | null;
  removable: boolean;
  onChange: (value: Candidate) => void;
  onRemove: () => void;
  individualIndustry?: boolean;
  formulas?: SavedResearchFormula[];
  split?: boolean;
  onCopy?: () => void;
}) {
  const rows = useMemo(() => {
    if (!canMixSavedFormulas(form, options) || !formulas) return value.factors;
    const present = new Set(
      value.factors
        .filter((row) => row.savedFormula)
        .map((row) => row.savedFormula?.id),
    );
    return [
      ...value.factors,
      ...formulas
        .filter((entry) => !present.has(entry.id))
        .map((entry) => ({ ...savedFormulaRow(entry), enabled: false })),
    ];
  }, [form, options, formulas, value.factors]);
  const enabled = value.factors.filter((row) => row.enabled);
  const financialVersionHintId = useId();
  const weightHintId = useId();
  const total = weightTotal({ ...form, factors: value.factors });
  const invalidWeight =
    enabled.length > 0 &&
    (total !== 100 || enabled.some((row) => row.weight <= 0));
  const hasFinancialVersion = Boolean(options.financial_data?.version);
  const [factorMenuOpen, setFactorMenuOpen] = useState(false);
  const financialVersionHint = hasFinancialVersion ? null : (
    <Typography.Paragraph id={financialVersionHintId} style={{ margin: 0 }}>
      {FINANCIAL_VERSION_REQUIRED}
    </Typography.Paragraph>
  );
  const setRow = (rowKey: string, patch: Partial<FactorRow>) =>
    onChange({
      ...value,
      factors: value.factors.map((row) =>
        row.key === rowKey ? { ...row, ...patch } : row,
      ),
    });
  const groups = useMemo(() => {
    const byFamily = new Map<string, FactorDefinition[]>();
    for (const definition of definitions) {
      const family = definition.family ?? "value";
      byFamily.set(family, [...(byFamily.get(family) ?? []), definition]);
    }
    return [...byFamily.entries()]
      .sort(
        ([left], [right]) =>
          FAMILY_ORDER.indexOf(left as (typeof FAMILY_ORDER)[number]) -
          FAMILY_ORDER.indexOf(right as (typeof FAMILY_ORDER)[number]),
      )
      .map(([family, items]) => ({
        family,
        label: items[0]?.family_label ?? family,
        options: items.map((definition) => ({
          value: definition.name,
          label: definition.label,
          disabled:
            !factorAvailable(definition, coverage, hasFinancialVersion) &&
            !value.factors.some(
              (row) => row.key === definition.name && row.enabled,
            ),
        })),
      }));
  }, [definitions, coverage, hasFinancialVersion, value.factors]);
  const saved = rows.filter((row) => row.savedFormula);
  const choices = saved.length
    ? [
        ...groups,
        {
          label: "已保存公式",
          options: saved.map((row) => ({
            label: `${row.savedFormula!.name} · 第 ${row.savedFormula!.revision} 版`,
            value: row.key,
            disabled: !row.enabled && !canMixSavedFormulas(form, options),
          })),
        },
      ]
    : groups;
  return (
    <Card
      size="small"
      type="inner"
      title={
        <Input
          aria-label="方案名称"
          value={value.name}
          variant="borderless"
          maxLength={80}
          onChange={(e) => onChange({ ...value, name: e.target.value })}
          style={{ fontWeight: 600, paddingInline: 0 }}
        />
      }
      extra={
        <Space>
          {onCopy && (
            <Button type="text" icon={<CopyOutlined />} onClick={onCopy}>
              复制方案
            </Button>
          )}
          {removable ? (
            <Button
              type="text"
              danger
              icon={<DeleteOutlined />}
              onClick={onRemove}
              aria-label="删除方案"
            />
          ) : null}
        </Space>
      }
    >
      {individualIndustry ? (
        <div style={{ marginBottom: 12 }}>
          <NeutralizationControls
            options={options}
            form={{
              ...form,
              neutralization: value.neutralization?.mode ?? "off",
              industryLevel: value.neutralization?.industry_level ?? "L1",
            }}
            update={(patch) => {
              const mode =
                patch.neutralization ?? value.neutralization?.mode ?? "off";
              const level =
                patch.industryLevel ??
                value.neutralization?.industry_level ??
                "L1";
              onChange({
                ...value,
                neutralization: {
                  mode,
                  ...(mode === "industry" && level !== "L1"
                    ? { industry_level: level }
                    : {}),
                },
              });
            }}
          />
        </div>
      ) : null}
      <Select
        mode="multiple"
        aria-label="选择因子"
        aria-describedby={
          hasFinancialVersion ? undefined : financialVersionHintId
        }
        onOpenChange={setFactorMenuOpen}
        popupRender={
          financialVersionHint
            ? (menu) => (
                <>
                  {factorMenuOpen ? (
                    <div style={{ padding: "6px 8px" }}>
                      {financialVersionHint}
                    </div>
                  ) : null}
                  {menu}
                </>
              )
            : undefined
        }
        value={enabled.map((row) => row.key)}
        onChange={(keys: string[]) =>
          onChange({
            ...value,
            factors: rows
              .filter((row) => !row.savedFormula || keys.includes(row.key))
              .map((row) => {
                const selected = keys.includes(row.key);
                return {
                  ...row,
                  enabled: selected,
                  weight: selected && keys.length === 1 ? 100 : row.weight,
                };
              }),
          })
        }
        options={choices}
        optionFilterProp="label"
        optionRender={(option) => {
          const definition = definitions.find(
            (item) => item.name === option.value,
          );
          return (
            <Space>
              {option.label}
              {definition ? (
                <FactorDataHint
                  definition={definition}
                  form={form}
                  options={options}
                  row={value.factors.find(
                    (row) => row.name === definition.name,
                  )}
                />
              ) : null}
            </Space>
          );
        }}
        style={{ width: "100%" }}
        placeholder="选择因子"
      />
      {!factorMenuOpen && financialVersionHint ? (
        <div style={{ marginTop: 6 }}>{financialVersionHint}</div>
      ) : null}
      {options.allocation && (
        <Flex wrap gap={8} justify="space-between" style={{ marginTop: 12 }}>
          <WeightMode
            dynamic={Boolean(value.allocation)}
            onChange={(dynamic) =>
              onChange({
                ...value,
                allocation: dynamic ? options.allocation : undefined,
              })
            }
          />
          <Button
            size="small"
            disabled={enabled.length < 2}
            onClick={() =>
              onChange({
                ...value,
                factors: equalWeights({ ...form, factors: value.factors })
                  .factors,
              })
            }
          >
            设为等权
          </Button>
        </Flex>
      )}
      <Typography.Paragraph
        id={weightHintId}
        type={invalidWeight ? "danger" : "secondary"}
        style={{ marginTop: 8, marginBottom: 0 }}
      >
        {enabled.length
          ? `当前权重合计 ${total}%。${invalidWeight ? "请将每个已选因子的权重设为正数，合计 100%。" : ""}`
          : "请从上方选择可用因子。"}
      </Typography.Paragraph>
      {enabled.map((row) => {
        const definition = definitions.find((d) => d.name === row.name);
        const available =
          !definition ||
          factorAvailable(definition, coverage, hasFinancialVersion);
        return (
          <Flex
            key={row.key}
            gap={12}
            align="center"
            style={{ marginTop: 8 }}
            wrap
          >
            <Space style={{ width: 145 }}>
              <Typography.Text>
                {row.savedFormula?.name ?? definition?.label ?? row.name}
              </Typography.Text>
              {definition ? (
                <FactorDataHint
                  definition={definition}
                  form={form}
                  options={options}
                  row={row}
                />
              ) : null}
            </Space>
            <InputNumber
              aria-label={`${row.savedFormula?.name ?? definition?.label ?? row.name}权重`}
              aria-describedby={weightHintId}
              size="small"
              min={0}
              max={100}
              value={row.weight}
              disabled={!available}
              suffix="%"
              style={{ width: 110 }}
              onChange={(v) => setRow(row.key, { weight: Number(v ?? 0) })}
            />
            {["value", "gross_margin_ttm"].includes(row.name) ? (
              <FactorMissingPolicy
                label={row.savedFormula?.name ?? definition?.label ?? row.name}
                value={row.missingPolicy}
                disabled={!available}
                onChange={(missingPolicy) => setRow(row.key, { missingPolicy })}
              />
            ) : null}
            {definition?.default_window != null ? (
              <InputNumber
                aria-label={`${definition.label}窗口`}
                size="small"
                min={2}
                max={252}
                value={row.window}
                disabled={!available}
                prefix="窗口"
                suffix="日"
                style={{ width: 130 }}
                onChange={(v) =>
                  setRow(row.key, { window: v === null ? null : Number(v) })
                }
              />
            ) : null}
          </Flex>
        );
      })}
      {value.allocation && (
        <div style={{ marginTop: 16 }}>
          <AllocationSection
            form={{ ...form, factors: value.factors }}
            options={options}
            config={value.allocation}
            split={split}
            update={(patch) =>
              onChange({ ...value, allocation: patch.allocation })
            }
          />
        </div>
      )}
    </Card>
  );
}
