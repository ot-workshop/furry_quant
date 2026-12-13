import assert from "node:assert/strict";
import { test } from "node:test";
import { load } from "./helpers/load.mjs";
import { options } from "./fixtures.mjs";

const { form: f } = await load({ form: "./src/research/form" });

test("defaults build a valid request with percent fields converted to fractions", () => {
  const form = f.defaultForm(options());
  const built = f.buildRequest(form, options());
  assert.deepEqual(built.errors, []);
  assert.deepEqual(built.request.data, { mode: "snapshot", snapshot_id: "shared-a", codes: ["600000.SH", "000001.SZ", "600036.SH"] });
  assert.equal(built.request.backtest.risk_degree, 0.9);
  assert.equal(built.request.backtest.impact_cost, 0.0005);
  assert.deepEqual(
    built.request.factors.map((item) => [item.name, item.weight, item.window]),
    [["momentum", 0.5, 20], ["value", 0.5, null]],
  );
});

test("weights must total 100% and equal weighting fixes it", () => {
  const opts = options();
  let form = f.defaultForm(opts);
  form = { ...form, factors: form.factors.map((row) => (row.name === "volatility" ? { ...row, enabled: true, weight: 10 } : row)) };
  assert.match(f.buildRequest(form, opts).errors.join(), /合计需为 100%，当前为 110%/);
  form = f.equalWeights(form);
  assert.equal(f.weightTotal(form), 100);
  assert.deepEqual(f.buildRequest(form, opts).errors, []);
});

test("warm-up boundary is derived from trading dates and enforced", () => {
  const opts = options();
  const form = { ...f.defaultForm(opts), start: "2025-01-06" };
  const earliest = f.earliestStart(form, opts);
  // momentum(20) needs 21 sessions of history before the first decision.
  assert.equal(earliest, opts.snapshots[0].trading_dates[21]);
  assert.match(f.buildRequest(form, opts).errors.join(), new RegExp(`最早可从 ${earliest}`));
  assert.deepEqual(f.buildRequest({ ...form, start: earliest }, opts).errors, []);
});

test("non-trading dates, too few stocks and oversized topk are rejected", () => {
  const opts = options();
  const base = f.defaultForm(opts);
  assert.match(f.buildRequest({ ...base, end: "2025-06-29" }, opts).errors.join(), /交易日/);
  assert.match(f.buildRequest({ ...base, codes: ["600000.SH"] }, opts).errors.join(), /至少需要 2 只/);
  assert.match(f.buildRequest({ ...base, topk: 4 }, opts).errors.join(), /不能超过股票池数量/);
});

test("extra factor instances get distinct ids and can be removed", () => {
  const opts = options();
  let form = f.addFactorInstance(f.defaultForm(opts), "momentum");
  const copy = form.factors.find((row) => row.key === "momentum_2");
  assert.ok(copy && copy.enabled && copy.weight === 0);
  form = { ...form, factors: form.factors.map((row) => (row.key === "momentum_2" ? { ...row, window: 30, weight: 20 } : row.key === "value" ? { ...row, weight: 30 } : row)) };
  const built = f.buildRequest(form, opts);
  assert.deepEqual(built.errors, []);
  assert.deepEqual(built.request.factors.find((item) => item.id === "momentum_2"), { name: "momentum", weight: 0.2, window: 30, id: "momentum_2" });
  assert.equal(f.removeFactorInstance(form, "momentum_2").factors.some((row) => row.key === "momentum_2"), false);
  assert.equal(f.removeFactorInstance(form, "momentum").factors.some((row) => row.key === "momentum"), true, "base rows stay");
});

test("restoring a request reports codes that disappeared from the dataset", () => {
  const opts = options();
  const request = f.buildRequest(f.defaultForm(opts), opts).request;
  const restored = f.formFromRequest({ ...request, data: { ...request.data, codes: [...request.data.codes, "000858.SZ"] } }, opts);
  assert.deepEqual(restored.form.codes, request.data.codes);
  assert.match(restored.warnings.join(), /已从股票池移除/);
  const missing = f.formFromRequest({ ...request, data: { ...request.data, snapshot_id: "gone" } }, opts);
  assert.match(missing.warnings.join(), /已不可用/);
});

test("drafts merge onto fresh defaults and drop stale values", () => {
  const opts = options();
  const base = f.defaultForm(opts);
  const merged = f.mergeDraft(base, { name: "草稿", snapshotId: "gone", topk: "x", factors: [{ key: "bogus", name: "bogus" }] }, opts);
  assert.equal(merged.name, "草稿");
  assert.equal(merged.snapshotId, base.snapshotId);
  assert.equal(merged.topk, base.topk);
  assert.ok(merged.factors.every((row) => row.name !== "bogus"));
});

