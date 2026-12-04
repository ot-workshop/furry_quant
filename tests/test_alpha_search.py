"""Alpha-GPT admission, candidate budget and partial horizon outcomes."""

from contextlib import nullcontext
from types import SimpleNamespace

import pandas as pd
import pytest

from finance_quant.application import alpha_search as search
from finance_quant.application.alpha_search_model import _expression as model_expression
from finance_quant.configuration import BacktestConfig
from finance_quant.research.manual_formula import ExpressionVersion


@pytest.mark.parametrize("fields", [["close"], ["close", "adjusted_close", "volume"], ["roe_ttm", "pb"]])
def test_transformer_proposals_rotate_through_selected_fields(fields):
    for index, field in enumerate([*fields, fields[0]]):
        text = model_expression({"field_names": fields}, [1, 4, 6], index)
        version = ExpressionVersion.from_input({"operator": "expression", "expression": text})
        assert version.expression.logical_fields == {field}


def test_seed_admission_distinguishes_logical_and_physical_fields(monkeypatch):
    sessions = pd.bdate_range("2024-01-02", periods=21)
    market = pd.DataFrame(columns=["close", "adj_factor"])
    calendar = pd.DataFrame({"date": sessions, "is_open": True})
    manifest = {"is_synthetic": True, "universe_type": "fixed_user_selection"}
    monkeypatch.setattr(
        search, "load_configured_snapshot", lambda *_args, **_kwargs: (market, None, calendar, manifest)
    )
    config = SimpleNamespace(financials=None, backtest=BacktestConfig("2024-01-02", "2024-02-02"))
    frozen = SimpleNamespace(binding=lambda: {})
    dates = sessions.strftime("%Y-%m-%d").tolist()
    folds = [
        {
            "train": dates[start : start + 2],
            "validation": dates[start + 3 : start + 5],
            "test": dates[start + 6 : start + 8],
        }
        for start in (0, 10)
    ]
    options = {
        "horizon_ids": ["d1"],
        "mode": "template",
        "folds": folds,
        "observation_cutoffs": [f"{dates[index]}T18:00:00+08:00" for index in (9, 20)],
        "budget": {"candidates_per_fold": 2, "seconds_per_fold": 20, "total_seconds": 40},
        "field_names": ["adjusted_close"],
    }
    good = search.freeze_alpha_search(config, frozen, {}, seeds=["lag(adjusted_close, 1)"], **options)
    assert good["field_names"] == ["adjusted_close"]
    with pytest.raises(ValueError, match="冻结计划"):
        search.freeze_alpha_search(config, frozen, {}, seeds=[["field", "close"]], **options)


@pytest.mark.parametrize("state", ["failed", "not_run", "cancelled", "no_qualified_candidate"])
def test_horizon_keeps_completed_fold_and_incomplete_reason(state):
    incomplete = {"fold": 2, "status": state, "reason": f"reason_{state}"}
    completed = {"fold": 1, "status": "completed", "holdout": {"backtest_id": "actual-run"}}
    summary = search._horizon_result("d1", [completed, incomplete])
    assert summary["status"] == "partially_completed"
    assert summary["reason"] == incomplete["reason"]
    assert summary["folds"] == [completed, incomplete]


