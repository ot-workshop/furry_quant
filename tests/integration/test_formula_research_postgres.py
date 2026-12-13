"""Exact version / evaluation / task links use the published Qlib artifacts and never rerun them."""

import os

import pytest
from test_backtest_lifecycle_postgres import mutate
from test_formula_library_postgres import ORIGINAL, URL, post, ready
from test_formula_library_postgres import formula_sample_id as formula_sample_id
from test_formula_library_postgres import library as library
from test_mixed_research_postgres import FORMULA, submit
from test_mixed_research_postgres import mixed as mixed
from test_postgres_runtime import engine as engine
from test_warehouse_formulas_postgres import INDEX, MARKET, warehouse_request

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")


def report(client, source, revision=1, status=200):
    return ready(client.get(f"{URL}/{source['id']}/revisions/{revision}/research"), status)


def test_library_account_exact_revision_read_only_and_hidden(library):
    client, queue, results, execute, _ = library
    saved = ready(post(client, "", ORIGINAL, "first"), 201)
    path = "/" + saved["id"]
    body = {
        "revision": 1,
        "snapshot_id": "formula-sample",
        "backtest": {"start": "2025-01-08", "end": "2025-01-14", "topk": 1},
    }
    created = ready(post(client, path + "/run", body, "run"), 202)
    pending = report(client, saved)
    assert pending["evaluations"] == [] and pending["tasks"][0]["id"] == created["id"]
    assert pending["fields"][0]["field"] == "adjusted_close" and "2 个交易日" in pending["meaning"]
    renamed = ready(post(client, path + "/edit", {**ORIGINAL, "name": "重命名", "revision": 1}, "rename"))
    assert renamed["formula_id"] == saved["formula_id"]
    result = execute(created["id"])
    digest = results.digest("evaluations", result["evaluation_run_id"])
    account_id = result["backtest_run_id"]
    expected = results.get("backtests", account_id)
    total = queue.list()["total"]
    current = report(client, saved)
    (record,) = current["evaluations"]
    assert record["id"] == result["evaluation_run_id"]
    assert record["factor_key"] == "manual_formula" and record["single"]
    (use,) = record["uses"]
    assert use["account"]["id"] == account_id and use["account"]["filled"]
    assert use["account"]["net"] == expected["summary"]["metrics"]["total_return"]
    assert report(client, saved, 2)["evaluations"] == []
    assert report(client, saved, 2)["tasks"] == []
    assert report(client, saved) == current
    assert digest == results.digest("evaluations", result["evaluation_run_id"])
    assert total == queue.list()["total"]
    ready(mutate(client, "hide", 0, account_id))
    hidden = report(client, saved)
    assert hidden["evaluations"][0]["uses"][0]["account"] is None
    assert account_id not in str(hidden)
    ready(post(client, path + "/remove", {"revision": 2}, "remove"))
    assert report(client, saved)["evaluations"] == hidden["evaluations"]
    report(client, saved, 3, 404)
    report(client, saved, 42, 404)


def test_mixed_version_reuses_evaluation_but_not_account_metrics(mixed):
    client, _, store, execute, _, source, request = mixed
    request["evaluation"]["horizons"] = [1, 3]
    ids = {}
    for cost in (0.001, 0.02):
        request["backtest"]["open_cost"] = cost
        job = execute(ready(submit(client, request, f"formula-cost-{int(cost * 10000)}"), 202)["id"])
        assert job["status"] == "succeeded", job.get("error")
        ids[job["id"]] = job["result"]["backtest_run_id"]
    data = report(client, source)
    (record,) = data["evaluations"]
    assert not record["single"] and record["horizons"] == [1, 3]
    assert record["factor_key"] == "saved_formula_" + source["id"].removeprefix("saved-formula-")
    assert {u["task_id"]: u["account"]["id"] for u in record["uses"]} == ids
    assert len({u["account"]["net"] for u in record["uses"]}) == 2
    for row in record["uses"]:
        actual = store.get("backtests", row["account"]["id"])
        assert row["account"]["net"] == pytest.approx(actual["equity"][-1]["equity"] - 1)
    saved = store.get("evaluations", record["id"])
    assert saved["factors"][record["factor_key"]]["horizons"]["1"] != saved["factors"]["composite"]["horizons"]["1"]
    assert len(data["tasks"]) == 2


