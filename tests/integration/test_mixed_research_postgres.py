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


def publish_four_stocks(root, *, codes=CODES, identifier="mixed-four", slope_step=0.0):
    base, benchmark = sample_market()
    sessions = pd.bdate_range("2025-03-03", "2025-03-21")
    template = base.iloc[[0] * len(sessions)].reset_index(drop=True)
    market = []
    for offset, code in enumerate(codes):
        index = offset % 4
        frame = template.copy()
        frame["date"] = sessions
        frame["instrument"] = to_qlib(code)
        frame["name"] = code
        frame["pe_ttm"] = frame["pe"]
        close = [10.0] * 4 + [[10.40, 10.10, 10.30, 10.20][index]]
        close.extend(10.0 + (0.02 + index * 0.007 + slope_step * offset) * day for day in range(10))
        frame["close"] = close
        frame["open"] = close
        frame.loc[frame.date == SIGNAL, "open"] = [9.90, 10.35, 10.25, 10.15][index]
        frame["high"] = frame[["close", "open"]].max(axis=1)
        frame["low"] = frame[["close", "open"]].min(axis=1)
        market.append(frame)
    baseline = benchmark.iloc[[0] * len(sessions)].reset_index(drop=True)
    baseline["date"] = sessions
    leaf = root / "research" / "subsets" / identifier
    leaf.mkdir(parents=True)
    manifest = {
        "schema_version": "market-v2",
        "id": identifier,
        "universe_type": "fixed_user_selection",
        "source": "synthetic-mixed-research",
        "is_synthetic": True,
        "start": "20250303",
        "end": "20250321",
        "codes": codes,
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


@pytest.mark.parametrize("case", ("invalid_filters", "warehouse", "field", "warmup", "duplicate", "weight", "inline"))
def test_mixed_public_request_rejects_unsupported_or_invalid_inputs(mixed, case):
    client, queue, _, _, _, source, request = mixed
    if case == "invalid_filters":
        request["data"]["filters"] = {"boards": []}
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


def test_research_capabilities_match_filtered_submission(mixed):
    client, queue, _, _, _, _, request = mixed
    options = ready(client.get("/api/v1/research/options"))
    caps = options["capabilities"]
    assert caps["snapshot"]["early_allocation"] is None
    assert caps["filtered"]["saved_formulas"] is None
    assert caps["warehouse"]["saved_formulas"] is None
    assert caps["warehouse"]["early_allocation"] == caps["filtered"]["early_allocation"]
    request["data"]["filters"] = {"boards": ["main"], "exclude_st": False, "min_listing_days": 0}
    request["allocation"] = {"frequency": "weekly", "weight_start": "2025-03-03", "rules": {"minimum_common_stocks": 2}}
    rejected = submit(client, request, "early-filtered")
    assert rejected.status_code == 422 and rejected.json()["detail"] == caps["filtered"]["early_allocation"]
    assert queue.list()["total"] == 0


def test_saved_formula_with_daily_board_filter(mixed, tmp_path):
    client, _, store, execute, _, source, request = mixed
    codes = [*CODES, "688001.SH"]
    publish_four_stocks(tmp_path / "data", codes=codes, identifier="mixed-board")
    request["data"].update(
        snapshot_id="mixed-board", codes=codes, filters={"boards": ["main"], "exclude_st": False, "min_listing_days": 0}
    )
    unsupported = submit(client, request, "unsupported-board")
    assert unsupported.status_code == 422 and "688001.SH" in unsupported.text
    codes = [*CODES, "300001.SZ"]
    publish_four_stocks(tmp_path / "data", codes=codes, identifier="mixed-chinext")
    request["data"].update(snapshot_id="mixed-chinext", codes=codes)
    request["backtest"]["risk_free_rate"] = 0.043
    task = ready(submit(client, request), 202)
    finished = execute(task["id"])
    assert finished["status"] == "succeeded", finished
    key = "saved_formula_" + source["id"].removeprefix("saved-formula-")
    factors = store.get("factors", finished["result"]["factor_run_id"])
    assert factors["metadata"]["factor_definitions"][key]["saved_formula"]["expression"] == FORMULA["expression"]
    assert {r["instrument"] for r in factors["history"]} == {to_qlib(code) for code in CODES}
    account = store.get("backtests", finished["result"]["backtest_run_id"])
    assert account["trades"] and all(t["instrument"] != "SZ300001" for t in account["trades"])
    assert account["performance"]["methodology"]["annual_risk_free_rate"] == 0.043


def test_dynamic_saved_formula_pins_limits_and_one_native_account(mixed, factor_computations):
    calls = factor_computations
    client, _, store, execute, _, source, request = mixed
    key = "saved_formula_" + source["id"].removeprefix("saved-formula-")
    request["allocation"] = {
        "frequency": "daily",
        "limits": {
            "momentum": {"minimum": 0.4, "maximum": 0.7},
            key: {"minimum": 0.3, "maximum": 0.6, "frequency": "weekly"},
        },
        "rules": {"window_sessions": 8, "minimum_common_days": 2, "minimum_common_stocks": 3},
    }
    created = ready(submit(client, request), 202)
    assert calls == []
    task = execute(created["id"])
    assert task["status"] == "succeeded", (task.get("error"), task.get("failure"))
    assert len(calls) == 1 and calls[0] > 0
    result = task["result"]
    account = store.get("backtests", result["backtest_run_id"])
    detail = ready(client.get("/api/v1/backtests/" + result["backtest_run_id"]))
    periods = detail["allocation"]["periods"]
    (origin,) = ready(client.get("/api/v1/backtests/" + result["backtest_run_id"] + "/research-sources"))["items"]
    assert origin["request"] == created["request"] and origin["task_id"] == created["id"]
    assert periods[0]["weights"] == {"momentum": 0.55, key: 0.45}
    assert periods[1]["due"] == ["momentum"]
    assert periods[1]["weights"] == periods[0]["weights"]
    assert account["trades"][0]["instrument"] == "SH600519"
    assert "dynamic_weight_variants" not in account
    assert store.get("evaluations", result["evaluation_run_id"])["metadata"]["factor_run_id"] == result["factor_run_id"]
    assert ready(submit(client, request), 202) == task


def test_published_snapshot_bounds_the_single_account_pool(mixed, tmp_path):
    client, _, store, execute, _, _, request = mixed
    codes = [f"{600000 + i}.SH" for i in range(100)]
    publish_four_stocks(tmp_path / "data", codes=codes, identifier="mixed-hundred")
    request["data"].update(snapshot_id="mixed-hundred", codes=codes)
    request["allocation"] = {"frequency": "weekly", "rules": {"window_sessions": 8, "minimum_common_days": 2}}
    outside = deepcopy(request)
    outside["data"]["codes"][-1] = "600999.SH"
    assert submit(client, outside, "outside-pool").status_code == 422
    created = ready(submit(client, request, "hundred-formula-research"), 202)
    assert created["request"]["data"]["codes"] == codes
    task = execute(created["id"])
    assert task["status"] == "succeeded", task.get("error")
    history = store.get("factors", task["result"]["factor_run_id"])["history"]
    assert {r["instrument"] for r in history if r["date"] == SIGNAL} == {to_qlib(c) for c in codes}


@pytest.mark.parametrize("filtered", [False, True])
@pytest.mark.parametrize("paired", [False, True])
def test_frozen_formula_and_dynamic_comparison_use_separate_native_accounts(mixed, tmp_path, paired, filtered):
    client, _, store, execute, _, source, request = mixed
    codes = [f"{600000 + i}.SH" for i in range(100)]
    publish_four_stocks(tmp_path / "data", codes=codes, identifier="comparison-100")
    request["data"].update(snapshot_id="comparison-100", codes=codes)
    if filtered:
        request["data"]["filters"] = {"exclude_st": False, "min_listing_days": 0, "boards": ["main"]}
    factors = request.pop("factors")
    request["backtest"] = {"topk": 2, "n_drop": 1, "initial_cash": 100000}
    formula_key = "saved_formula_" + source["id"].removeprefix("saved-formula-")
    policy = {
        "frequency": "daily",
        "rules": {"window_sessions": 6, "minimum_common_days": 2, "maximum_change": 0.08, "minimum_common_stocks": 80},
        "limits": {"momentum": {"minimum": 0.35, "maximum": 0.70}, formula_key: {"minimum": 0.30, "maximum": 0.65}},
    }
    candidates = [
        {"id": "dynamic", "name": "动态", "factors": factors, "allocation": policy},
        {"id": "static", "name": "固定", "factors": factors},
    ]
    request["plan"] = {
        "candidates": candidates,
        "periods": {
            "train": {"start": ENTRY, "end": "2025-03-17"},
            "validation": {"start": "2025-03-18", "end": "2025-03-21"},
        },
    }
    if paired:
        request["plan"].update(
            comparison={"baseline_id": "static", "sample_mode": "common"},
            periods={"analysis": {"start": ENTRY, "end": "2025-03-21"}},
        )

    def send(body, key="compare-frozen-100"):
        return client.post("/api/v1/research/experiments", json=body, headers={"Idempotency-Key": key})

    invalid = deepcopy(request)
    invalid["plan"]["candidates"][0]["factors"][1]["expression"] = "close"
    assert send(invalid, "inline-not-allowed").status_code == 422
    invalid = deepcopy(request)
    invalid["data"]["codes"][-1] = "600999.SH"
    assert send(invalid, "out-of-pool").status_code == 422
    created = ready(send(request), 202)
    pinned = created["request"]["plan"]["candidates"][0]["factors"]
    assert all("formula_version" not in spec for spec in pinned)
    assert next(spec["saved_formula"] for spec in pinned if "saved_formula" in spec)["revision"] == 1
    ready(post(client, f"/{source['id']}/edit", {**FORMULA, "expression": "close", "revision": 1}, "compare-edit"))
    assert ready(send(request), 202)["id"] == created["id"]
    assert send(request, "compare-stale-reference").status_code == 409
    task = execute(created["id"])
    assert task["status"] == "succeeded", (task.get("error"), task.get("failure"))
    result = store.get("experiments", task["result"]["experiment_run_id"])
    assert len(result["shared_parameters"]["codes"]) == 100
    assert len(result["rows"]) == (4 if paired else 3)
    if not paired:
        tests = [row for row in result["rows"] if row["period"] == "validation"]
        assert len(tests) == 1 and tests[0]["candidate_id"] == result["selection"]["candidate_id"]
    first_runs = {}
    for row in result["rows"]:
        account = store.get("backtests", row["backtest_run_id"])
        sources = ready(client.get("/api/v1/backtests/" + row["backtest_run_id"] + "/research-sources"))["items"]
        exact = next(
            item
            for item in sources
            if item["task_id"] == created["id"] and item.get("common") == (row.get("sample") == "common")
        )
        restored = exact["request"]
        assert restored["backtest"]["start"] == request["plan"]["periods"][row["period"]]["start"]
        assert ("allocation" in restored) == (row["candidate_id"] == "dynamic")
        assert restored["factors"][1]["saved_formula"]["revision"] == 1
        assert row["factor_run_id"] == account["metadata"]["factor_run_id"]
        assert account["trades"]
        assert row["metrics"]["total_return"] == pytest.approx(account["equity"][-1]["equity"] - 1)
        meta = store.get("factors", row["factor_run_id"], hydrate=False)["metadata"]
        assert meta["factor_definitions"][formula_key]["saved_formula"]["expression"] == FORMULA["expression"]
        if row["period"] in ("train", "analysis") and row.get("sample", "independent") == "independent":
            first_runs[row["candidate_id"]] = row["backtest_run_id"]
        if row["candidate_id"] == "static":
            assert "allocation" not in account["metadata"]
            continue
        schedule = account["metadata"]["allocation"]["periods"]
        assert len(schedule) == row["trading_days"]
        assert all(0.30 <= d["weights"][formula_key] <= 0.65 for d in schedule)
        if row["period"] == "validation":
            assert all(
                d["training_evidence_cutoff_at"][:10] < d["signal_date"] < d["first_execution"] for d in schedule
            )
        if paired and row["sample"] == "common":
            assert any(d["valid_signal_days"] >= 2 for d in schedule)
    assert len(set(first_runs.values())) == 2


def test_formula_library_preview_and_research_accept_full_hundred_stock_snapshot(mixed, tmp_path):
    client, _, store, execute, _, source, _ = mixed
    codes = [f"{600000 + i}.SH" for i in range(100)]
    publish_four_stocks(tmp_path / "data", codes=codes, identifier="library-100")
    preview = ready(
        post(client, "/preview", {"expression": FORMULA["expression"], "snapshot_id": "library-100"}, "large-preview"),
        202,
    )
    task = execute(preview["id"])
    assert task["status"] == "succeeded", task.get("error")
    assert len(task["result"]["formula_preview"]["rows"]) > 0
    run = ready(
        post(
            client,
            f"/{source['id']}/run",
            {"revision": 1, "snapshot_id": "library-100", "backtest": {"start": ENTRY, "end": "2025-03-21", "topk": 3}},
            "large-library-run",
        ),
        202,
    )
    task = execute(run["id"])
    assert task["status"] == "succeeded", task.get("error")
    factors = store.get("factors", task["result"]["factor_run_id"])
    assert {row["instrument"] for row in factors["history"] if row["date"] == SIGNAL} == {
        to_qlib(code) for code in codes
    }
    assert store.get("backtests", task["result"]["backtest_run_id"])["trades"]
