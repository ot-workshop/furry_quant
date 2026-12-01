"""Purge ordering, confined file deletion and process-death recovery on PostgreSQL."""

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from test_backtest_lifecycle_postgres import (
    PATH,
    RUN,
    document,
    experiment,
    inventory,
    mutate,
    setup,
    wait_until_blocked,
)
from test_postgres_runtime import engine as engine

from finance_quant.application.task_worker import run_task
from finance_quant.checksums import file_sha256
from finance_quant.persistence import backtest_purge
from finance_quant.persistence.backtest_lifecycle import lock_publication, purge_plan, purge_progress
from finance_quant.persistence.maintenance import MAINTENANCE_LOCK, MaintenanceBusy, write_gate
from finance_quant.persistence.purge_files import PurgeDirectory, PurgeRejected, _RunDirectory
from finance_quant.persistence.schema import backtest_purge as plans
from finance_quant.persistence.schema import backtest_purge_item as items
from finance_quant.persistence.schema import dataset, research_run, run_artifact, run_equity, run_metrics, run_trade
from finance_quant.persistence.tasks import worker_lock

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL only")
linux_only = pytest.mark.skipif(sys.platform != "linux", reason="Linux root-relative handles")


def seed(root, engine, *, positions=True):
    store, queue, client = setup(root, engine)
    store.publish("backtests", RUN, document(RUN, positions=positions))
    assert client.get(PATH + "/download").status_code == 200
    assert mutate(client, "hide", 0).status_code == 200
    return store, queue, client


def execute(store, queue, identifier):
    assert queue.claim() == identifier
    with worker_lock(queue.engine):
        run_task(
            store.root,
            store.storage_root / "data",
            identifier,
            task_store=queue,
            result_store_factory=lambda: store,
            storage_root=store.storage_root,
        )
    return queue.get(identifier)


def purge_request(client, version):
    response = mutate(client, "purge", version)
    assert response.status_code == 202, response.text
    return response.json()["purge"]


def test_purge_platform_capability_and_request_validation(engine, tmp_path, monkeypatch):
    _, queue, client = seed(tmp_path, engine)
    monkeypatch.setattr(backtest_purge, "supported", lambda: False)
    assert mutate(client, "purge", 1).json()["code"] == "purge_unavailable"
    assert mutate(client, "purge", 1, "unknown-backtest").status_code == 404
    assert mutate(client, "purge", 1, Origin="http://evil.example").status_code == 403
    assert client.post(PATH + "/purge", json={"run_id": "other", "version": 1}).status_code == 422
    assert mutate(client, "purge", 0).json()["code"] == "stale_state"
    versions = client.get(PATH + "/lifecycle").json()
    assert versions["state"] == "soft_deleted" and versions["version"] == 1 and queue.list()["total"] == 0
    assert mutate(client, "restore", 1).status_code == 200
    assert mutate(client, "purge", 2).json()["code"] == "invalid_state"


def test_purge_commits_manifest_and_intent_before_the_file_operation(engine, tmp_path, monkeypatch):
    store, queue, client = seed(tmp_path, engine)
    file = store.root / "backtests" / RUN / "positions.parquet"
    original = file_sha256(file)

    class FileOperationProbe:
        def __init__(self, *_):
            pass

        @contextmanager
        def open(self):
            yield self

        def entries(self):
            return {file.name}

        def verify(self, name, sha256, size=None):
            assert name == file.name and sha256 == original
            if size is not None:
                assert size == file.stat().st_size
            return (0, 0, file.stat().st_size)

        def unlink(self, name, identity):
            with engine.connect() as observer:
                receipt = purge_progress(observer, RUN)["items"][0]
            assert receipt["state"] == "removing" and receipt["updated_at"] is not None
            raise PurgeRejected("把文件操作替换为测试探针。")

    monkeypatch.setattr(backtest_purge, "supported", lambda: True)
    monkeypatch.setattr(backtest_purge, "PurgeDirectory", FileOperationProbe)
    accepted = purge_request(client, 1)
    task = execute(store, queue, accepted["task_id"])
    assert task["status"] == "failed" and task["error"] == "把文件操作替换为测试探针。"
    assert file_sha256(file) == original
    assert client.get(PATH + "/lifecycle").json()["purge"]["items"][0]["state"] == "removing"


