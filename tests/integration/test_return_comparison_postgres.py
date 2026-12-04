"""Isolated PostgreSQL queue, frozen inputs and paired comparison artifacts."""

import json
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_postgres_runtime import engine as engine
from test_return_comparison import setup_comparison

from finance_quant.api import create_app
from finance_quant.application import warehouse_comparison_limits as limits
from finance_quant.application.task_worker import run_task
from finance_quant.application.tasks import TaskService
from finance_quant.checksums import sha256_bytes
from finance_quant.persistence.market import MarketRepository
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.schema import dataset, research_run
from finance_quant.persistence.tasks import PgTaskStore

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL only")


@pytest.mark.parametrize("mode", ["snapshot", "index_warehouse", "market_warehouse", "market_projection"])
def test_paired_comparison_keeps_datasets_and_old_results_immutable(engine, tmp_path, workspace, monkeypatch, mode):
    pool_mode = "market_warehouse" if mode == "market_projection" else mode
    data, runs, document = setup_comparison(tmp_path, workspace, pool_mode, monkeypatch)
    if mode == "market_projection":
        manifest_path = next(data.glob("shared-market/versions/*/market-view/manifest.json"))
        original = json.loads(manifest_path.read_bytes())
        original["is_synthetic"] = True
        manifest_path.write_text(json.dumps(original), encoding="utf-8")
        document["data"]["warehouse_id"] = "market-" + sha256_bytes(manifest_path.read_bytes())[:20]
        codes = sorted(original["assets"])
        document["data"]["codes"] = codes[:-1]
        # A full-warehouse probe or freeze would touch this missing unselected leaf.
        (manifest_path.parent / original["assets"][codes[-1]]["file"]).unlink()
    queue = PgTaskStore(runs, engine=engine)
    service = TaskService(runs, data, task_store=queue)
    store = PgResultStore(runs, engine=engine, storage_root=tmp_path)
    client = TestClient(create_app(result_store=store, task_service=service), base_url="http://127.0.0.1")
    first = None
    for attempt in range(2):
        response = client.post(
            "/api/v1/research/experiments",
            json=document,
            headers={"Idempotency-Key": f"pg-return-comparison-{attempt}"},
        )
        assert response.status_code == 202, response.text
        identifier = response.json()["id"]
        assert queue.claim() == identifier
        run_task(
            runs,
            data,
            identifier,
            task_store=queue,
            result_store_factory=lambda dataset_id: PgResultStore(
                runs, engine=engine, storage_root=tmp_path, dataset_id=dataset_id
            ),
            market_repository=MarketRepository(engine),
            storage_root=tmp_path,
        )
        task = queue.get(identifier)
        assert task["status"] == "succeeded", task
        saved = client.get("/api/v1/experiments/" + task["result"]["experiment_run_id"]).json()
        assert saved["metadata"]["dataset_id"] == task["result"]["dataset_id"]
        assert saved["selection"] is None and len(saved["rows"]) == 4
        if mode == "market_projection":
            assert saved["metadata"]["source_label"] == "合成行情"
            assert saved["metadata"]["is_synthetic"] is True
            assert saved["metadata"]["data_version"] == document["data"]["warehouse_id"]
            assert saved["metadata"]["provenance"]["frozen_dataset_id"] == task["result"]["dataset_id"]
            with engine.connect() as connection:
                pinned = (
                    connection.execute(select(dataset).where(dataset.c.id == task["result"]["dataset_id"]))
                    .mappings()
                    .one()
                )
            assert pinned["manifest"]["codes"] == document["data"]["codes"]
            assert pinned["manifest"]["kind"] == "historical_market_projection"
            assert queue.get(identifier, private=True)["execution"]["frozen_dataset_id"] == pinned["id"]
        for row in saved["rows"]:
            for category, key in (
                ("factors", "factor_run_id"),
                ("backtests", "backtest_run_id"),
                ("evaluations", "evaluation_run_id"),
            ):
                artifact = store.get(category, row[key], hydrate=False)
                assert artifact["metadata"]["dataset_id"] == saved["metadata"]["dataset_id"]
                if mode == "market_projection":
                    assert artifact["metadata"]["provenance"]["frozen_dataset_id"] == task["result"]["dataset_id"]
                    assert artifact["metadata"]["source_label"] == "合成行情"
                    assert artifact["metadata"]["is_synthetic"] is True
                    if category == "factors":
                        assert artifact["metadata"]["name"].startswith("合成行情：")
        report = client.get(f"/api/v1/experiments/{saved['metadata']['id']}/report")
        assert report.status_code == 200 and "共同样本" in report.text
        if mode == "market_projection":
            assert "行情来源：合成行情" in report.text
            assert client.get(f"/api/v1/experiments/{saved['metadata']['id']}/download").json() == saved
        if first is None:
            first = saved
        else:
            assert task["result"]["reused"] and saved == first
    if mode in {"market_warehouse", "market_projection"}:
        run_id = saved["metadata"]["id"]
        report_file = store.path("experiments", run_id).with_name("report.md")
        original_report = report_file.read_bytes()
        run_digest = store.digest("experiments", run_id)
        old_metadata = {
            key: value for key, value in saved["metadata"].items() if key not in {"source_label", "dataset_id"}
        }
        old_metadata.update(source="official_tushare_market_warehouse", is_synthetic=False)
        # Reproduce the provenance fields that earlier warehouse runs stored.
        with engine.begin() as connection:
            connection.execute(research_run.update().where(research_run.c.id == run_id).values(metadata=old_metadata))
        expected = "合成行情" if mode == "market_projection" else "来源未标注"
        for suffix in ("", "/download"):
            current = client.get(f"/api/v1/experiments/{run_id}{suffix}").json()
            assert current["metadata"]["source_label"] == expected
            assert current["metadata"]["is_synthetic"] is (mode == "market_projection")
            assert current["rows"] == saved["rows"]
        assert f"行情来源：{expected}" in client.get(f"/api/v1/experiments/{run_id}/report").text
        assert store.get("experiments", run_id)["metadata"]["source"] == old_metadata["source"]
        assert store.digest("experiments", run_id) == run_digest
        assert report_file.read_bytes() == original_report
        factor_id = saved["rows"][0]["factor_run_id"]
        factor = store.get("factors", factor_id, hydrate=False)["metadata"]
        factor.pop("source_label")
        factor.pop("dataset_id")
        legacy_name = "真实行情：动量、波动率"
        factor.update(name=legacy_name, source="official_tushare_market_warehouse", is_synthetic=False)
        with engine.begin() as connection:
            connection.execute(research_run.update().where(research_run.c.id == factor_id).values(metadata=factor))
        listing = client.get("/api/v1/factor-runs").json()
        score = client.get(f"/api/v1/factor-runs/{factor_id}/scores").json()
        for metadata in (next(item for item in listing["items"] if item["id"] == factor_id), score["metadata"]):
            assert metadata["name"] == expected + "：动量、波动率"
            assert metadata["source_label"] == expected
        assert store.get("factors", factor_id, hydrate=False)["metadata"]["name"] == legacy_name
    if mode == "market_warehouse":
        monkeypatch.setattr(limits, "MAX_STOCKS", 1)
        replay = client.post(
            "/api/v1/research/experiments", json=document, headers={"Idempotency-Key": "pg-return-comparison-1"}
        )
        assert replay.status_code == 202 and replay.json()["id"] == identifier
        assert client.get(f"/api/v1/research/tasks/{identifier}").json() == task
        assert client.get(f"/api/v1/experiments/{saved['metadata']['id']}").json()["rows"] == saved["rows"]


