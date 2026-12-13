"""Saved expressions go through the same causal warehouse and Qlib accounts as built-ins."""

import json
import os
from copy import deepcopy

import pandas as pd
import pytest
from test_dynamic_experiments import pool, refresh
from test_formula_library_postgres import post, ready
from test_mixed_research_postgres import FORMULA, submit
from test_mixed_research_postgres import mixed as mixed
from test_postgres_runtime import engine as engine

from finance_quant.application.mixed_research import read_bound_factors
from finance_quant.data.financials import financial_root
from finance_quant.data.historical_warehouse import warehouse_option
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import write_market_snapshot_files
from finance_quant.data.market_universe import market_option
from support.financial import income, publish

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")
INDEX = "index_warehouse"
MARKET = "market_warehouse"
CODES = ["600000.SH", "600100.SH", "000001.SZ", "600101.SH"]


def warehouse_request(tmp_path, mode, request):
    _, root, document = pool(tmp_path, mode, 7)
    request["data"] = document["data"]
    request["backtest"] = {**document["backtest"], "start": "2024-01-08", "end": "2024-02-02"}
    return root, document


def policy(key):
    return {
        "frequency": "daily",
        "rules": {"window_sessions": 6, "minimum_common_days": 2, "minimum_common_stocks": 3},
        "limits": {"momentum": {"minimum": 0.35, "maximum": 0.7}, key: {"minimum": 0.30, "maximum": 0.65}},
    }


@pytest.mark.parametrize("mode", [INDEX, MARKET])
@pytest.mark.parametrize("dynamic", [False, True])
def test_warehouse_formula_membership_warmup_and_blocked_exit(mixed, tmp_path, mode, dynamic):
    client, queue, store, execute, _, source, request = mixed
    root, _ = warehouse_request(tmp_path, mode, request)
    key = "saved_formula_" + source["id"].removeprefix("saved-formula-")
    if dynamic:
        request["allocation"] = policy(key)
    created = ready(submit(client, request), 202)
    assert queue.get(created["id"], private=True)["execution"]["manifest_sha256"].startswith(
        request["data"]["warehouse_id"].split("-")[1]
    )
    ready(post(client, f"/{source['id']}/edit", {**FORMULA, "expression": "-open", "revision": 1}, "edit-after-submit"))
    assert ready(submit(client, request), 202)["id"] == created["id"]
    assert submit(client, request, "stale-warehouse-formula").status_code == 409
    task = execute(created["id"])
    assert task["status"] == "succeeded", task.get("error")
    result = task["result"]
    frozen = tmp_path / "datasets" / result["dataset_id"]
    assert (frozen / "manifest.json").read_bytes() == (root / "manifest.json").read_bytes()
    factors = store.get("factors", result["factor_run_id"])
    assert factors["metadata"]["factor_definitions"][key]["saved_formula"]["expression"] == FORMULA["expression"]
    history = {(r["date"], r["instrument"]): r for r in factors["history"]}
    account = store.get("backtests", result["backtest_run_id"])
    assert account["metadata"]["engine"] == "qlib"
    assert account["trades"][0]["instrument"] == "SH600000"
    assert ("allocation" in account["metadata"]) == dynamic
    if dynamic:
        periods = account["metadata"]["allocation"]["periods"]
        assert any(p["valid_signal_days"] >= 2 for p in periods)
        assert all(0.30 <= p["weights"][key] <= 0.65 for p in periods)
    (origin,) = ready(client.get(f"/api/v1/backtests/{result['backtest_run_id']}/research-sources"))["items"]
    assert origin["request"]["data"] == created["request"]["data"]
    assert origin["request"]["factors"][1]["saved_formula"]["revision"] == 1
    if mode == INDEX:
        assert not any(day < "2024-01-17" and code == "SH688001" for day, code in history)
        first = history["2024-01-17", "SH688001"]
        assert first["raw"][key] == pytest.approx((10 + 11 * 0.12) / (10 + 10 * 0.12) - 1)
        assert first["rank"] == 1
        assert ("2024-01-17", "SH600000") not in history
        exits = [e for e in account["execution_events"] if e["reason"] == "index_exit" and e["status"] == "blocked"]
        assert [e["block_reason"] for e in exits[:2]] == ["suspended", "limit_down"]
        sales = [t["date"] for t in account["trades"] if t["instrument"] == "SH600000" and t["side"] == "sell"]
        assert sales == ["2024-01-22"]
    else:
        assert ("2024-01-05", "SH688001") in history
        assert ("2024-01-24", "SH600000") in history
        assert ("2024-01-26", "SH600000") not in history
        assert not any(code == "SH600103" and day < "2024-01-19" for day, code in history)