test("earnings yield missing policy survives request and draft round trips without changing weights", () => {
  const opts = options();
  const base = f.defaultForm(opts);
  for (const missingPolicy of ["zero", "neutral", "exclude"]) {
    const form = { ...base, factors: base.factors.map((row) => row.name === "value" ? { ...row, missingPolicy } : row) };
    const built = f.buildRequest(form, opts);
    assert.deepEqual(built.errors, []);
    assert.equal(built.request.factors.find((row) => row.name === "value").missing_policy, missingPolicy);
    assert.equal(built.request.factors.find((row) => row.name === "value").weight, .5);
    const restored = f.formFromRequest(built.request, opts).form;
    assert.equal(restored.factors.find((row) => row.name === "value").missingPolicy, missingPolicy);
    assert.equal(f.mergeDraft(base, restored, opts).factors.find((row) => row.name === "value").missingPolicy, missingPolicy);
    const noReports = { ...opts, financial_data: null };
    const blocked = f.buildRequest(form, noReports);
    assert.equal(blocked.request, null);
    assert.match(blocked.errors.join(), /暂无可用财务版本/);
    assert.doesNotMatch(blocked.errors.join(), /切换缺失处理/);
  }
  const insufficientCoverage = { ...opts, snapshots: opts.snapshots.map((row) => ({ ...row, financial_coverage: { covered: 1, total: 3 } })) };
  const strict = { ...base, factors: base.factors.map((row) => row.name === "value" ? { ...row, missingPolicy: "exclude" } : row) };
  assert.match(f.buildRequest(strict, insufficientCoverage).errors.join(), /切换缺失处理/);
  assert.deepEqual(f.buildRequest(base, insufficientCoverage).errors, []);
});

test("filtered pools can mix saved formulas without silently discarding early allocation", () => {
  const opts = options();
  const form = {...f.defaultForm(opts),filtersEnabled:true};
  assert.equal(f.canMixSavedFormulas(form,opts),true);
  assert.match(f.poolCapabilities(form,opts).early_allocation,/提前调权/);
  const next={...form,dynamic:true,allocation:{weight_start:"2025-01-03",frequency:"weekly",limits:{},rules:{minimum_common_days:3,window_sessions:20},holding_sessions:1}};
  assert.match(f.buildRequest(next,opts).errors.join(),/提前调权/);
  assert.equal(f.canMixSavedFormulas({...form,sourceMode:"index_warehouse"},opts),false);
});

test("warehouse formulas use the selected pool's history, financial coverage and version", () => {
  const opts = options();
  opts.snapshots[0].market_fields = ["close"];
  const market = {
    id: "market-a", codes_count: 3, codes: opts.defaults.data.codes, trading_dates: opts.snapshots[0].trading_dates,
    start: "2025-01-02", data_start: "2025-01-02", end: "2025-06-30",
    financial_coverage: { covered: 3, total: 3 },
  };
  const index = { ...market, id: "csi300-a" };
  opts.historical_indices = [index];
  opts.market_universes = [market];
  const saved = { id: "saved-formula-warehouse", revision: 2, formula_id: "earnings", name: "利润市值比",
    fields: ["total_mv", "ttm_net_profit"], financial_fields: ["ttm_net_profit"],
    expression: "ttm_net_profit / total_mv", lookback: 2, source: "manual" };
  const base = { ...f.defaultForm(opts), filtersEnabled:false, factors: [f.savedFormulaRow(saved, 100)] };
  for (const state of [
    { ...base, sourceMode: "index_warehouse" },
    { ...base, sourceMode: "market_warehouse" },
    { ...base, snapshotId: market.id },
  ]) {
    assert.ok(f.canMixSavedFormulas(state, opts));
    assert.match(f.poolCapabilities(state, opts).early_allocation, /提前调权/);
    const result = f.buildRequest(state, opts, [saved]);
    assert.deepEqual(result.errors, []);
    assert.equal(result.request.data.warehouse_id, state.sourceMode === "index_warehouse" ? index.id : market.id);
    assert.equal(result.request.financial_version, opts.financial_data.version);
    assert.equal(result.request.factors[0].saved_formula.revision, 2);
    const restored = f.formFromRequest(result.request, opts);
    assert.deepEqual(restored.warnings, []);
    assert.deepEqual(f.buildRequest(restored.form, opts, [saved]).request.data, result.request.data);
    assert.match(f.buildRequest(state, { ...opts, financial_data: null }, [saved]).errors.join(), /财务/);
  }
  market.financial_coverage = { covered: 2, total: 3, covered_codes: market.codes.slice(0, 2) };
  const subset = { ...base, snapshotId: market.id, codes: market.codes.slice(1) };
  assert.deepEqual(f.financialCoverage(subset, opts), { covered: 1, total: 2 });
  assert.match(f.buildRequest(subset, opts, [saved]).errors.join(), /财务数据须覆盖/);
  assert.deepEqual(f.buildRequest({ ...subset, codes: market.codes.slice(0, 2) }, opts, [saved]).errors, []);
  index.financial_coverage = { covered: 1, total: 3 };
  assert.match(f.buildRequest({ ...base, sourceMode: "index_warehouse" }, opts, [saved]).errors.join(), /财务/);
  assert.equal(f.canMixSavedFormulas({ ...base, warehouseId: "gone", sourceMode: "index_warehouse" }, opts), false);
  assert.match(f.buildRequest(base, opts, [saved]).errors.join(), /缺少行情字段 total_mv/);
});

