"""Regression checks for the causal clock and constrained allocation in v2."""

import math

import numpy as np
import pandas as pd
import pytest

from finance_quant.application.research_requests import pin_displayed_financials
from finance_quant.data.financials import FinancialStore
from finance_quant.research.allocation import SectionAllocation, allocation_config
from finance_quant.research.dynamic_weights import (
    WeightRules,
    month_schedule,
    project_weights,
    rank_ics,
    train_schedule,
    weight_schedule,
    weighted_statistics,
)
from finance_quant.research.registry import FactorConfig, FactorSpec
from finance_quant.task_contracts import FinancialVersionChanged


def test_projection_meets_all_bounds_without_post_normalization():
    previous = {"a": 0.34, "b": 0.34, "c": 0.32}
    result = project_weights({"a": 0.95, "b": 0.04, "c": 0.01}, previous, 0.35, 0.10)
    assert result == pytest.approx({"a": 0.35, "b": 0.34, "c": 0.31})
    assert math.fsum(result.values()) == pytest.approx(1)
    for key, weight in result.items():
        assert 0 <= weight <= 0.35
        assert abs(weight - previous[key]) <= 0.1


def test_default_bounds_preflight_rejects_unreachable_prior():
    with pytest.raises(ValueError, match="单项上限"):
        WeightRules.parse({}, {"a": 0.75, "b": 0.25})
    with pytest.raises(ValueError, match="未知参数"):
        WeightRules.parse({"undocumented": 1}, {"a": 0.5, "b": 0.5})
    assert WeightRules.parse({}, {"a": 0.5, "b": 0.5}).maximum_weight == 0.7


def test_decay_retains_missing_session_distance_and_unbiased_variance():
    records = [{"rank_ic": {"factor": 0.2}}, {"rank_ic": None}, {"rank_ic": {"factor": 0.8}}]
    stats, effective = weighted_statistics(records, ("factor",), 1)
    expected_mean = 0.2 * 0.2 + 0.8 * 0.8
    expected_std = math.sqrt((0.2 * (0.2 - expected_mean) ** 2 + 0.8 * (0.8 - expected_mean) ** 2) / (1 - 0.68))
    assert effective == pytest.approx(1 / 0.68)
    assert stats["factor"] == pytest.approx(
        {
            "mean_rank_ic": expected_mean,
            "sample_std": expected_std,
            "icir": expected_mean / expected_std,
        }
    )


def test_common_rank_ic_rejects_small_sample_and_constant_factor():
    observations = [{"a": i, "b": -i, "label": i} for i in range(8)]
    assert rank_ics(observations[:-1], ("a", "b"), 8) == (None, "insufficient_common_stocks")
    assert rank_ics(observations, ("a", "b"), 8)[0] == pytest.approx({"a": 1, "b": -1})
    for record in observations:
        record["a"] = 1
    assert rank_ics(observations, ("a", "b"), 8) == (None, "constant_factor")


def test_monthly_clock_and_holdout_use_exchange_sessions():
    # Two days are deliberately missing from the weekday calendar.
    sessions = pd.bdate_range("2023-12-01", "2024-04-12").difference(pd.DatetimeIndex(["2024-01-01", "2024-02-01"]))
    months = month_schedule(sessions, "2024-01-02", "2024-04-12", "2024-03-01", 126)
    january, february, march, april = months
    assert january["signal_date"] == "2023-12-29"
    assert january["cutoff_at"] == "2023-12-28T18:00:00+08:00"
    assert february["first_execution"] == "2024-02-02"
    assert february["signal_date"] == "2024-01-31"
    assert april["cutoff_at"] == "2024-03-28T18:00:00+08:00"
    assert april["training_evidence_cutoff_at"] == "2024-02-29T18:00:00+08:00"
    assert march["training_evidence_cutoff_at"] < april["training_evidence_cutoff_at"]
    assert april["embargo_exit_from"] == "2024-02-29"


