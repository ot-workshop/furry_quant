import json
from datetime import date

import pandas as pd
import pytest
from filelock import FileLock
from test_industry_neutralization import history
from test_manual_formula import CODES, A, B, C
from test_real_workflow import sample_market

from finance_quant.application import rolling_validation
from finance_quant.checksums import canonical_json_sha256, file_sha256
from finance_quant.data.industries import publish_industries
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import write_market_snapshot_files
from finance_quant.data.point_in_time import daily_label_maturity
from finance_quant.manual_formula import main
from finance_quant.research.rolling_maturity import (
    aware,
    choose,
    gated_labels,
    labels_for_pool,
    parse_evidence,
    with_scores,
)
from finance_quant.storage import ResultStore


def test_label_uses_holiday_sessions_and_keeps_missing_exit():
    sessions = pd.DatetimeIndex(["2025-01-24", "2025-01-27", "2025-02-05"])
    frame = pd.DataFrame(
        [
            {"date": day, "instrument": instrument, "open": price, "adj_factor": 1.0, "is_suspended": halted}
            for instrument, data in {
                A: [(sessions[0], 10, False), (sessions[1], 10, False), (sessions[2], 11, False)],
                B: [(sessions[0], 10, False), (sessions[1], 10, False), (sessions[2], None, False)],
                C: [(sessions[1], 10, True), (sessions[2], 11, False)],
            }.items()
            for day, price, halted in data
        ]
    )
    labels = labels_for_pool(frame, sessions, (A, B, C))
    evidence = {
        (day, stock): aware(f"{day}T12:00:00+08:00") for day in ("2025-01-27", "2025-02-05") for stock in (A, B, C)
    }
    rows = {
        row["instrument"]: row
        for row in gated_labels(labels, ["2025-01-24"], evidence, aware("2025-02-05T15:00:00+08:00"))
    }
    assert rows[A]["entry_date"] == "2025-01-27" and rows[A]["exit_date"] == rows[B]["exit_date"] == "2025-02-05"
    assert rows[A]["forward_return"] == pytest.approx(0.1)
    assert rows[A]["label_available_at"] == daily_label_maturity(date(2025, 2, 5)).isoformat()
    assert rows[B]["label_exclusion"] == "missing_entry_or_exit" and rows[B]["forward_return"] is None
    assert rows[C]["label_exclusion"] == "non_trading_entry_or_exit"
    absent = labels_for_pool(frame.loc[frame["instrument"].ne(B)], sessions, (A, B, C))
    missing = absent.loc[absent["date"].eq("2025-01-24") & absent["instrument"].eq(B)].iloc[0]
    assert missing["exclusion"] == "missing_entry_or_exit" and missing["exit_date"] == "2025-02-05"


def test_exact_decision_cutoff_purge_embargo_and_insufficient_common_dates():
    sessions = pd.bdate_range("2025-01-06", periods=8)
    days = sessions.strftime("%Y-%m-%d").tolist()
    frame = pd.DataFrame(
        [
            {"date": day, "instrument": stock, "open": 10 + i * move, "adj_factor": 1.0}
            for i, day in enumerate(sessions)
            for stock, move in ((A, 0.1), (B, 0), (C, -0.1))
        ]
    )
    labels = labels_for_pool(frame, sessions, (A, B, C))
    cutoff = aware(f"{days[6]}T18:00:00+08:00")
    evidence = {
        (days[4], A): aware(f"{days[4]}T15:00:00+08:00"),
        (days[4], B): aware(f"{days[4]}T15:00:00+08:00"),
        (days[5], A): cutoff,
        (days[5], B): cutoff + pd.Timedelta(seconds=1),
    }
    rows = gated_labels(labels, days[3:6], evidence, cutoff, next_start=days[7], previous_day=days[6])
    by_key = {(row["date"], row["instrument"]): row for row in rows}
    assert by_key[days[3], A]["label_exclusion"] is None
    assert (
        by_key[days[3], B]["label_exclusion"]
        == by_key[days[3], C]["label_exclusion"]
        == "availability_unproven_at_cutoff"
    )
    assert by_key[days[3], B]["label_available_at"] is None
    assert {row["label_exclusion"] for row in rows if row["date"] == days[4]} == {"embargo_previous_session"}
    assert {row["label_exclusion"] for row in rows if row["date"] == days[5]} == {"purged_cross_boundary"}
    observed = with_scores(rows, {"a": {(days[3], A): 2.0}, "b": {(days[3], A): 3.0}})
    assert choose(observed, ("a", "b"))["reason"] == "insufficient_common_rank_ic_dates"


