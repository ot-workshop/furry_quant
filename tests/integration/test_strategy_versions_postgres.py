"""End-to-end strategy revision, worker execution, and evidence isolation."""

import json
import os
from copy import deepcopy

import pytest
from test_backtest_lifecycle_postgres import mutate
from test_formula_library_postgres import post, ready
from test_mixed_research_postgres import FORMULA, submit
from test_mixed_research_postgres import mixed as mixed
from test_postgres_runtime import engine as engine
from test_warehouse_formulas_postgres import INDEX, MARKET, warehouse_request

from finance_quant.data.financials import financial_root
from finance_quant.persistence.maintenance import write_gate
from support.financial import income, publish

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")
URL = "/api/v1/research/strategies"


def send(client, body, key, path=URL):
    return client.post(path, json=body, headers={"Idempotency-Key": key})


def ref(row):
    return {k: row[k] for k in ("id", "revision")}


def path(row):
    return f"{URL}/{row['id']}/revisions/{row['revision']}"


def dynamic(request, source):
    factor = "saved_formula_" + source["id"].removeprefix("saved-formula-")
    request["allocation"] = {
        "frequency": "daily",
        "limits": {
            "momentum": {"minimum": 0.4, "maximum": 0.7},
            factor: {"minimum": 0.3, "maximum": 0.6, "frequency": "weekly"},
        },
        "rules": {"window_sessions": 8, "minimum_common_days": 2, "minimum_common_stocks": 3},
    }
    return factor


def test_save_copy_and_conflicts_do_not_queue_or_rewrite(mixed, engine):
    client, queue, _, _, _, source, request = mixed
    first = ready(send(client, {"request": request}, "strategy-one"), 201)
    assert ready(send(client, {"request": request}, "strategy-one"), 201) == first
    original = ready(client.get(path(first)))
    assert original["request"]["factors"][1]["saved_formula"]["formula_id"] == source["formula_id"]
    assert "formula_version" not in original["request"]["factors"][1] and "bindings" not in original
    repeat = {
        "base": ref(first),
        "request": {**request, "name": "改仓位", "backtest": {**request["backtest"], "risk_degree": 0.75}},
    }
    assert send(client, repeat, "strategy-one").status_code == 409
    second = ready(send(client, repeat, "strategy-two"), 201)
    assert second["revision"] == 2 and second["id"] == first["id"]
    assert send(client, repeat, "stale-base").status_code == 409
    copy = ready(send(client, {"copy": ref(first), "name": "独立副本"}, "copy-old-version"), 201)
    assert copy["id"] != first["id"] and copy["revision"] == 1
    assert ready(client.get(path(copy)))["origin"] == ref(first)
    assert ready(client.get(path(copy)))["request"] == {**original["request"], "name": "独立副本"}
    assert ready(client.get(path(first)))["request"] == original["request"]
    assert ready(client.get(path(second)))["request"]["backtest"]["risk_degree"] == 0.75
    assert [v["revision"] for v in ready(client.get(path(first)))["history"]] == [2, 1]
    assert {v["name"] for v in ready(client.get(URL))["items"]} == {"改仓位", "独立副本"}
    assert client.get(path({**first, "revision": 9})).status_code == 404
    forged = deepcopy(request)
    forged["factors"][1]["saved_formula"]["expression"] = "close"
    assert send(client, {"request": forged}, "strategy-forged").status_code == 422
    with write_gate(engine, exclusive=True):
        assert send(client, {"request": request}, "strategy-locked").status_code == 409
    assert queue.list()["total"] == 0


@pytest.mark.parametrize("warehouse", [False, True])
def test_strategy_queued_after_formula_change_reuses_original_qlib_and_strategy_controls(mixed, tmp_path, warehouse):
    client, _, store, execute, _, source, request = mixed
    if warehouse:
        warehouse_request(tmp_path, MARKET, request)
    key = dynamic(request, source)
    request["backtest"].update(open_cost=0.002, close_cost=0.003, risk_degree=0.9)
    request["evaluation"] = {"horizons": [1], "auto_max_groups": 15}
    first = ready(send(client, {"request": request}, "strategy-freeze"), 201)
    original = ready(client.get(path(first)))["request"]
    ordinary = execute(ready(submit(client, request, "matching-direct"), 202)["id"])
    assert ordinary["status"] == "succeeded", ordinary["error"]
    ready(post(client, f"/{source['id']}/edit", {**FORMULA, "revision": 1, "expression": "close"}, "revise-formula"))
    assert send(client, {"request": request}, "strategy-stale-formula").status_code == 409
    endpoint = path(first) + "/runs"
    dates = {k: request["backtest"][k] for k in ("start", "end")}
    single = {"mode": "single", **dates}
    assert send(client, {**single, "topk": 2}, "forged-topk", endpoint).status_code == 422
    created = ready(send(client, single, "run-strategy", endpoint), 202)
    assert created["request"] == original
    row = execute(created["id"])
    assert row["status"] == "succeeded", row["error"]
    assert row["result"]["backtest_run_id"] == ordinary["result"]["backtest_run_id"]
    assert ready(send(client, single, "run-strategy", endpoint), 202)["id"] == created["id"]
    new_period = {**single, "end": "2024-01-30" if warehouse else "2025-03-21"}
    assert send(client, new_period, "run-strategy", endpoint).status_code == 409
    later = execute(ready(send(client, new_period, "run-later", endpoint), 202)["id"])
    assert later["status"] == "succeeded", later["error"]
    assert later["request"] == {**original, "backtest": {**original["backtest"], "end": new_period["end"]}}
    assert later["result"]["backtest_run_id"] != row["result"]["backtest_run_id"]
    paired = execute(ready(send(client, {**dates, "mode": "comparison"}, "control-strategy", endpoint), 202)["id"])
    assert paired["status"] == "succeeded", paired["error"]
    assert paired["strategy_source"] == ref(first)
    result = store.get("experiments", paired["result"]["experiment_run_id"])
    assert {r["candidate_id"] for r in result["rows"]} == {"fixed", "dynamic"}
    assert len({r["backtest_run_id"] for r in result["rows"]}) == 2
    for control in result["rows"]:
        account = store.get("backtests", control["backtest_run_id"])
        assert account["trades"]
        assert control["metrics"]["total_return"] == pytest.approx(account["equity"][-1]["equity"] - 1)
        definition = store.get("factors", control["factor_run_id"])["metadata"]["factor_definitions"][key]
        assert definition["saved_formula"]["expression"] == FORMULA["expression"]
        if control["candidate_id"] == "dynamic":
            periods = account["metadata"]["allocation"]["periods"]
            assert periods[0]["weights"] == {"momentum": 0.55, key: 0.45}
            assert all(0.3 - 1e-9 <= p["weights"][key] <= 0.6 + 1e-9 for p in periods)
        else:
            assert "allocation" not in account["metadata"]
    saved = ready(client.get(path(first)))
    assert saved["request"] == original
    assert {r["task_id"] for r in saved["runs"]} == {row["id"], later["id"], paired["id"]}


