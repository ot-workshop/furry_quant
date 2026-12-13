"""The normal HTTP endpoints and worker against the migrated formula library."""

from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from test_manual_formula import _publish
from test_postgres_runtime import engine as engine

from finance_quant.api import create_app
from finance_quant.application.task_worker import run_task
from finance_quant.application.tasks import TaskService
from finance_quant.data.managed import atomic_json
from finance_quant.persistence.database import SchemaNotReady, check_schema
from finance_quant.persistence.maintenance import write_gate
from finance_quant.persistence.market import MarketRepository
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.schema import formula_discovery, formula_revision, research_run
from finance_quant.persistence.tasks import PgTaskStore
from finance_quant.storage import ResultStore

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")
URL = "/api/v1/formulas"
ORIGINAL = {"name": "两个交易日复权收益率", "expression": "adjusted_close / lag(adjusted_close, 2) - 1"}


def test_discovery_upgrade_preserves_existing_formula_and_blocks_unmigrated_startup(engine):
    config = Config("alembic.ini")
    command.downgrade(config, "0006_alpha_sessions")
    with pytest.raises(SchemaNotReady, match="0006_alpha_sessions"):
        check_schema(engine)
    with engine.begin() as connection:
        connection.execute(
            formula_revision.insert().values(
                entry_id="entry-existing", revision=1, idempotency_key="first", fingerprint="a" * 64, document="{}"
            )
        )
        before = connection.execute(select(formula_revision)).one()
    command.upgrade(config, "head")
    check_schema(engine)
    with engine.begin() as connection:
        assert connection.execute(select(formula_revision)).one() == before
        assert connection.scalar(select(func.count()).select_from(formula_discovery)) == 0
        connection.execute(
            formula_discovery.insert().values(
                entry_id="entry-existing", revision=1, idempotency_key="second", fingerprint="b" * 64, origin="{}"
            )
        )
        assert connection.execute(select(formula_revision)).one() == before


@pytest.fixture
def formula_sample_id():
    return "formula-sample"


@pytest.fixture
def library(engine, tmp_path, monkeypatch, formula_sample_id):
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    data, runs = tmp_path / "data", tmp_path / "runs"
    batch = data / "research" / "downloads" / "formula"
    leaf, manifest = _publish(batch, formula_sample_id, 10)
    manifest.update(trading_days=10, source="synthetic_formula_fixture", is_synthetic=True)
    atomic_json(leaf / "manifest.json", manifest)
    atomic_json(batch / "manifest.json", manifest)
    tasks = PgTaskStore(runs, engine=engine)
    results = PgResultStore(runs, engine=engine, storage_root=tmp_path)
    service = TaskService(runs, data, task_store=tasks)
    app = create_app(result_store=results, task_service=service)

    def execute(identifier):
        assert tasks.claim() == identifier
        run_task(
            runs,
            data,
            identifier,
            task_store=tasks,
            result_store_factory=lambda dataset: PgResultStore(
                runs, engine=engine, storage_root=tmp_path, dataset_id=dataset
            ),
            market_repository=MarketRepository(engine=engine),
            storage_root=tmp_path,
        )
        current = tasks.get(identifier)
        assert current["status"] == "succeeded", current
        return current["result"]

    return TestClient(app, base_url="http://127.0.0.1"), tasks, results, execute, leaf


def post(client, action, document, label):
    return client.post(f"{URL}{action}", json=document, headers={"Idempotency-Key": f"fixture-{label}"})


def ready(reply, status=200):
    assert reply.status_code == status, reply.text
    return reply.json()


