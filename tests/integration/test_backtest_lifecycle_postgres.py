"""Recoverable visibility, reference races and historical snapshots against real PostgreSQL."""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from test_backtest_comparisons import backtest
from test_backup_updates import configure
from test_postgres_runtime import engine as engine

from finance_quant import backup
from finance_quant.api import create_app
from finance_quant.application import task_worker
from finance_quant.application.tasks import TaskService
from finance_quant.checksums import file_sha256
from finance_quant.persistence.backtest_lifecycle import change_lifecycle
from finance_quant.persistence.database import check_schema
from finance_quant.persistence.maintenance import write_gate
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.schema import research_run
from finance_quant.persistence.tasks import PgTaskStore

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL only")

RUN = "old-result"
PATH = f"/api/v1/backtests/{RUN}"


def document(identifier, *, positions=True):
    result = backtest(identifier, performance=None)
    result["summary"].update(strategy="TopkDropoutStrategy", is_synthetic=True)
    result["trades"][0].update(side="buy", amount=100, price=11)
    result.pop("tables")
    if not positions:
        result["positions"] = []
    return result


def setup(root, engine, *, days=7):
    store = PgResultStore(root / "runs", engine=engine, storage_root=root)
    queue = PgTaskStore(store.root, engine=engine)
    client = TestClient(
        create_app(
            result_store=store,
            task_service=TaskService(store.root, root / "data", task_store=queue),
            backtest_retention_days=days,
        ),
        base_url="http://127.0.0.1",
    )
    return store, queue, client


def mutate(client, mode, version, identifier=RUN, **headers):
    return client.post(
        f"/api/v1/backtests/{identifier}/{mode}", json={"run_id": identifier, "version": version}, headers=headers
    )


def inventory(root):
    return {path.relative_to(root): file_sha256(path) for path in root.rglob("*") if path.is_file()}


def experiment(store, kind, identifier):
    store.publish(
        "experiments",
        identifier,
        {
            "metadata": {"id": identifier, "name": identifier, "validation_kind": kind},
            "rows": [{"backtest_run_id": RUN, "artifact_sha256": {"backtests": store.digest("backtests", RUN)}}],
        },
    )


def test_lifecycle_preserves_reads_files_and_original_retention(engine, tmp_path):
    store, _, client = setup(tmp_path, engine, days=2)
    store.publish("backtests", RUN, document(RUN))
    store.publish("backtests", "old-result-v2", document("old-result-v2", positions=False))
    store.publish("evaluations", RUN, {"metadata": {"id": RUN}})
    digest = store.digest("backtests", RUN)
    files = inventory(tmp_path)
    state = client.get(PATH + "/lifecycle").json()
    assert state["version"] == 0 and state["state"] == "active"
    paths = [
        PATH + suffix
        for suffix in ("", "/equity", "/positions", "/trades", "/industries", "/execution-events", "/download")
    ]
    comparison = "/api/v1/backtest-comparisons?baseline_run_id=old-result&candidate_run_id=old-result-v2"
    paths.append(comparison)
    old_responses = [client.get(path) for path in paths]
    assert all(response.status_code == 200 for response in old_responses)
    assert client.get("/api/v1/overview").json()["backtests"] == 2

    with write_gate(engine, exclusive=True):
        assert mutate(client, "hide", 0).status_code == 409
    assert mutate(client, "hide", 0, Origin="http://evil.example").status_code == 403
    assert client.post(PATH + "/hide", json={"run_id": "other", "version": 0}).status_code == 422
    assert mutate(client, "hide", 0, "Old-result").status_code == 404
    assert client.get("/api/v1/backtests?state=unknown").status_code == 422
    removed = mutate(client, "hide", 0).json()
    assert removed["state"] == "soft_deleted" and removed["version"] == 1 and not removed["idempotent"]
    assert datetime.fromisoformat(removed["retain_until"]) - datetime.fromisoformat(removed["hidden_at"]) == timedelta(
        days=2
    )
    # Configuration can change between retries without resetting the saved deadline.
    _, _, changed_config = setup(tmp_path, engine, days=4)
    assert mutate(changed_config, "hide", 0).json() == {**removed, "idempotent": True}
    assert all(client.get(path).status_code == 404 for path in paths)
    assert client.get("/api/v1/overview").json()["backtests"] == 1
    active = client.get("/api/v1/backtests").json()
    assert active["lifecycle_available"] is True
    assert [item["id"] for item in active["items"]] == ["old-result-v2"]
    assert [item["id"] for item in client.get("/api/v1/backtests?state=soft_deleted").json()["items"]] == [RUN]
    assert client.get(f"/api/v1/evaluations/{RUN}").status_code == 200
    assert store.exists("backtests", RUN) and store.digest("backtests", RUN) == digest
    assert inventory(tmp_path) == files

    restored = mutate(client, "restore", 1).json()
    assert restored["state"] == "active" and restored["version"] == 2
    assert restored["hidden_at"] is None and restored["retain_until"] is None
    assert mutate(client, "restore", 1).json() == {**restored, "idempotent": True}
    assert mutate(client, "hide", 0).json()["code"] == "stale_state"
    assert [client.get(path).json() for path in paths] == [response.json() for response in old_responses]
    assert store.digest("backtests", RUN) == digest and inventory(tmp_path) == files
    audit = client.get(PATH + "/lifecycle").json()["audit"]
    assert [entry["outcome"] for entry in audit] == ["stale_state", "idempotent", "applied", "idempotent", "applied"]
    assert {entry["actor"] for entry in audit} == {"unauthenticated"}
    assert len({entry["request_id"] for entry in audit}) == len(audit)


