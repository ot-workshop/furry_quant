from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from finance_quant.application import formula_library
from finance_quant.application.formula_drafts import _checked_draft
from finance_quant.application.pe_screen import RULE_VERSION, _screen_rows, screen_conditions
from finance_quant.research.factor_expression import evaluate_expression, parse_expression
from finance_quant.research.manual_formula import ExpressionVersion, read_formula_version
from finance_quant.task_contracts import TaskConflict

CONDITIONS = {"version": RULE_VERSION, "pe_limit": 10, "price_basis": "adjusted_close", "sessions": 1}
SIGNAL = "2025-12-08"
PREVIOUS = "2025-12-05"
ORIGINAL = "pe低于10并且量价齐升"


@pytest.mark.parametrize("expression", ["pb", "ttm_net_profit / total_mv"])
def test_save_alpha_candidate_preserves_sealed_valuation_version(monkeypatch, expression):
    old = ExpressionVersion.from_input({"operator": "expression", "expression": expression})
    selection = {"alpha_task_id": "search", "horizon_id": "d1", "fold": 1, "formula_id": old.id}
    source = {**selection, "selection_sha256": "a" * 64}
    candidate = {"expression": expression, "formula_version": old.as_dict()}
    output = {"alpha_source": source, "formula_id": old.id}
    preview = {"id": "preview", "status": "succeeded", "result": {"formula_preview": output}}
    service = SimpleNamespace(store=SimpleNamespace(get=lambda *_args, **_kw: preview))
    monkeypatch.setattr(
        formula_library, "sealed_alpha_candidate", lambda *_args: (candidate, {"mode": "mutation"}, source)
    )
    monkeypatch.setattr(formula_library, "publish_revision", lambda *_args, **kw: kw["prepare"]())
    connection = SimpleNamespace(begin=nullcontext)
    document = {"name": "Legacy valuation candidate", "preview_task_id": "preview", **selection}
    saved = formula_library.save_alpha_candidate(connection, service, document, "test-save")
    assert saved["formula_id"] == old.id and saved["formula_version"] == old.as_dict()
    assert saved["alpha_source"]["formula_id"] == old.id
    assert formula_library.validate_draft(expression)["formula_id"] != old.id
    output["formula_id"] = "unrelated"
    with pytest.raises(TaskConflict, match="请先成功试算"):
        formula_library.save_alpha_candidate(connection, service, document, "wrong-preview")


def test_valuations_are_versioned_and_late_observations_stay_excluded():
    old = ExpressionVersion(parse_expression("-pb"))
    new = ExpressionVersion.from_input({"operator": "expression", "expression": "-pb"}, strict_valuation=True)
    assert old.operation_version == "daily-expression-v3" and read_formula_version(old.as_dict()) == old
    assert new.operation_version == "daily-expression-v4" and read_formula_version(new.as_dict()) == new
    assert old.id != new.id

    frame = pd.DataFrame(
        {
            "instrument": ["SZ000001"] * 3,
            "date": pd.to_datetime(["2025-12-08", "2025-12-09", "2025-12-10"]),
            "pb": [2.0, 2.1, 0],
            "pb_asof": ["2025-12-08", "2025-12-09", "2025-12-10"],
            "pb_available_at": ["2025-12-08T18:00:00+08:00", "2025-12-09T18:01:00+08:00", None],
        }
    )
    values, reasons = evaluate_expression(frame, new.expression, strict_valuation=True)
    assert values.iloc[0] == -2 and values.iloc[1:].isna().all()
    assert reasons.tolist() == [None, "late_valuation", "nonpositive_valuation"]


def test_text_draft_keeps_the_original_conditions_and_rejects_model_scope():
    draft = {"kind": "screen", "pe_limit": 10, "price_basis": "adjusted_close", "sessions": 1}
    assert _checked_draft(draft, "zh", ORIGINAL) == {"kind": "screen", "conditions": CONDITIONS}
    for changed in ({"pe_limit": 20}, {"sessions": 2}, {"price_basis": "close"}, {"codes": ["000001.SZ"]}):
        assert _checked_draft(draft | changed, "zh", ORIGINAL)["kind"] == "clarification"
    assert (
        _checked_draft({"kind": "draft", "expression": "close", "direction": "higher"}, "zh", ORIGINAL)["kind"]
        == "clarification"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"pe_limit": True},
        {"pe_limit": 0},
        {"pe_limit": float("inf")},
        {"pe_limit": 10**400},
        {"sessions": 1.0},
        {"sessions": 0},
        {"sessions": 253},
        {"price_basis": "open"},
        {"version": "old"},
        {"or": True},
    ],
)
def test_invalid_structured_conditions_are_rejected(change):
    with pytest.raises(ValueError):
        screen_conditions(CONDITIONS | change)


@pytest.mark.parametrize(
    ("change", "prior", "reasons"),
    [
        ({}, {}, []),
        ({"pe_ttm": 10}, {}, ["pe_at_or_above_limit"]),
        ({"pe_ttm": 0}, {}, ["nonpositive_pe"]),
        ({"pe_ttm": None}, {}, ["missing_pe"]),
        ({"pe_ttm_available_at": "2025-12-08T18:01:00+08:00"}, {}, ["late_pe"]),
        ({"pe_ttm_available_at": "2025-12-08T18:00:00"}, {}, ["unverified_pe_time"]),
        ({"valuation_asof": PREVIOUS}, {}, ["pe_not_for_signal_day"]),
        ({"close": 50, "adj_factor": 2}, {}, ["price_not_up"]),
        ({"volume": 100}, {}, ["volume_not_up"]),
        ({"is_suspended": True}, {}, ["suspended_session"]),
        ({}, None, ["missing_session"]),
        ({}, {"adj_factor": 0}, ["missing_or_invalid_price_volume"]),
        ({}, {"adjustment_available_at": "2025-12-05T18:01:00+08:00"}, ["late_adjustment"]),
    ],
)
def test_screen_uses_calendar_pairs_and_only_asof_data(change, prior, reasons):
    good = {
        "instrument": "SZ000001",
        "close": 105,
        "adj_factor": 1,
        "volume": 110,
        "is_suspended": False,
        "pe_ttm": 9,
        "valuation_asof": SIGNAL,
        "pe_ttm_available_at": f"{SIGNAL}T18:00:00+08:00",
        "date": datetime.fromisoformat(SIGNAL),
        "adjustment_available_at": f"{SIGNAL}T15:00:00+08:00",
    }
    previous = {
        **good,
        "date": datetime.fromisoformat(PREVIOUS),
        "close": 100,
        "volume": 100,
        "adjustment_available_at": f"{PREVIOUS}T15:00:00+08:00",
    }
    frame = pd.DataFrame(
        [
            good | change,
            previous | {"date": datetime(2025, 12, 4)},
            *([previous | prior] if prior is not None else []),
        ]
    )
    plan = {
        "signal_day": SIGNAL,
        "comparison_day": PREVIOUS,
        "cutoff": f"{SIGNAL}T18:00:00+08:00",
        "comparison_cutoff": f"{PREVIOUS}T18:00:00+08:00",
        "conditions": CONDITIONS,
        "codes": ["000001.SZ"],
        "adjustment_source": "observed_timestamp",
    }
    [row] = _screen_rows(frame, plan)
    assert row["reasons"] == reasons
    assert row["matched"] == (not reasons)
    future = pd.DataFrame([good | {"date": datetime(2025, 12, 9), "pe_ttm": 1, "close": 500}])
    assert _screen_rows(pd.concat([frame, future], ignore_index=True), plan) == [row]