def test_purge_read_failure_releases_both_session_locks(engine, tmp_path, monkeypatch, caplog):
    store, queue, client = seed(tmp_path, engine, positions=False)

    class EmptyDirectory:
        def __init__(self, *_):
            pass

        @contextmanager
        def open(self):
            yield None

    monkeypatch.setattr(backtest_purge, "supported", lambda: True)
    monkeypatch.setattr(backtest_purge, "PurgeDirectory", EmptyDirectory)
    accepted = purge_request(client, 1)
    holder = None

    def fail_read(connection, *_args, **_kwargs):
        nonlocal holder
        holder = connection.scalar(text("SELECT pg_backend_pid()"))
        connection.exec_driver_sql("SELECT * FROM purge_regression_missing_relation")

    monkeypatch.setattr(backtest_purge, "purge_progress", fail_read)
    task = execute(store, queue, accepted["task_id"])
    assert task["status"] == "failed"
    assert client.get(PATH + "/lifecycle").json()["state"] == "purge_failed"
    assert holder is not None

    # Keep two distinct sessions checked out so lock checks cannot re-enter the
    # worker's session: PostgreSQL allows the same session to reacquire its locks.
    with engine.connect() as first, engine.connect() as second:
        witness = second if first.scalar(text("SELECT pg_backend_pid()")) == holder else first
        assert witness.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE pid = :pid)"), {"pid": holder})
        publication_available = lock_publication(witness, RUN, wait=False)
        maintenance_available = witness.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": MAINTENANCE_LOCK}
        )
        assert (publication_available, maintenance_available) == (True, True)
    assert "SQLSTATE=42P01" in caplog.text
    assert "SQLSTATE=25P02" not in caplog.text


