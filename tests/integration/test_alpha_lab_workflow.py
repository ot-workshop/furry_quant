"""Exercise the actual AlphaLab HTTP, PostgreSQL, CPU sampler and Qlib path."""

import os
import shutil

import pytest
from test_monthly_weight_postgres import research as research
from test_postgres_runtime import engine as engine

from finance_quant.alpha_lab.artifacts import folder, read
from finance_quant.application.monthly_weights_sample import SAMPLE_END, SAMPLE_START, SNAPSHOT_LEAF
from finance_quant.checksums import file_sha256
from support.monthly_weights_fixture import create_fixture

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL only")
LAB = "/api/v1/alpha-lab"


def test_train_freeze_validate_and_run_a_portfolio_on_the_same_model(tmp_path, research):
    client, data, execute = research
    sample, _ = create_fixture(tmp_path / "sample")
    shutil.copytree(sample / SNAPSHOT_LEAF, data / SNAPSHOT_LEAF)
    snapshot = read(data / SNAPSHOT_LEAF / "manifest.json")
    plan = {
        "data": {"snapshot_id": snapshot["id"], "fields": ["close", "open"]},
        "periods": {
            "train": ["2024-09-03", "2024-11-22"],
            "validation": ["2024-11-26", "2025-01-27"],
            "holdout": [SAMPLE_START, SAMPLE_END],
        },
        "training": {
            "device": "cpu",
            "batch_size": 8,
            "microbatch": 4,
            "updates": 1,
            "max_tokens": 4,
            "episode_sessions": 20,
        },
        "seeds": ["rolling_mean(close, 5) + 1", "close / lag(close, 3) - 1"],
        "selection": {"picks": {"sharpe": 2}},
        "backtest": {"topk": 3, "open_cost": 0.002},
    }

    def submit(path, document, key):
        response = client.post(LAB + path, json=document, headers={"Idempotency-Key": key})
        assert response.status_code == 202, response.text
        return response.json()["id"]

    task = submit("/train", plan, "reuse-train")
    assert submit("/train", plan, "reuse-train") == task
    terminal = execute(task)
    assert terminal["status"] == "succeeded", terminal
    assert terminal["result"]["alpha_lab_model"] == task
    model = client.get(f"{LAB}/models/{task}").json()
    assert model["plan"]["periods"] == plan["periods"]
    assert model["plan"]["data"]["codes"] == sorted(snapshot["codes"])
    assert model["runtime"]["updates"] == 1 and model["runtime"]["device"] == "cpu"
    root = folder(tmp_path / "runs", task)
    assert model["checkpoint_sha256"] == file_sha256(root / "checkpoint.pt")
    (batch,) = client.get(f"{LAB}/models/{task}/progress").json()["batches"]
    assert batch["gradient_device"] == "cpu" and batch["lord_steps"] == 1
    assert batch["context_gradient"] > 0
    assert model["candidate_count"] > len(plan["seeds"])
    picks = read(root / "selection-freeze.json")["selection"]["picks"]
    ids = [pick["formula_id"] for pick in picks]
    assert len(set(ids)) == 2 and ids == model["selected_ids"]
    assert set(model["validation_runs"]) == set(ids) and not model["validation_failures"]
    rows = client.get(f"{LAB}/models/{task}/candidates?selected=true").json()["items"]
    assert [row["formula_id"] for row in rows] == ids

    def account(run_id):
        response = client.get(f"/api/v1/backtests/{run_id}")
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["id"] == run_id and report["engine"] == "qlib"
        assert report["data_version"] == snapshot["id"]
        return report

    for row in rows:
        formula = row["formula_id"]
        report = account(model["validation_runs"][formula])
        assert report["formula_source"] == {
            "kind": "candidate_validation",
            "model_id": task,
            "task_id": task,
            "formula_id": formula,
        }
        assert [report["start_date"], report["end_date"]] == plan["periods"]["validation"]
        assert report["metrics"]["total_return"] == pytest.approx(row["validation_net"])
        assert report["metrics"]["avg_turnover"] == pytest.approx(row["turnover"])

    portfolio = submit(
        "/portfolios",
        {
            "model_id": task,
            "candidate_ids": ids,
            "dates": plan["periods"]["holdout"],
            "backtest": plan["backtest"],
            "variants": ["fixed"],
        },
        "reuse-portfolio",
    )
    completed = execute(portfolio)
    assert completed["status"] == "succeeded", completed
    result = client.get(f"{LAB}/portfolios/{portfolio}").json()
    assert (result["model_id"], result["candidate_ids"], result["dates"]) == (task, ids, plan["periods"]["holdout"])
    fixed = result["accounts"]["fixed"]
    assert fixed["trade_count"] > 0 and fixed["run_id"] not in model["validation_runs"].values()
    assert account(fixed["run_id"])["metrics"]["total_return"] == pytest.approx(fixed["equity"][-1]["equity"] - 1)
