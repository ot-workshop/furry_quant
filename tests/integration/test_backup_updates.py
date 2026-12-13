"""Full update -> backup -> empty-database restore -> incremental reuse, no live APIs."""

import sys

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from test_backtest_lifecycle_postgres import PATH, RUN, inventory, mutate
from test_backtest_lifecycle_postgres import document as backtest_document
from test_backtest_lifecycle_postgres import setup as setup_lifecycle
from test_backtest_purge_postgres import execute as execute_purge
from test_backtest_purge_postgres import purge_request
from test_data_updates import CombinedProvider, spec
from test_dynamic_experiments import pool
from test_joint_data import Secondary

from finance_quant import backup
from finance_quant.api import create_app
from finance_quant.application import (
    backup_jobs,
    data_updates,
    financial_download,
    industry_download,
    market_download,
    task_worker,
)
from finance_quant.application.tasks import TaskService
from finance_quant.data import benchmarks, industries, postgres_market, shared_market
from finance_quant.data.financials import FinancialStore
from finance_quant.persistence import database, purge_files
from finance_quant.persistence.maintenance import write_gate
from finance_quant.persistence.market import MarketRepository
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.schema import dataset, research_run
from finance_quant.persistence.tasks import PgTaskStore, worker_lock


def configure(monkeypatch, root, engine):
    for name, value in {
        "STORAGE_ROOT": root,
        "FINANCE_QUANT_DATA": root / "data",
        "FINANCE_QUANT_RUNS": root / "runs",
        "FINANCE_QUANT_INDUSTRY_ROOT": root / "data/industries/official-tushare",
        "FINANCE_QUANT_BENCHMARK_ROOT": root / "data/benchmarks/official-tushare",
        "FINANCE_QUANT_QUOTA_DB": root / "network/quota.sqlite3",
    }.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.setattr(database, "make_engine", lambda: engine)
    monkeypatch.setattr(postgres_market, "repository", lambda: MarketRepository(engine))
    shared_market.configure_store(postgres_market.PostgresMarketStore())