@pytest.fixture
def training_market():
    sessions = pd.bdate_range("2023-01-02", "2024-02-02")
    rng = np.random.default_rng(121)
    # Independent synthetic price paths yield nonconstant stock and label ranks.
    market = pd.concat(
        [
            pd.DataFrame(
                {
                    "date": sessions,
                    "instrument": f"SH{600000 + i}",
                    "name": str(i),
                    "industry": "synthetic",
                    "is_suspended": False,
                    "adj_factor": 1.0,
                    "close": 10 * np.exp(rng.normal(0, 0.02, len(sessions)).cumsum()),
                }
            )
            for i in range(8)
        ],
        ignore_index=True,
    )
    market["open"] = market.close * 0.998
    return sessions, market


def test_training_excludes_future_open_perturbations_throughout_holdout(training_market):
    sessions, market = training_market
    held = "2023-12-01"
    months = month_schedule(sessions, "2023-11-01", "2024-01-31", held, 30)
    factors = FactorConfig((FactorSpec("momentum", 0.5, 10), FactorSpec("volatility", 0.5, 8)))
    rules = WeightRules.parse({"window_sessions": 30, "minimum_common_days": 10}, factors.weights)
    _, _, original = train_schedule(market, sessions, factors, None, months, 1, rules)
    changed = market.copy()
    changed.loc[changed.date.ge(held), "open"] *= 7
    _, _, perturbed = train_schedule(changed, sessions, factors, None, months, 1, rules)
    assert original == perturbed
    assert all(period["valid_signal_days"] >= 10 for period in original)
    for period in original:
        assert all(item["exit_date"] < held for item in period["observations"])


@pytest.mark.parametrize(("policy", "score"), [("zero", 0.0), ("neutral", 50.0)])
def test_execution_fills_missing_financial_scores_without_training_on_them(training_market, policy, score):
    sessions, market = training_market
    months = month_schedule(sessions, "2023-11-01", "2023-11-30", "2023-11-20", 30)
    factors = FactorConfig((FactorSpec("momentum", 0.5, 10), FactorSpec("value", 0.5, missing_policy=policy)))
    rules = WeightRules.parse({"window_sessions": 30, "minimum_common_days": 10}, factors.weights)
    history, _, training = train_schedule(market, sessions, factors, None, months, 1, rules)

    signal = months[0]["signal_date"]
    rows = [row for (day, _), row in history.items() if day == signal]
    assert len(rows) == 8
    assert all(row["raw"]["value"] is None for row in rows)
    assert all(row["scores"]["value"] == score for row in rows)
    assert all(row["factor_details"]["value"]["imputed"] for row in rows)
    assert training[0]["observations"] == []
    assert training[0]["row_exclusions"]["missing_factor_value"] > 0
    assert training[0]["fallback_reason"] == "insufficient_common_days"


def test_displayed_financial_version_is_checked_against_one_pointer_read(tmp_path, monkeypatch):
    factors = FactorConfig((FactorSpec("momentum", 0.5, 10), FactorSpec("value", 0.5, missing_policy="neutral")))
    displayed, promoted = "a" * 24, "b" * 24
    pointer = iter(({"id": displayed}, {"id": promoted}, None))
    monkeypatch.setattr(FinancialStore, "current", lambda _: next(pointer))

    binding = pin_displayed_financials(factors, tmp_path, displayed)
    assert binding is not None and binding.version == displayed
    with pytest.raises(FinancialVersionChanged):
        pin_displayed_financials(factors, tmp_path, displayed)
    assert pin_displayed_financials(factors, tmp_path, None) is None


def test_missing_version_cannot_submit_a_required_financial_factor(tmp_path):
    factors = FactorConfig((FactorSpec("momentum", 0.5, 10), FactorSpec("value", 0.5, missing_policy="exclude")))
    with pytest.raises(ValueError, match="需要财务数据"):
        pin_displayed_financials(factors, tmp_path, None)