@pytest.mark.parametrize("mode,custom", [(INDEX, False), (MARKET, False), (MARKET, True)])
@pytest.mark.parametrize("paired", [False, True])
def test_warehouse_bound_candidates_split_and_common_accounts(mixed, tmp_path, mode, custom, paired):
    client, _, store, execute, _, source, request = mixed
    _, document = warehouse_request(tmp_path, mode, request)
    if custom:
        document["data"]["codes"] = CODES
        document["evaluation"] = {"horizons": [1], "auto_max_groups": 10}
    key = "saved_formula_" + source["id"].removeprefix("saved-formula-")
    factors = request["factors"]
    document["plan"]["candidates"] = [
        {"id": "fixed", "name": "固定", "factors": factors},
        {"id": "dynamic", "name": "动态", "factors": factors, "allocation": policy(key)},
    ]
    if paired:
        document["plan"].update(
            comparison={"baseline_id": "fixed", "sample_mode": "common"},
            periods={"analysis": {"start": "2024-01-08", "end": "2024-02-02"}},
        )
    created = ready(
        client.post(
            "/api/v1/research/experiments", json=document, headers={"Idempotency-Key": "saved-warehouse-compare"}
        ),
        202,
    )
    ready(post(client, f"/{source['id']}/remove", {"revision": 1}, "remove-queued-formula"))
    task = execute(created["id"])
    assert task["status"] == "succeeded", task.get("error")
    result = store.get("experiments", task["result"]["experiment_run_id"])
    assert len(result["rows"]) == (4 if paired else 3)
    if paired:
        assert {r["sample"] for r in result["rows"]} == {"common", "independent"}
    else:
        (winner,) = [r for r in result["rows"] if r["period"] == "validation"]
        assert winner["candidate_id"] == result["selection"]["candidate_id"]
    if custom:
        assert set(result["shared_parameters"]["codes"]) == set(CODES)
    for row in result["rows"]:
        account = store.get("backtests", row["backtest_run_id"])
        if custom:
            diagnostic = store.get("evaluations", row["evaluation_run_id"])
            assert diagnostic["metadata"]["evaluation"] == {"horizons": [1], "groups": 3, "min_cross_section": 3}
            assert len(diagnostic["factors"]["composite"]["horizons"]["1"]["groups"]) == 3
        factors_run = store.get("factors", row["factor_run_id"])
        assert account["metadata"]["dataset_id"] == task["result"]["dataset_id"]
        assert account["metadata"]["factor_run_id"] == row["factor_run_id"]
        assert account["trades"] and row["metrics"]["total_return"] == pytest.approx(
            account["equity"][-1]["equity"] - 1
        )
        assert factors_run["metadata"]["factor_definitions"][key]["saved_formula"]["revision"] == 1
        assert ("allocation" in account["metadata"]) == (row["candidate_id"] == "dynamic")
        if custom:
            assert {r["instrument"] for r in factors_run["history"]} <= {code[-2:] + code[:6] for code in CODES}
        if row["candidate_id"] == "dynamic" and row["period"] != "validation":
            assert any(p["valid_signal_days"] >= 2 for p in account["metadata"]["allocation"]["periods"])