def test_preview_save_edit_queued_pin_remove_and_replay(engine, library):
    client, tasks, results, execute, _ = library
    check = ready(post(client, "/validate", {"expression": ORIGINAL["expression"]}, "validate"))
    invalid = post(client, "/validate", {"expression": "lag(close, -2)"}, "validate-invalid")
    assert invalid.status_code == 422 and "column" in invalid.json()["detail"]
    preview_doc = {"expression": ORIGINAL["expression"], "snapshot_id": "formula-sample"}
    preview = ready(post(client, "/preview", preview_doc, "preview"), 202)
    assert ready(post(client, "/preview", preview_doc, "preview"), 202)["id"] == preview["id"]
    sample = execute(preview["id"])["formula_preview"]
    assert sample["formula_id"] == check["formula_id"] and len(sample["rows"]) == 15
    assert ready(client.get(URL)) == {"items": []}
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(research_run)) == 0

    created = ready(post(client, "", ORIGINAL, "save"), 201)
    assert ready(post(client, "", ORIGINAL, "save"), 201) == created
    assert post(client, "", {**ORIGINAL, "name": "参数变更"}, "save").status_code == 409
    route = "/" + created["id"]
    assert ready(client.get(URL + route))["versions"] == [created]
    run_doc = {
        "revision": 1,
        "snapshot_id": "formula-sample",
        "backtest": {"start": "2025-01-08", "end": "2025-01-14", "topk": 1},
    }
    saved_run = ready(post(client, f"{route}/run", run_doc, "run"), 202)
    new = ready(
        post(client, f"{route}/edit", {**ORIGINAL, "expression": "close / lag(close, 3) - 1", "revision": 1}, "edit")
    )
    assert new["revision"] == 2 and new["formula_id"] != created["formula_id"]
    assert ready(post(client, f"{route}/run", run_doc, "run"), 202)["id"] == saved_run["id"]
    assert post(client, f"{route}/run", run_doc, "stale-run").status_code == 409
    assert post(client, f"{route}/remove", {"revision": 1}, "stale-remove").status_code == 409

    removed = ready(post(client, f"{route}/remove", {"revision": 2}, "remove"))
    assert removed["removed"] and removed["revision"] == 3
    assert ready(post(client, f"{route}/remove", {"revision": 2}, "remove")) == removed
    assert ready(client.get(URL)) == {"items": []}
    assert ready(client.get(URL + route))["versions"] == [removed, new, created]
    assert post(client, f"{route}/run", {**run_doc, "revision": 3}, "removed-run").status_code == 409

    historical = execute(saved_run["id"])
    assert historical["formula_id"] == created["formula_id"]
    original = ready(client.get(f"/api/v1/backtests/{historical['backtest_run_id']}"))
    assert original["formula_source"]["revision"] == 1
    (source,) = ready(client.get(f"/api/v1/backtests/{historical['backtest_run_id']}/research-sources"))["items"]
    assert source["task_id"] == saved_run["id"]
    assert source["request"]["factors"][0]["saved_formula"]["revision"] == 1
    assert source["request"]["backtest"]["start"] == run_doc["backtest"]["start"]
    assert original["formula_source"]["expression"] == ORIGINAL["expression"]
    assert original["provenance"]["frozen_snapshot"]["data_version"] == "formula-sample"
    artifact = results.get("backtests", historical["backtest_run_id"])
    assert artifact["trades"][0]["instrument"] == "SH600000"
    digest = results.digest("backtests", historical["backtest_run_id"])
    replay = ready(post(client, "/replay", {"evaluation_id": historical["evaluation_run_id"]}, "replay"), 202)
    assert execute(replay["id"]) == historical
    rebuilt = ResultStore(results.root / ".replays" / replay["id"]).get("backtests", historical["backtest_run_id"])
    assert rebuilt["trades"] == artifact["trades"]
    assert results.digest("backtests", historical["backtest_run_id"]) == digest
    assert ready(client.get(f"/api/v1/backtests/{historical['backtest_run_id']}")) == original
    assert tasks.list()["total"] == 3


def test_save_deduplicates_across_sources_without_rewriting_history(library):
    client, *_ = library
    for index, expr in enumerate(
        ("42", "close - close", "open / open", "0 * high", "close / (2 - 2)", "rolling_mean(1, 2)")
    ):
        assert post(client, "/validate", {"expression": expr}, f"invalid-{index}").status_code == 422
        assert post(client, "", {"name": "无效", "expression": expr}, f"save-invalid-{index}").status_code == 422
    first = ready(post(client, "", ORIGINAL, "initial"), 201)
    second = {**ORIGINAL, "expression": "(" + ORIGINAL["expression"] + ")", "source": "model"}
    assert ready(post(client, "", second, "rediscovered"), 201) == first
    assert ready(post(client, "", second, "retry-discovery"), 201) == first
    assert post(client, "", ORIGINAL, "rediscovered").status_code == 409
    assert ready(client.get(URL))["items"] == [first]
    route = "/" + first["id"]
    (item,) = ready(client.get(URL + route))["versions"]
    assert [(r["source"], r["expression"]) for r in item["discoveries"]] == [("model", second["expression"])]
    changed = ready(post(client, route + "/edit", {"name": "编辑", "expression": "close/100", "revision": 1}, "edit"))
    assert changed["revision"] == 2 and "discoveries" not in changed
    assert ready(post(client, "", second, "rediscovered"), 201) == first
    assert ready(client.get(URL + route))["versions"] == [changed, item]