def test_builtin_strategy_rejects_invalid_period_and_mutated_snapshot(mixed):
    client, queue, _, execute, leaf, _, request = mixed
    request["factors"] = [{"name": "momentum", "window": 2, "weight": 1}]
    first = ready(send(client, {"request": request}, "builtin-copy"), 201)
    endpoint = path(first) + "/runs"
    body = {"mode": "single", "start": "2025-03-10", "end": "2025-03-19"}
    assert send(client, {**body, "mode": "comparison"}, "builtin-compare", endpoint).status_code == 422
    assert send(client, {**body, "start": "2025-03-22"}, "bad-period", endpoint).status_code == 422
    task = execute(ready(send(client, body, "builtin-valid", endpoint), 202)["id"])
    assert task["status"] == "succeeded", task["error"]
    account_id = task["result"]["backtest_run_id"]
    (link,) = ready(client.get(path(first)))["runs"]
    assert link["metrics"]["total_return"] == pytest.approx(
        ready(client.get("/api/v1/backtests/" + account_id))["metrics"]["total_return"]
    )
    ready(mutate(client, "hide", 0, account_id))
    (hidden,) = ready(client.get(path(first)))["runs"]
    assert hidden["task_id"] == task["id"] and hidden["backtest_run_id"] is None and hidden["metrics"] is None
    ready(mutate(client, "restore", 1, account_id))
    assert ready(client.get(path(first)))["runs"] == [link]
    with (leaf / "manifest.json").open("a", encoding="utf8") as stream:
        stream.write("\n")
    assert send(client, body, "builtin-moved", endpoint).status_code == 409
    assert ready(send(client, body, "builtin-valid", endpoint), 202)["id"] == task["id"]
    assert queue.list()["total"] == 1


def test_index_strategy_uses_saved_financial_revision_after_new_reports(mixed, tmp_path):
    client, _, store, execute, _, source, request = mixed
    root, _ = warehouse_request(tmp_path, INDEX, request)
    codes = sorted(json.loads((root / "manifest.json").read_bytes())["assets"])
    financials = financial_root(tmp_path / "data")
    saved = publish(
        financials,
        [income(code, period="20231231", announce="20240103", n_income_attr_p=100 + i) for i, code in enumerate(codes)],
        seen_on="2024-01-05",
    )["id"]
    request["financial_version"] = saved
    request["factors"][0] = {"name": "value", "weight": 0.55}
    dynamic(request, source)
    limits = request["allocation"]["limits"]
    limits["value"] = limits.pop("momentum")
    version = ready(send(client, {"request": request}, "strategy-financials"), 201)
    new = publish(
        financials,
        [income(codes[0], period="20231231", announce="20240103", n_income_attr_p=900)],
        seen_on="2024-01-10",
    )
    assert saved != new["id"]
    dates = {k: request["backtest"][k] for k in ("start", "end")}
    for mode in ("single", "comparison"):
        task = execute(
            ready(send(client, {**dates, "mode": mode}, "frozen-financial-" + mode, path(version) + "/runs"), 202)["id"]
        )
        assert task["status"] == "succeeded", task["error"]
        if mode == "comparison":
            experiment = store.get("experiments", task["result"]["experiment_run_id"])
            ids = [row["factor_run_id"] for row in experiment["rows"]]
        else:
            ids = [task["result"]["factor_run_id"]]
        for fid in ids:
            factors = store.get("factors", fid)
            assert factors["metadata"]["provenance"]["financial_version"] == saved
            values = [r["raw"]["value"] for r in factors["history"] if r["instrument"] == codes[0][-2:] + codes[0][:6]]
            assert values and values[-1] == pytest.approx(100 / 1e10, abs=1e-15)