@pytest.mark.parametrize("mode", [INDEX, MARKET])
def test_warehouse_financial_visibility_and_version(mixed, tmp_path, mode):
    client, _, store, execute, _, _, request = mixed
    root, _ = warehouse_request(tmp_path, mode, request)
    earnings = {"name": "利润市值比", "expression": "ttm_net_profit / total_mv"}
    saved = ready(post(client, "", earnings, "earnings-warehouse"), 201)
    request["factors"][1]["saved_formula"] = {"id": saved["id"], "revision": 1}
    assert submit(client, request, "no-reports").status_code == 422
    codes = sorted(json.loads((root / "manifest.json").read_bytes())["assets"])
    reports = [
        income(
            code, period="20231231", announce="20240115" if code == "600100.SH" else "20240103", n_income_attr_p=100 + i
        )
        for i, code in enumerate(codes)
    ]
    financials = financial_root(tmp_path / "data")
    version = publish(financials, reports, seen_on="2024-01-15")["id"]
    request["financial_version"] = version
    task = ready(submit(client, request), 202)
    updated = publish(
        financials,
        [income("600100.SH", period="20231231", announce="20240115", n_income_attr_p=800)],
        seen_on="2024-01-16",
    )
    assert updated["id"] != version
    assert submit(client, request, "stale-financial-version").status_code == 409
    result = execute(task["id"])
    assert result["status"] == "succeeded", result.get("error")
    factors = store.get("factors", result["result"]["factor_run_id"])
    assert factors["metadata"]["provenance"]["financial_version"] == version
    key = task["request"]["factors"][1]["id"]
    history = {r["date"]: r for r in factors["history"] if r["instrument"] == "SH600100"}
    assert "2024-01-15" not in history or history["2024-01-15"]["raw"][key] is None
    assert history["2024-01-16"]["raw"][key] == pytest.approx((100 + codes.index("600100.SH")) / 1e10, abs=1e-15)


def test_warehouse_formula_missing_column_and_short_history_fail_closed(mixed, tmp_path):
    client, _, _, execute, _, _, request = mixed
    root, _ = warehouse_request(tmp_path, MARKET, request)
    # The start is a valid session in the research range but only four earlier bars exist.
    long = ready(post(client, "", {"name": "十日收益", "expression": "close / lag(close, 10) - 1"}, "long"), 201)
    invalid = deepcopy(request)
    invalid["factors"][1]["saved_formula"] = {"id": long["id"], "revision": 1}
    rejected = submit(client, invalid, "no-history")
    assert rejected.status_code == 422
    assert "需要11个" in rejected.json()["detail"] and "只有4个" in rejected.json()["detail"]
    manifest = json.loads((root / "manifest.json").read_bytes())
    for asset in manifest["assets"].values():
        path = root / asset["file"]
        pd.read_parquet(path).drop(columns="pb").to_parquet(path, index=False)
    refresh(root, manifest)
    saved = ready(post(client, "", {"name": "净值", "expression": "1 / pb"}, "needs-pb"), 201)
    request["factors"][1]["saved_formula"] = {"id": saved["id"], "revision": 1}
    assert submit(client, request, "changed-manifest").status_code == 422
    request["data"]["warehouse_id"] = market_option(root)["id"]
    task = ready(submit(client, request), 202)
    result = execute(task["id"])
    assert result["status"] == "failed" and "pb" in result["error"]
    assert not result.get("result")


