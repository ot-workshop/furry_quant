"""A saved expression and a built-in score one managed stock pool."""

import os
from copy import deepcopy

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from test_formula_library_postgres import post, ready
from test_postgres_runtime import engine as engine
from test_real_workflow import sample_market

from finance_quant.api import create_app
from finance_quant.application.task_worker import run_task
from finance_quant.application.tasks import TaskService
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import write_market_snapshot_files
from finance_quant.data.symbols import to_qlib
from finance_quant.persistence.market import MarketRepository
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.tasks import PgTaskStore

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")
TASKS = "/api/v1/research/tasks"
CODES = ["600000.SH", "000001.SZ", "600519.SH", "000002.SZ"]
SIGNAL = "2025-03-07"
ENTRY = "2025-03-10"
FORMULA = {"name": "开盘动量", "expression": "open / lag(open, 1) - 1"}


def publish_four_stocks(root):
    base, benchmark = sample_market()
    sessions = pd.bdate_range("2025-03-03", "2025-03-21")
    template = base.iloc[[0] * len(sessions)].reset_index(drop=True)
    market = []
    for index, code in enumerate(CODES):
        frame = template.copy()
        frame["date"] = sessions
        frame["instrument"] = to_qlib(code)
        frame["name"] = code
        frame["pe_ttm"] = frame["pe"]
        close = [10.0] * 4 + [[10.40, 10.10, 10.30, 10.20][index]]
        close.extend(10.0 + (0.02 + index * 0.007) * day for day in range(10))
        frame["close"] = close
        frame["open"] = close
        frame.loc[frame.date == SIGNAL, "open"] = [9.90, 10.35, 10.25, 10.15][index]
        frame["high"] = frame[["close", "open"]].max(axis=1)
        frame["low"] = frame[["close", "open"]].min(axis=1)
        market.append(frame)
    baseline = benchmark.iloc[[0] * len(sessions)].reset_index(drop=True)
    baseline["date"] = sessions
    leaf = root / "research" / "subsets" / "mixed-four"
    leaf.mkdir(parents=True)
    manifest = {
        "schema_version": "market-v2",
        "id": "mixed-four",
        "universe_type": "fixed_user_selection",
        "source": "synthetic-mixed-research",
        "is_synthetic": True,
        "start": "20250303",
        "end": "20250321",
        "codes": CODES,
        "benchmark": "000300.SH",
        "trading_days": len(sessions),
        "files": write_market_snapshot_files(
            leaf, pd.concat(market, ignore_index=True), baseline, pd.DataFrame({"date": sessions, "is_open": True})
        ),
    }
    atomic_json(leaf / "manifest.json", manifest)
    return leaf


@pytest.fixture
def mixed(engine, tmp_path, monkeypatch):
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    data, runs = tmp_path / "data", tmp_path / "runs"
    leaf = publish_four_stocks(data)
    queue = PgTaskStore(runs, engine=engine)
    store = PgResultStore(runs, engine=engine, storage_root=tmp_path)
    service = TaskService(runs, data, task_store=queue)
    client = TestClient(create_app(result_store=store, task_service=service), base_url="http://127.0.0.1")

    def execute(identifier):
        assert queue.claim() == identifier
        run_task(
            runs,
            data,
            identifier,
            task_store=queue,
            result_store_factory=lambda dataset: PgResultStore(
                runs, engine=engine, storage_root=tmp_path, dataset_id=dataset
            ),
            market_repository=MarketRepository(engine=engine),
            storage_root=tmp_path,
        )
        return queue.get(identifier)

    source = ready(post(client, "", FORMULA, "mixed-save"), 201)
    request = {
        "name": "55/45 四股",
        "data": {"mode": "snapshot", "snapshot_id": "mixed-four", "codes": CODES},
        "factors": [
            {"name": "momentum", "window": 2, "weight": 0.55},
            {"saved_formula": {"id": source["id"], "revision": 1}, "weight": 0.45},
        ],
        "backtest": {"start": ENTRY, "end": "2025-03-19", "topk": 1, "initial_cash": 100000},
        "evaluation": {"horizons": [1], "groups": 2, "min_cross_section": 3},
    }
    return client, queue, store, execute, leaf, source, request


def submit(client, request, key="mixed-fixture-submit"):
    return client.post(TASKS, json=request, headers={"Idempotency-Key": key})