@linux_only
@pytest.mark.parametrize("positions", [True, False])
def test_purge_deletes_only_owned_backtest_and_preserves_tombstone(engine, tmp_path, positions):
    store, queue, client = seed(tmp_path, engine, positions=positions)
    digest = store.digest("backtests", RUN)
    sibling = RUN + "-sibling"
    # Independent files can have the same Parquet bytes and a common dataset.
    store.publish("backtests", sibling, document(sibling))
    with engine.begin() as connection:
        connection.execute(
            dataset.insert().values(
                id="shared-source", request={}, manifest={}, relative_path="datasets/example", status="ready"
            )
        )
    store.attach_dataset("backtests", RUN, "shared-source")
    store.attach_dataset("backtests", sibling, "shared-source")
    store.publish("evaluations", RUN + "-evaluation", {"metadata": {"id": RUN + "-evaluation"}})
    store.publish("factors", RUN + "-factor", {"metadata": {"id": RUN + "-factor"}, "history": []})
    shared = tmp_path / "datasets" / "example"
    shared.mkdir(parents=True)
    (shared / "source").write_bytes(b"shared source data")
    before = inventory(tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        confirmations = [pool.submit(purge_request, client, 1) for _ in range(2)]
        first, duplicate = [future.result(timeout=10) for future in confirmations]
    assert first == duplicate and queue.list()["total"] == 1
    assert mutate(client, "restore", 2).json()["code"] == "purge_in_progress"
    assert not client.get("/api/v1/backtests").json()["items"][0]["id"] == RUN
    assert client.get("/api/v1/backtests?state=soft_deleted").json()["items"][0]["lifecycle_state"] == "purging"
    finished = execute(store, queue, first["task_id"])
    assert finished["status"] == "succeeded", finished
    assert finished["result"] == {"run_id": RUN, "purge_id": first["purge_id"], "status": "purged"}
    state = client.get(PATH + "/lifecycle").json()
    assert state["state"] == "purged" and state["name"] is None and state["purge"]["document_sha256"] == digest
    assert state["purge"]["purged_at"] and state["purge"]["total"] == int(positions)
    assert [item["outcome"] for item in state["purge"]["items"]] == (["deleted"] if positions else [])
    repeated = mutate(client, "purge", 1)
    assert repeated.status_code == 200 and repeated.json()["idempotent"]
    assert mutate(client, "restore", state["version"]).json()["code"] == "already_purged"
    assert client.get(PATH + "/download").status_code == 404
    assert client.get("/api/v1/backtests?state=soft_deleted").json()["items"] == []
    assert not store.exists("backtests", RUN)
    with engine.connect() as connection:
        for table in (run_equity, run_trade, run_metrics, run_artifact):
            assert connection.scalar(select(func.count()).select_from(table).where(table.c.run_id == RUN)) == 0
        assert connection.scalar(select(dataset.c.id)) == "shared-source"
    assert {path: sha for path, sha in inventory(tmp_path).items() if path.parts[1:2] != ("tasks",)} == {
        path: sha for path, sha in before.items() if path.parts[:3] != ("runs", "backtests", RUN)
    }
    directory = store.root / "backtests" / RUN
    directory.rmdir()
    for category in ("backtests", "evaluations"):
        with pytest.raises(ValueError, match="无法再发布"):
            store.publish(category, RUN, document(RUN))
        with pytest.raises(ValueError, match="无法再发布"):
            store.publish_report(RUN, "example", category=category)
    with pytest.raises(ValueError, match="无法再发布"):
        store.attach_dataset("backtests", RUN, "shared-source")
    assert not directory.exists()
    assert client.get(f"/api/v1/research/tasks/{first['task_id']}").status_code == 200


@linux_only
@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("traversal", "ownership_conflict"),
        ("outside", "ownership_conflict"),
        ("shared_path", "ownership_conflict"),
        ("cross_category", "ownership_conflict"),
        ("file_symlink", None),
        ("directory_symlink", None),
        ("hard_link", None),
        ("unknown", None),
        ("changed", None),
        ("missing", None),
    ],
)
def test_purge_rejects_unproven_ownership_without_deleting(engine, tmp_path, change, code):
    store, queue, client = seed(tmp_path, engine)
    directory = store.root / "backtests" / RUN
    leaf = directory / "positions.parquet"
    other = tmp_path / "keep.parquet"
    original = leaf.read_bytes()
    with engine.begin() as connection:
        if change in ("traversal", "outside"):
            path = "../keep.parquet" if change == "traversal" else "/root/keep.parquet"
            connection.execute(run_artifact.update().where(run_artifact.c.run_id == RUN).values(relative_path=path))
        elif change == "shared_path":
            connection.execute(
                run_artifact.insert().values(
                    run_id=RUN + "-other",
                    category="evaluations",
                    name="report",
                    format="parquet",
                    relative_path=f"runs/backtests/{RUN}/positions.parquet",
                    sha256="0" * 64,
                )
            )
    if change == "cross_category":
        store.publish("evaluations", RUN, {"metadata": {"id": RUN}})
    elif change == "file_symlink":
        leaf.rename(other)
        leaf.symlink_to(other)
    elif change == "directory_symlink":
        outside = tmp_path / "outside-directory"
        directory.rename(outside)
        directory.symlink_to(outside, target_is_directory=True)
    elif change == "hard_link":
        other.hardlink_to(leaf)
    elif change == "unknown":
        (directory / "unregistered.txt").write_bytes(original)
    elif change == "changed":
        leaf.write_bytes(b"changed without registration")
    elif change == "missing":
        leaf.rename(other)
    before = inventory(tmp_path)
    response = mutate(client, "purge", 1)
    if code:
        assert response.status_code == 409, response.text
        assert response.json()["code"] == code
        assert queue.list()["total"] == 0
    else:
        assert response.status_code == 202, response.text
        failed = execute(store, queue, response.json()["purge"]["task_id"])
        assert failed["status"] == "failed", failed
        state = client.get(PATH + "/lifecycle").json()
        assert state["state"] == "purge_failed"
        assert state["purge"]["error"] and not state["purge"]["items"]
    assert {path: digest for path, digest in inventory(tmp_path).items() if path.parts[1:2] != ("tasks",)} == before
    assert store.exists("backtests", RUN)