def test_mixed_clocks_follow_first_exchange_session_and_lock_other_factors():
    dates = pd.DatetimeIndex(
        ["2025-01-22", "2025-01-23", "2025-01-24", "2025-01-27", "2025-02-05", "2025-02-06", "2025-02-10"]
    )
    static = {"a": 0.3, "b": 0.4, "c": 0.3}
    limits = {"a": {"frequency": "daily", "maximum": 0.36}, "b": {"minimum": 0.32}, "c": {"frequency": "monthly"}}
    config = allocation_config({"limits": limits}, static, "2025-01-24", "2025-02-10")
    periods = weight_schedule(dates, 2, 6, 30, frequency="weekly", limits=config["limits"])
    assert [p["due"] for p in periods] == [list(static), ["a", "b"], list(static), ["a"], ["a", "b"]]
    for row in periods:
        result = project_weights(
            {"a": 1.0, "b": 0.0, "c": 0.0}, static, 1.0, 0.1, limits=config["limits"], due=row["due"]
        )
        assert sum(result.values()) == pytest.approx(1)
        assert result["a"] <= 0.36 and result["b"] >= 0.32
        for key in static.keys() - set(row["due"]):
            assert result[key] == static[key]
        if len(row["due"]) == 1:
            assert result == static
    assert result == pytest.approx({"a": 0.36, "b": 0.34, "c": 0.30})


@pytest.mark.parametrize(
    "bad",
    [
        {"frequency": "quarterly"},
        {"frequency": "2d"},
        {"limits": {"a": {}}},
        {"limits": {"a": {"minimum": 0.6}, "b": {}}},
        {"limits": {"a": {}, "b": {"maximum": 0.4}}},
        {"limits": {"a": {}, "b": {"frequency": "quarterly"}}},
        {"limits": {"a": {}, "b": {"maximum": True}}},
        {"holding_sessions": 70},
        {"rules": {"maximum_change": -1}},
    ],
)
def test_reject_unknown_infeasible_or_stale_factor_constraints(bad):
    with pytest.raises(ValueError):
        allocation_config(bad, {"a": 0.5, "b": 0.5}, "2024-01-01", "2024-12-31")


def test_streamed_daily_weights_ignore_holdout_quotes_and_match_full_estimator(training_market):
    sessions, market = training_market
    factors = FactorConfig((FactorSpec("momentum", 0.5, 10), FactorSpec("volatility", 0.5, 8)))
    start, end, holdout = "2023-11-01", "2024-01-31", "2023-12-01"
    policy = allocation_config(
        {"frequency": "daily", "rules": {"window_sessions": 30, "minimum_common_days": 10}, "holdout_start": holdout},
        factors.weights,
        start,
        end,
    )
    binding = {"policy": policy, "start": start, "end": end}

    def run(quotes):
        stream = SectionAllocation(quotes, sessions, factors, binding, {"is_synthetic": True})
        history, _, batch = train_schedule(
            quotes, sessions, factors, None, stream.schedule, 1, WeightRules(**policy["rules"])
        )
        for d in sessions.strftime("%Y-%m-%d"):
            stream.advance(d)
            stream.record(d, [history[d, i] for i in quotes.instrument.unique() if (d, i) in history])
        assert len(stream.receipts) == len(batch)
        for actual, expected in zip(stream.receipts, batch, strict=True):
            assert actual["weights"] == pytest.approx(expected["weights"])
            assert actual["valid_signal_days"] == expected["valid_signal_days"]
            assert actual["training_evidence_cutoff_at"][:10] < holdout
        return stream.receipts

    changed = market.copy()
    mask = changed.date.ge(holdout)
    changed.loc[mask, "open"] *= np.random.default_rng(62).uniform(0.5, 1.5, mask.sum())
    assert run(market) == run(changed)
