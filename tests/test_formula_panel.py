"""The training grid and published formula must agree before any trading decision."""

import math
from statistics import mean, stdev

import numpy as np
import pandas as pd
import pytest

from finance_quant.research.alpha_batch_rewards import BatchRewards
from finance_quant.research.evaluation import rank_ic_summary
from finance_quant.research.expression_windows import rolling_values
from finance_quant.research.factor_expression import evaluate_expression, parse_expression


def grid(prices):
    codes = [f"SH60080{i}" for i in range(len(prices))]
    sessions = pd.bdate_range("2024-01-02", periods=len(prices[0]))
    market = pd.MultiIndex.from_product([codes, sessions], names=["instrument", "date"]).to_frame(index=False)
    market["close"] = np.asarray(prices, dtype=float).ravel()
    market["adj_factor"] = 1.0
    market["is_suspended"] = False
    return market, sessions, codes


def batch(market, sessions, codes):
    return BatchRewards(market, sessions, codes, sessions[-1], ["close", "adjusted_close"], [], None, min_days=2)


def test_equal_rolling_volatility_keeps_its_tie_even_from_a_late_range():
    market, sessions, codes = grid([[1, 1, 2, 9], [1, 1, 3, 9]])
    tree = parse_expression("rolling_mean(rolling_std(close, 2), 3)")
    expected = evaluate_expression(market, tree)[0].to_numpy().reshape(2, -1)
    assert expected[0, -1] == expected[1, -1] == 1.8856180831641267
    quick = batch(market, sessions, codes)
    np.testing.assert_array_equal(quick.evaluate_range(tree, 3, 4), expected[:, 3:])
    np.testing.assert_array_equal(quick.evaluate(tree), expected)


@pytest.mark.parametrize(
    "text",
    [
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
        "rolling_sum(abs(log(adjusted_close)), 2) / 100",
        "rolling_std(lag(close, 2), 3)",
        "1 / (close - 3)",
        "lag(rolling_sum(1, 2), 0) + close",
    ],
)
def test_unseeded_batch_obeys_daily_expression_semantics(text):
    prices = [2, 3, 5, 3, 0, -2, 7, np.nan, 9, 10, 11, 12, 13, 14, 15]
    market, sessions, codes = grid([prices, prices[::-1]])
    market.loc[2, "is_suspended"] = True
    market.loc[[0, 5], "adj_factor"] = [np.nan, 1.3]
    tree = parse_expression(text)
    expected = evaluate_expression(market, tree)[0].to_numpy().reshape(len(codes), -1)
    assert np.isfinite(expected).any()
    quick = batch(market, sessions, codes)
    with np.errstate(invalid="ignore", divide="ignore"):
        np.testing.assert_array_equal(quick.evaluate(tree), expected)
        for start, stop in [(0, 1), (6, 13), (12, 15)]:
            np.testing.assert_array_equal(quick.evaluate_range(tree, start, stop), expected[:, start:stop])


@pytest.mark.parametrize("size", [2, 3, 5, 10, 20, 60, 252])
def test_shared_reductions_match_independent_scalar_definitions(size):
    rng = np.random.default_rng(511 + size)
    samples = rng.normal(size=(12, size))
    windows = np.vstack(
        [
            samples,
            samples + 1e14,
            np.round(samples + 22, 2),
            samples * 1e-150,
            samples * 1e140,
            samples * np.power(10.0, rng.uniform(-125, 125, size=samples.shape)),
            np.zeros(size),
        ]
    )
    for op, reference in (("rolling_mean", mean), ("rolling_std", stdev), ("rolling_sum", math.fsum)):
        values = rolling_values(windows, op, size)
        assert np.isnan(values[:, :-1]).all()
        np.testing.assert_array_equal(values[:, -1], [reference(row) for row in windows])


def test_rank_ic_counts_only_mature_nonconstant_pairs():
    signals = np.array([[1, 1, 2, 4], [3, 2, 1, 5], [8, 8, 8, 8], [1, 2, 3, 4]], dtype=float)
    returns = np.array([[3, 3, 4, 5], [1, 2, 3, np.nan], [1, 2, 3, 4], [1, 2, np.nan, np.nan]])
    ic = rank_ic_summary(signals, returns, minimum=3)
    assert (ic.mean, ic.days, ic.observations) == (0.0, 2, 7)
    empty = rank_ic_summary(signals[2:], returns[2:], minimum=3)
    assert (empty.mean, empty.days, empty.observations) == (None, 0, 0)


@pytest.mark.parametrize("op", ["rolling_mean", "rolling_std", "rolling_min", "rolling_max", "rolling_sum"])
def test_large_panel_has_no_cross_stock_state(op):
    data = np.random.default_rng(1211).uniform(5, 30, (26, 801))
    data[9, 357] = np.nan
    data[10, 670:] = 6.0
    full = rolling_values(data, op, 20)
    for index in (0, 9, 10, 19, 20, 25):
        separate = rolling_values(data[index], op, 20)
        np.testing.assert_array_equal(full[index], separate)
