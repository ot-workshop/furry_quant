"""Exercise actual Qlib trades and published results when inputs change."""

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from finance_quant.data.market import load_market
from finance_quant.research.allocation import SectionAllocation
from finance_quant.research.market_factors import market_factors
from finance_quant.research.registry import FactorConfig, FactorSpec
from finance_quant.storage import ResultStore
from support.fakes import make_app, make_service, run_claimed
from support.monthly_weights_fixture import CODES, SAMPLE_END, SAMPLE_START, published_fixed_pool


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
