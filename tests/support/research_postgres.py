"""Isolated task submission fixtures for native research and training tests."""

import pytest
from fastapi.testclient import TestClient

from finance_quant.api import create_app
from finance_quant.application.task_worker import run_task
from finance_quant.application.tasks import TaskService
from finance_quant.persistence.market import MarketRepository
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.tasks import PgTaskStore


@pytest.fixture
def research(engine, tmp_path):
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

    return client, data, execute