def test_warehouse_budget_failure_preserves_postgres_inventory_and_queue_row(engine, tmp_path, workspace, monkeypatch):
    data, runs, document = setup_comparison(tmp_path, workspace, "market_warehouse", monkeypatch)
    queue = PgTaskStore(runs, engine=engine)
    service = TaskService(runs, data, task_store=queue)
    store = PgResultStore(runs, engine=engine, storage_root=tmp_path)
    client = TestClient(create_app(result_store=store, task_service=service), base_url="http://127.0.0.1")
    key = {"Idempotency-Key": "pg-warehouse-budget"}
    worker_lock = (runs / "tasks" / "execution.lock").relative_to(tmp_path)

    def inventory():
        with engine.connect() as connection:
            counts = [connection.scalar(select(func.count()).select_from(table)) for table in (dataset, research_run)]
        # UnixFileLock keeps this coordination file after release.
        files = {path.relative_to(tmp_path) for path in tmp_path.rglob("*") if path.is_file()}
        return counts, files - {worker_lock}

    response = client.post("/api/v1/research/experiments", json=document, headers=key)
    assert response.status_code == 202, response.text
    identifier = response.json()["id"]
    pending = queue.get(identifier, private=True)["execution"]
    before = inventory()
    monkeypatch.setattr(limits, "MAX_STOCKS", 5)
    assert queue.claim() == identifier
    run_task(
        runs,
        data,
        identifier,
        task_store=queue,
        result_store_factory=lambda dataset_id: PgResultStore(
            runs, engine=engine, storage_root=tmp_path, dataset_id=dataset_id
        ),
        market_repository=MarketRepository(engine),
        storage_root=tmp_path,
    )
    task = queue.get(identifier)
    assert task["status"] == "failed" and task["result"] is None
    assert task["error_details"]["stage"] == "prepare" and "展开后的股票数" in task["error"]
    assert queue.get(identifier, private=True)["execution"] == pending
    assert inventory() == before
    assert client.post("/api/v1/research/experiments", json=document, headers=key).json()["id"] == identifier
    changed = {**document, "name": "修改请求"}
    assert client.post("/api/v1/research/experiments", json=changed, headers=key).status_code == 409
    assert queue.list()["total"] == 1
