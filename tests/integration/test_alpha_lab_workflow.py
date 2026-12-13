"""Exercise the actual AlphaLab HTTP, PostgreSQL, CPU sampler and Qlib path."""

import os
import shutil
import sqlite3
from contextlib import closing

import pytest
from test_postgres_runtime import engine as engine

from finance_quant.alpha_lab.artifacts import folder, read, write
from finance_quant.checksums import file_sha256
from support.monthly_weights_fixture import SAMPLE_END, SAMPLE_START, SNAPSHOT_LEAF, create_fixture
from support.research_postgres import research as research

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL only")
LAB = "/api/v1/alpha-lab"


def test_train_freeze_validate_reselect_and_resume(tmp_path, research):
    client, data, execute = research
    sample, _ = create_fixture(tmp_path / "sample")
    shutil.copytree(sample / SNAPSHOT_LEAF, data / SNAPSHOT_LEAF)
    snapshot = read(data / SNAPSHOT_LEAF / "manifest.json")
    plan = {
        "data": {"snapshot_id": snapshot["id"], "fields": ["close", "open"]},
        "periods": {
            "train": ["2024-09-03", "2024-11-22"],
            "validation": ["2024-11-26", "2025-01-27"],
        },
        "training": {
            "device": "cpu",
            "batch_size": 8,
            "microbatch": 4,
            "updates": 1,
            "max_tokens": 4,
            "episode_sessions": 20,
        },
        "seeds": [
            "rolling_mean(close, 5)",
            "close * 100 - 1",
            "close / lag(close, 5) - 1",
            "rolling_sum(close, 5)",
            "rolling_max(close, 3)",
            "rolling_min(close, 3)",
            "abs(close - 25)",
            "log(close)",
            "sqrt(close)",
            "lag(close, 0)",
        ],
        "selection": {"picks": {"sharpe": 2}},
        "backtest": {"topk": 3, "open_cost": 0.002},
    }

    def submit(path, document, key):
        response = client.post(LAB + path, json=document, headers={"Idempotency-Key": key})
        assert response.status_code == 202, response.text
        return response.json()["id"]

    checks = client.post(LAB + "/preflight", json=plan)
    assert checks.status_code == 200, checks.text
    measured = checks.json()
    assert measured["device"] == "cpu" and measured["updates"] == 0 and measured["samples"] == 8
    assert measured["stock_days"] == 8 * 20 * len(snapshot["codes"])
    assert measured["fields"] == {"close": 1.0, "open": 1.0}
    assert measured["periods"]["train"]["days"] > 20
    impossible = {**plan, "training": {**plan["training"], "episode_sessions": 120}}
    assert client.post(LAB + "/preflight", json=impossible).status_code == 422
    task = submit("/train", plan, "reuse-train")
    assert submit("/train", plan, "reuse-train") == task

    def rejected(path, document, key, status=409):
        response = client.post(LAB + path, json=document, headers={"Idempotency-Key": key})
        assert response.status_code == status, response.text

    rejected("/train", impossible, "impossible-window", 422)
    rejected("/train", {**plan, "seeds": ["close", "(close)"]}, "duplicate-seeds", 422)
    rejected("/train", {**plan, "seeds": ["open + (-open)"]}, "constant-seeds", 422)
    changed = {**plan, "training": {**plan["training"], "updates": 400}}
    rejected("/train", changed, "reuse-train")
    rejected("/portfolios", {}, "removed-portfolio", 405)
    assert set(measured["periods"]) == {"train", "validation"}
    rejected(
        "/train", {**plan, "periods": {**plan["periods"], "holdout": [SAMPLE_START, SAMPLE_END]}}, "third-period", 422
    )
    options = client.get(f"{LAB}/options").json()
    available = next(x["fields"] for x in options["snapshots"] if x["id"] == snapshot["id"])
    assert "close" in available and "total_mv" not in available
    rejected("/train", {**plan, "data": {**plan["data"], "fields": ["close", "total_mv"]}}, "missing-field", 422)
    terminal = execute(task)
    assert terminal["status"] == "succeeded", terminal.get("error") or terminal
    assert terminal["result"]["alpha_lab_model"] == task
    model = client.get(f"{LAB}/models/{task}").json()
    dataset_id = "snapshot-" + file_sha256(data / SNAPSHOT_LEAF / "manifest.json")
    assert terminal["result"]["dataset_id"] == model["dataset_id"] == dataset_id
    assert model["plan"]["periods"] == plan["periods"]
    assert model["plan"]["data"]["codes"] == sorted(snapshot["codes"])
    assert model["runtime"]["updates"] == 1 and model["runtime"]["device"] == "cpu"
    root = folder(tmp_path / "runs", task)
    assert model["checkpoint_sha256"] == file_sha256(root / "checkpoint.pt")
    (batch,) = client.get(f"{LAB}/models/{task}/progress").json()["batches"]
    assert batch["gradient_device"] == "cpu" and batch["lord_steps"] == 1
    assert batch["context_gradient"] > 0
    assert model["candidate_count"] > len(plan["seeds"])
    assert model["scoring_version"] == "shared-daily-panel-v1"
    assert read(root / "selection-freeze.json")["basis"]["scoring_version"] == model["scoring_version"]
    picks = read(root / "selection-freeze.json")["selection"]["picks"]
    ids = [pick["formula_id"] for pick in picks]
    assert len(set(ids)) == 2 and ids == model["selected_ids"]
    assert set(model["validation_runs"]) == set(ids) and not model["validation_failures"]
    rows = client.get(f"{LAB}/models/{task}/candidates?selected=true").json()["items"]
    assert [row["formula_id"] for row in rows] == ids
    eligible = client.get(f"{LAB}/models/{task}/candidates").json()["items"]
    unselected = [row for row in eligible if row["formula_id"] not in ids]
    assert set(plan["seeds"]) <= {row["expression"] for row in eligible if row["first_batch"] == 0}
    assert unselected and all(row["validation_rank_ic"] is None for row in unselected)
    assert all(row["training_rank_ic"] is not None and row["training_rank_ic_days"] > 0 for row in eligible)
    assert all(row["training_rank_ic_observations"] >= row["training_rank_ic_days"] * 3 for row in eligible)

    def account(run_id):
        response = client.get(f"/api/v1/backtests/{run_id}")
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["id"] == run_id and report["engine"] == "qlib"
        assert report["dataset_id"] == dataset_id
        assert report["data_version"] == snapshot["id"]
        return report

    for row in rows:
        formula = row["formula_id"]
        report = account(model["validation_runs"][formula])
        assert report["formula_source"] == {
            "kind": "candidate_validation",
            "model_id": task,
            "task_id": task,
            "formula_id": formula,
        }
        assert [report["start_date"], report["end_date"]] == plan["periods"]["validation"]
        assert report["metrics"]["total_return"] == pytest.approx(row["validation_net"])
        assert report["metrics"]["avg_turnover"] == pytest.approx(row["turnover"])

    transfer = "/api/v1/formulas/from-training"
    payload = {"model_id": task, "candidate_ids": ids}

    def import_formulas(data, key):
        return client.post(transfer, json=data, headers={"Idempotency-Key": key})

    assert import_formulas({**payload, "candidate_ids": [ids[0], "invalid"]}, "reject-invalid").status_code == 422
    assert not client.get("/api/v1/formulas").json()["items"]
    handoff = import_formulas(payload, "save-selected")
    assert handoff.status_code == 200, handoff.text
    saved = handoff.json()["items"]
    assert [row["formula_id"] for row in saved] == ids
    assert import_formulas(payload, "again").json()["items"] == saved
    assert len(client.get("/api/v1/formulas").json()["items"]) == len(ids)
    assert import_formulas({**payload, "candidate_ids": ids[::-1]}, "save-selected").status_code == 409
    assert saved[0]["training_source"]["model_id"] == task
    assert saved[0]["training_source"]["selected_goal"] == picks[0]["goal"]
    for entry in saved:
        archive_url = f"/api/v1/formulas/{entry['id']}/revisions/{entry['revision']}/research"
        archive_response = client.get(archive_url)
        assert archive_response.status_code == 200
        (validation,) = archive_response.json()["validations"]
        assert validation["model_id"] == task
        assert validation["id"] == model["validation_runs"][entry["formula_id"]]
        assert validation["net"] == account(validation["id"])["metrics"]["total_return"]
    other = {**payload, "candidate_ids": [unselected[0]["formula_id"]]}
    assert import_formulas(other, "unselected-rejected").status_code == 422
    exploratory = import_formulas({**other, "allow_exploratory": True}, "explore").json()["items"][0]
    assert exploratory["training_source"]["selected_goal"] is None
    assert exploratory["formula_id"] not in ids
    settings = {"candidate_ids": ids}
    validate_path = f"/models/{task}/validation-tasks"

    def protected_account(run_id, kind):
        response = client.post(f"/api/v1/backtests/{run_id}/hide", json={"run_id": run_id, "version": 0})
        assert response.status_code == 409, response.text
        assert any(
            item.get("model_id") == task and item["validation_kind"] == kind for item in response.json()["references"]
        )
        assert client.get(f"/api/v1/backtests/{run_id}/lifecycle").json()["state"] == "active"

    protected_account(picks[0]["training_run_id"], "model")
    protected_account(model["validation_runs"][ids[0]], "model")
    assert all(model["runtime"][key] > 0 for key in ("model_seconds", "selection_seconds", "validation_seconds"))

    reselect = f"/models/{task}/reselect"
    rejected(reselect, {"training": {"updates": 10}}, "no-retraining", 422)
    replay = submit(reselect, {}, "replay-frozen")
    assert replay == submit(reselect, {}, "replay-frozen")
    rejected(reselect, {"selection": {"minimum_net": 0.1}}, "replay-frozen")
    parent_files = [
        root / name for name in ("model.json", "checkpoint.pt", "selection-freeze.json", "candidates.sqlite3")
    ]
    original_hashes = list(map(file_sha256, parent_files))
    completed = execute(replay)
    assert completed["status"] == "succeeded", completed
    assert completed["result"]["alpha_lab_model"] == replay
    recomputed = client.get(f"{LAB}/models/{replay}").json()
    assert recomputed["selection_source"] == task and recomputed["selected_ids"] == ids
    assert recomputed["source_sha256"] == model["candidate_sha256"]
    assert import_formulas({**payload, "model_id": replay}, "second-model").json()["items"] == saved
    (original_version,) = client.get("/api/v1/formulas/" + saved[0]["id"]).json()["versions"]
    (found,) = original_version["discoveries"]
    assert found["training_source"]["model_id"] == replay and found["training_source"]["training_model_id"] == task
    assert not (folder(tmp_path / "runs", replay) / "checkpoint.pt").exists()
    assert list(map(file_sha256, parent_files)) == original_hashes
    assert client.get(f"{LAB}/tasks/{replay}").json()["request"]["formula_action"] == "conditioned_alpha_reselect"
    assert any(job["id"] == replay for job in client.get(LAB + "/models").json()["tasks"])
    empty = submit(reselect, {"selection": {"minimum_net": 9999}}, "no-replacement")
    assert execute(empty)["status"] == "succeeded"
    result_empty = client.get(f"{LAB}/models/{empty}").json()
    assert result_empty["plan"]["selection"]["picks"] == plan["selection"]["picks"]
    assert result_empty["selected_ids"] == [] and result_empty["validation_runs"] == {}
    drift_replay = submit(reselect, {}, "replay-mutated")

    # Tampering between enqueue and execution cannot publish a report. Retries
    # still refer to the exact request, even with the archive temporarily broken.
    bad = submit(validate_path, settings, "tampered-candidate")
    with closing(sqlite3.connect(root / "candidates.sqlite3")) as archive:
        archive.execute("UPDATE candidates SET expression='open + 42' WHERE formula_id=?", (ids[0],))
        archive.commit()
        assert execute(drift_replay)["status"] == "failed"
        assert submit(validate_path, settings, "tampered-candidate") == bad
        rejected(validate_path, settings, "invalid-candidate", 422)
        failed = execute(bad)
        assert failed["status"] == "failed" and "标识" in failed["error"]
        assert not (failed.get("result") or {}).get("validation_runs")
        assert client.get(f"/api/v1/backtests/alpha-lab-{bad}-fixed").status_code == 404
        archive.execute("UPDATE candidates SET expression=? WHERE formula_id=?", (picks[0]["expression"], ids[0]))
        archive.commit()
    seal_path = root / "selection-freeze.json"
    original = read(seal_path)
    edited = read(seal_path)
    edited["selection"]["picks"][0]["goal"] = "drawdown"
    write(seal_path, edited)
    rejected(validate_path, settings, "tampered-freeze", 422)
    write(seal_path, original)
    drift = submit(validate_path, settings, "tampered-plan")
    changed_model = read(root / "model.json")
    changed_model["plan"]["backtest"]["open_cost"] = 0.009
    write(root / "model.json", changed_model)
    assert execute(drift)["status"] == "failed"
    write(root / "model.json", model)

    # Preserve an old success, simulate a failed validation on the other formula,
    # then run two distinct real backfills. SQLite selection must not be rewritten.
    first, second = ids
    model["validation_runs"].pop(first)
    model["validation_failures"] = {first: "原验证缺少基准"}
    write(root / "model.json", model)
    with closing(sqlite3.connect(root / "candidates.sqlite3")) as archive:
        archive.execute("UPDATE candidates SET validation_net=NULL,turnover=NULL WHERE formula_id=?", (first,))
        archive.commit()
    before_backfill = file_sha256(root / "candidates.sqlite3")
    route = f"/models/{task}/validation-tasks"
    formula_route = f"{LAB}/models/{task}/candidates/{first}"
    run_ids = []
    for index, requested in enumerate((ids, [first])):
        key = f"backfill-{index}"
        backfill = submit(route, {"candidate_ids": requested}, key)
        rejected(route, {"candidate_ids": [second]}, key)
        result = execute(backfill)
        assert result["status"] == "succeeded", result
        run = result["result"]["validation_runs"][first]
        run_ids.append(run)
        protected_account(run, "backfill")
        report = account(run)
        assert report["formula_source"]["task_id"] == backfill
        linked = client.get(formula_route).json()
        assert linked["validation_run_id"] == run and linked["validation_task_id"] == backfill
        curve = client.get(f"/api/v1/backtests/{run}/equity").json()["items"]
        assert linked["validation_net"] == pytest.approx(curve[-1]["equity"] / curve[0]["equity"] - 1)
        assert linked["turnover"] == pytest.approx(report["metrics"]["avg_turnover"])
        assert linked["original_validation"]["failure"] == "原验证缺少基准"
        assert linked["original_validation"]["validation_net"] is None
        selected = client.get(f"{LAB}/models/{task}/candidates?selected=true").json()["items"]
        assert [row["formula_id"] for row in selected] == ids and selected[0] == linked
    assert run_ids[0] != run_ids[1]
    assert file_sha256(root / "candidates.sqlite3") == before_backfill
    previous = client.get(formula_route, params={"run_id": run_ids[0]}).json()
    assert previous["validation_run_id"] == run_ids[0]
    feasibility = client.get(formula_route + "/feasibility", params={"run_id": run_ids[0]}).json()
    assert feasibility["validation_run_id"] == run_ids[0] and feasibility["dimensions"][2]["points"] is not None
    assert client.get(formula_route, params={"run_id": model["validation_runs"][second]}).status_code == 404
    restored = client.get(f"{LAB}/models/{task}").json()
    assert first not in restored["validation_failures"]
    assert restored["original_validation_runs"] == model["validation_runs"]
    assert restored["selected_ids"] == ids and restored["selection_sha256"] == model["selection_sha256"]

    # Continuation must leave the parent archive, seal and checkpoint unchanged.
    protected = [root / name for name in ("candidates.sqlite3", "checkpoint.pt", "selection-freeze.json")]
    before = [file_sha256(item) for item in protected]
    child = submit("/train", {**model["plan"], "parent": task}, "reuse-continue")
    assert child != task
    completed = execute(child)
    assert completed["status"] == "succeeded", completed
    resumed = client.get(f"{LAB}/models/{child}").json()
    assert resumed["runtime"]["updates"] == 2
    assert resumed["context_sha256"] == model["context_sha256"]
    assert resumed["checkpoint_sha256"] != model["checkpoint_sha256"]
    assert [file_sha256(item) for item in protected] == before
    items = client.get(f"{LAB}/models/{child}/candidates").json()["items"]
    assert items and all(row["training_rank_ic_days"] > 0 for row in items)
