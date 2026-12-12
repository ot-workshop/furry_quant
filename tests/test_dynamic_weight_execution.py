"""Exercise actual Qlib trades and published results when inputs change."""

import json

import pytest
from fastapi.testclient import TestClient

from finance_quant.application.monthly_weights_sample import CODES, SAMPLE_END, SAMPLE_START, SNAPSHOT_LEAF
from finance_quant.storage import ResultStore
from support.fakes import make_app, make_service, run_claimed
from support.monthly_weights_fixture import create_fixture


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
            assert posted.status_code == 202, posted.text
            task_id = posted.json()["id"]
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