def test_update_backup_restore_and_incremental_reuse(empty_databases, tmp_path, monkeypatch):
    source, target = empty_databases
    source_root, restored_root = tmp_path / "source", tmp_path / "restored"
    configure(monkeypatch, source_root, source)
    command.upgrade(Config("alembic.ini"), "head")
    provider = CombinedProvider()
    monkeypatch.setattr(market_download, "official_provider", lambda: provider)
    monkeypatch.setattr(market_download, "BaoStockProvider", lambda *a, **kw: Secondary())
    monkeypatch.setattr(financial_download, "default_provider", lambda: provider)
    monkeypatch.setattr(industry_download, "default_provider", lambda: provider)
    monkeypatch.setattr(benchmarks, "TushareProvider", lambda settings: provider)
    monkeypatch.setenv("TUSHARE_TOKEN", "isolated-test-no-network")
    data = source_root / "data"
    document = spec()
    plan = data_updates.preview(data, document, provider=provider)
    queue = PgTaskStore(source_root / "runs", engine=source)
    task = data_updates.start_task(data, queue, plan["id"])
    assert queue.claim() == task["id"]
    task_worker.run_task(
        source_root / "runs",
        data,
        task["id"],
        task_store=queue,
        result_store_factory=lambda _: None,
        storage_root=source_root,
    )
    saved = queue.get(task["id"])
    assert saved["status"] == "succeeded", saved
    result = saved["result"]
    assert set(result["steps"]) == {"market", "financial", "industry", "benchmarks"}
    stored_result = {
        "metadata": {
            "id": "backup-evaluation",
            "name": "preserved evaluation",
            "is_synthetic": True,
            "created_at": "2025-01-01T00:00:00Z",
            "config": {},
        },
        "methodology": {"label": "backup test"},
    }
    PgResultStore(source_root / "runs", engine=source, storage_root=source_root).publish(
        "evaluations", "backup-evaluation", stored_result
    )
    financial_version = FinancialStore(data / "financials").current()["id"]
    industry_version = industries.load_industries().manifest["id"]
    benchmark_digest = benchmarks.load_series("H00300.CSI")[1]["series_sha256"]
    # Exercise restore's queue and schedule handling without starting a worker.
    pending = queue.create_download("data_update", {"name": "pending"}, {"spec": document}, "backup-pending")
    data_updates.save_schedule(data, {"enabled": True, "hour": 19, "spec": document})
    marker = data / "financials/jobs/preserved-checkpoint.json"
    marker.write_text('{"streams":["income:1"]}', encoding="utf-8")
    destination = tmp_path / "backup"
    manifest = backup.create(destination, root=source_root, engine=source)
    assert "data/financials/jobs/preserved-checkpoint.json" in manifest["files"]
    backup.verify(destination)
    with worker_lock(source):
        with pytest.raises(RuntimeError):
            backup.create(tmp_path / "while-worker-running", root=source_root, engine=source)
    backup.restore(destination, root=restored_root, engine=target)
    configure(monkeypatch, restored_root, target)
    assert FinancialStore(restored_root / "data/financials").current()["id"] == financial_version
    assert industries.load_industries().manifest["id"] == industry_version
    assert benchmarks.load_series("H00300.CSI")[1]["series_sha256"] == benchmark_digest
    assert (restored_root / "data/financials/jobs/preserved-checkpoint.json").read_text(
        encoding="utf-8"
    ) == marker.read_text(encoding="utf-8")
    assert PgTaskStore(restored_root / "runs", engine=target).get(pending["id"])["status"] == "interrupted"
    assert PgResultStore(restored_root / "runs", engine=target, storage_root=restored_root).get(
        "evaluations", "backup-evaluation"
    )["methodology"] == {"label": "backup test"}
    assert data_updates.status(restored_root / "data")["schedule"]["enabled"] is False
    with source.connect() as left, target.connect() as right:
        for name in ("daily_bar", "valuation", "adjustment", "index_member", "data_release", "data_revision"):
            assert (
                left.execute(text(f"SELECT count(*) FROM {name}")).scalar_one()
                == right.execute(text(f"SELECT count(*) FROM {name}")).scalar_one()
            )
    # A restored full update must reuse stored quotes and financial observations.
    before_quotes = len([c for c in provider.calls if c[0] == "daily"])
    before_financial = len([c for c in provider.financial.calls if c[0] != "trade_cal"])
    document["industry"]["refresh"] = False
    next_plan = data_updates.preview(restored_root / "data", document, provider=provider)
    next_result = data_updates.run(restored_root / "data", next_plan["id"], provider=provider, secondary=Secondary())
    assert next_result["status"] == "complete", next_result
    assert len([c for c in provider.calls if c[0] == "daily"]) == before_quotes
    assert len([c for c in provider.financial.calls if c[0] != "trade_cal"]) == before_financial
    # A nonempty database can never be overwritten, even when the file target is empty.
    with pytest.raises(ValueError, match="空数据库"):
        backup.restore(destination, root=tmp_path / "other-empty-target", engine=target)


