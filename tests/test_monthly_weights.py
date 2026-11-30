"""Contract tests for the offline monthly weighting experiment."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pandas as pd
import pytest

from finance_quant.application.monthly_weights import plan_monthly_weights, run_monthly_weights
from finance_quant.checksums import canonical_json_sha256
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import load_frozen_snapshot
from finance_quant.monthly_weights import main
from finance_quant.research import monthly_weights as model
from finance_quant.storage import ResultStore
from support.monthly_weights_fixture import create_fixture


def _training_rows(count, scores=None, labels=None):
    days = pd.bdate_range("2024-06-03", periods=count).strftime("%Y-%m-%d").tolist()
    scores = scores or (list(range(8)), [1, 0, 2, 3, 4, 5, 6, 7])
    labels = list(range(8)) if labels is None else labels
    return days, [
        {
            "date": day,
            "instrument": f"SH{index:06d}",
            "aligned_factors": dict(zip(model.FACTORS, values, strict=True)),
            "forward_return": labels[index],
            "exclusion": None,
        }
        for day in days
        for index, values in enumerate(zip(*scores, strict=True))
    ]


def test_hand_calculated_spearman_and_59_60_boundary():
    days, rows = _training_rows(60)
    short = model.choose_weights(days[:-1], rows[:-8])
    full = model.choose_weights(days, rows)
    secondary_ic = 1 - 6 * (1**2 + 1**2) / (8 * (8**2 - 1))
    expected = (1 / (1 + secondary_ic) + 4 / 7) / 2
    assert short["valid_signal_days"] == 59
    assert short["fallback_reason"] == "insufficient_common_days"
    assert short["weights"] == model.STATIC
    assert full["valid_signal_days"] == 60
    assert full["fallback_reason"] is None
    assert full["statistics"]["momentum"]["mean_rank_ic"] == pytest.approx(1)
    assert full["statistics"]["volatility"]["mean_rank_ic"] == pytest.approx(secondary_ic)
    assert full["statistics"]["volatility"]["icir"] is None
    assert full["weights"] == pytest.approx({"momentum": expected, "volatility": 1 - expected})


def test_constant_missing_and_negative_samples():
    ranks = list(range(8))
    days, rows = _training_rows(60, (ranks[::-1], ranks[::-1]))
    negative = model.choose_weights(days, rows)
    assert negative["fallback_reason"] == "zero_positive_rank_ic"
    assert negative["weights"] == model.STATIC
    assert negative["statistics"]["momentum"]["mean_rank_ic"] == pytest.approx(-1)
    rows[-1]["exclusion"] = "unknown_label_availability"
    missing = model.choose_weights(days, rows)
    assert missing["valid_signal_days"] == 59
    assert missing["daily"][-1]["common_stocks"] == 7
    assert all(value is None for value in missing["daily"][-1]["rank_ic"].values())

    constant_days, constant_factor = _training_rows(1, (ranks, [1] * 8))
    record = model.choose_weights(constant_days, constant_factor)
    assert record["daily"][0]["exclusion"] == "constant_factor"
    label_days, constant_label = _training_rows(1, labels=[0] * 8)
    assert model.choose_weights(label_days, constant_label)["daily"][0]["exclusion"] == "constant_label"


@pytest.mark.parametrize(
    ("aligned_scores", "expected"),
    [((list(range(8)), list(range(8))[::-1]), 0.7), ((list(range(8))[::-1], list(range(8))), 0.3)],
)
def test_weight_caps(aligned_scores, expected):
    days, rows = _training_rows(60, aligned_scores)
    weights = model.choose_weights(days, rows)["weights"]
    assert weights == {"momentum": expected, "volatility": 1 - expected}


def test_label_maturity_boundary_embargo_and_reason():
    row = SimpleNamespace(
        date="2025-01-21",
        entry_date="2025-01-22",
        exit_date="2025-01-23",
        instrument="SH600000",
        exclusion=None,
        forward_return=0.0,
    )
    entry = row.entry_date, row.instrument
    exit_ = row.exit_date, row.instrument
    cutoff = model.clock("2025-01-24", 18)
    evidence = {
        entry: (model.clock(row.entry_date, 10), None, model.clock(row.entry_date, 15)),
        exit_: (model.clock(row.exit_date, 10), None, cutoff),
    }
    statuses = {entry: False, exit_: False}

    def receipt(*, boundary="2025-01-27", embargo="2025-01-24"):
        return model.label_receipt(row, evidence, statuses, cutoff, boundary=boundary, embargo=embargo)

    assert receipt()["forward_return"] == 0
    assert receipt()["label_available_at"] == cutoff.isoformat()
    evidence[exit_] = evidence[exit_][:2] + (model.clock(row.exit_date, 14),)
    assert receipt()["label_available_at"] == model.clock(row.exit_date, 15).isoformat()
    evidence[exit_] = evidence[exit_][:2] + (cutoff + pd.Timedelta(nanoseconds=1),)
    assert receipt()["label_exclusion"] == model.EVIDENCE_UNAVAILABLE
    assert receipt(boundary=None, embargo=None)["label_exclusion"] == "late_label"
    evidence[exit_] = evidence[exit_][:2] + (None,)
    assert receipt()["label_exclusion"] == model.EVIDENCE_UNAVAILABLE
    assert receipt(boundary=None, embargo=None)["label_exclusion"] == "unknown_label_availability"
    assert receipt(embargo=row.exit_date)["label_exclusion"] == "embargo_exit"
    assert receipt(boundary=row.exit_date)["label_exclusion"] == "out_of_training_boundary"
    row.exclusion = "non_trading_entry_or_exit"
    assert receipt()["label_exclusion"] == model.EVIDENCE_UNAVAILABLE
    assert receipt(boundary=None, embargo=None)["label_exclusion"] == "non_trading_entry_or_exit"
    evidence[exit_] = evidence[exit_][:2] + (cutoff,)
    assert receipt()["label_exclusion"] == "non_trading_entry_or_exit"
    row.exclusion = None
    statuses[entry] = None
    assert receipt()["label_exclusion"] == model.EVIDENCE_UNAVAILABLE
    assert receipt(boundary=None, embargo=None)["label_exclusion"] == "unknown_endpoint_trading_status"


def _planned(root, scenario="baseline"):
    data, request = create_fixture(root, scenario)
    store = ResultStore(root / "runs")
    identifier = plan_monthly_weights(request, data_root=data, store=store)
    record = store.root / ".monthly-weights" / identifier
    return data, store, identifier, record, json.loads((record / "plan.json").read_bytes())


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    return _planned(tmp_path_factory.mktemp("monthly") / "baseline")


def test_two_sealed_windows_and_future_perturbations(tmp_path, baseline):
    original = baseline[-1]
    first, second = original["months"]
    assert (first["first_execution"], first["signal_date"], first["cutoff_day"]) == (
        "2025-02-05",
        "2025-01-27",
        "2025-01-24",
    )
    assert (second["first_execution"], second["signal_date"], second["cutoff_day"]) == (
        "2025-03-03",
        "2025-02-28",
        "2025-02-27",
    )
    for month in (first, second):
        assert len(month["window_dates"]) == 126
        assert len(month["observations"]) == 126 * 12
        assert month["valid_signal_days"] >= 60
        assert month["fallback_reason"] is None
        accepted = [row for row in month["observations"] if row["exclusion"] is None]
        assert max(row["exit_date"] for row in accepted) < min(first["signal_date"], month["cutoff_day"])
        assert max(row["label_available_at"] for row in accepted) <= month["training_evidence_cutoff_at"]
        assert all(row["aligned_factors"]["volatility"] <= 0 for row in accepted)
    assert first["weights"] != second["weights"]
    holiday_label = next(row for row in first["observations"] if row["date"] == "2025-01-24")
    assert (holiday_label["entry_date"], holiday_label["exit_date"]) == ("2025-01-27", "2025-02-05")

    future = _planned(tmp_path / "future", "holdout-perturbation")[-1]
    assert original["months"] == future["months"]
    assert original["signal_sha256"] != future["signal_sha256"]
    matured = _planned(tmp_path / "matured", "mature-perturbation")[-1]
    assert [row["weights"] for row in original["months"]] != [row["weights"] for row in matured["months"]]
    assert original["signal_sha256"]["static"] == matured["signal_sha256"]["static"]


def test_both_months_seal_at_first_cutoff(tmp_path, baseline):
    first, second = baseline[-1]["months"]
    common_exit_days = sorted(
        {row["exit_date"] for row in first["observations"] if row["exclusion"] is None}
        & {row["exit_date"] for row in second["observations"] if row["exclusion"] is None}
    )
    delayed_days = set(common_exit_days[:56])
    plans = []
    for hour in (18, 19):
        root = tmp_path / f"arrival-{hour}"
        data, request = create_fixture(root)
        evidence_path = data / "availability.json"
        evidence = json.loads(evidence_path.read_bytes())
        for row in evidence["rows"]:
            if row["date"] in delayed_days:
                row["open_available_at"] = model.clock(first["cutoff_day"], hour).isoformat()
        atomic_json(evidence_path, evidence)
        store = ResultStore(root / "runs")
        identifier = plan_monthly_weights(request, data_root=data, store=store)
        plan = json.loads((store.root / ".monthly-weights" / identifier / "plan.json").read_bytes())
        plans.append(plan["months"])

    on_time, late = plans
    for index, (expected, eligible, excluded) in enumerate(zip((first, second), on_time, late, strict=True)):
        assert eligible["weights"] == expected["weights"]
        assert eligible["valid_signal_days"] == expected["valid_signal_days"]
        assert excluded["window_dates"] == expected["window_dates"]
        assert excluded["embargo_exit_from"] == expected["embargo_exit_from"]
        assert excluded["valid_signal_days"] < eligible["valid_signal_days"], index
        assert excluded["row_exclusions"][model.EVIDENCE_UNAVAILABLE] >= len(delayed_days) * 12
        assert eligible["training_evidence_cutoff_at"] == excluded["training_evidence_cutoff_at"] == first["cutoff_at"]
    assert late[1]["fallback_reason"] == "insufficient_common_days"
    assert late[1]["weights"] == model.STATIC


@pytest.mark.parametrize(
    ("field", "day", "signal_day", "reason_field"),
    [
        ("open_available_at", "2025-01-23", "2025-01-21", "label_exclusion"),
        ("close_available_at", "2025-01-21", "2025-01-21", "signal_exclusion"),
    ],
)
def test_sealed_training_cannot_detect_later_evidence(tmp_path, field, day, signal_day, reason_field):
    plans = []
    instrument = "SH600000"
    for suffix, available in (("missing", None), ("during-holdout", "2025-02-10T16:00:00+08:00")):
        root = tmp_path / suffix
        data, request = create_fixture(root)
        evidence_path = data / "availability.json"
        document = json.loads(evidence_path.read_bytes())
        observation = next(row for row in document["rows"] if (row["date"], row["instrument"]) == (day, instrument))
        observation[field] = available
        atomic_json(evidence_path, document)
        store = ResultStore(root / "runs")
        identifier = plan_monthly_weights(request, data_root=data, store=store)
        plan = json.loads((store.root / ".monthly-weights" / identifier / "plan.json").read_bytes())
        plans.append(plan["months"])

    assert canonical_json_sha256(plans[0]) == canonical_json_sha256(plans[1])
    assert plans[0] == plans[1]
    for month in plans[0]:
        row = next(row for row in month["observations"] if (row["date"], row["instrument"]) == (signal_day, instrument))
        assert row["exclusion"] == row[reason_field] == model.EVIDENCE_UNAVAILABLE
        assert row["aligned_factors"] is None
        if reason_field == "signal_exclusion":
            assert row["label_available_at"] is not None and row["forward_return"] is not None
        else:
            assert row["label_available_at"] is None and row["forward_return"] is None


def test_signal_inputs_known_at_close_and_labels_are_separate(baseline):
    data, _, _, _, plan = baseline
    frozen = load_frozen_snapshot(data, plan["snapshot"])
    market, _, calendar, _ = frozen.inputs
    sessions = pd.DatetimeIndex(calendar.loc[calendar["is_open"], "date"])
    instruments = sorted(market["instrument"].unique())
    evidence = model.parse_availability(
        json.loads((data / plan["evidence"]["path"]).read_bytes()),
        versions=plan["snapshot"],
        instruments=set(instruments),
        days=set(sessions.strftime("%Y-%m-%d")),
    )
    signal = "2025-01-27"
    equal, late, unknown, suspended = instruments[:4]
    market = market.copy()
    market.loc[market.date.eq(pd.Timestamp(signal)) & market.instrument.eq(suspended), "is_suspended"] = True
    for code, stamp in (
        (equal, model.clock(signal, 18)),
        (late, model.clock(signal, 18) + pd.Timedelta("1ns")),
        (unknown, None),
    ):
        available = evidence[signal, code]
        evidence[signal, code] = (None, stamp, available[2])
    history, reasons, _ = model.score_sections(market, sessions, instruments, evidence)
    assert (signal, equal) in history
    assert reasons[signal, late] == "late_signal_input"
    assert reasons[signal, unknown] == "unknown_signal_input_availability"
    assert reasons[signal, suspended] == "suspended_signal"
    assert reasons["2025-02-14", equal] == "unknown_signal_trading_status"


def test_qlib_month_continuation_weights_replay_and_tamper(baseline, tmp_path):
    data, store, identifier, record, plan = baseline
    original = run_monthly_weights(identifier, data_root=data, store=store)
    variants = original["report"]["variants"]
    assert variants["dynamic"]["account_sha256"] != variants["static"]["account_sha256"]
    assert variants["dynamic"]["binding"]["weights"] == [month["weights"] for month in plan["months"]]
    for variant in variants.values():
        assert len(variant["equity"]) == 1 + sum(len(month["executions"]) for month in plan["months"])
        first, second = variant["months"]
        assert second["anchor_date"] == first["last_execution"]
        for field in ("cash_yuan", "account_yuan", "positions"):
            assert first[f"closing_{field}"] == second[f"opening_{field}"]
        for row in variant["signals"]:
            assert row["composite"] == sum(row["scores"][name] * row["weights"][name] for name in model.FACTORS)
        assert (first["cost_yuan"] + second["cost_yuan"]) == pytest.approx(variant["metrics"]["total_cost_amount"])
    assert all(
        row["weights"]
        == next(month["weights"] for month in plan["months"] if (row["execution_date"] in month["executions"].values()))
        for row in variants["dynamic"]["signals"]
    )
    assert original["report"]["weight_switch_topk"] == plan["weight_switch_topk"]
    assert plan["weight_switch_topk"][1]["added"] and plan["weight_switch_topk"][1]["removed"]
    assert all(
        not any(row["date"] == "2025-02-14" and row["instrument"] == "SH600000" for row in variant["trades"])
        for variant in variants.values()
    )
    replay = ResultStore(tmp_path / "replay")
    assert run_monthly_weights(identifier, data_root=data, store=store, replay=replay) == original
    assert (replay.root / ".monthly-weights" / identifier / "result.json").read_bytes() == (
        record / "result.json"
    ).read_bytes()

    original_bytes = (record / "result.json").read_bytes()
    altered = json.loads(original_bytes)
    altered["report"]["variants"]["dynamic"]["months"][0]["cost_yuan"] += 1
    atomic_json(record / "result.json", altered)
    failed = ResultStore(tmp_path / "replay-failed")
    with pytest.raises(ValueError, match="frozen digest"):
        run_monthly_weights(identifier, data_root=data, store=store, replay=failed)
    assert not failed.root.exists()

    altered["summary_sha256"] = canonical_json_sha256(altered["report"])
    atomic_json(record / "result.json", altered)
    with pytest.raises(ValueError, match="differs from the original"):
        run_monthly_weights(identifier, data_root=data, store=store, replay=failed)
    assert not failed.root.exists()
    (record / "result.json").write_bytes(original_bytes)


def test_all_month_fallback_matches_static_execution(tmp_path):
    data, store, identifier, _, plan = _planned(tmp_path / "fallback", "fallback")
    assert all(month["fallback_reason"] == "insufficient_common_days" for month in plan["months"])
    assert all(month["row_exclusions"][model.EVIDENCE_UNAVAILABLE] for month in plan["months"])
    variants = run_monthly_weights(identifier, data_root=data, store=store)["report"]["variants"]
    for field in ("signals", "equity", "positions", "trades", "orders", "months", "account_sha256"):
        assert variants["static"][field] == variants["dynamic"][field]


@pytest.mark.parametrize("edit", ["plan", "evidence", "parquet"])
def test_changed_inputs_stop_before_execution_and_record_failure(tmp_path, edit, monkeypatch):
    data, store, identifier, record, plan = _planned(tmp_path / edit)
    if edit == "plan":
        target = record / "plan.json"
        plan["months"][0]["weights"] = {"momentum": 0.5, "volatility": 0.5}
        atomic_json(target, plan)
    else:
        target = (
            data / plan["evidence"]["path"]
            if edit == "evidence"
            else data / plan["snapshot"]["snapshot_dir"] / "market.parquet"
        )
        with target.open("ab") as stream:
            stream.write(b" ")
    monkeypatch.setattr(
        "finance_quant.application.monthly_weights.run_qlib",
        lambda *args, **kwargs: pytest.fail("Qlib must not start when frozen bytes differ"),
    )
    assert main(["--data-root", str(data), "--runs-dir", str(store.root), "run", identifier]) == 1
    assert not (record / "result.json").exists()
    receipts = list((store.root / ".monthly-weights" / "failures").glob("*.json"))
    assert len(receipts) == 1
    assert json.loads(receipts[0].read_bytes())["status"] == "failed"
