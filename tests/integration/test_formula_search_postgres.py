"""Registered synthetic search through HTTP, real queue, child process and recovery."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient
from filelock import Timeout
from sqlalchemy import func, select
from test_formula_library_postgres import post, ready

from finance_quant import backup, server
from finance_quant.application.formula_search import search_store
from finance_quant.application.formula_search_sample import SAMPLE_ID, install_sample, snapshot_leaf
from finance_quant.application.rolling_validation import plan_rolling, run_rolling
from finance_quant.checksums import canonical_json_sha256
from finance_quant.persistence import database
from finance_quant.persistence import tasks as task_persistence
from finance_quant.persistence.maintenance import write_gate
from finance_quant.persistence.schema import formula_revision, research_run
from finance_quant.persistence.tasks import PgTaskStore, worker_lock
from finance_quant.storage import ResultStore

TASKS = "/api/v1/research/tasks"
FORMULAS = "/api/v1/formulas"
SEARCH = {"sample_id": SAMPLE_ID}


def service(monkeypatch, root, engine, *, migrate=False):
    monkeypatch.setattr(server, "make_engine", lambda: engine)
    monkeypatch.setattr(database, "make_engine", lambda: engine)
    if migrate:
        server.migrate()
    monkeypatch.setenv("FINANCE_QUANT_INDUSTRY_ROOT", str(root / "data" / "industries" / "official-tushare"))
    monkeypatch.setenv("FINANCE_QUANT_BENCHMARK_ROOT", str(root / "data" / "benchmarks" / "official-tushare"))
    monkeypatch.setenv("STORAGE_ROOT", str(root))
    monkeypatch.setenv("POSTGRES_DB", engine.url.database)
    for variable in ("FINANCE_QUANT_RUNS", "FINANCE_QUANT_DATA", "FINANCE_QUANT_QUOTA_DB", "ALLOWED_ORIGINS"):
        monkeypatch.delenv(variable, raising=False)
    root, runs, data = server.paths()
    client = TestClient(server.create_http_app(), base_url="http://127.0.0.1")
    return client, runs, data


def drain(engine, root, runs, data):
    stop = threading.Event()

    class Queue(PgTaskStore):
        def claim(self, worker_id=None):
            identifier = super().claim(worker_id)
            if identifier is None:
                stop.set()
            return identifier

    with worker_lock(engine) as connection:
        server.consume(Queue(runs, engine=engine), root, runs, data, stop, connection)


def task_detail(client, task):
    return ready(client.get(f"{TASKS}/{task['id']}"))


def database_count(engine, table):
    with engine.connect() as conn:
        return conn.scalar(select(func.count()).select_from(table))


@pytest.fixture
def workdir(tmp_path_factory):
    return tmp_path_factory.mktemp("fs")


def test_real_search_preview_save_and_restore(empty_databases, workdir, monkeypatch):
    tmp_path = workdir
    engine, restore_engine = empty_databases
    root = tmp_path / "s"
    client, runs, data = service(monkeypatch, root, engine, migrate=True)
    options_path = FORMULAS + "/search/options"
    assert ready(client.get(options_path))["samples"] == []
    assert post(client, "/search", SEARCH, "uninstalled").status_code == 422
    assert post(client, "/search", {"sample_id": "real-market"}, "foreign").status_code == 422
    assert post(client, "/search", {**SEARCH, "trial_budget": 40}, "overrides").status_code == 422
    assert ready(client.get(TASKS))["total"] == 0
    assert not (runs / "formula-search").exists()
    sample = install_sample(data)
    with pytest.raises(FileExistsError):
        install_sample(data)
    options = ready(client.get(options_path))
    assert options["available"] and options["samples"][0]["sessions"] == 40
    with write_gate(engine, exclusive=True):
        assert post(client, "/search", SEARCH, "maintenance").status_code == 409

    original_open = Path.open
    with monkeypatch.context() as bounded:

        def no_prices(path, *args, **kwargs):
            assert path.suffix != ".parquet", "admission must not read quotes"
            return original_open(path, *args, **kwargs)

        bounded.setattr(Path, "open", no_prices)
        with ThreadPoolExecutor(max_workers=4) as group:
            replies = list(group.map(lambda _: post(client, "/search", SEARCH, "shared"), range(4)))
        tasks = [ready(reply, 202) for reply in replies]
        search = tasks[0]
        assert {task["id"] for task in tasks} == {search["id"]}
        with ThreadPoolExecutor(max_workers=2) as group:
            blocked = list(group.map(lambda index: post(client, "/search", SEARCH, f"in-flight-{index}"), range(2)))
        assert [reply.status_code for reply in blocked] == [409, 409]

    source_ref = {"search_task_id": search["id"], "formula_id": "formula-unknown"}
    assert post(client, "/preview", source_ref, "before-search").status_code == 409
    drain(engine, root, runs, data)
    completed = task_detail(client, search)
    assert completed["status"] == "succeeded", completed
    outcome = completed["result"]["formula_search"]
    assert outcome["sample"] == options["samples"][0]
    assert outcome["outcome"] == "complete" and 0 < outcome["elapsed_seconds"] < 60
    assert outcome["completed_trials"] == 12 and outcome["unexecuted_trials"] == 0
    assert len(outcome["candidates"]) == 6
    assert {item["reason"] for item in outcome["enumeration"] if item["status"] == "rejected"} == {
        "duplicate_formula",
        "window_not_allowlisted",
    }
    by_id = {c["formula_id"]: c for c in outcome["candidates"]}
    winners = [by_id[fold["validation_result"]["winner"]] for fold in outcome["folds"]]
    assert [(item["template"], item["window"]) for item in winners] == [("momentum", 3), ("momentum", 2)]
    for index, winner in enumerate(winners):
        assert winner["folds"][index]["common_valid_dates"] == 4
        assert winner["folds"][index]["mean_rank_ic"] == pytest.approx((0.225, 0.450)[index])
    local = ResultStore(tmp_path / "l")
    rolling_id = plan_rolling(sample / "plan.json", store=local, data_root=sample, templates=True)["rolling_id"]
    assert rolling_id == outcome["rolling_id"]
    offline = run_rolling(rolling_id, store=local, data_root=sample)
    assert all(offline[key] == outcome[key] for key in ("selection_sha256", "trials_sha256", "result_sha256"))
    primary = search_store(runs, search["id"])
    rebuilt = run_rolling(rolling_id, store=primary, data_root=sample, output=tmp_path / "rep")
    assert rebuilt == primary.get("experiments", rolling_id)

    source_ref["formula_id"] = winners[0]["formula_id"]
    assert post(client, "/preview", {**source_ref, "expression": "close"}, "tamper").status_code == 422
    assert post(client, "/preview", {**source_ref, "formula_id": "missing"}, "invalid-id").status_code == 422
    preview = ready(post(client, "/preview", source_ref, "preview"), 202)
    save = {"name": "Three-day momentum", **source_ref, "preview_task_id": preview["id"]}
    assert post(client, "", save, "save").status_code == 409
    drain(engine, root, runs, data)
    preview_done = task_detail(client, preview)
    assert preview_done["status"] == "succeeded", preview_done
    result = preview_done["result"]["formula_preview"]
    assert len(result["rows"]) == 20 and result["source"]["trials_sha256"] == outcome["trials_sha256"]
    row = result["rows"][0]
    assert row["date"] == "2025-08-19" and row["instrument"] == "SH600000" and row["reason"] is None
    assert row["value"] == pytest.approx((11.11 / 10.72) - 1)
    assert ready(client.get(FORMULAS)) == {"items": []}
    assert database_count(engine, research_run) == 0 and database_count(engine, formula_revision) == 0
    assert post(client, "", {**save, "preview_task_id": search["id"]}, "unrelated").status_code == 409
    assert post(client, "", {**save, "source": "template"}, "self-report").status_code == 422
    with ThreadPoolExecutor(max_workers=2) as group:
        versions = [ready(reply, 201) for reply in group.map(lambda _: post(client, "", save, "save"), range(2))]
    saved = versions[0]
    assert versions[1] == saved and saved["revision"] == 1 and saved["source"] == "template"
    assert database_count(engine, formula_revision) == 1
    assert saved["template_source"] == {**result["source"], "preview_task_id": preview["id"]}

    path = f"/{saved['id']}"
    renamed = ready(
        post(
            client,
            path + "/edit",
            {
                "name": "renamed",
                "expression": saved["expression"],
                "revision": 1,
            },
            "rename",
        )
    )
    edited = ready(
        post(
            client,
            path + "/edit",
            {
                "name": "updated",
                "expression": "close",
                "revision": 2,
            },
            "edit",
        )
    )
    assert renamed["template_source"] == saved["template_source"] and renamed["source"] == "template"
    assert edited["source"] == "manual" and "template_source" not in edited
    assert ready(post(client, "", save, "save"), 201) == saved
    assert post(client, "", {**save, "name": "new intent"}, "save").status_code == 409

    duplicate = {"name": "rediscovered", "expression": "(close)", "source": "model"}
    assert ready(post(client, "", duplicate, "rediscovery"), 201) == edited
    versions_before = ready(client.get(FORMULAS + path))["versions"]
    assert versions_before[0]["discoveries"][0]["source"] == "model"
    assert versions_before[1:] == [renamed, saved]

    backup_dir = tmp_path / "b"
    archived = backup.create(backup_dir, root=root, engine=engine)
    assert "data/formula-search/" + SAMPLE_ID + "/availability.json" in archived["files"]
    assert any(name.endswith("/trials.json") and search["id"] in name for name in archived["files"])
    backup.verify(backup_dir)
    restored = tmp_path / "r"
    backup.restore(backup_dir, root=restored, engine=restore_engine)
    restored_client, restored_runs, restored_data = service(monkeypatch, restored, restore_engine)
    assert task_detail(restored_client, search) == completed
    assert task_detail(restored_client, preview) == preview_done
    assert ready(restored_client.get(FORMULAS + path))["versions"] == versions_before
    assert ready(post(restored_client, "", duplicate, "rediscovery"), 201) == edited
    again = ready(post(restored_client, "/preview", source_ref, "after-restore"), 202)
    drain(restore_engine, restored, restored_runs, restored_data)
    assert task_detail(restored_client, again)["result"] == preview_done["result"]


def test_sample_changes_timeout_and_no_comparable_results(empty_databases, workdir, monkeypatch):
    tmp_path = workdir
    engine, _ = empty_databases
    root = tmp_path / "s"
    client, runs, data = service(monkeypatch, root, engine, migrate=True)
    sample = install_sample(data)
    search = ready(post(client, "/search", SEARCH, "changed"), 202)
    market = sample / snapshot_leaf() / "market.parquet"
    original = market.read_bytes()
    market.write_bytes(original + b"changed")
    drain(engine, root, runs, data)
    failed = task_detail(client, search)
    assert failed["status"] == "failed" and failed["error_details"]["stage"] == "prepare"
    assert failed["result"]["formula_search"]["candidates"] == []
    assert ready(post(client, "/search", SEARCH, "changed"), 202)["id"] == search["id"]
    assert post(client, "/search", {"sample_id": "changed"}, "changed").status_code == 409
    market.write_bytes(original)

    evidence = sample / "availability.json"
    search = ready(post(client, "/search", SEARCH, "evidence"), 202)
    original_evidence = evidence.read_bytes()
    evidence.write_bytes(original_evidence + b" ")
    assert not ready(client.get(FORMULAS + "/search/options"))["available"]
    drain(engine, root, runs, data)
    assert task_detail(client, search)["status"] == "failed"
    assert ready(post(client, "/search", SEARCH, "evidence"), 202)["id"] == search["id"]
    evidence.write_bytes(original_evidence)

    timed = ready(post(client, "/search", SEARCH, "deadline"), 202)
    # Inject only the validation computation in an actual child. All 12 training slots
    # must already be durable when the supervisor reaches its configured hard deadline.
    script = tmp_path / "delayed.py"
    script.write_text(
        "import time\nfrom finance_quant.application import rolling_validation, task_worker\n"
        "rolling_validation._test_fold = lambda *args: time.sleep(90)\n"
        "task_worker.main()\n",
        encoding="utf-8",
    )
    popen = subprocess.Popen
    with monkeypatch.context() as delayed:
        delayed.setattr(
            server.subprocess, "Popen", lambda cmd, **kw: popen([sys.executable, str(script), *cmd[3:]], **kw)
        )
        drain(engine, root, runs, data)
    expired = task_detail(client, timed)
    assert expired["status"] == "failed" and expired["error_details"]["code"] == "formula_search_timeout"
    assert expired["error_details"]["stage"] == "backtest"
    partial = expired["result"]["formula_search"]
    assert 59.5 <= partial["elapsed_seconds"] < 65
    assert partial["completed_trials"] == 12 and partial["trials_sha256"]
    assert not any(item["can_preview"] for item in partial["candidates"])
    assert post(client, "/preview", {"search_task_id": timed["id"], "formula_id": "any"}, "expired").status_code == 409

    script.write_text(
        "from finance_quant.application import rolling_validation, task_worker\n"
        "rolling_validation._candidate_scores = lambda *args: {}\n"
        "task_worker.main()\n",
        encoding="utf-8",
    )
    empty = ready(post(client, "/search", SEARCH, "no-samples"), 202)
    with monkeypatch.context() as no_scores:
        no_scores.setattr(
            server.subprocess, "Popen", lambda cmd, **kw: popen([sys.executable, str(script), *cmd[3:]], **kw)
        )
        drain(engine, root, runs, data)
    done = task_detail(client, empty)
    assert done["status"] == "succeeded", done
    assert done["result"]["formula_search"]["outcome"] == "no_comparable_candidates"
    assert all(not row["can_preview"] for row in done["result"]["formula_search"]["candidates"])
    assert database_count(engine, formula_revision) == database_count(engine, research_run) == 0


def test_restart_reads_interrupted_search_ledger(empty_databases, workdir, monkeypatch):
    engine, _ = empty_databases
    root = workdir / "s"
    client, runs, data = service(monkeypatch, root, engine, migrate=True)
    install_sample(data)
    task = ready(post(client, "/search", SEARCH, "restart"), 202)
    queue = PgTaskStore(runs, engine=engine)
    marker = workdir / "sealed"
    script = workdir / "interrupted.py"
    script.write_text(
        "import time\nfrom pathlib import Path\n"
        "from finance_quant.application import rolling_validation, task_worker\n"
        "def validation_stage(*args):\n"
        f"    Path({str(marker)!r}).touch()\n"
        "    time.sleep(90)\n"
        "rolling_validation._test_fold = validation_stage\n"
        "task_worker.main()\n",
        encoding="utf-8",
    )
    with worker_lock(engine):
        assert queue.claim() == task["id"]
        command = [
            sys.executable,
            str(script),
            "--runs-root",
            str(runs),
            "--data-root",
            str(data),
            "--task-id",
            task["id"],
            "--storage-root",
            str(root),
        ]
        with (workdir / "child.log").open("wb") as log:
            child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = monotonic() + 40
                while not marker.exists() and child.poll() is None and monotonic() < deadline:
                    sleep(0.05)
                assert marker.exists(), "Worker did not reach the validation_stage stage"
                assert task_detail(client, task)["stage"] == "backtest"
                with monkeypatch.context() as nonblocking:
                    nonblocking.setattr(task_persistence, "FORMULA_SEARCH_SECONDS", 0)
                    with pytest.raises(Timeout):
                        queue.recover()
                assert task_detail(client, task)["status"] == "running"
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=10)

    store = search_store(runs, task["id"])
    rolling_id = json.loads((store.root / "search.json").read_text(encoding="utf-8"))["rolling_id"]
    digest = canonical_json_sha256(store.read_experiment_record(rolling_id, "trials"))

    with worker_lock(engine):
        queue.recover()
    interrupted = task_detail(client, task)
    assert interrupted["status"] == "interrupted"
    assert interrupted["error_details"]["code"] == "formula_search_worker_restarted"
    assert interrupted["error_details"]["stage"] == "backtest"
    journal = interrupted["result"]["formula_search"]
    assert journal["rolling_id"] == rolling_id and journal["trials_sha256"] == digest
    assert journal["outcome"] == "incomplete" and journal["completed_trials"] == 12
    assert journal["unexecuted_trials"] == journal["interrupted_trials"] == 0
    assert journal["elapsed_seconds"] is None
    assert len(journal["candidates"]) == 6 and not any(row["can_preview"] for row in journal["candidates"])
    chosen = {"search_task_id": task["id"], "formula_id": journal["candidates"][0]["formula_id"]}
    assert post(client, "/preview", chosen, "recovered-preview").status_code == 409
    assert (
        post(client, "", {**chosen, "name": "Unsealed", "preview_task_id": task["id"]}, "recovered-save").status_code
        == 409
    )
    assert ready(post(client, "/search", SEARCH, "restart"), 202) == interrupted

    next_task = ready(post(client, "/search", SEARCH, "after-restart"), 202)
    with worker_lock(engine):
        assert queue.claim() == next_task["id"]
        queue.recover()
        queue.recover()
    assert task_detail(client, task) == interrupted
    early = task_detail(client, next_task)
    assert early["status"] == "interrupted" and early["error_details"]["stage"] == "prepare"
    assert early["result"]["formula_search"]["completed_trials"] == 0
    assert early["result"]["formula_search"]["unexecuted_trials"] == 12