def test_decision_rows_are_stable_when_excluded_observations_change():
    sessions = pd.bdate_range("2025-01-06", periods=8)
    days = sessions.strftime("%Y-%m-%d").tolist()
    frame = pd.DataFrame(
        [
            {"date": day, "instrument": A, "open": 10.0 + index / 10, "adj_factor": 1.0}
            for index, day in enumerate(sessions)
        ]
    )
    cutoff = aware(f"{days[6]}T18:00:00+08:00")
    evidence = {(day, A): aware(f"{day}T15:00:00+08:00") for day in days}
    evidence[days[5], A] = cutoff + pd.Timedelta(seconds=1)

    def seal(quotes, clocks):
        return gated_labels(
            labels_for_pool(quotes, sessions, (A,)),
            days[3:6],
            clocks,
            cutoff,
            next_start=days[7],
            previous_day=days[6],
        )

    original = seal(frame, evidence)
    changed = {
        **evidence,
        (days[5], A): cutoff + pd.Timedelta(seconds=2),
        (days[6], A): cutoff + pd.Timedelta(hours=1),
        (days[7], A): cutoff + pd.Timedelta(days=1),
    }
    assert seal(frame.loc[frame["date"].ne(sessions[5])], changed) == original
    del changed[days[5], A]
    assert seal(frame, changed) == original
    assert all(row["label_available_at"] is None and row["forward_return"] is None for row in original)


def test_evidence_requires_both_timestamped_inputs_and_the_frozen_market_digest():
    day = "2025-02-05"
    row = {
        "date": day,
        "instrument": A,
        "open_available_at": f"{day}T09:30:00+08:00",
        "adjustment_available_at": f"{day}T10:00:01Z",
    }
    document = {
        "schema_version": 1,
        "data_version": "frozen",
        "market_sha256": "a" * 64,
        "certification": "unverified",
        "rows": [row, {**row, "instrument": B, "adjustment_available_at": None}],
    }
    options = {"data_version": "frozen", "market_sha256": "a" * 64, "instruments": {A, B}, "days": {day}}
    certification, rows = parse_evidence(document, **options)
    assert certification == "unverified"
    assert rows[day, A].isoformat() == f"{day}T18:00:01+08:00"
    assert rows[day, B] is None
    with pytest.raises(ValueError, match="frozen market"):
        parse_evidence({**document, "market_sha256": "b" * 64}, **options)


def test_rank_ic_uses_only_dates_valid_for_both_and_breaks_ties_by_id():
    rows = []
    for day in ("2025-01-07", "2025-01-08", "2025-01-09"):
        for instrument, value in zip((A, B, C), (-0.1, 0, 0.1), strict=True):
            rows.append(
                {
                    "date": day,
                    "entry_date": "2025-01-10",
                    "exit_date": "2025-01-13",
                    "instrument": instrument,
                    "forward_return": value,
                    "exclusion": None,
                    "scores": {"a": value, "b": 1.0 if day == "2025-01-09" else value},
                }
            )
    result = choose(rows, ("b", "a"))
    assert result["winner"] == "a" and result["valid_dates"] == ["2025-01-07", "2025-01-08"]
    assert result["mean_rank_ic"] == {"a": 1.0, "b": 1.0}


