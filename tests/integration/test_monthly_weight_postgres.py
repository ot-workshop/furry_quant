"""Exercise the registered monthly-weight sample through HTTP, PostgreSQL and Qlib."""

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_postgres_runtime import engine as engine

from finance_quant.api import create_app
from finance_quant.application.monthly_weight_tasks import submit_monthly_weights
from finance_quant.application.monthly_weights_sample import EVIDENCE_FILE, SAMPLE_ID, install_sample, sample_option
from finance_quant.application.task_worker import run_task
from finance_quant.application.tasks import TaskService
from finance_quant.checksums import canonical_json_sha256
from finance_quant.persistence.market import MarketRepository
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.schema import dataset, research_run
from finance_quant.persistence.tasks import PgTaskStore

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL only")
URL = "/api/v1/research/tasks"
REQUEST = {"weight_mode": "monthly", "sample_id": SAMPLE_ID}


def _research(engine, tmp_path):
    data, runs = tmp_path / "data", tmp_path / "runs"
    queue = PgTaskStore(runs, engine=engine)

    def store(dataset_id=None):
        return PgResultStore(runs, engine=engine, storage_root=tmp_path, dataset_id=dataset_id)

    service = TaskService(runs, data, task_store=queue)
    client = TestClient(
        create_app(task_service=service, result_store=store()),
        base_url="http://127.0.0.1",
    )

    def execute(identifier):
        assert queue.claim() == identifier
        run_task(
            runs,
            data,
            identifier,
            task_store=queue,
            result_store_factory=store,
            market_repository=MarketRepository(engine),
            storage_root=tmp_path,
        )
        return queue.get(identifier)

    return client, data, execute, service


@pytest.fixture
def legacy_research(engine, tmp_path):
    return _research(engine, tmp_path)


@pytest.fixture
def research(engine, tmp_path):
    return _research(engine, tmp_path)[:3]


@pytest.mark.parametrize("scenario", ("baseline", "fallback"))
def test_sample_publishes_one_continuous_monthly_account(legacy_research, scenario):
    client, data, execute, service = legacy_research
    install_sample(data, scenario=scenario)
    option = sample_option(data)["sample"]
    assert option["id"] == SAMPLE_ID and option["trading_days"] == 39 and option["stock_count"] == 12
    headers = {"Idempotency-Key": "monthly-integration-key"}
    submitted = client.post(URL, json=REQUEST, headers=headers)
    assert submitted.status_code == 422, submitted.text
    assert "monthly_weights" not in client.get("/api/v1/research/options").json()
    identifier = submit_monthly_weights(service, REQUEST, headers["Idempotency-Key"])["id"]
    terminal = execute(identifier)
    assert terminal["status"] == "succeeded", terminal
    result = terminal["result"]
    assert not result["backtest_reused"]
    url = "/api/v1/backtests/" + result["backtest_run_id"]
    detail = client.get(url)
    assert detail.status_code == 200, detail.text
    monthly = detail.json()["monthly_weights"]
    assert detail.json()["dataset_id"] == result["dataset_id"]
    assert monthly["plan_id"] == result["monthly_plan_id"]
    assert [item["first_execution"] for item in monthly["months"]] == ["2025-02-05", "2025-03-03"]
    download = client.get(url + "/download")
    assert download.status_code == 200, download.text
    document = download.json()
    assert len(document["equity"]) == 40 and len(document["monthly_weight_signals"]) == 467
    assert document["monthly_weight_plan"]["evidence"]["sha256"] == monthly["availability_sha256"]
    assert document["monthly_weight_plan"]["signal_sha256"]["dynamic"] == monthly["signal_sha256"]
    assert canonical_json_sha256(document["monthly_weight_signals"]) == monthly["signal_sha256"]
    assert "monthly-weights-" + canonical_json_sha256(document["monthly_weight_plan"]) == monthly["plan_id"]
    first, second = document["monthly_weight_accounts"]
    assert first["closing_account_yuan"] == second["opening_account_yuan"]
    assert first["closing_cash_yuan"] == second["opening_cash_yuan"]
    assert first["closing_positions"] == second["opening_positions"]
    if scenario == "baseline":
        assert [item["weights"]["momentum"] for item in monthly["months"]] == pytest.approx([0.6477999612327972, 0.7])
        assert [item["valid_signal_days"] for item in monthly["months"]] == [123, 106]
        assert len(document["trades"]) == 48
        assert sum(item["cost_yuan"] for item in monthly["months"]) == pytest.approx(1188.6718015155793)
    else:
        assert all(item["weights"]["momentum"] == 4 / 7 for item in monthly["months"])
        assert all(item["fallback_reason"] == "insufficient_common_days" for item in monthly["months"])
        assert document["monthly_weight_plan"]["signal_sha256"]["static"] == monthly["signal_sha256"]
    assert client.post(URL, json=REQUEST, headers=headers).json()["id"] == identifier
    replay = client.post(URL, json=REQUEST, headers={"Idempotency-Key": "monthly-integration-new"})
    assert replay.status_code == 422
    second_task = execute(submit_monthly_weights(service, REQUEST, "monthly-integration-new")["id"])
    assert second_task["result"] == {**result, "backtest_reused": True}


def test_missing_or_changed_sample_cannot_publish(engine, legacy_research):
    client, data, execute, service = legacy_research
    headers = {"Idempotency-Key": "monthly-bad-fixture"}
    unavailable = sample_option(data)
    assert unavailable["sample"] is None and "时点证据" in unavailable["reason"]
    assert client.post(URL, json=REQUEST, headers=headers).status_code == 422
    sample = install_sample(data)
    changed = client.post(URL, json={**REQUEST, "backtest": {"start": "2025-02-07"}}, headers=headers)
    assert changed.status_code == 422
    submission = client.post(URL, json=REQUEST, headers=headers)
    assert submission.status_code == 422
    identifier = submit_monthly_weights(service, REQUEST, headers["Idempotency-Key"])["id"]
    (sample / "data" / EVIDENCE_FILE).unlink()
    assert sample_option(data)["sample"] is None
    assert client.post(URL, json=REQUEST, headers=headers).json()["id"] == identifier
    failed = execute(identifier)
    assert failed["status"] == "failed" and failed["result"] is None
    assert "时点证据" in failed["error"]
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(dataset)) == 0
        assert connection.scalar(select(func.count()).select_from(research_run)) == 0