def test_web_maintenance_queue_creates_verifies_and_restores_separate_database(empty_databases, tmp_path, monkeypatch):

    source, target = empty_databases
    storage = tmp_path / "storage"
    configure(monkeypatch, storage, source)
    monkeypatch.setenv("BACKUP_ROOT", str(tmp_path / "backups"))
    monkeypatch.setenv("RESTORE_ROOT", str(tmp_path / "restores"))
    command.upgrade(Config("alembic.ini"), "head")
    (storage / "data").mkdir(parents=True)
    (storage / "data/preserved.txt").write_text("keep financial and industry", encoding="utf-8")
    queue = PgTaskStore(storage / "runs", engine=source)
    service = TaskService(storage / "runs", storage / "data", task_store=queue)
    client = TestClient(
        create_app(
            result_store=PgResultStore(storage / "runs", engine=source, storage_root=storage), task_service=service
        ),
        base_url="http://127.0.0.1",
    )

    def perform(document):
        response = client.post("/api/v1/research/backups", json=document)
        assert response.status_code == 200, response.text
        task = response.json()
        assert queue.claim() == task["id"]
        with worker_lock(source):
            task_worker.run_task(
                storage / "runs",
                storage / "data",
                task["id"],
                task_store=queue,
                result_store_factory=lambda _: None,
                storage_root=storage,
            )
        saved = queue.get(task["id"])
        assert saved["status"] == "succeeded", saved
        return saved["result"]

    with write_gate(source, exclusive=True):
        assert client.post("/api/v1/research/backups", json={"action": "create"}).status_code == 409

    created = perform({"action": "create"})
    identifier = created["backup_id"]
    assert client.get("/api/v1/research/backups").json()["backups"][0]["id"] == identifier
    perform({"action": "verify", "backup_id": identifier})
    refused = client.post(
        "/api/v1/research/backups", json={"action": "restore", "backup_id": identifier, "database": source.url.database}
    )
    assert refused.status_code == 422
    # Name validation is mandatory even though the underlying empty test fixture uses fq_backup_*.
    with pytest.raises(ValueError):
        backup_jobs.validate_request(
            {"action": "restore", "backup_id": identifier, "database": "finance_quant_dev"}, source.url.database
        )
    # A third database has a web-approved name and is created only on this isolated server.
    name = "fq_restore_" + identifier.removeprefix("backup-")
    try:
        restored = perform({"action": "restore", "backup_id": identifier, "database": name})
        assert restored["database"] == name
        assert (tmp_path / "restores" / name / "data/preserved.txt").read_text(
            encoding="utf-8"
        ) == "keep financial and industry"
        assert (storage / "data/preserved.txt").read_text(encoding="utf-8") == "keep financial and industry"
        again = client.post(
            "/api/v1/research/backups", json={"action": "restore", "backup_id": identifier, "database": name}
        )
        assert again.status_code == 422
    finally:
        with source.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            assert name.startswith("fq_restore_")
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.mark.parametrize("hidden", [False, True])
def test_full_backup_restores_visibility_from_its_own_snapshot(empty_databases, tmp_path, monkeypatch, hidden):
    source, target = empty_databases
    source_root = tmp_path / "source"
    configure(monkeypatch, source_root, source)
    command.upgrade(Config("alembic.ini"), "0003_formula_library")
    store, _, client = setup_lifecycle(source_root, source)
    legacy = RUN + "-legacy-reference"
    # The seeded 0003 schema predates lifecycle admission checks.
    with monkeypatch.context() as legacy_schema:
        legacy_schema.setattr("finance_quant.persistence.results.require_publishable", lambda *_: None)
        store.publish("backtests", RUN, backtest_document(RUN))
        store.publish("backtests", legacy, backtest_document(legacy, positions=False))
    original = store.digest("backtests", RUN)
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
    _, _, restored = setup_lifecycle(restored_root, target)
    assert database.check_schema(target)["revision"] == database.SCHEMA_REVISION
    assert restored.get(PATH + "/lifecycle").json() == snapshot
    assert restored.get(PATH).status_code == (404 if hidden else 200)
    assert PgResultStore(restored_root / "runs", engine=target).digest("backtests", RUN) == original
    assert inventory(restored_root) == original_files
    assert inventory(directory) == expected_files


@pytest.mark.skipif(sys.platform != "linux", reason="Linux root-relative handles")
@pytest.mark.parametrize("empty_databases", [3], indirect=True)
def test_full_backups_restore_each_side_of_backtest_purge(empty_databases, tmp_path, monkeypatch):
    source, before_db, after_db = empty_databases
    root = tmp_path / "source"
    configure(monkeypatch, root, source)
    command.upgrade(Config("alembic.ini"), "head")
    store, queue, client = setup_lifecycle(root, source)
    store.publish("backtests", RUN, backtest_document(RUN))
    original = store.digest("backtests", RUN)
    sibling = RUN + "-sibling"
    store.publish("backtests", sibling, backtest_document(sibling))
    sibling_digest = store.digest("backtests", sibling)
    assert mutate(client, "hide", 0).status_code == 200
    hidden_files = inventory(root)
    before, after = tmp_path / "backup-before", tmp_path / "backup-after"
    backup.create(before, root=root, engine=source)
    before_hashes = inventory(before)
    admission = purge_request(client, 1)
    task = execute_purge(store, queue, admission["task_id"])
    assert task["status"] == "succeeded", task
    tombstone = client.get(PATH + "/lifecycle").json()
    assert tombstone["state"] == "purged"
    backup.create(after, root=root, engine=source)
    after_hashes = inventory(after)
    backup.verify(before)
    backup.verify(after)

    before_root, after_root = tmp_path / "restore-before", tmp_path / "restore-after"
    backup.restore(before, root=before_root, engine=before_db)
    backup.restore(after, root=after_root, engine=after_db)
    pre, _, pre_api = setup_lifecycle(before_root, before_db)
    post, _, post_api = setup_lifecycle(after_root, after_db)
    assert inventory(before_root) == hidden_files
    pre_state = pre_api.get(PATH + "/lifecycle").json()
    assert pre_state["state"] == "soft_deleted" and not pre_state["purge"]
    assert pre_api.get(PATH + "/download").status_code == 404
    assert mutate(pre_api, "restore", pre_state["version"]).status_code == 200
    assert pre_api.get(PATH + "/download").status_code == 200
    assert pre.digest("backtests", RUN) == original
    assert post_api.get(PATH + "/lifecycle").json() == tombstone
    assert post_api.get(PATH + "/download").status_code == 404
    assert mutate(post_api, "purge", 1).json()["idempotent"] is True
    assert mutate(post_api, "purge", 1, "never-existed").status_code == 404
    assert not (after_root / "runs" / "backtests" / RUN / "positions.parquet").exists()
    assert post.digest("backtests", sibling) == pre.digest("backtests", sibling) == sibling_digest
    assert inventory(before) == before_hashes and inventory(after) == after_hashes