def _market_fixture(batch, days, version, *, future=False, validation=False):
    instruments = (A, B, C)
    template, benchmark_template = sample_market()
    market = (
        template.drop_duplicates("instrument").drop(columns="date").merge(pd.DataFrame({"date": days}), how="cross")
    )
    for field in ("open", "close"):
        market[field] = 10.0
    for j in (7, 19):
        closes = {
            j - 3: (10.4, 10, 9.6),
            j - 2: (9.6, 10, 10.4),
            j - 1: (10.4, 10, 9.6),
            j + 3: (9.6, 10, 10.4),
            j + 4: (9.6, 10, 10.4),
        }
        opens = {j + 2: (10.2, 10, 9.8), j + 3: (10.30, 10.25, 9.81), j + 7: (10.2, 10, 9.8), j + 8: (10.4, 10, 9.6)}
        if j == 19 and future:
            opens.update({j + 7: (9.8, 10, 10.2), j + 8: (9.6, 10, 10.4)})
        if j == 19 and validation:
            opens[j + 1] = (10.5, 10, 10)
        for field, values in (("close", closes), ("open", opens)):
            for index, prices in values.items():
                for instrument, price in zip(instruments, prices, strict=True):
                    market.loc[market["date"].eq(days[index]) & market["instrument"].eq(instrument), field] = price
    market["high"] = market[["open", "close"]].max(axis=1) * 1.01
    market["low"] = market[["open", "close"]].min(axis=1) * 0.99
    benchmark = pd.concat([benchmark_template.iloc[[0]]] * len(days), ignore_index=True).assign(date=days)
    leaf = batch / "snapshots" / version
    leaf.mkdir(parents=True)
    files = write_market_snapshot_files(leaf, market, benchmark, pd.DataFrame({"date": days, "is_open": True}))
    manifest = {
        "schema_version": "market-v2",
        "id": version,
        "snapshot_path": f"snapshots/{version}",
        "universe_type": "fixed_user_selection",
        "start": days[0].strftime("%Y%m%d"),
        "end": days[-1].strftime("%Y%m%d"),
        "codes": list(CODES),
        "benchmark": "000300.SH",
        "files": files,
    }
    atomic_json(leaf / "manifest.json", manifest)
    atomic_json(batch / "manifest.json", manifest)
    return leaf, manifest


@pytest.fixture
def rolling_case(tmp_path, capsys):
    store = ResultStore(tmp_path / "runs")
    data = tmp_path / "data"
    batch = data / "research" / "downloads" / "rolling"
    days = pd.bdate_range("2025-01-06", periods=30)
    ds = days.strftime("%Y-%m-%d").tolist()
    formula = tmp_path / "formula.json"
    plan_path = tmp_path / "plan.json"

    def command(*args, error=None, source=store):
        capsys.readouterr()
        status = main(["--runs-dir", str(source.root), *args])
        captured = capsys.readouterr()
        if error is not None:
            assert status == 1 and error in captured.err and not captured.out
            return None
        assert status == 0, captured.err
        return json.loads(captured.out)

    def register(window):
        atomic_json(formula, {"operator": "price_return", "window": window})
        return command("register", str(formula))["formula_id"]

    v1, v2 = register(2), register(3)

    def plan(version, *, future=False, validation=False, no_evidence=False, budget=4, error=None):
        leaf, manifest = _market_fixture(batch, days, version, future=future, validation=validation)
        evidence_path = data / f"{version}.json"
        atomic_json(
            evidence_path,
            {
                "schema_version": 1,
                "data_version": version,
                "market_sha256": manifest["files"]["market.parquet"],
                "certification": "synthetic",
                "rows": []
                if no_evidence
                else [
                    {
                        "date": day,
                        "instrument": stock,
                        "open_available_at": f"{day}T09:30:00+08:00",
                        "adjustment_available_at": (
                            f"{ds[6]}T18:00:01+08:00" if (day, stock) == (ds[5], A) else f"{day}T15:00:00+08:00"
                        ),
                    }
                    for day in ds
                    for stock in (A, B, C)
                ],
            },
        )
        atomic_json(
            plan_path,
            {
                "research": {
                    "data": {"root": str(batch), "start": ds[0], "end": ds[-1], "codes": list(CODES)},
                    "backtest": {"start": ds[13], "end": ds[26], "topk": 1},
                },
                "formula_ids": [v2, v1],
                "trial_budget": budget,
                "folds": [
                    {"train": [ds[j - 4], ds[j - 1]], "validation": [ds[j], ds[j + 4]], "test": [ds[j + 5], ds[j + 6]]}
                    for j in (7, 19)
                ],
                "report_cutoff": f"{ds[-1]}T18:00:00+08:00",
                "evidence": evidence_path.name,
            },
        )
        result = command("rolling-plan", "--data-root", str(data), "--plan", str(plan_path), error=error)
        return result["rolling_id"] if result else None, leaf, evidence_path

    return store, data, plan_path, (v1, v2), command, register, plan


