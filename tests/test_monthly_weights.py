"""Maturity and embargo checks shared by daily, weekly and monthly allocation."""

from types import SimpleNamespace

import pandas as pd

from finance_quant.research import weight_evidence as model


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