test("preserve rates, refuse stale formula identity and show missing snapshot fields",()=>{
  const opts=options();
  opts.snapshots[0].market_fields=["close"];
  const saved={id:"saved-formula-f",revision:2,formula_id:"one",name:"PB",fields:["pb"],expression:"pb",lookback:0,source:"manual"};
  const form={...f.defaultForm(opts),riskFreeRate:4.25,factors:[f.savedFormulaRow(saved,100)]};
  assert.match(f.buildRequest(form,opts,[{...saved,formula_id:"two"}]).errors.join(),/有效的已保存公式/);
  assert.match(f.buildRequest(form,opts,[saved]).errors.join(),/缺少行情字段 pb/);
  opts.snapshots[0].market_fields.push("pb");
  const result=f.buildRequest(form,opts,[saved]);
  assert.deepEqual(result.errors,[]);
  assert.equal(result.request.backtest.risk_free_rate,0.0425);
  const restored=f.formFromRequest(result.request,opts);
  assert.equal(restored.form.riskFreeRate,4.25);
  assert.equal(restored.form.factors.find(row=>row.savedFormula).savedFormula.formula_id,"one");
});

test("auto grouping is adjustable, and manual counts above ten survive draft and account reuse", () => {
  const opts = options();
  const form = f.defaultForm(opts);
  const built = f.buildRequest(form,opts);
  assert.equal(built.request.evaluation.auto_max_groups,10);
  assert.deepEqual([20,99,100,299,300,5000].map(n=>f.suggestedGroups(n,10)),[3,3,5,5,10,10]);
  assert.equal(f.suggestedGroups(5000,25),25);
  assert.equal(f.suggestedGroups(100,4),4);
  const changed = f.buildRequest({...form,autoMaxGroups:40},opts);
  assert.equal(f.formFromRequest(changed.request,opts).form.autoMaxGroups,40);
  const errors=[];
  const manual = f.buildEvaluation({...form,grouping:"manual",groups:20},errors,200);
  assert.deepEqual(errors,[]);
  assert.equal(manual.groups,20);
  assert.equal(manual.min_cross_section,form.minCrossSection);
  assert.ok(!("auto_max_groups" in manual));
  assert.equal(f.mergeDraft(form,{groups:20},opts).grouping,"manual");
  const restored=f.formFromRequest({...built.request,evaluation:manual},opts).form;
  assert.equal(restored.grouping,"manual");
  assert.equal(restored.groups,20);
  assert.match(f.buildRequest(restored,opts).errors.join(),/仅有 3 只股票/);
  assert.match(f.buildRequest({...form,autoMaxGroups:1},opts).errors.join(),/自动分组上限/);
});

test("head bands and Top-K have separate boundaries and do not alter the main account", () => {
  const opts=options();
  const form={...f.defaultForm(opts), grouping:"percentile",percentileText:"1， 10"};
  const built=f.buildRequest(form,opts);
  assert.deepEqual(built.request.evaluation.percentiles,[1,10]);
  assert.equal(f.formFromRequest(built.request,opts).form.percentileText,"1, 10");
  for (const percentileText of ["0,1","5,5","10,2","5,100","","bad"]) {
    assert.match(f.buildRequest({...form,percentileText},opts).errors.join(),/分位边界/);
  }
  assert.deepEqual(f.parseHoldings("10， 50, 20, 10"),[10,20,50]);
  assert.deepEqual(f.suggestedHoldings(10,300,35),[10,20,35,50,100]);
  assert.deepEqual(f.suggestedHoldings(1,3,3),[1,2,3]);
  assert.equal(built.request.backtest.topk,form.topk);
});
