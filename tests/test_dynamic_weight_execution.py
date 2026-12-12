"""Exercise actual Qlib trades and published results when inputs change."""

import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from finance_quant.application.dynamic_weight_tasks import submit_dynamic_weights
from finance_quant.application.monthly_weights_sample import CODES, SAMPLE_END, SAMPLE_START, SNAPSHOT_LEAF
from finance_quant.data.market import load_market
from finance_quant.research.allocation import SectionAllocation
from finance_quant.research.market_factors import market_factors
from finance_quant.research.registry import FactorConfig, FactorSpec
from finance_quant.storage import ResultStore
from support.fakes import make_app, make_service, run_claimed
from support.monthly_weights_fixture import create_fixture, published_fixed_pool


def test_dynamic_weight_accounts_follow_weights_and_fees(tmp_path):
    data, _ = create_fixture(tmp_path / "fixture")
    snapshot = json.loads((data / SNAPSHOT_LEAF / "manifest.json").read_bytes())
    runs = tmp_path / "runs"
    service = make_service(runs, data)
    store = ResultStore(runs)
    request = {
        "name": "动态权重输入敏感性",
        "weight_mode": "dynamic_weights",
        "data": {"mode": "snapshot", "snapshot_id": snapshot["id"], "codes": CODES},
        "backtest": {"start": SAMPLE_START, "end": SAMPLE_END, "topk": 3, "initial_cash": 100000},
        "rules": {"minimum_common_days": 20},
    }

    with TestClient(make_app(runs, data, service=service), base_url="http://127.0.0.1") as client:

        def execute(key, momentum, fee):
            payload = {
                **request,
                "backtest": {**request["backtest"], "open_cost": fee, "close_cost": fee},
                "factors": [
                    {"name": "momentum", "weight": momentum, "window": 20},
                    {"name": "volatility", "weight": round(1 - momentum, 2), "window": 10},
                ],
            }
            posted = client.post("/api/v1/research/tasks", json=payload, headers={"Idempotency-Key": key})
            assert posted.status_code == 422, posted.text
            task_id = submit_dynamic_weights(service, payload, key)["id"]
            assert (
                client.post("/api/v1/research/tasks", json=payload, headers={"Idempotency-Key": key}).json()["id"]
                == task_id
            )
            assert service.store.claim() == task_id
            task = run_claimed(service, task_id)
            assert task["status"] == "succeeded", task
            assert task["result"]["backtest_reused"] is False
            run_id = task["result"]["backtest_run_id"]
            saved = store.get("backtests", run_id)
            response = client.get(f"/api/v1/backtests/{run_id}")
            assert response.status_code == 200, response.text
            assert response.json()["id"] == saved["summary"]["id"] == run_id
            variants = saved["dynamic_weight_variants"]
            assert set(variants) == {"equal", "static", "dynamic"}
            returned = response.json()["dynamic_weights"]["variants"]
            assert len(returned) == len(variants)
            for variant in returned:
                ledger = variants[variant["key"]]
                equity = [{"date": row["date"], "equity": row["equity"]} for row in ledger["equity"]]
                assert variant["equity"] == equity
                assert variant["metrics"] == ledger["metrics"]
                assert variant["metrics"]["total_return"] == pytest.approx(
                    equity[-1]["equity"] / equity[0]["equity"] - 1
                )

            decisions = saved["dynamic_weight_plan"]["decision_rebalances"]
            for day in (decisions[0], decisions[-1]):
                decision = client.get(f"/api/v1/backtests/{run_id}/weight-decision", params={"date": day})
                assert decision.status_code == 200, decision.text
                body = decision.json()
                scores = [
                    row
                    for row in variants["dynamic"]["signals"]
                    if row["execution_date"] == day and row["composite"] is not None
                ]
                ranked = sorted(scores, key=lambda row: (-row["composite"], row["instrument"]))
                assert body["date"] == day
                assert [(row["instrument"], row["composite"]) for row in body["targets"]] == [
                    (row["instrument"], row["composite"]) for row in ranked[:3]
                ]
                assert body["orders"] == [row for row in variants["dynamic"]["orders"] if row["date"] == day]
            assert (
                client.get(f"/api/v1/backtests/{run_id}/weight-decision", params={"date": "1900-01-01"}).status_code
                == 404
            )
            return saved

        baseline = execute("momentum-heavy", 0.65, 0.001)
        reversed_weights = execute("volatility-heavy", 0.35, 0.001)
        higher_fee = execute("higher-fee", 0.65, 0.012)

    assert len({run["summary"]["id"] for run in (baseline, reversed_weights, higher_fee)}) == 3
    base, changed, dearer = [run["dynamic_weight_variants"] for run in (baseline, reversed_weights, higher_fee)]
    assert base["equal"]["equity"] == changed["equal"]["equity"]
    for variant in ("static", "dynamic"):
        assert base[variant]["signals"] != changed[variant]["signals"]
        assert base[variant]["trades"] != changed[variant]["trades"]
        assert base[variant]["equity"] != changed[variant]["equity"]
    for variant in base:
        assert base[variant]["signals"] == dearer[variant]["signals"]
        assert dearer[variant]["metrics"]["total_cost_amount"] > base[variant]["metrics"]["total_cost_amount"]
        assert dearer[variant]["equity"] != base[variant]["equity"]