@pytest.mark.skipif(sys.platform != "linux", reason="Linux root-relative handles")
def test_backup_restore_pauses_a_partially_applied_purge(empty_databases, tmp_path, monkeypatch):
    source, target = empty_databases
    root = tmp_path / "source"
    configure(monkeypatch, root, source)
    command.upgrade(Config("alembic.ini"), "head")
    store, queue, client = setup_lifecycle(root, source)
    store.publish("backtests", RUN, backtest_document(RUN))
    assert mutate(client, "hide", 0).status_code == 200
    admission = purge_request(client, 1)

    class StopChild(BaseException):
        pass

    unlink = purge_files._RunDirectory.unlink

    def stop_after_unlink(*args):
        unlink(*args)
        raise StopChild

    with monkeypatch.context() as interrupted:
        interrupted.setattr(purge_files._RunDirectory, "unlink", stop_after_unlink)
        with pytest.raises(StopChild):
            execute_purge(store, queue, admission["task_id"])
    assert queue.get(admission["task_id"])["status"] == "running"
    assert client.get(PATH + "/lifecycle").json()["purge"]["items"][0]["state"] == "removing"
    assert not (root / "runs" / "backtests" / RUN / "positions.parquet").exists()
    archive = tmp_path / "snapshot"
    backup.create(archive, root=root, engine=source)
    archive_hashes = inventory(archive)
    target_root = tmp_path / "restore"
    backup.restore(archive, root=target_root, engine=target)
    restored, restored_queue, restored_api = setup_lifecycle(target_root, target)
    state = restored_api.get(PATH + "/lifecycle").json()
    assert state["state"] == "purge_failed" and state["purge"]["items"][0]["state"] == "removing"
    assert restored_queue.get(admission["task_id"])["status"] == "interrupted"
    assert restored_queue.claim() is None
    retry = purge_request(restored_api, state["version"])
    assert retry["purge_id"] == admission["purge_id"] and retry["attempt"] == 2
    task = execute_purge(restored, restored_queue, retry["task_id"])
    assert task["status"] == "succeeded", task
    final = restored_api.get(PATH + "/lifecycle").json()
    assert final["state"] == "purged" and final["purge"]["items"][0]["outcome"] == "recovered_absent"
    assert inventory(archive) == archive_hashes


