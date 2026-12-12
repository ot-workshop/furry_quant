"""Run AlphaGPT on the ordinary fixed-pool market contract through the real worker."""

import json
import os

import pytest
from test_monthly_weight_postgres import research as research
from test_postgres_runtime import engine as engine

from finance_quant.persistence.tasks import PgTaskStore
from support.monthly_weights_fixture import published_fixed_pool

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL only")


def test_alpha_uses_the_same_published_fixed_pool_as_new_research(tmp_path, research, monkeypatch):
    client, data, execute = research
    manifest_path, manifest = published_fixed_pool(tmp_path, data)
    original = manifest_path.read_bytes()

    normal = client.get("/api/v1/research/options").json()["snapshots"]
    [snapshot] = client.get("/api/v1/formulas/alpha-search/options").json()["snapshots"]
    assert snapshot["id"] == normal[0]["id"] == "a-share-history"
    assert snapshot["is_synthetic"] is False
    assert snapshot["source"] == manifest["source"]
    assert "官方共享行情" in snapshot["label"]
    assert snapshot["end"] == normal[0]["end"]

    url = "/api/v1/formulas/alpha-search"
    request = {
        "mode": "template",
        "snapshot_id": snapshot["id"],
        "codes": snapshot["codes"][:-1],
        "fields": ["close", "adjusted_close"],
        "seeds": ["adjusted_close / lag(adjusted_close, 20) - 1"],
        "folds": snapshot["defaults"],
        "horizon_ids": ["d1"],
        "candidate_count": 6,
        "fold_seconds": 30,
        "total_seconds": 60,
    }
    invalid_folds = [{**request["folds"][0], "train": ["2020-01-02", "2020-01-03"]}, request["folds"][1]]
    response = client.post(url, json={**request, "folds": invalid_folds}, headers={"Idempotency-Key": "outside-alpha"})
    assert response.status_code == 422
    assert "覆盖范围" in response.json()["detail"]
    assert not (data / "research" / "subsets").exists()
    admitted = client.post(url, json=request, headers={"Idempotency-Key": "historical-alpha"})
    assert admitted.status_code == 202, admitted.text
    task_id = admitted.json()["id"]
    task_url = f"{url}/{task_id}"
    bound = client.get(task_url).json()["bindings"]
    assert bound["certification"] == "unverified"
    subset_id = bound["snapshot"]["data_version"]
    assert subset_id.startswith("subset-")
    projected = data / bound["snapshot"]["snapshot_dir"]
    subset = json.loads((projected / "manifest.json").read_bytes())
    assert subset["projection"]["parent_data_version"] == snapshot["id"]
    assert subset["codes"] == request["codes"]
    assert subset["validation_counts"] == {
        "single_source_passed": len(subset["codes"]),
        "dual_source_verified": 0,
        "secondary_fallback_passed": 0,
    }

    stages = []
    stage_task = PgTaskStore.stage

    def track_stage(store, identifier, stage, message, completed):
        if identifier == task_id:
            stages.append((stage, message, completed))
        return stage_task(store, identifier, stage, message, completed)

    monkeypatch.setattr(PgTaskStore, "stage", track_stage)
    terminal = execute(task_id)
    assert terminal["status"] == "succeeded", terminal
    search = client.get(task_url).json()["result"]
    assert search == terminal["result"]["alpha_search"]
    assert search["plan"]["certification"] == "unverified"
    listing = client.get(url, params={"status": "succeeded", "limit": 1}).json()
    assert listing["total"] == 1
    [job] = listing["items"]
    assert job["id"] == task_id
    assert job["certification"] == "unverified"
    assert job["stock_count"] == len(request["codes"])
    assert job["horizon_ids"] == request["horizon_ids"]
    assert job["fold_count"] == len(request["folds"])
    assert job["backtested_folds"] == sum(bool(row.get("holdout")) for row in search["horizons"][0]["folds"])
    assert "horizons" not in job
    assert client.get(url, params={"status": "running"}).json() == {"items": [], "total": 0}
    assert client.get(url, params={"offset": 1}).json() == {"items": [], "total": 1}
    assert [count for _, _, count in stages] == sorted(count for _, _, count in stages)
    assert any(stage == "factors" and message.startswith("搜索 d1 第") for stage, message, _ in stages)
    assert any(stage == "backtest" and message.startswith("留出回测 d1 第") for stage, message, _ in stages)
    assert stages[-1][:2] == ("evaluation", "汇总跨周期对照")

    folds = search["horizons"][0]["folds"]
    holdouts = [fold["holdout"] for fold in folds if fold["status"] == "completed"]
    assert holdouts, [(fold["status"], fold.get("reason"), fold.get("message")) for fold in folds]
    for holdout in holdouts:
        endpoint = f"/api/v1/backtests/{holdout['backtest_id']}"
        detail = client.get(endpoint)
        assert detail.status_code == 200, detail.text
        result = detail.json()
        assert result["engine"] == "qlib"
        assert result["is_synthetic"] is False
        assert result["id"] == holdout["backtest_id"]
        assert result["source"] == manifest["source"]
        assert result["data_version"] == subset_id
        assert result["metrics"] == holdout["metrics"]
        assert client.get(f"{endpoint}/equity").json()["items"]
        evaluation = client.get(f"/api/v1/evaluations/{holdout['evaluation_id']}").json()
        assert evaluation["metadata"]["point_in_time_certified"] is False
        assert evaluation["metadata"]["evidence"]["certification"] == "unverified"
        accepted = [row for row in evaluation["rows"] if row["exclusion"] is None]
        assert accepted
        assert all(row["label_available_at"][11:] == "18:00:00+08:00" for row in accepted)

    assert manifest_path.read_bytes() == original