@pytest.mark.parametrize("mode", [INDEX, MARKET])
@pytest.mark.parametrize("n_drop", [0, 1])
def test_same_universe_formulas_match_fixed_pool_raw_ranks_trades_and_net_nav(mixed, tmp_path, mode, n_drop):
    client, _, store, execute, _, _, request = mixed
    root, _ = warehouse_request(tmp_path, mode, request)
    # A short-lived leader forces a real rotation only when replacements are enabled.
    path = root / "assets/600100.SH/market.parquet"
    bars = pd.read_parquet(path)
    bars.loc[bars.date.eq("2024-01-10"), ["open", "high", "low", "close"]] *= 1.06
    bars["pre_close"] = bars.close.shift(1).fillna(10)
    bars["up_limit"], bars["down_limit"] = bars.pre_close * 1.1, bars.pre_close * 0.9
    bars["change"] = bars.close / bars.pre_close - 1
    bars.to_parquet(path, index=False)
    refresh(root, json.loads((root / "manifest.json").read_bytes()))
    request["data"]["warehouse_id"] = (market_option if mode == MARKET else warehouse_option)(root)["id"]
    request["backtest"]["n_drop"] = n_drop
    codes = [*CODES, "600102.SH"]
    request["backtest"]["end"] = "2024-01-17"  # Last session before index rotation.
    if mode == MARKET:
        request["data"]["codes"] = codes
    start, end = "20240102", "20240117"
    calendar = pd.read_parquet(root / "reference/calendar.parquet").query("date <= '2024-01-17'")
    benchmark = pd.read_parquet(root / "reference/benchmark.parquet").query("date <= '2024-01-17'")
    bars = pd.concat([pd.read_parquet(root / "assets" / code / "market.parquet") for code in codes], ignore_index=True)
    leaf = tmp_path / "data/research/subsets/mirror-fixed"
    leaf.mkdir(parents=True)
    atomic_json(
        leaf / "manifest.json",
        {
            "schema_version": "market-v2",
            "id": leaf.name,
            "source": "synthetic-parity",
            "is_synthetic": True,
            "universe_type": "fixed_user_selection",
            "start": start,
            "end": end,
            "trading_days": len(calendar),
            "benchmark": "000300.SH",
            "codes": codes,
            "files": write_market_snapshot_files(leaf, bars.loc[bars.date.le(end)].copy(), benchmark, calendar),
        },
    )

    def run(data, key):
        created = ready(submit(client, {**request, "data": data}, key), 202)
        task = execute(created["id"])
        assert task["status"] == "succeeded", task.get("error")
        result = task["result"]
        scoring = store.get("factors", result["factor_run_id"])
        history = {
            (r["date"], r["instrument"]): r for r in scoring["history"] if "2024-01-05" <= r["date"] < "2024-01-17"
        }
        return history, store.get("backtests", result["backtest_run_id"])

    fixed, baseline = run({"mode": "snapshot", "snapshot_id": leaf.name, "codes": codes}, "fixed-parity")
    daily, account = run(request["data"], "warehouse-parity")
    assert set(fixed) == set(daily)
    assert len(daily) == 8 * len(codes)
    assert daily["2024-01-05", "SH600000"]["rank"] == 1
    assert daily["2024-01-10", "SH600100"]["rank"] == 1
    assert [t["side"] for t in account["trades"]] == (["buy", "sell", "buy", "sell", "buy"] if n_drop else ["buy"])
    for index, row in fixed.items():
        for key in ("rank", "raw", "scores", "composite", "contributions"):
            assert row[key] == pytest.approx(daily[index][key])
    assert len(account["trades"]) == len(baseline["trades"]) > 0
    for trade, original in zip(account["trades"], baseline["trades"], strict=True):
        for field in ("date", "instrument", "side", "price", "amount", "cost"):
            assert trade[field] == original[field]
        assert trade["cost"] > 0
    assert [r["date"] for r in account["equity"]] == [r["date"] for r in baseline["equity"]]
    assert [r["equity"] for r in account["equity"]] == pytest.approx(
        [r["equity"] for r in baseline["equity"]], abs=1e-10
    )


def test_market_formula_checks_financial_coverage_of_selected_codes(mixed, tmp_path):
    client, _, store, execute, _, _, request = mixed
    warehouse_request(tmp_path, MARKET, request)
    saved = ready(post(client, "", {"name": "归母利润", "expression": "ttm_net_profit"}, "selected-earnings"), 201)
    request["factors"][1]["saved_formula"] = {"id": saved["id"], "revision": 1}
    covered = CODES[:3]
    version = publish(
        financial_root(tmp_path / "data"),
        [income(c, period="20231231", announce="20240103", n_income_attr_p=100 + i) for i, c in enumerate(covered)],
        seen_on="2024-01-03",
    )
    options = ready(client.get("/api/v1/research/options"))
    summary = options["market_universes"][0]["financial_coverage"]
    assert summary == {"covered": len(covered), "covered_codes": sorted(covered), "total": 7}
    request["financial_version"] = version["id"]
    request["data"]["codes"] = [CODES[0], CODES[3], "600102.SH"]
    rejected = submit(client, request, "one-of-three")
    assert rejected.status_code == 422 and "只覆盖 1 只" in rejected.json()["detail"]
    request["data"]["codes"] = covered
    task = execute(ready(submit(client, request, "three-of-three"), 202)["id"])
    assert task["status"] == "succeeded", task.get("error")
    history = store.get("factors", task["result"]["factor_run_id"])["history"]
    assert {r["instrument"] for r in history} == {code[-2:] + code[:6] for code in covered}


def test_queued_warehouse_formula_rejects_missing_or_mismatched_binding(mixed, tmp_path):
    client, queue, _, _, _, _, request = mixed
    warehouse_request(tmp_path, INDEX, request)
    created = ready(submit(client, request), 202)
    execution = queue.get(created["id"], private=True)["execution"]
    assert read_bound_factors(created["request"], execution).specs[1].saved_formula["revision"] == 1
    with pytest.raises(ValueError, match="缺少冻结公式"):
        read_bound_factors(created["request"], {})
    altered = deepcopy(created["request"])
    altered["factors"][1]["saved_formula"]["revision"] = 2
    with pytest.raises(ValueError, match="冻结公式不一致"):
        read_bound_factors(altered, execution)