@pytest.mark.parametrize("kind", ["return_comparison", "retrospective_split"])
def test_experiment_references_follow_exact_rows(engine, tmp_path, kind):
    store, _, client = setup(tmp_path, engine)
    store.publish("backtests", RUN, document(RUN))
    store.publish("backtests", RUN + "-other", document(RUN + "-other"))
    experiment(store, kind, "existing-experiment")
    before = inventory(tmp_path), store.digest("experiments", "existing-experiment")
    response = mutate(client, "hide", 0)
    assert response.status_code == 409 and response.json()["code"] == "referenced"
    assert response.json()["references"] == [
        {
            "id": "existing-experiment",
            "validation_kind": kind,
            "name": "existing-experiment",
            "href": "/experiments/existing-experiment",
        }
    ]
    assert client.get("/api/v1" + response.json()["references"][0]["href"]).status_code == 200
    assert client.get(PATH + "/lifecycle").json()["state"] == "active"
    assert mutate(client, "hide", 0, RUN + "-other").status_code == 200
    assert (inventory(tmp_path), store.digest("experiments", "existing-experiment")) == before


def test_audit_pages_keep_actions_visible_after_many_retries(engine, tmp_path):
    store, _, client = setup(tmp_path, engine)
    store.publish("backtests", RUN, document(RUN))
    assert mutate(client, "hide", 0).status_code == 200
    with engine.begin() as connection:
        for _ in range(51):
            assert change_lifecycle(connection, RUN, "hide", 0, 7)[1]["idempotent"] is True
    lifecycle_path = PATH + "/lifecycle"
    first = client.get(lifecycle_path).json()
    assert len(first["audit"]) == 50
    assert all(entry["outcome"] == "idempotent" for entry in first["audit"])
    last = client.get(lifecycle_path, params={"audit_before": first["next_audit_before"]}).json()
    assert [entry["outcome"] for entry in last["audit"]] == ["idempotent", "applied"]
    assert last["next_audit_before"] is None
    assert client.get(lifecycle_path, params={"audit_actions_only": "true"}).json()["audit"] == last["audit"][1:]


def wait_until_blocked(observer, blocker):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        observer.execute(text("SELECT pg_stat_clear_snapshot()"))
        if observer.scalar(
            text("SELECT EXISTS (SELECT FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid)))"),
            {"pid": blocker},
        ):
            return
        time.sleep(0.015)
    pytest.fail("The competing transaction never waited on the backtest row")


@pytest.mark.parametrize("first", ["hide", "experiment"])
def test_experiment_and_hide_serialize_on_postgresql_row(engine, tmp_path, first):
    store, _, client = setup(tmp_path, engine)
    store.publish("backtests", RUN, document(RUN))
    digest = store.digest("backtests", RUN)
    if first == "hide":
        with ThreadPoolExecutor() as executor, engine.begin() as locker:
            assert change_lifecycle(locker, RUN, "hide", 0, 7)[0] == 200
            publishing = executor.submit(experiment, store, "return_comparison", "concurrent")
            wait_until_blocked(locker, locker.scalar(text("SELECT pg_backend_pid()")))
        with pytest.raises(ValueError, match="已移出"):
            publishing.result()
        assert client.get("/api/v1/experiments/concurrent").status_code == 404
        assert client.get(PATH + "/lifecycle").json()["state"] == "soft_deleted"
    else:
        inserted, release = Event(), Event()
        publisher = []

        def pause_insert(connection, _cursor, statement, _parameters, _context, _many):
            if statement.startswith("INSERT INTO research_run"):
                publisher.append(connection.connection.driver_connection.info.backend_pid)
                inserted.set()
                assert release.wait(8)

        event.listen(engine, "after_cursor_execute", pause_insert)
        try:
            with ThreadPoolExecutor() as executor, engine.connect() as observer:
                try:
                    publishing = executor.submit(experiment, store, "return_comparison", "concurrent")
                    assert inserted.wait(6)
                    hiding = executor.submit(mutate, client, "hide", 0)
                    wait_until_blocked(observer, publisher[0])
                finally:
                    release.set()
                publishing.result()
                assert hiding.result().json()["code"] == "referenced"
        finally:
            event.remove(engine, "after_cursor_execute", pause_insert)
        assert client.get("/api/v1/experiments/concurrent").status_code == 200
        assert client.get(PATH + "/lifecycle").json()["state"] == "active"
    assert store.digest("backtests", RUN) == digest