@linux_only
def test_replacement_after_durable_intent_is_rejected(engine, tmp_path, monkeypatch):
    store, queue, client = seed(tmp_path, engine)
    leaf = store.root / "backtests" / RUN / "positions.parquet"
    saved_leaf = tmp_path / "original-positions"
    original = file_sha256(leaf)
    unlink = _RunDirectory.unlink

    def replace_leaf(self, name, expected):
        leaf.rename(saved_leaf)
        leaf.write_bytes(b"a different file at the original leaf")
        unlink(self, name, expected)

    monkeypatch.setattr(_RunDirectory, "unlink", replace_leaf)
    admission = purge_request(client, 1)
    failed = execute(store, queue, admission["task_id"])
    assert failed["status"] == "failed" and "身份" in failed["error"]
    assert file_sha256(saved_leaf) == original and leaf.read_bytes() == b"a different file at the original leaf"
    state = client.get(PATH + "/lifecycle").json()
    assert state["state"] == "purge_failed" and state["purge"]["items"][0]["state"] == "removing"
    assert store.exists("backtests", RUN)


@linux_only
@pytest.mark.parametrize("kind", ("return_comparison", "retrospective_split"))
def test_legacy_linked_reference_commits_before_purge(engine, tmp_path, kind):
    store, queue, client = seed(tmp_path, engine)
    files = inventory(tmp_path)
    with ThreadPoolExecutor(max_workers=1) as pool, engine.begin() as earlier:
        earlier.execute(text("SELECT id FROM research_run WHERE category = 'backtests' FOR UPDATE"))
        earlier.execute(
            research_run.insert().values(
                id="legacy-plan",
                category="experiments",
                name="legacy plan",
                status="succeeded",
                summary={},
                configuration={},
                metadata={"validation_kind": kind, "name": "legacy plan"},
                payload={"rows": [{"backtest_run_id": RUN}]},
                document_sha256="0" * 64,
            )
        )
        blocked = pool.submit(mutate, client, "purge", 1)
        wait_until_blocked(earlier, earlier.scalar(text("SELECT pg_backend_pid()")))
        earlier.commit()
        refused = blocked.result(timeout=8)
    assert refused.status_code == 409 and refused.json()["code"] == "referenced"
    assert refused.json()["references"][0]["href"] == "/experiments/legacy-plan"
    assert client.get("/api/v1/experiments/legacy-plan").status_code == 200
    assert queue.list()["total"] == 0 and inventory(tmp_path) == files
    assert store.exists("backtests", RUN)


@linux_only
def test_restore_order_worker_mutex_queue_rollback_and_reference_refusal(engine, tmp_path):
    store, queue, client = seed(tmp_path, engine)
    restored = mutate(client, "restore", 1)
    assert restored.status_code == 200
    assert mutate(client, "purge", 1).json()["code"] == "stale_state"
    assert mutate(client, "purge", 2).json()["code"] == "invalid_state"
    assert mutate(client, "hide", 2).status_code == 200
    with write_gate(engine, exclusive=True):
        assert mutate(client, "purge", 3).status_code == 409
    for index in range(20):
        queue.create({"name": "test"}, {}, f"other-task-{index}")
    assert mutate(client, "purge", 3).json()["code"] == "queue_rejected"
    assert client.get(PATH + "/lifecycle").json()["state"] == "soft_deleted"
    for task in queue.list()["items"]:
        queue.cancel(task["id"])
    accepted = purge_request(client, 3)
    with engine.begin() as locker:
        assert lock_publication(locker, RUN)
        assert mutate(client, "purge", 3).json()["purge"] == accepted
    assert mutate(client, "restore", 4).json()["code"] == "purge_in_progress"
    with pytest.raises(ValueError, match="已移出"):
        experiment(store, "return_comparison", "late-comparison")
    running = accepted["task_id"]
    queue.cancel(running)
    failed = client.get(PATH + "/lifecycle").json()
    assert failed["state"] == "purge_failed" and "取消" in failed["purge"]["error"]
    with engine.begin() as locker:
        assert lock_publication(locker, RUN)
        assert mutate(client, "purge", failed["version"]).json()["code"] == "publication_busy"
    assert mutate(client, "purge", 3).json()["code"] == "stale_state"
    retry = purge_request(client, failed["version"])
    assert retry["purge_id"] == accepted["purge_id"]
    assert retry["attempt"] == 2 and retry["task_id"] != running
    assert execute(store, queue, retry["task_id"])["status"] == "succeeded"