def test_backup_round_trip_preserves_projected_and_whole_warehouse_results(empty_databases, tmp_path, monkeypatch):
    source, target = empty_databases
    storage, restored = tmp_path / "s", tmp_path / "r"
    configure(monkeypatch, storage, source)
    command.upgrade(Config("alembic.ini"), "head")
    data_root, _, request = pool(storage, "market_warehouse", 5)
    runs = storage / "runs"
    queue = PgTaskStore(runs, engine=source)
    repository = MarketRepository(source)
    store = PgResultStore(runs, engine=source, storage_root=storage)
    service = TaskService(runs, data_root, task_store=queue)
    client = TestClient(create_app(result_store=store, task_service=service), base_url="http://127.0.0.1")
    results = {}
    for kind in ("whole", "selected"):
        if kind == "selected":
            market = client.get("/api/v1/research/options").json()["market_universes"][0]
            request["data"]["codes"] = market["codes"][:4]
        submitted = client.post(
            "/api/v1/research/experiments", json=request, headers={"Idempotency-Key": f"projection-backup-{kind}"}
        )
        assert submitted.status_code == 202, submitted.text
        identifier = submitted.json()["id"]
        assert queue.claim() == identifier
        task_worker.run_task(
            runs,
            data_root,
            identifier,
            task_store=queue,
            result_store_factory=lambda dataset_id: PgResultStore(
                runs, engine=source, storage_root=storage, dataset_id=dataset_id
            ),
            market_repository=repository,
            storage_root=storage,
        )
        terminal = queue.get(identifier)
        assert terminal["status"] == "succeeded", terminal
        result_id = terminal["result"]["experiment_run_id"]
        data_id = terminal["result"]["dataset_id"]
        report = client.get(f"/api/v1/experiments/{result_id}/report")
        assert report.status_code == 200
        results[kind] = (result_id, data_id, report.content, store.get("experiments", result_id, hydrate=False))

    # A saved strategy must survive restoration without retaining the old storage path.
    strategy_request = {
        "name": "迁移后复用",
        "data": request["data"],
        "factors": request["plan"]["candidates"][0]["factors"],
        "backtest": {**request["backtest"], **request["plan"]["periods"]["train"]},
        "evaluation": request["evaluation"],
    }
    created = client.post(
        "/api/v1/research/strategies",
        json={"request": strategy_request},
        headers={"Idempotency-Key": "backup-strategy"},
    )
    assert created.status_code == 201, created.text
    strategy_url = f"/api/v1/research/strategies/{created.json()['id']}/revisions/1"
    strategy = client.get(strategy_url).json()
    assert strategy["request"]["data"]["codes"] == sorted(strategy_request["data"]["codes"])
    whole, selected = results["whole"], results["selected"]
    assert whole[1].startswith("historical-") and not whole[1].startswith("historical-market-projection-")
    assert selected[1].startswith("historical-market-projection-")
    assert whole[0] != selected[0]
    assert whole[3]["metadata"]["data_version"] == selected[3]["metadata"]["data_version"]
    assert selected[3]["metadata"]["provenance"]["frozen_dataset_id"] == selected[1]
    projection_path = f"datasets/{selected[1]}/warehouse-projection.json"
    archive = tmp_path / "b"
    manifest = backup.create(archive, root=storage, engine=source)
    assert projection_path in manifest["files"]
    backup.verify(archive)
    backup.restore(archive, root=restored, engine=target)
    assert (storage / projection_path).read_bytes() == (restored / projection_path).read_bytes()
    recovered_runs = restored / "runs"
    recovered_store = PgResultStore(recovered_runs, engine=target, storage_root=restored)
    recovered_service = TaskService(
        recovered_runs, restored / data_root.relative_to(storage), task_store=PgTaskStore(recovered_runs, engine=target)
    )
    recovered = TestClient(
        create_app(result_store=recovered_store, task_service=recovered_service), base_url="http://127.0.0.1"
    )
    assert recovered.get(strategy_url).json() == strategy
    launched = recovered.post(
        strategy_url + "/runs",
        json={"mode": "single", **request["plan"]["periods"]["train"]},
        headers={"Idempotency-Key": "restored-strategy"},
    )
    assert launched.status_code == 202, launched.text
    assert launched.json()["request"] == strategy["request"]
    with target.connect() as connection:
        saved = {row.id: row.manifest["kind"] for row in connection.execute(select(dataset.c.id, dataset.c.manifest))}
    assert saved[whole[1]] == "historical_market_warehouse"
    assert saved[selected[1]] == "historical_market_projection"
    for result_id, data_id, report, payload in results.values():
        assert recovered_store.get("experiments", result_id, hydrate=False) == payload
        assert recovered.get(f"/api/v1/experiments/{result_id}/report").content == report
        for row in payload["rows"]:
            result = recovered_store.get("backtests", row["backtest_run_id"], hydrate=False)
            assert result["metadata"]["dataset_id"] == data_id