def test_ordinary_research_runs_single_bounded_qlib_account(tmp_path):
    data = tmp_path / "data"
    _, snapshot = published_fixed_pool(tmp_path, data)
    runs = tmp_path / "runs"
    service = make_service(runs, data)
    store = ResultStore(runs)
    request = {
        "name": "按周调权、按日交易",
        "data": {"mode": "snapshot", "snapshot_id": snapshot["id"], "codes": CODES},
        "backtest": {
            "start": SAMPLE_START,
            "end": SAMPLE_END,
            "topk": 3,
            "initial_cash": 100000,
            "rebalance_frequency": "daily",
        },
        "factors": [
            {"name": "momentum", "weight": 0.5, "window": 20},
            {"name": "volatility", "weight": 0.5, "window": 10},
        ],
        "evaluation": {"horizons": [1, 5], "groups": 3, "min_cross_section": 8},
    }
    allocation = {
        "frequency": "weekly",
        "rules": {"minimum_common_days": 20, "maximum_change": 0.04},
        "limits": {"momentum": {"minimum": 0.43, "maximum": 0.57}, "volatility": {"minimum": 0.44, "maximum": 0.56}},
    }
    with TestClient(make_app(runs, data, service=service), base_url="http://127.0.0.1") as client:
        options = client.get("/api/v1/research/options").json()
        assert "monthly_weights" not in options and "dynamic_weights" not in options
        assert options["allocation"]["frequency"] == "weekly"

        def execute(key, extra):
            response = client.post(
                "/api/v1/research/tasks", json={**request, **extra}, headers={"Idempotency-Key": key}
            )
            assert response.status_code == 202, response.text
            task_id = response.json()["id"]
            assert service.store.claim() == task_id
            task = run_claimed(service, task_id)
            assert task["status"] == "succeeded", (task.get("error"), task.get("failure"))
            ids = task["result"]
            run_id = ids["backtest_run_id"]
            detail = client.get(f"/api/v1/backtests/{run_id}").json()
            run = store.get("backtests", run_id)
            factors = store.get("factors", ids["factor_run_id"])
            assert run["metadata"]["factor_run_id"] == factors["metadata"]["id"]
            assert ids["evaluation_run_id"] and run["trades"]
            return detail, run, factors

        fixed, base, static = execute("ordinary-fixed-key", {})
        dynamic, actual, factors = execute("ordinary-weekly-key", {"allocation": allocation})
        locked, control, _ = execute(
            "ordinary-locked-key",
            {"allocation": {**allocation, "rules": {**allocation["rules"], "maximum_change": 0.0}}},
        )
        assert all(row["weights"] == {"momentum": 0.5, "volatility": 0.5} for row in locked["allocation"]["periods"])
        assert control["orders"] == base["orders"]
        assert control["trades"] == base["trades"]
        assert control["equity"] == base["equity"]
        assert "allocation" not in fixed
        assert "dynamic_weight_variants" not in actual
        assert fixed["id"] != dynamic["id"] and base["metadata"]["factor_run_id"] != actual["metadata"]["factor_run_id"]
        periods = dynamic["allocation"]["periods"]
        assert len(periods) == 9 and periods[0]["first_execution"] == SAMPLE_START
        assert any(day["weights"]["momentum"] != 0.5 for day in periods)
        for day in periods:
            weights = day["weights"]
            scores = client.get(
                f"/api/v1/factor-runs/{factors['metadata']['id']}/scores", params={"date": day["signal_date"]}
            )
            assert scores.status_code == 200, scores.text
            assert scores.json()["metadata"]["weights"] == weights
            assert sum(weights.values()) == pytest.approx(1)
            assert 0.44 - 1e-10 <= weights["momentum"] <= 0.56 + 1e-10
            assert abs(weights["momentum"] - day["previous_weights"]["momentum"]) <= 0.04 + 1e-10
            rows = [row for row in factors["history"] if row["date"] == day["signal_date"]]
            assert rows
            for row in rows:
                assert row["composite"] == pytest.approx(sum(row["scores"][k] * v for k, v in weights.items()))
        assert actual["trades"] != base["trades"]
        # Fixed runs score the full snapshot. Allocation stops at the specified account end.
        reference = [row for row in static["history"] if row["date"] <= SAMPLE_END]
        assert max(row["date"] for row in factors["history"]) == SAMPLE_END
        assert [(r["date"], r["instrument"], r["scores"]) for r in factors["history"]] == [
            (r["date"], r["instrument"], r["scores"]) for r in reference
        ]


def test_locked_three_factor_composite_preserves_exact_floating_point_ties(tmp_path):
    path, manifest = published_fixed_pool(tmp_path, tmp_path / "data")
    market, _, calendar, _ = load_market(path.parent)
    sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open, "date"])
    factors = FactorConfig(
        (
            FactorSpec("momentum", 0.4, 20),
            FactorSpec("volatility", 0.3, 20),
            FactorSpec("momentum", 0.3, 60, id="momentum_2"),
        )
    )
    market = market.loc[market.date <= SAMPLE_END]
    binding = {"start": SAMPLE_START, "end": SAMPLE_END, "policy": {"rules": {"maximum_change": 0.0}}}
    fixed = market_factors(market, manifest["id"], factors)
    locked = market_factors(
        market, manifest["id"], factors, allocation=SectionAllocation(market, sessions, factors, binding, manifest)
    )
    assert fixed["history"] == locked["history"]
