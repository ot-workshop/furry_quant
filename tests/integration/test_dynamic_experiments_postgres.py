"""Migrated, isolated PostgreSQL queue/results for all dynamic split pool kinds."""

import json
import os

import pytest
from fastapi.testclient import TestClient
from test_dynamic_experiments import pool
from test_postgres_runtime import engine as engine

from finance_quant.api import create_app
from finance_quant.application.task_worker import run_task
from finance_quant.application.tasks import TaskService
from finance_quant.persistence.market import MarketRepository
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.tasks import PgTaskStore

pytestmark = pytest.mark.skipif(
    os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="requires isolated PostgreSQL"
)


@pytest.mark.parametrize("mode", ["index_warehouse", "market_warehouse"])
def test_dynamic_split_queue_frozen_dataset_and_readonly_analysis(engine, tmp_path, mode):
    data, root, request = pool(tmp_path, mode, 5)
    runs = tmp_path / "runs"
    repository = MarketRepository(engine)
    queue = PgTaskStore(runs, engine=engine)
    service = TaskService(runs, data, task_store=queue)
    store = PgResultStore(runs, engine=engine, storage_root=tmp_path)
    client = TestClient(create_app(result_store=store, task_service=service), base_url="http://127.0.0.1")
    source = (root / "manifest.json").read_bytes()

    def submit(key):
        response = client.post("/api/v1/research/experiments", json=request, headers={"Idempotency-Key": key})
        assert response.status_code == 202, response.text
        return response.json()["id"]

    def execute(identifier):
        assert queue.claim() == identifier
        run_task(
            runs,
            data,
            identifier,
            task_store=queue,
            result_store_factory=lambda dataset_id: PgResultStore(
                runs, engine=engine, storage_root=tmp_path, dataset_id=dataset_id
            ),
            market_repository=repository,
            storage_root=tmp_path,
        )
        return queue.get(identifier)

    identifier = submit("pg-dynamic-split-flow")
    finished = execute(identifier)
    assert finished["status"] == "succeeded", finished
    dataset_id = finished["result"]["dataset_id"]
    frozen = tmp_path / "datasets" / dataset_id
    assert (frozen / "manifest.json").read_bytes() == source == (root / "manifest.json").read_bytes()
    result = client.get("/api/v1/experiments/" + finished["result"]["experiment_run_id"]).json()
    assert len(result["rows"]) == 5
    assert result["metadata"]["dataset_id"] == dataset_id
    for row in result["rows"]:
        for category, field in (
            ("factors", "factor_run_id"),
            ("backtests", "backtest_run_id"),
            ("evaluations", "evaluation_run_id"),
        ):
            saved = store.get(category, row[field], hydrate=False)
            assert saved["metadata"]["dataset_id"] == dataset_id
        before = store.digest("evaluations", row["evaluation_run_id"])
        response = client.get(
            "/api/v1/evaluations/" + row["evaluation_run_id"] + "/analysis",
            params={"horizon": 1, "window": 3, "min_periods": 2},
        )
        assert response.status_code == 200, response.text
        assert response.json()["series"]
        assert store.digest("evaluations", row["evaluation_run_id"]) == before
    run_id = finished["result"]["experiment_run_id"]
    report_path = store.path("experiments", run_id).with_name("report.md")
    report = report_path.read_bytes()
    original_digest = store.digest("experiments", run_id)
    report_url = f"/api/v1/experiments/{run_id}/report"
    response = client.get(report_url)
    assert response.status_code == 200
    assert response.content == report.replace(b"\r\n", b"\n")
    assert submit("pg-dynamic-split-flow") == identifier
    replay_id = submit("pg-dynamic-split-replay")
    assert replay_id != identifier
    replay = execute(replay_id)
    assert replay["status"] == "succeeded", replay
    assert replay["result"] == {**finished["result"], "reused": True}
    assert client.get(report_url).content == response.content
    assert report_path.read_bytes() == report
    assert store.digest("experiments", run_id) == original_digest
    other_id = "split-other-result"
    other = {**result, "metadata": {**result["metadata"], "id": other_id, "name": "Other comparison"}}
    store.publish("experiments", other_id, other)
    plan_path = report_path.with_name("plan.json")
    frozen = json.loads(plan_path.read_text(encoding="utf-8"))
    frozen["shared_parameters"]["backtest"]["topk"] += 1
    plan_path.write_text(json.dumps(frozen, ensure_ascii=False), encoding="utf-8")

    catalogue = client.get("/api/v1/experiments")
    assert catalogue.status_code == 200
    assert {item["id"] for item in catalogue.json()["items"]} == {run_id, other_id}
    for suffix in ("", "/download"):
        public = client.get(f"/api/v1/experiments/{run_id}{suffix}")
        assert public.status_code == 200
        assert public.json() == result
    public_report = client.get(report_url)
    assert public_report.status_code == 200
    assert public_report.headers["content-type"].startswith("text/markdown")
    assert run_id in public_report.text

    rejected = execute(submit("pg-dynamic-split-plan-conflict"))
    assert rejected["status"] == "failed" and rejected["result"] is None
    assert "封存计划与已存结果不一致" in rejected["error"]
    assert report_path.read_bytes() == report
    assert store.digest("experiments", run_id) == original_digest