def test_rolling_cli_seals_selection_and_replays_original_inputs(tmp_path, monkeypatch, rolling_case):
    store, data, plan_path, (v1, v2), command, register, plan = rolling_case
    ds = pd.bdate_range("2025-01-06", periods=30).strftime("%Y-%m-%d").tolist()
    original, leaf, evidence = plan("original")
    assert store.read_experiment_record(original, "plan")["point_in_time_certified"] is False
    assert not store.exists("experiments", original)
    calls = []
    run_configured = rolling_validation.run_configured
    expected_id = original
    final_output = None

    def observed(config, *, result_store, frozen_snapshot):
        if final_output is not None:
            assert not final_output.exists()
        chosen = result_store.read_experiment_record(expected_id, "selection")
        trials = result_store.read_experiment_record(expected_id, "trials")
        assert len(trials["candidates"]) == 4
        assert all(row["checkpoint_sha256"] is not None for row in trials["candidates"])
        position = len(calls) % 2
        formula_id = config.factors.specs[0].formula_version.id
        assert chosen["folds"][position]["choice"]["winner"] == formula_id
        calls.append(formula_id)
        return run_configured(config, result_store=result_store, frozen_snapshot=frozen_snapshot)

    monkeypatch.setattr(rolling_validation, "run_configured", observed)
    run = lambda identifier: command("rolling-run", "--data-root", str(data), "--rolling-id", identifier)
    first = run(original)
    choice = store.read_experiment_record(original, "selection")
    assert calls == [v1, v1]
    trials = store.read_experiment_record(original, "trials")
    assert first["trials_sha256"] == canonical_json_sha256(trials)
    assert [(row["formula_id"], row["status"]) for row in trials["candidates"]] == [
        (v2, "not_selected"),
        (v1, "selected"),
    ] * 2
    assert all(row["mean_rank_ic"] is not None and row["common_valid_dates"] >= 2 for row in trials["candidates"])
    assert choice["folds"][1]["choice"]["valid_dates"] == ds[19:21]
    assert run(original) == first and len(calls) == 2

    future, _, _ = plan("future", future=True)
    expected_id = future
    second = run(future)
    changed_future = store.read_experiment_record(future, "selection")
    assert changed_future == choice and calls[-2:] == [v1, v1]
    assert future != original and store.read_experiment_record(future, "trials") == trials
    assert second["trials_sha256"] == first["trials_sha256"]
    old_test = store.get("evaluations", first["folds"][1]["evaluation_id"])
    new_test = store.get("evaluations", second["folds"][1]["evaluation_id"])
    assert old_test["rank_ic"]["summary"]["rank_ic"]["mean"] == pytest.approx(1)
    assert new_test["rank_ic"]["summary"]["rank_ic"]["mean"] == pytest.approx(-1)

    changed, _, _ = plan("validation", validation=True)
    expected_id = changed
    assert [fold["winner"] for fold in run(changed)["folds"]] == [v1, v2]
    assert calls[-2:] == [v1, v2]

    insufficient, _, _ = plan("insufficient", no_evidence=True)
    expected_id = insufficient
    count = len(calls)
    assert run(insufficient)["folds"] == [{"winner": None, "reason": "insufficient_common_rank_ic_dates"}] * 2
    assert len(calls) == count
    assert {
        (row["status"], row["reason"], row["common_valid_dates"])
        for row in store.read_experiment_record(insufficient, "trials")["candidates"]
    } == {("insufficient_samples", "insufficient_common_rank_ic_dates", 0)}
    assert all(
        fold["validation"]["summary"]["exclusions"]["availability_unproven_at_cutoff"] > 0
        for fold in store.read_experiment_record(insufficient, "selection")["folds"]
    )

    changed_evidence = json.loads(evidence.read_text(encoding="utf-8"))
    timestamps = {
        ds[5]: f"{ds[6]}T18:00:02+08:00",
        ds[23]: f"{ds[23]}T16:00:00+08:00",
        ds[24]: f"{ds[24]}T16:00:00+08:00",
    }
    for row in changed_evidence["rows"]:
        if row["instrument"] == A and row["date"] in timestamps:
            row["adjustment_available_at"] = timestamps[row["date"]]
    evidence_variant = data / "changed-evidence.json"
    atomic_json(evidence_variant, changed_evidence)
    original_plan = store.read_experiment_record(original, "plan")
    research = original_plan["research"]
    research["data"]["root"] = str(leaf)
    atomic_json(
        plan_path,
        {
            "research": research,
            "formula_ids": [v1, v2],
            "folds": original_plan["folds"],
            "report_cutoff": original_plan["report_cutoff"],
            "evidence": evidence_variant.name,
        },
    )
    expected_id = command("rolling-plan", "--data-root", str(data), "--plan", str(plan_path))["rolling_id"]
    assert expected_id != original
    assert run(expected_id)["selection_sha256"] == first["selection_sha256"]
    assert store.read_experiment_record(expected_id, "selection") == choice

    register(4)
    publish_industries(history([A, B, C]).frame)
    experiment = store.path("experiments", original).parent
    paths = sorted(experiment.glob("*.json"))
    for fold in first["folds"]:
        paths += [
            store.path(category, fold[key])
            for category, key in (
                ("factors", "factor_run_id"),
                ("backtests", "backtest_id"),
                ("evaluations", "evaluation_id"),
            )
        ]
    digests = {path: file_sha256(path) for path in paths}
    replay = ("rolling-replay", "--data-root", str(data), "--rolling-id", original)
    expected_id = original
    output = tmp_path / "replay"
    final_output = output
    restored = command(*replay, "--output", str(output))
    assert restored == first and calls[-2:] == [v1, v1]
    assert all(
        file_sha256(output / path.relative_to(store.root)) == file_sha256(path) for path in experiment.glob("*.json")
    )
    assert {path: file_sha256(path) for path in paths} == digests
    replayed_sha = ResultStore(output).digest("experiments", original)
    count = len(calls)
    command(*replay, "--output", str(output), error="output_unavailable")
    assert len(calls) == count and ResultStore(output).digest("experiments", original) == replayed_sha

    # Change a second-fold result while making the enclosing digest internally consistent.
    # This bypasses record preflight and fails only after both tests have run.
    forged = ResultStore(tmp_path / "forged")
    for version_id in (v1, v2):
        forged.publish("formulas", version_id, store.get("formulas", version_id))
    for path in experiment.glob("*.json"):
        if path.stem != "result":
            forged.publish_experiment_record(original, path.stem, store.read_experiment_record(original, path.stem))
    altered_result = store.get("experiments", original)
    altered_result["folds"][1]["evaluation_sha256"] = "0" * 64
    altered_result["result_sha256"] = canonical_json_sha256(altered_result["folds"])
    forged.publish("experiments", original, altered_result)
    forged_sha = forged.digest("experiments", original)
    mismatch = tmp_path / "mismatch"
    final_output = mismatch
    count = len(calls)
    command(*replay, "--output", str(mismatch), error="rolling_test_failed", source=forged)
    assert calls[count:] == [v1, v1]
    assert not mismatch.exists()
    assert not list(tmp_path.glob(".rolling-stage-*"))
    assert forged.digest("experiments", original) == forged_sha
    assert {path: file_sha256(path) for path in paths} == digests
    receipt_paths = list(forged.root.glob("formula_failures/*/result.json"))
    assert len(receipt_paths) == 1
    failure = json.loads(receipt_paths[0].read_text(encoding="utf-8"))
    assert (failure["code"], failure["rolling_id"]) == ("rolling_test_failed", original)

    failed = tmp_path / "failed"
    for path, error in (
        (leaf / "manifest.json", "snapshot_unavailable"),
        (leaf / "market.parquet", "snapshot_unavailable"),
        (evidence, "evidence_unavailable"),
        (store.path("formulas", v1), "formula_version_unavailable"),
        (experiment / "selection.json", "invalid_rolling_result"),
        (experiment / "trial-1-1.json", "invalid_rolling_result"),
        (experiment / "trials.json", "invalid_rolling_result"),
    ):
        original_bytes = path.read_bytes()
        path.unlink()
        command(*replay, "--output", str(failed), error=error)
        path.write_bytes(original_bytes[:-1] + b"!")
        command(*replay, "--output", str(failed), error=error)
        path.write_bytes(original_bytes)
        assert not failed.exists()
    runtime = rolling_validation.source_provenance()
    monkeypatch.setattr(rolling_validation, "source_provenance", lambda: {**runtime, "python_version": "changed"})
    command(*replay, "--output", str(failed), error="runtime_mismatch")
    assert not failed.exists() and {path: file_sha256(path) for path in paths} == digests
    receipts = [
        json.loads(path.read_text(encoding="utf-8")) for path in store.root.glob("formula_failures/*/result.json")
    ]
    assert len(receipts) == 16 and all(row["rolling_id"] == original for row in receipts)


