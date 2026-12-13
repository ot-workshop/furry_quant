import json
from pathlib import Path
from runpy import run_path

import pytest

from finance_quant.application import rolling_validation
from finance_quant.application.manual_formula import ManualFormulaError
from finance_quant.checksums import canonical_json_sha256
from finance_quant.data.managed import atomic_json
from finance_quant.manual_formula import main
from finance_quant.research.formula_templates import enumerate_templates
from finance_quant.research.rolling_maturity import causal_scores
from finance_quant.storage import ResultStore

SAMPLE = run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "replay_template_search.py"))
CODES, DAYS, FOLD_STARTS = SAMPLE["CODES"], SAMPLE["DAYS"], SAMPLE["FOLD_STARTS"]
write_sample = SAMPLE["write_sample"]


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _plan(source, data, *, future=False):
    path = write_sample(data, future=future)
    return rolling_validation.plan_rolling(path, store=source, data_root=data, templates=True)["rolling_id"]


def test_template_rejects_third_period_before_scoring(tmp_path):
    data = tmp_path / "data"
    source = ResultStore(tmp_path / "runs")
    path = write_sample(data)
    plan = _json(path)
    for fold in plan["folds"]:
        fold["test"] = fold["validation"]
    atomic_json(path, plan)
    with pytest.raises(ManualFormulaError, match="Fold bounds"):
        rolling_validation.plan_rolling(path, store=source, data_root=data, templates=True)
    assert not (source.root / "experiments").exists()


def test_template_cli_rejects_before_reservation(tmp_path, capsys):
    data = tmp_path / "data"
    source = ResultStore(tmp_path / "runs")
    path = write_sample(data)
    raw = _json(path)
    raw["trial_budget"] = 11
    atomic_json(path, raw)
    args = ["--runs-dir", str(source.root), "template-plan", "--data-root", str(data), "--plan", str(path)]
    assert main(args) == 1
    assert "requires 12 slots, 11 available" in capsys.readouterr().err
    (receipt,) = source.list("formula_failures")
    assert (receipt["code"], receipt["required"], receipt["available"]) == ("insufficient_trial_budget", 12, 11)
    assert [row["reason"] for row in receipt["enumeration"][-2:]] == ["duplicate_formula", "window_not_allowlisted"]
    assert not (source.root / "experiments").exists()
    assert not (source.root / "formulas").exists()

    raw["templates"] = [{"template": "forward_return", "window": 2}]
    atomic_json(path, raw)
    assert main(args) == 1
    assert "no_eligible_templates" in capsys.readouterr().err
    failure = next(row for row in source.list("formula_failures") if row["code"] == "no_eligible_templates")
    assert failure["enumeration"][0]["reason"] == "template_not_allowlisted"

    raw = _json(write_sample(tmp_path / "unverified"))
    manifest = tmp_path / "unverified" / raw["research"]["data"]["root"] / "manifest.json"
    atomic_json(manifest, {**_json(manifest), "is_synthetic": False})
    with pytest.raises(ManualFormulaError, match="Unable to freeze"):
        rolling_validation.plan_rolling(
            tmp_path / "unverified" / "plan.json", store=source, data_root=tmp_path / "unverified", templates=True
        )
    assert not (source.root / "experiments").exists()


def test_template_search_common_sample_and_real_sealed_winners_replay(tmp_path, monkeypatch, capsys):
    source = ResultStore(tmp_path / "runs")
    data = tmp_path / "data"
    request = write_sample(data)
    raw = _json(request)
    raw["templates"].reverse()
    atomic_json(request, raw)
    assert (
        main(["--runs-dir", str(source.root), "template-plan", "--data-root", str(data), "--plan", str(request)]) == 0
    )
    identifier = json.loads(capsys.readouterr().out)["rolling_id"]
    document = source.read_experiment_record(identifier, "plan")
    entries, versions = enumerate_templates(raw["templates"])
    trials = rolling_validation.read_rolling_trials(identifier, store=source)
    assert document["schema_version"] == 3 and trials["enumeration"] == entries
    assert [row["formula_id"] for row in trials["candidates"]] == list(versions) * 2
    assert {row["status"] for row in trials["candidates"]} == {"not_executed"}
    assert trials["budget"]["unit"] == "formula_version_per_training_fold"
    assert trials["budget"]["required"] == trials["budget"]["available"] == 12
    assert all(source.exists("formulas", key) for key in versions)

    expected_id = identifier
    calls = []
    execution = rolling_validation.run_configured

    def run_test(config, *, result_store, frozen_snapshot):
        selected = result_store.read_experiment_record(expected_id, "selection")
        sealed = result_store.read_experiment_record(expected_id, "trials")
        assert all(row["checkpoint_sha256"] for row in sealed["candidates"])
        winner = config.factors.specs[0].formula_version.id
        fold = len(calls) % 2
        assert selected["folds"][fold]["choice"]["winner"] == winner
        calls.append(winner)
        return execution(config, result_store=result_store, frozen_snapshot=frozen_snapshot)

    monkeypatch.setattr(rolling_validation, "run_configured", run_test)
    result = rolling_validation.run_rolling(identifier, store=source, data_root=data)
    trials = rolling_validation.read_rolling_trials(identifier, store=source)
    assert [fold["winner"] for fold in result["folds"]] == calls
    assert len(calls) == 2 and all(calls)
    assert sum(row["status"] == "selected" for row in trials["candidates"]) == 2
    assert sum(row["status"] == "not_selected" for row in trials["candidates"]) == 10
    selected = source.read_experiment_record(identifier, "selection")
    assert result["selection_sha256"] == canonical_json_sha256(selected)
    for fold, limits in zip(selected["folds"], document["template_search"]["decision_limits"], strict=True):
        assert set(fold) == {"train", "choice"}
        assert fold["train"]["cutoff"] == limits["cutoff"]
        for row in fold["train"]["rows"]:
            if row["exclusion"] is None:
                assert row["label_available_at"] <= limits["cutoff"]
                assert row["exit_date"] < limits["previous_day"]
                assert row["scores"].keys() == versions.keys()
        assert fold["choice"]["valid_dates"]
    first = selected["folds"][0]["train"]
    assert first["summary"]["exclusions"]["availability_unproven_at_cutoff"] > 0
    assert all(
        len({row["date"] for row in daily if row["rank_ic"] is not None}) >= 2
        for daily in selected["folds"][0]["choice"]["daily"].values()
    )

    output = tmp_path / "replay"
    assert rolling_validation.run_rolling(identifier, store=source, data_root=data, output=output) == result
    replica = ResultStore(output)
    assert all(replica.exists("formulas", key) for key in versions)
    assert rolling_validation.read_rolling_trials(identifier, store=replica) == trials
    assert calls[:2] == calls[2:]

    future_data = tmp_path / "future"
    future_request = write_sample(future_data, future=True)
    atomic_json(future_request, {**_json(future_request), "templates": raw["templates"]})
    expected_id = rolling_validation.plan_rolling(future_request, store=source, data_root=future_data, templates=True)[
        "rolling_id"
    ]
    changed = rolling_validation.run_rolling(expected_id, store=source, data_root=future_data)
    assert expected_id != identifier and len(calls) == 6
    assert changed["selection_sha256"] == result["selection_sha256"]
    assert changed["trials_sha256"] == result["trials_sha256"]
    assert changed["folds"][1]["evaluation_sha256"] != result["folds"][1]["evaluation_sha256"]
    assert changed["folds"][1]["backtest_sha256"] != result["folds"][1]["backtest_sha256"]


