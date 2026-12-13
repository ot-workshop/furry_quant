"""Use two independent execution paths, never a second copy of the archived result."""

from itertools import combinations

import numpy as np
import pandas as pd
import pytest

from finance_quant.alpha_lab.config import Plan
from finance_quant.alpha_lab.data import load_data, version_for
from finance_quant.alpha_lab.fast_account import ReplayTrace
from finance_quant.alpha_lab.training import build_scorer, interval
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import freeze_market_snapshot, write_market_snapshot_files
from finance_quant.research.market_factors import calculate_factor_values
from finance_quant.research.rolling_maturity import formula_config
from finance_quant.storage import ResultStore
from support.monthly_weights_fixture import CODES, SNAPSHOT_LEAF, create_fixture


def test_daily_rewards_follow_standard_signals_and_net_qlib_account(tmp_path):
    data, _ = create_fixture(tmp_path / "fixture")
    leaf = data / SNAPSHOT_LEAF
    market, benchmark, calendar, manifest = freeze_market_snapshot(data, leaf).inputs
    # The fixture deliberately lacks one suspension flag. A known status on every day
    # is necessary to take the fast path rather than silently running Qlib twice.
    market["is_suspended"] = market["is_suspended"].fillna(False)
    # Avoid a constant cross section in synthetic volume and intraday price features.
    rng = np.random.default_rng(42)
    market["volume"] = rng.integers(1_000_000, 5_000_000, len(market))
    market["high"] = market[["high", "open", "close"]].max(axis=1) * (1 + rng.uniform(0.001, 0.02, len(market)))
    # Exercise the conversion from adjusted account units to reported shares.
    market.loc[market.date >= pd.Timestamp("2024-09-30"), "adj_factor"] *= 1.02137
    manifest["files"] = write_market_snapshot_files(leaf, market, benchmark, calendar)
    manifest.pop("snapshot_dir", None)
    atomic_json(leaf / "manifest.json", manifest)
    original = freeze_market_snapshot(data, leaf)
    plan = Plan.model_validate(
        {
            "data": {
                "snapshot_id": manifest["id"],
                "codes": CODES,
                "fields": ["close", "open", "low", "high", "volume"],
            },
            "periods": {
                "train": ["2024-09-03", "2024-11-22"],
                "validation": ["2024-11-26", "2025-01-27"],
            },
            "backtest": {"topk": 3, "open_cost": 0.002, "close_cost": 0.003},
            "reward": {"risk_free_rate": 0.067},
        }
    )
    runs = tmp_path / "runs"
    runs.mkdir()
    store = ResultStore(runs)
    frozen, sessions, instruments, _, config = load_data(data, runs, plan, original.binding())
    left, right = interval(sessions, plan.periods.train)
    scorer = build_scorer(plan, frozen, sessions, instruments, None, config, store, through=right)
    assert scorer.tape is not None
    # A T signal enters at the following open and exits one open later.
    opens = market.assign(adjusted=market.open * market.adj_factor).pivot(
        index="date", columns="instrument", values="adjusted"
    )
    halted = market.pivot(index="date", columns="instrument", values="is_suspended")
    returns = (opens / opens.shift() - 1).mask(halted | halted.shift(fill_value=False))
    realized = returns.loc[sessions[left + 2 : right + 1], instruments].reset_index(drop=True)
    assert np.isnan(scorer.labels[right - 1 :]).all()
    curves = []
    for expression in (
        "rolling_mean(close, 5) + 1",
        "rolling_mean(rolling_mean(high - low, 3), 5) / (close + 0.001)",
        "volume / (rolling_mean(volume, 10) + 1) - 1",
        "(close - lag(open, 2)) * 100 / (lag(close, 1) + 1)",
        "close / lag(close, 3) - 1",
        "rolling_mean(rolling_std(lag(low, 20), 2), 3)",
    ):
        version = version_for(expression, plan.data.fields)
        frame, _, _ = calculate_factor_values(market, formula_config(version), exchange_calendar=sessions)
        signals = frame.pivot(index="date", columns="instrument", values="factor_manual_formula")
        expected = signals.loc[sessions[left:right], instruments].to_numpy()
        actual = scorer.predictions(version.expression, left, right)
        np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)
        np.testing.assert_array_equal(pd.DataFrame(actual).rank(axis=1), pd.DataFrame(expected).rank(axis=1))
        trace = ReplayTrace()
        fast = scorer.tape.replay(actual, left, right, track_exposure=True, trace=trace)
        assert fast is not None
        ic = pd.DataFrame(expected[:-1], columns=instruments).corrwith(realized, axis=1, method="spearman")
        assert scorer.ic(version.expression, left, right) == pytest.approx(ic.mean(), abs=1e-10)
        reference, run_id = scorer.native(version, left, right, report=False)
        assert reference is not None
        assert fast.sharpe == pytest.approx(reference["sharpe"], abs=1e-9)
        training = scorer.measure(version, left, right)
        selection = scorer.measure(version, left, right, selection=True)
        for key in ("net", "turnover", "annual", "sharpe", "drawdown", "volatility"):
            assert training[key] == pytest.approx(reference[key], abs=1e-9)
            assert selection[key] == pytest.approx(reference[key], abs=1e-9)
        report = store.get("backtests", run_id)
        assert report["metadata"]["engine"] == "qlib" and report["trades"]
        positions = {(p["date"], p["instrument"]): p["amount"] for p in report["positions"]}
        assert positions and trace.positions == pytest.approx(positions, abs=1e-10)
        for trade, row in zip(trace.trades, report["trades"], strict=True):
            assert trade[:3] == (row["date"], row["instrument"], row["side"])
            assert trade[3:] == pytest.approx((row["amount"], row["value"], row["cost"]), rel=1e-10)
        metrics = report["summary"]["metrics"]
        assert report["performance"]["methodology"]["annual_risk_free_rate"] == 0.067
        assert metrics["sharpe_ratio"] == pytest.approx(fast.sharpe, abs=1e-9)
        assert fast.total_cost > 0
        assert fast.total_cost == pytest.approx(metrics["total_cost_amount"], rel=1e-9)
        assert fast.turnover == pytest.approx(metrics["avg_turnover"], abs=1e-10)
        assert fast.net == pytest.approx(metrics["total_return"], abs=1e-10)
        np.testing.assert_allclose(fast.equity, [row["equity"] for row in report["equity"]], rtol=1e-10)
        curves.append(fast.equity)
    for first, second in combinations(curves, 2):
        assert not np.allclose(first, second)