@pytest.fixture
def search_fold(monkeypatch):
    plan = {
        "mode": "template",
        "field_names": ["close"],
        "seeds": ["close"],
        "budget": {"candidates_per_fold": 2},
        "min_valid_days": 2,
    }
    dates = ["2024-01-03", "2024-01-04"]
    fold = {name: {"days": dates} for name in ("train", "validation")}
    stages = {name: {"cutoff": None, "next_start": None, "previous_day": None} for name in fold}
    monkeypatch.setattr(search, "_decision_limits", lambda *_args: stages)
    monkeypatch.setattr(search, "_stage_rows", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(search, "_coverage", lambda _rows: {"valid_signal_days": 2})
    monkeypatch.setattr(search, "with_scores", lambda _labels, scores: list(scores))
    monkeypatch.setattr(search, "row_summary", lambda _rows: {})
    monkeypatch.setattr(
        search, "diagnostics", lambda *_args, **_kwargs: {"daily": [{"date": day, "rank_ic": 0.5} for day in dates]}
    )
    monkeypatch.setattr(search, "_summary", lambda *_args, **_kwargs: {"rank_ic": {"mean": 0.5, "valid_dates": 2}})

    def execute(options=None, *, proposer=None):
        return search._search_fold(
            plan if options is None else {**plan, **options},
            "d1",
            1,
            fold,
            None,
            pd.DatetimeIndex(dates),
            (),
            {},
            None,
            10,
            proposer,
            lambda: False,
        )

    return execute


@pytest.mark.parametrize("mode", ["template", "mutation", "transformer"])
def test_each_search_mode_rejects_proposals_outside_logical_scope(search_fold, monkeypatch, mode):
    proposal = {"expression": "rolling_mean(close, 2)"}
    monkeypatch.setattr(search, "_builtin_proposal", lambda *_args: proposal)
    monkeypatch.setattr(search, "monotonic", lambda: 0)

    def unexpected(*_args, **_kwargs):
        pytest.fail("An unselected logical field reached scoring")

    monkeypatch.setattr(search, "causal_scores", unexpected)
    proposer = SimpleNamespace(propose=lambda *_args, **_kwargs: proposal, observe=lambda *_args, **_kwargs: None)
    result = search_fold(
        {"mode": mode, "field_names": ["adjusted_close"], "seeds": []}, proposer=lambda *_args: nullcontext(proposer)
    )
    assert result["status"] == "no_qualified_candidate"
    assert [row["reason"] for row in result["attempts"]] == ["invalid_candidate", "invalid_candidate"]


def test_timed_out_duplicate_does_not_remove_previously_committed_scores(search_fold, monkeypatch):
    monkeypatch.setattr(search, "_builtin_proposal", lambda *_args: {"expression": "close"})
    values = iter([0, 0, 0, 0, 0, 10])
    monkeypatch.setattr(search, "monotonic", values.__next__)
    monkeypatch.setattr(search, "causal_scores", lambda *_args, **_kwargs: {("2024-01-03", "SH600000"): 0.5})
    result = search_fold()
    first, duplicate = result["attempts"]
    assert result["status"] == "selected" and result["reason"] == "budget_exhausted"
    assert first["status"] == "evaluated" and result["winner"] == first["formula_id"]
    assert duplicate["reason"] == "duplicate_formula" and duplicate["formula_id"] == first["formula_id"]
    assert list(result["validation"]) == [first["formula_id"]]


def test_holdout_coverage_recounts_durable_rows_when_summary_is_separate(monkeypatch):
    version = search._version("close", {"close"})
    evaluated = {
        "rank_ic": {"summary": {"rank_ic": {"valid_dates": 2}}},
        "rows": [
            {
                "date": "2024-01-02",
                "entry_date": "2024-01-03",
                "exit_date": "2024-01-04",
                "label_available_at": "2024-01-04T15:00:00+08:00",
                "label_exclusion": None,
                "exclusion": None,
            },
            {
                "date": "2024-01-02",
                "entry_date": "2024-01-03",
                "exit_date": "2024-01-04",
                "label_available_at": "2024-01-04T15:00:00+08:00",
                "label_exclusion": None,
                "exclusion": "missing_candidate_score",
            },
        ],
    }
    store = SimpleNamespace(get=lambda *_args: evaluated)
    monkeypatch.setattr(search, "_test_fold", lambda *_args, **_kwargs: {"evaluation_id": "real-evaluation"})
    result = search._held_out(
        {
            "observation_cutoffs": ["2024-02-01T18:00:00+08:00"],
            "certification": "synthetic",
            "availability_sha256": "0" * 64,
            "portfolio": {},
            "min_valid_days": 2,
        },
        {"test": {"start_index": 0, "end_index": 1}},
        {
            "winner": version.id,
            "reason": None,
            "fold": 1,
            "attempts": [{"formula_id": version.id, "formula_version": version.as_dict()}],
        },
        "d1",
        None,
        None,
        pd.bdate_range("2024-01-02", periods=4),
        (),
        {},
        None,
        store,
        "search-example",
    )
    assert result["status"] == "completed"
    assert result["holdout"]["coverage"]["retained"] == 2
    assert result["holdout"]["coverage"]["scored_stock_days"] == 1


@pytest.mark.parametrize("saved_sha", [None, "different-selection"])
def test_explicit_holdout_cannot_generate_or_change_selection(tmp_path, monkeypatch, saved_sha):
    market = pd.DataFrame({"instrument": ["SH600000"]})
    calendar = pd.DataFrame({"date": pd.bdate_range("2024-01-02", periods=4), "is_open": True})
    frozen = SimpleNamespace(inputs=(market, None, calendar, {}))
    config = SimpleNamespace(financials=None, backtest=None)
    plan = {
        "horizon_ids": ["d1"],
        "mode": "template",
        "folds": [],
        "observation_cutoffs": [],
        "budget": {},
        "field_names": ["close"],
        "seeds": [],
        "min_valid_days": 2,
        "certification": "synthetic",
        "model": None,
    }
    monkeypatch.setattr(search, "freeze_alpha_search", lambda *_args, **_kwargs: plan)
    monkeypatch.setattr(search, "_window_plan", lambda *_args: [])
    monkeypatch.setattr(
        search, "_search_fold", lambda *_args: pytest.fail("Holdout attempted to rerun candidate search")
    )

    def read_record(_run_id, name):
        if name == "trials" or saved_sha is None:
            raise FileNotFoundError(name)
        return {"horizons": [{"horizon_id": "d1", "folds": []}], "usage": {}}

    store = SimpleNamespace(
        root=tmp_path, publish_experiment_record=lambda *_args: None, read_experiment_record=read_record
    )
    with pytest.raises(ValueError, match="封存选优"):
        search.run_alpha_search(
            plan,
            config=config,
            frozen=frozen,
            evidence={},
            store=store,
            attempt_id="confirmed-attempt",
            holdout_only=True,
            expected_selection_sha256="0" * 64,
        )