@pytest.mark.parametrize("mode, paired", [(INDEX, False), (MARKET, True)])
def test_only_actual_experiment_rows_for_requested_saved_version(mixed, tmp_path, mode, paired):
    client, _, store, execute, _, source, request = mixed
    _, doc = warehouse_request(tmp_path, mode, request)
    doc["plan"]["candidates"][1]["factors"] = request["factors"]
    if paired:
        doc["plan"].update(
            comparison={"baseline_id": "momentum", "sample_mode": "common"},
            periods={"analysis": {"start": "2024-01-08", "end": "2024-02-02"}},
        )
    queued = ready(
        client.post("/api/v1/research/experiments", json=doc, headers={"Idempotency-Key": "version-linkage"}), 202
    )
    task = execute(queued["id"])
    assert task["status"] == "succeeded", task.get("error")
    result = store.get("experiments", task["result"]["experiment_run_id"])
    expected = [r for r in result["rows"] if r["candidate_id"] == "reversal"]
    data = report(client, source)
    assert data["tasks"][0]["experiment_id"] == task["result"]["experiment_run_id"]
    assert {r["id"] for r in data["evaluations"]} == {r["evaluation_run_id"] for r in expected}
    uses = [u for r in data["evaluations"] for u in r["uses"]]
    assert all(u["candidate_id"] == "reversal" for u in uses)
    assert {u["account"]["id"] for u in uses} == {row["backtest_run_id"] for row in expected}
    assert {u["period"] for u in uses} == {row["period"] for row in expected}
    assert {u["sample"] for u in uses} == {row.get("sample") for row in expected}


def test_discovery_and_field_details_are_version_scoped(mixed):
    client, _, _, _, _, source, _ = mixed
    rediscovery = {**FORMULA, "source": "model"}
    ready(post(client, "", rediscovery, "discovered"), 201)
    ready(post(client, f"/{source['id']}/edit", {**FORMULA, "name": "再次命名", "revision": 1}, "new"))
    current, original = ready(client.get(URL + "/" + source["id"]))["versions"]
    assert original["discoveries"][0]["source"] == "model"
    assert "discoveries" not in current
    double = ready(
        post(client, "", {"name": "平滑", "expression": "rolling_mean(rolling_mean(close, 5), 10)"}, "twice"), 201
    )
    assert report(client, double)["meaning"].count("均值") == 2
    value = ready(post(client, "", {"name": "收益率", "expression": "ttm_net_profit / total_mv"}, "financial"), 201)
    assert "盈利收益率" in report(client, value)["meaning"]
    assert {f["source"] for f in report(client, value)["fields"]} == {"financial", "valuation"}


def test_qlib_reuse_after_restore_preserves_exact_account(mixed):
    client, _, store, execute, _, source, request = mixed

    def run(key):
        return execute(ready(submit(client, request, key), 202)["id"])

    original = run("profile-lifecycle-original")
    assert original["status"] == "succeeded"
    account_id = original["result"]["backtest_run_id"]
    digest = store.digest("backtests", account_id)
    assert store.get("backtests", account_id)["trades"]
    ready(mutate(client, "hide", 0, account_id))
    assert client.get("/api/v1/backtests/" + account_id).status_code == 404
    hidden = run("profile-lifecycle-hidden")
    assert hidden["status"] == "failed" and hidden["result"] is None, hidden
    assert account_id not in str(report(client, source))
    ready(mutate(client, "restore", 1, account_id))
    restored = run("profile-lifecycle-restored")
    assert restored["status"] == "succeeded" and restored["result"]["backtest_reused"]
    assert restored["result"]["backtest_run_id"] == account_id
    assert store.digest("backtests", account_id) == digest
    (record,) = report(client, source)["evaluations"]
    assert {use["task_id"] for use in record["uses"]} == {original["id"], restored["id"]}
    assert {use["account"]["id"] for use in record["uses"]} == {account_id}