def test_concurrent_edits_gate_and_retry(engine, library):
    client, _, _, _, _ = library
    cross_site = client.post(
        URL, json=ORIGINAL, headers={"Origin": "https://elsewhere.invalid", "Idempotency-Key": "fixture-foreign"}
    )
    assert cross_site.status_code == 403
    with write_gate(engine, exclusive=True):
        blocked = post(client, "", ORIGINAL, "blocked")
        assert blocked.status_code == 409 and blocked.json()["code"] == "maintenance"
        assert (
            post(
                client, "/preview", {"expression": "close", "snapshot_id": "formula-sample"}, "blocked-preview"
            ).status_code
            == 409
        )
        assert post(client, "/validate", {"expression": "close"}, "still-validates").status_code == 200
        assert ready(client.get(URL)) == {"items": []}
    created = ready(post(client, "", ORIGINAL, "blocked"), 201)
    route = "/" + created["id"]

    def edit(index):
        body = {"name": f"并发版本 {index}", "expression": f"lag(close, {index})", "revision": 1}
        return index, body, post(client, f"{route}/edit", body, f"concurrent-{index}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(edit, (2, 3)))
    assert sorted(reply.status_code for _, _, reply in attempts) == [200, 409]
    index, body, reply = next(attempt for attempt in attempts if attempt[2].status_code == 200)
    assert ready(post(client, f"{route}/edit", body, f"concurrent-{index}")) == reply.json()
    assert post(client, f"{route}/remove", {"revision": 1}, "concurrent-stale").status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        edit_again = pool.submit(post, client, f"{route}/edit", {**ORIGINAL, "revision": 2}, "same-revision-edit")
        remove_now = pool.submit(post, client, f"{route}/remove", {"revision": 2}, "same-revision-remove")
        assert sorted((edit_again.result().status_code, remove_now.result().status_code)) == [200, 409]
    history = ready(client.get(URL + route))["versions"]
    assert [entry["revision"] for entry in history] == [3, 2, 1]
    assert history[1] == reply.json() and history[2] == created
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(formula_revision)) == 3


def test_read_only_connection_preserves_library(engine, library):
    client, tasks, results, _, leaf = library
    created = ready(post(client, "", ORIGINAL, "existing"), 201)
    with engine.connect() as connection:
        schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    read_only = create_engine(
        engine.url, connect_args={"options": f"-c search_path={schema} -c default_transaction_read_only=on"}
    )
    try:
        service = TaskService(tasks.root, leaf.parents[4], task_store=PgTaskStore(tasks.root, engine=read_only))
        read_client = TestClient(
            create_app(task_service=service, result_store=results, database_probe=lambda: check_schema(read_only)),
            base_url="http://127.0.0.1",
        )
        assert ready(read_client.get("/api/v1/health"))["read_only"] is True
        assert ready(read_client.get(URL)) == {"items": [created]}
        assert ready(read_client.get(f"{URL}/{created['id']}"))["versions"] == [created]
        assert post(read_client, "", {"name": "只读请求", "expression": "close"}, "readonly").status_code == 403
        assert post(read_client, f"/{created['id']}/remove", {"revision": 1}, "readonly-delete").status_code == 403
        assert ready(read_client.get(URL)) == {"items": [created]}
    finally:
        read_only.dispose()


def test_structured_binary64_literals_survive_queue_artifacts_and_replay(library):
    client, _, results, execute, _ = library
    # Preserve extreme finite and signed-zero literals in a signal that can rank stocks.
    expression = ["add", ["div", ["field", "close"], ["div", ["number", 1e308], ["number", 1e308]]], ["number", -0.0]]
    saved = ready(post(client, "", {"name": "结构化表达式", "expression": expression}, "structured"), 201)
    route = "/" + saved["id"]
    original = ready(client.get(URL + route))["versions"][0]["formula_version"]["expression"]
    assert original == expression and math.copysign(1, original[2][1]) == -1
    run_doc = {
        "revision": 1,
        "snapshot_id": "formula-sample",
        "backtest": {"start": "2025-01-08", "end": "2025-01-14", "topk": 1},
    }
    task = ready(post(client, f"{route}/run", run_doc, "structured-run"), 202)
    result = execute(task["id"])
    assert result["formula_id"] == saved["formula_id"]
    provenance = results.get("evaluations", result["evaluation_run_id"])["metadata"]["provenance"]
    record = provenance["manual_formula_replay"]["config"]["factors"][0]["formula_version"]
    assert type(record["expression"][1][2][1][1]) is float and record["expression"][1][2][1][1] == 1e308
    assert math.copysign(1, record["expression"][2][1]) == -1
    replay = ready(post(client, "/replay", {"evaluation_id": result["evaluation_run_id"]}, "structured-replay"), 202)
    assert execute(replay["id"]) == result