CHILD = r"""
import sys
import time
from pathlib import Path
from sqlalchemy import create_engine
from finance_quant.application.task_worker import run_task
from finance_quant.persistence import backtest_purge as purge, purge_files
from finance_quant.persistence.database import database_url
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.tasks import PgTaskStore, worker_lock
root, schema, identifier, marker, point = sys.argv[1:]
root = Path(root)
engine = create_engine(database_url(), connect_args={"options": f"-c timezone=UTC -c search_path={schema}"})
queue = PgTaskStore(root / "runs", engine=engine)
store = PgResultStore(root / "runs", engine=engine, storage_root=root)

def freeze():
    Path(marker).write_text(point, encoding="utf-8")
    while True:
        time.sleep(1)

if point == "before_intent":
    purge._remove_items = lambda *args: freeze()
elif point in {"after_intent", "after_unlink"}:
    unlink = purge_files._RunDirectory.unlink
    def pause_unlink(*args):
        if point == "after_unlink":
            unlink(*args)
        freeze()
    purge_files._RunDirectory.unlink = pause_unlink
elif point == "after_item":
    purge._complete = lambda *args: freeze()
else:
    finish = PgTaskStore.finish
    def pause_commit(self, identifier, status, **fields):
        finish(self, identifier, status, **fields)
        if status == "succeeded":
            freeze()
    PgTaskStore.finish = pause_commit

with worker_lock(engine):
    run_task(store.root, root / "data", identifier,
             task_store=queue, result_store_factory=lambda: store, storage_root=root)
"""


@linux_only
@pytest.mark.parametrize(
    ("point", "item_state", "file_present"),
    [
        ("before_intent", "pending", True),
        ("after_intent", "removing", True),
        ("after_unlink", "removing", False),
        ("after_item", "done", False),
        ("before_commit", "done", False),
    ],
)
def test_killed_worker_preserves_progress_and_retries_exact_attempt(engine, tmp_path, point, item_state, file_present):
    store, queue, client = seed(tmp_path, engine)
    first = purge_request(client, 1)
    assert queue.claim() == first["task_id"]
    with engine.connect() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
    marker = tmp_path.parent / (tmp_path.name + ".marker")
    child = subprocess.Popen([sys.executable, "-c", CHILD, str(tmp_path), schema, first["task_id"], str(marker), point])
    try:
        deadline = time.monotonic() + 30
        while not marker.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert marker.exists() and child.poll() is None
        with pytest.raises(MaintenanceBusy), write_gate(engine, exclusive=True):
            pytest.fail("The child did not hold the shared maintenance gate")
        with ThreadPoolExecutor(max_workers=1) as pool:
            expected = pool.submit(store.publish, "backtests", RUN, document(RUN))
            try:
                with engine.connect() as observer:
                    holder = observer.scalar(
                        text("""
                        SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND classid = 663420123
                        AND objid::bigint = (hashtext(:id)::bigint & 4294967295) AND granted LIMIT 1
                    """),
                        {"id": RUN},
                    )
                    assert holder
                    wait_until_blocked(observer, holder)
                assert not expected.done()
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=12)
            with pytest.raises(ValueError, match="无法再发布"):
                expected.result(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=12)
    assert child.returncode == -9
    assert store.exists("backtests", RUN)
    assert (store.root / "backtests" / RUN / "positions.parquet").exists() is file_present
    with worker_lock(engine):
        queue.recover()
    failed = client.get(PATH + "/lifecycle").json()
    assert failed["state"] == "purge_failed" and failed["purge"]["items"][0]["state"] == item_state
    assert queue.get(first["task_id"])["status"] == "interrupted"
    retry = purge_request(client, failed["version"])
    assert retry["purge_id"] == first["purge_id"] and retry["attempt"] == 2
    completed = execute(store, queue, retry["task_id"])
    assert completed["status"] == "succeeded", completed
    final = client.get(PATH + "/lifecycle").json()
    expected_outcome = "recovered_absent" if point == "after_unlink" else "deleted"
    assert final["state"] == "purged" and final["purge"]["items"][0]["outcome"] == expected_outcome
    assert len([entry for entry in final["audit"] if entry["action"] == "purge_file"]) == 1