def test_absent_close_keeps_calendar_windows_and_common_sample(tmp_path):
    source = ResultStore(tmp_path / "runs")
    data = tmp_path / "data"
    identifier = _plan(source, data)
    _, _, frozen, sessions, folds, versions, evidence = rolling_validation._load_plan(
        identifier, source, data, source.root
    )
    market = frozen.inputs[0].copy()
    instrument = market.iloc[0]["instrument"]
    instruments = set(market["instrument"])
    missing = FOLD_STARTS[0]
    through = DAYS[missing + 6].strftime("%Y-%m-%d")
    market.loc[market["date"].eq(DAYS[missing]) & market["instrument"].eq(instrument), "close"] = float("nan")
    volatility = list(versions.values())[-1]
    scores = causal_scores(market, sessions, instruments, through, volatility)
    assert all((DAYS[index].strftime("%Y-%m-%d"), instrument) not in scores for index in range(missing, missing + 4))
    assert (DAYS[missing + 4].strftime("%Y-%m-%d"), instrument) in scores
    selected = rolling_validation._select(folds, market, sessions, instruments, versions, evidence)
    rows = selected["folds"][0]["train"]["rows"]
    date = DAYS[missing + 2].strftime("%Y-%m-%d")
    row = next(row for row in rows if row["date"] == date and row["instrument"] == instrument)
    assert row["label_exclusion"] is None and row["exclusion"] == "missing_candidate_score"
    assert row["scores"][volatility.id] is None
    assert (
        len({row["instrument"] for row in rows if row["date"] == date and row["exclusion"] is None}) == len(CODES) - 1
    )


@pytest.mark.parametrize(("fault", "status"), [(RuntimeError, "failed"), (KeyboardInterrupt, "interrupted")])
def test_template_search_keeps_slots_after_stop(tmp_path, monkeypatch, fault, status):
    source = ResultStore(tmp_path / "runs")
    data = tmp_path / "data"
    identifier = _plan(source, data)
    calls, tests = [], []
    compute = rolling_validation._candidate_scores
    execute = rolling_validation._test_fold

    def interrupted(*args, **kwargs):
        calls.append(args[4].id)
        if len(calls) == 5:
            raise fault("controlled stop")
        return compute(*args, **kwargs)

    def test_fold(rolling_id, fold, *args):
        tests.append(fold)
        return execute(rolling_id, fold, *args)

    monkeypatch.setattr(rolling_validation, "_candidate_scores", interrupted)
    monkeypatch.setattr(rolling_validation, "_test_fold", test_fold)
    with pytest.raises(ManualFormulaError if fault is RuntimeError else fault):
        rolling_validation.run_rolling(identifier, store=source, data_root=data)
    rows = rolling_validation.read_rolling_trials(identifier, store=source)["candidates"]
    assert tests == [] and [row["status"] for row in rows] == ["evaluated"] * 4 + [status] + ["not_executed"] * 7
    assert not source.exists("experiments", identifier)
    result = rolling_validation.run_rolling(identifier, store=source, data_root=data)
    assert len(calls) == 12 and tests == [2]
    assert result["folds"][0]["reason"] == "common_sample_unavailable_after_candidate_failure"
    assert result["folds"][1]["winner"]
    completed = rolling_validation.read_rolling_trials(identifier, store=source)["candidates"]
    assert completed[4]["status"] == status
    assert [row["checkpoint_sha256"] for row in completed[:4]] == [row["checkpoint_sha256"] for row in rows[:4]]
    assert (
        rolling_validation.run_rolling(identifier, store=source, data_root=data, output=tmp_path / "replay") == result
    )
    assert tests == [2, 2] and len(calls) == 23
