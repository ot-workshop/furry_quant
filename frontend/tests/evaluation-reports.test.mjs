import assert from "node:assert/strict";
import { test } from "node:test";
import { load } from "./helpers/load.mjs";

const { reports } = await load({
  reports: "./src/evaluation/evaluationReports",
});

const formulaSha = "a".repeat(64);
const stored = {
  id: "rolling-eval-example",
  created_at: "2026-01-01T00:00:00Z",
  name: "滚动留出",
  rolling_id: "rolling-example",
  fold: 2,
  formula_id: `formula-${formulaSha}`,
};

test("recognizes both evaluation shapes and preserves an unrecorded horizon", () => {
  assert.equal(reports.isRollingMetadata(stored), true);
  assert.equal(reports.isStandardMetadata(stored), false);
  assert.equal(reports.rollingHorizon(stored.horizon_id), "未记录");
  assert.equal(reports.rollingHorizon("m1_calendar"), "自然一月");
  const standard = {
    id: "market-eval-example",
    name: "常规评估",
    created_at: stored.created_at,
    start: "2025-01-02",
    end: "2025-01-31",
    sample_size: 20,
    factor_config: [{ name: "momentum" }],
    evaluation: { horizons: [1, 5] },
  };
  assert.equal(reports.isStandardMetadata(standard), true);
  assert.equal(reports.isRollingMetadata(standard), false);
  assert.equal(
    reports.isRollingEvaluation({
      metadata: stored,
      rank_ic: { summary: {}, groups: [], daily: [] },
    }),
    true,
  );
  assert.equal(
    reports.isRollingEvaluation({
      metadata: stored,
      rank_ic: { groups: [], daily: [] },
    }),
    false,
  );
});

test("rejects incomplete ordinary diagnostics before rendering the detail", () => {
  const diagnostic = {
    groups: [],
    daily: [],
    summary: {
      ic: { mean: null, ir: null, positive_fraction: null },
      rank_ic: { mean: null, ir: null, positive_fraction: null },
      signal_dates: 0,
      mean_high_minus_low: null,
    },
  };
  const standard = {
    metadata: {
      id: "market-eval-example",
      name: "常规评估",
      created_at: stored.created_at,
      start: "2025-01-02",
      end: "2025-01-31",
      sample_size: 20,
      factor_config: [{ name: "momentum" }],
      evaluation: { horizons: [1, 5] },
    },
    factors: {
      momentum: { horizons: { 1: diagnostic, 5: structuredClone(diagnostic) } },
    },
    labels: {},
    correlations: {},
    signal_coverage: [],
    methodology: { limitations: [] },
  };
  assert.equal(reports.isStandardEvaluation(standard), true);

  for (const remove of [
    (horizon) => delete horizon.groups,
    (horizon) => {
      horizon.groups = [null];
    },
    (horizon) => delete horizon.summary,
    (horizon) => delete horizon.summary.ic,
    (horizon) => delete horizon.summary.rank_ic,
  ]) {
    const malformed = structuredClone(standard);
    const horizon = malformed.factors.momentum.horizons[5];
    remove(horizon);
    assert.equal(reports.isStandardEvaluation(malformed), false);
  }
});

test("only reads the expression from the bound scoring run and formula SHA", () => {
  const expression = ["field", "close"];
  const response = {
    id: "factors-example",
    factor_config: [
      {
        formula_version: {
          family: "manual_formula",
          operator: "expression",
          expression,
          sha256: formulaSha,
        },
      },
    ],
  };
  assert.deepEqual(
    reports.frozenExpression(response, response.id, stored.formula_id),
    expression,
  );
  assert.equal(
    reports.frozenExpression(response, "a-different-run", stored.formula_id),
    null,
  );
  assert.equal(
    reports.frozenExpression(
      response,
      response.id,
      `formula-${"b".repeat(64)}`,
    ),
    null,
  );
});