def test_duplicate_hides_and_worker_reuse_after_rollback(engine, tmp_path, monkeypatch):
    store, queue, client = setup(tmp_path, engine, days=0)
    store.publish("backtests", RUN, document(RUN))
    try:
        with engine.begin() as connection:
            assert change_lifecycle(connection, RUN, "hide", 0, 0)[0] == 200
            raise RuntimeError("abort before commit")
    except RuntimeError:
        pass
    assert client.get(PATH + "/lifecycle").json()["audit"] == []
    with ThreadPoolExecutor() as executor, engine.begin() as locker:
        locker.execute(text("SELECT id FROM research_run WHERE category = 'backtests' FOR UPDATE"))
        operations = [executor.submit(mutate, client, "hide", 0) for _ in range(2)]
        wait_until_blocked(locker, locker.scalar(text("SELECT pg_backend_pid()")))
    assert sorted(response.result().json()["idempotent"] for response in operations) == [False, True]
    assert client.get(PATH + "/lifecycle").json()["retention_elapsed"] is True

    original = store.digest("backtests", RUN)
    monkeypatch.setattr(task_worker, "_run_snapshot", lambda *args: {"backtest_run_id": RUN})
    result_ids = []
    for index in range(2):
        task = queue.create(
            {"name": "reuse", "data": {"mode": "existing"}}, {"mode": "existing"}, f"lifecycle-reuse-{index}"
        )
        assert queue.claim() == task["id"]
        task_worker.run_task(
            store.root, tmp_path / "data", task["id"], task_store=queue, result_store_factory=lambda _: store
        )
        result_ids.append(task["id"])
        if index == 0:
            failed = queue.get(task["id"])
            assert failed["status"] == "failed" and "已移出" in failed["error"] and failed["result"] is None
            assert mutate(client, "restore", 1).status_code == 200
    assert queue.get(result_ids[-1])["result"]["backtest_run_id"] == RUN
    assert queue.get(result_ids[-1])["status"] == "succeeded"
    assert store.digest("backtests", RUN) == original


@pytest.mark.parametrize("hidden", [False, True])
def test_full_backup_restores_visibility_from_its_own_snapshot(empty_databases, tmp_path, monkeypatch, hidden):
    source, target = empty_databases
    source_root = tmp_path / "source"
    configure(monkeypatch, source_root, source)
    command.upgrade(Config("alembic.ini"), "0003_formula_library")
    store, _, client = setup(source_root, source)
    store.publish("backtests", RUN, document(RUN))
    original = store.digest("backtests", RUN)
    legacy = RUN + "-legacy-reference"
    store.publish("backtests", legacy, document(legacy, positions=False))
    with source.begin() as connection:
        connection.execute(
            research_run.insert().values(
                id="legacy-experiment",
                category="experiments",
                name="legacy experiment",
                status="succeeded",
                summary={},
                configuration={},
                metadata={"name": "legacy experiment", "validation_kind": "retrospective_split"},
                payload={"rows": [{"backtest_run_id": legacy}]},
                document_sha256="0" * 64,
            )
        )
    command.upgrade(Config("alembic.ini"), "head")
    assert client.get(PATH + "/lifecycle").json()["version"] == 0
    assert mutate(client, "hide", 0, legacy).json()["references"][0]["id"] == "legacy-experiment"
    if hidden:
        assert mutate(client, "hide", 0).status_code == 200
    snapshot = client.get(PATH + "/lifecycle").json()
    directory = tmp_path / "backup"
    backup.create(directory, root=source_root, engine=source)
    expected_files = inventory(directory)
    original_files = inventory(source_root)

    assert mutate(client, "restore" if hidden else "hide", snapshot["version"]).status_code == 200
    restored_root = tmp_path / "restored"
    backup.restore(directory, root=restored_root, engine=target)
    _, _, restored = setup(restored_root, target)
    assert check_schema(target)["revision"] == "0004_backtest_lifecycle"
    assert restored.get(PATH + "/lifecycle").json() == snapshot
    assert restored.get(PATH).status_code == (404 if hidden else 200)
    assert PgResultStore(restored_root / "runs", engine=target).digest("backtests", RUN) == original
    assert inventory(restored_root) == original_files
    assert inventory(directory) == expected_files