def test_mixed_score_first_fill_and_frozen_retries(mixed):
    client, queue, store, execute, _, source, request = mixed
    created = ready(submit(client, request), 202)
    task_id = created["id"]
    field = next(item for item in created["request"]["factors"] if item.get("saved_formula"))
    assert field["saved_formula"]["formula_id"] == source["formula_id"]
    assert field["saved_formula"]["revision"] == 1
    assert "formula_version" not in field
    assert "bound_factors" not in created
    assert "manifest_sha256" in queue.get(task_id, private=True)["execution"]

    route = f"/{source['id']}"
    ready(post(client, route + "/edit", {**FORMULA, "expression": "close", "revision": 1}, "mixed-edit"))
    assert ready(submit(client, request), 202)["id"] == task_id
    assert submit(client, request, "mixed-fixture-new-key").status_code == 409
    changed = deepcopy(request)
    changed["factors"][0]["weight"] = 0.60
    changed["factors"][1]["weight"] = 0.40
    assert submit(client, changed).status_code == 409
    ready(post(client, route + "/remove", {"revision": 2}, "mixed-remove"))

    terminal = execute(task_id)
    assert terminal["status"] == "succeeded", terminal
    result = terminal["result"]
    factor_id = result["factor_run_id"]
    artifact = store.get("factors", factor_id)
    ordered = sorted((row for row in artifact["history"] if row["date"] == SIGNAL), key=lambda row: row["rank"])
    assert [row["instrument"] for row in ordered] == ["SH600519", "SH600000", "SZ000001", "SZ000002"]
    assert [row["composite"] for row in ordered] == pytest.approx([75, 66.25, 58.75, 50])
    assert ordered[0]["scores"][field["id"]] == pytest.approx(75)
    assert ordered[0]["contributions"][field["id"]] == pytest.approx(33.75)
    backtest = store.get("backtests", result["backtest_run_id"])
    evaluation = store.get("evaluations", result["evaluation_run_id"])
    assert backtest["metadata"]["provenance"]["factor_run_id"] == evaluation["metadata"]["factor_run_id"] == factor_id
    first = backtest["trades"][0]
    assert (first["date"], first["instrument"], first["side"]) == (ENTRY, "SH600519", "buy")
    assert ready(submit(client, request), 202) == terminal


def test_mixed_projects_and_reuses_only_the_selected_stocks(mixed):
    client, _, store, execute, _, source, request = mixed
    request["data"]["codes"] = CODES[:3]
    route = f"/{source['id']}/edit"
    updated = ready(post(client, route, {**FORMULA, "name": "动量", "revision": 1}, "mixed-rename"))
    request["factors"][1]["saved_formula"]["revision"] = updated["revision"]
    for key in ("mixed-subset-first", "mixed-subset-cached"):
        task = execute(ready(submit(client, request, key), 202)["id"])
        assert task["status"] == "succeeded", task
        artifact = store.get("factors", task["result"]["factor_run_id"])
        assert {row["instrument"] for row in artifact["history"]} == {to_qlib(code) for code in CODES[:3]}
        descriptors = artifact["metadata"]["factor_definitions"]
        assert descriptors["momentum"]["label"] == "动量"
        assert [item["label"] for item in descriptors.values() if "saved_formula" in item] == ["动量 · 第 2 版"]


def test_mixed_rejects_change_to_parent_after_queueing(mixed):
    client, _, _, execute, leaf, _, request = mixed
    created = ready(submit(client, request), 202)
    manifest = leaf / "manifest.json"
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    task = execute(created["id"])
    assert task["status"] == "failed", task
    assert "排队期间" in str(task["error"])


@pytest.mark.parametrize("case", ("filters", "warehouse", "field", "warmup", "duplicate", "weight", "inline"))
def test_mixed_public_request_rejects_unsupported_or_invalid_inputs(mixed, case):
    client, queue, _, _, _, source, request = mixed
    if case == "filters":
        request["data"]["filters"] = {}
    elif case == "warehouse":
        request["data"]["mode"] = "market_warehouse"
    elif case == "field":
        edited = ready(
            post(client, f"/{source['id']}/edit", {**FORMULA, "expression": "amount", "revision": 1}, "missing-field")
        )
        request["factors"][1]["saved_formula"]["revision"] = edited["revision"]
    elif case == "warmup":
        request["backtest"]["start"] = "2025-03-05"
    elif case == "duplicate":
        request["factors"][0] = deepcopy(request["factors"][1])
        request["factors"][0]["weight"] = 0.55
    elif case == "weight":
        request["factors"][0]["weight"] = 0.20
    else:
        request["factors"][1]["saved_formula"]["expression"] = "close"
    reply = submit(client, request)
    assert reply.status_code == 422, reply.text
    if case == "field":
        assert "amount" in reply.json()["detail"]
    assert queue.list()["total"] == 0