def test_rolling_budget_rejects_before_scoring(rolling_case, monkeypatch):
    store, data, plan_path, _, command, _, plan = rolling_case
    monkeypatch.setattr(rolling_validation, "causal_scores", lambda *_: pytest.fail("unexpected scoring"))
    plan("under_budget", budget=3, error="requires 4 slots, 3 available")
    assert not (store.root / "experiments").exists()
    (receipt,) = store.list("formula_failures")
    assert (receipt["code"], receipt["required"], receipt["available"]) == ("insufficient_trial_budget", 4, 3)
    raw = json.loads(plan_path.read_text(encoding="utf-8"))
    raw["trial_budget"] = True
    atomic_json(plan_path, raw)
    command("rolling-plan", "--data-root", str(data), "--plan", str(plan_path), error="invalid_rolling_plan")


@pytest.mark.parametrize("fault", [RuntimeError, KeyboardInterrupt])
def test_rolling_stopped_run_preserves_original_slots(tmp_path, rolling_case, monkeypatch, fault):
    store, data, _, (v1, v2), command, _, plan = rolling_case
    identifier, _, _ = plan("stopped")
    original_score = rolling_validation.causal_scores
    calls = []
    tested = []
    run = ("rolling-run", "--data-root", str(data), "--rolling-id", identifier)
    read = ("rolling-trials", "--rolling-id", identifier)
    reserved = command(*read)
    assert [row["reason"] for row in reserved["candidates"]] == ["awaiting_execution"] * 4

    with FileLock(store.root / ".locks" / f"{identifier}.lock", timeout=0):

        def unexpected(*_):
            calls.append("scored under competing lock")
            raise AssertionError("Competing run scored a candidate")

        monkeypatch.setattr(rolling_validation, "causal_scores", unexpected)
        command(*run, error="rolling_plan_busy")
    assert calls == []

    def interrupted(market, sessions, instruments, through, version):
        calls.append(version.id)
        if len(calls) == 2:
            raise fault("controlled stop in second candidate")
        return original_score(market, sessions, instruments, through, version)

    test_fold = rolling_validation._test_fold

    def observe_test(rolling_id, index, *args):
        destination = args[-1]
        trials = destination.read_experiment_record(rolling_id, "trials")
        assert trials["budget"] == reserved["budget"]
        assert all(row["checkpoint_sha256"] is not None for row in trials["candidates"])
        tested.append(index)
        return test_fold(rolling_id, index, *args)

    monkeypatch.setattr(rolling_validation, "causal_scores", interrupted)
    monkeypatch.setattr(rolling_validation, "_test_fold", observe_test)
    if fault is RuntimeError:
        command(*run, error="selection_failed")
    else:
        with pytest.raises(KeyboardInterrupt, match="controlled stop"):
            rolling_validation.run_rolling(identifier, store=store, data_root=data)
    assert calls == [v2, v1] and tested == []
    status = command(*read)
    failure = "failed" if fault is RuntimeError else "interrupted"
    assert status["budget"] == reserved["budget"]
    assert [row["status"] for row in status["candidates"]] == ["evaluated", failure, "not_executed", "not_executed"]
    assert [row["reason"] for row in status["candidates"][-2:]] == ["run_interrupted_before_candidate"] * 2
    assert not store.exists("experiments", identifier)
    experiment = store.path("experiments", identifier).parent
    original_files = {path: file_sha256(path) for path in experiment.glob("*.json")}

    completed = command(*run)
    assert calls == [v2, v1, v2, v1, v1] and tested == [2]
    assert [row["winner"] for row in completed["folds"]] == [None, v1]
    sealed = command(*read)
    assert [row["status"] for row in sealed["candidates"]] == ["not_selected", failure, "not_selected", "selected"]
    assert sealed["candidates"][0]["checkpoint_sha256"] == status["candidates"][0]["checkpoint_sha256"]
    assert {path: file_sha256(path) for path in original_files} == original_files
    assert command(*run) == completed and len(calls) == 5 and tested == [2]

    replay = command(
        "rolling-replay", "--data-root", str(data), "--rolling-id", identifier, "--output", str(tmp_path / "replayed")
    )
    assert replay == completed
    assert calls[5:] == [v2, v2, v1, v1] and tested == [2, 2]
    assert {path: file_sha256(path) for path in original_files} == original_files