@linux_only
def test_linux_handles_reject_a_nested_mount():

    # procfs is a different mount below the trusted root. No file I/O is
    # attempted after the kernel refuses the directory lookup.
    with pytest.raises(PurgeRejected, match="挂载"), PurgeDirectory(Path("/"), "proc").open():
        pytest.fail("The nested mount must not yield a directory handle")


@linux_only
def test_item_progress_does_not_repeat_completed_file_in_multi_item_adapter(engine, tmp_path, monkeypatch):

    store, queue, client = seed(tmp_path, engine)
    directory = store.root / "backtests" / RUN
    extra = directory / "z-synthetic-test-only"
    extra.write_bytes(b"second file used only by this execution adapter")
    first = purge_request(client, 1)
    assert queue.claim() == first["task_id"]
    with engine.begin() as connection:
        frozen = [
            dict(
                purge_id=first["purge_id"],
                name=file.name,
                state="pending",
                relative_path=file.relative_to(store.storage_root).as_posix(),
                size=file.stat().st_size,
                sha256=file_sha256(file),
                updated_at=func.now(),
            )
            for file in sorted(directory.iterdir())
        ]
        connection.execute(items.insert().values(frozen))
        connection.execute(plans.update().where(plans.c.run_id == RUN).values(sealed_at=func.now()))

    def continue_items(identifier):
        task = queue.get(identifier, private=True)
        with engine.connect() as connection:
            plan = purge_plan(connection, RUN)
            receipts = purge_progress(connection, RUN, plan=plan)["items"]
            connection.commit()
            with PurgeDirectory(store.storage_root, plan["binding"]["directory"]).open() as folder:
                backtest_purge._remove_items(connection, task, plan, folder, receipts)

    unlink = _RunDirectory.unlink

    def interrupt_second(self, name, identity):
        if name == extra.name:
            raise RuntimeError("injected interruption after second intent")
        unlink(self, name, identity)

    with monkeypatch.context() as interrupt:
        interrupt.setattr(_RunDirectory, "unlink", interrupt_second)
        with pytest.raises(RuntimeError, match="injected interruption"):
            continue_items(first["task_id"])
    queue.finish(first["task_id"], "interrupted")
    assert not (directory / "positions.parquet").exists() and extra.exists()
    current = client.get(PATH + "/lifecycle").json()
    assert [row["state"] for row in current["purge"]["items"]] == ["done", "removing"]
    second = purge_request(client, current["version"])
    assert queue.claim() == second["task_id"]
    continue_items(second["task_id"])
    final = client.get(PATH + "/lifecycle").json()
    assert [row["state"] for row in final["purge"]["items"]] == ["done", "done"]
    assert [row["outcome"] for row in final["purge"]["items"]] == ["deleted", "deleted"]
    assert [row["action"] for row in final["audit"]].count("purge_file") == 2
    assert not list(directory.iterdir())
