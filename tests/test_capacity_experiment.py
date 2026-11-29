import json
from math import fsum

import pandas as pd
import pytest

from finance_quant.application import capacity_experiment as experiment
from finance_quant.capacity import main
from finance_quant.data.market import load_frozen_snapshot
from finance_quant.research.capacity import SOURCE, WINDOW, turnover_participation
from finance_quant.storage import ResultStore
from support.capacity_fixture import create_fixture


def _observation_inputs():
    sessions = pd.bdate_range("2025-03-03", periods=24)
    # Leave a weekday closed in the frozen calendar so subtracting one day would be wrong.
    sessions = sessions.delete(20)
    market = pd.DataFrame(
        {
            "date": sessions,
            "instrument": "SH600000",
            "amount": 2000.0,
            "amount_source": SOURCE,
            "is_suspended": False,
            "volume": 500,
            "amount_available_at": sessions.strftime("%Y-%m-%dT18:00:00+08:00"),
        }
    )
    execution = sessions[20].strftime("%Y-%m-%d")
    fills = [
        {"date": execution, "instrument": "SH600000", "amount": 100, "value": value, "price": abs(value) / 100}
        for value in (1000.0, -500.0)
    ]
    signals = [{"date": f"{sessions[19]:%Y-%m-%d}", "available_at": f"{sessions[19]:%Y-%m-%d}T18:00:00+08:00"}]
    return market, sessions, fills, signals


def test_participation_uses_signal_window_absolute_fills_and_available_yuan():
    market, sessions, fills, signals = _observation_inputs()
    market.loc[4, "amount"] = 0.0

    def stock_day(frame):
        return turnover_participation(frame, sessions, fills, signals)["stock_days"][0]

    unproven = stock_day(market)
    assert unproven["coverage"]["statuses"]["unproven_zero"] == 1
    assert unproven["mean_daily_amount_yuan"] is None
    market.loc[4, "is_suspended"] = True
    market.loc[4, "volume"] = 0

    row = stock_day(market)
    assert row["execution_date"] == sessions[20].strftime("%Y-%m-%d")
    assert row["signal_date"] == sessions[19].strftime("%Y-%m-%d")
    assert row["fill_count"] == 2 and row["trade_value_yuan"] == 1500
    assert row["mean_daily_amount_yuan"] == 1900
    assert row["participation_rate"] == pytest.approx(1500 / 1900)
    assert row["coverage"]["statuses"] == {"observed": 19, "observed_zero": 1}

    market.loc[20:, "amount"] = 999_999.0
    assert stock_day(market) == row
    market.loc[19, "amount"] = 4000.0
    assert stock_day(market)["mean_daily_amount_yuan"] == 2000

    missing = stock_day(market.drop(index=4))
    assert missing["coverage"]["observed_sessions"] == WINDOW - 1
    assert missing["coverage"]["statuses"]["missing_quote"] == 1
    assert missing["unavailable_reason"] == "insufficient_history"
    assert missing["mean_daily_amount_yuan"] is None and missing["participation_rate"] is None
    market.loc[4, "amount"] = None
    market.loc[19, "amount_available_at"] = f"{sessions[19]:%Y-%m-%d}T18:00:01+08:00"
    assert stock_day(market)["coverage"]["statuses"] == {
        "observed": 18,
        "missing_amount": 1,
        "not_available_at_signal": 1,
    }
    zero = market.assign(
        amount=0.0, is_suspended=True, volume=0, amount_available_at=sessions.strftime("%Y-%m-%dT18:00:00+08:00")
    )
    assert stock_day(zero)["unavailable_reason"] == "zero_history_mean"
    assert stock_day(zero)["mean_daily_amount_yuan"] == 0
    assert stock_day(zero)["participation_rate"] is None
    with pytest.raises(ValueError, match="signal day and cutoff"):
        turnover_participation(market, sessions, fills, [])
    with pytest.raises(ValueError, match="reconcile"):
        turnover_participation(market, sessions, [{**fills[0], "price": 99}], signals)


def test_frozen_cli_round_trip_and_integrity_rejection(tmp_path, capsys):
    data, request = create_fixture(tmp_path / "fixture")
    store = ResultStore(tmp_path / "runs")
    replay = ResultStore(tmp_path / "replay")
    args = ["--data-root", str(data), "--runs-dir", str(store.root)]
    assert main([*args, "plan", "--config", str(request)]) == 0
    identifier = json.loads(capsys.readouterr().out)["capacity_id"]
    plan = store.read_experiment_record(identifier, "plan")
    assert "initial_cash" not in plan["shared_research"]["backtest"]
    assert plan["market_audit"]["adjustment_factor_changes"][0]["adj_factor"] == 2

    assert main([*args, "run", identifier]) == 0
    capsys.readouterr()
    result = store.get("experiments", identifier)
    assert len({row["input_sha256"] for row in result["tiers"]}) == 3
    assert {row["factor_run_id"] for row in result["tiers"]} == {plan["signals"]["factor_run_id"]}
    assert len({row["benchmark_return"] for row in result["tiers"]}) == 1
    assert len({row["backtest_run_id"] for row in result["tiers"]}) == 3
    assert [row["initial_cash_yuan"] for row in result["tiers"]] == [100_000, 1_000_000, 10_000_000]
    frozen = load_frozen_snapshot(data, plan["snapshot"])
    original_hashes = {}
    frozen_backtest_inputs = []
    for row in result["tiers"]:
        run = store.get("backtests", row["backtest_run_id"])
        assert run["summary"]["is_synthetic"] is True
        metrics = run["summary"]["metrics"]
        assert row["actual_trade_value_yuan"] == fsum(abs(trade["value"]) for trade in run["trades"]) > 0
        assert row["cost_yuan"] == metrics["total_cost_amount"] > 0
        assert row["net_excess_return"] == metrics["excess_return"]
        assert row["participation"]["coverage"]["known_participation_stock_days"] > 0
        provenance = run["metadata"]["provenance"]
        assert row["initial_cash_yuan"] == provenance["initial_cash"]
        frozen_backtest_inputs.append({key: value for key, value in provenance.items() if key != "initial_cash"})
        original_hashes[row["backtest_run_id"]] = store.digest("backtests", row["backtest_run_id"])
    assert frozen_backtest_inputs[0] == frozen_backtest_inputs[1] == frozen_backtest_inputs[2]
    assert list(original_hashes.values()) == [row["backtest_sha256"] for row in result["tiers"]]
    assert main([*args, "replay", identifier, "--output", str(replay.root)]) == 0
    capsys.readouterr()
    assert replay.get("experiments", identifier)["summary_sha256"] == result["summary_sha256"]

    with (frozen.root / "market.parquet").open("ab") as stream:
        stream.write(b"changed")
    rejected = ResultStore(tmp_path / "rejected")
    assert main([*args, "replay", identifier, "--output", str(rejected.root)]) == 1
    assert "checksum mismatch" in capsys.readouterr().err
    assert not rejected.exists("experiments", identifier)
    assert len(list((rejected.root / ".capacity-failures").glob("*.json"))) == 1
    assert {run_id: store.digest("backtests", run_id) for run_id in original_hashes} == original_hashes


def test_failed_middle_tier_retains_receipt_and_runs_following_tier(tmp_path, monkeypatch, capsys):
    data, request = create_fixture(tmp_path / "fixture", "missing-quote")
    store = ResultStore(tmp_path / "runs")
    identifier = experiment.plan_capacity(request, data_root=data, store=store)
    run_configured = experiment.run_configured

    def fail_middle(config, **kw):
        if config.backtest.initial_cash == 1_000_000:
            raise ValueError("Synthetic middle-tier execution failure")
        return run_configured(config, **kw)

    monkeypatch.setattr(experiment, "run_configured", fail_middle)
    args = ["--data-root", str(data), "--runs-dir", str(store.root), "run", identifier]
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "partial"
    result = store.get("experiments", identifier)
    assert [row["status"] for row in result["tiers"]] == ["succeeded", "failed", "succeeded"]
    failed = result["tiers"][1]
    assert failed["reason"] == "Synthetic middle-tier execution failure"
    assert failed["initial_cash_yuan"] == 1_000_000
    parent = store.path("experiments", identifier).parent
    assert [json.loads((parent / f"tier-{i}.json").read_text(encoding="utf-8")) for i in (1, 2, 3)] == result["tiers"]
    for index in (0, 2):
        row = result["tiers"][index]
        assert store.exists("backtests", row["backtest_run_id"])
        first, *following = row["participation"]["stock_days"]
        assert first["mean_daily_amount_yuan"] is None and first["coverage"]["statuses"]["missing_quote"] == 1
        assert all(stock_day["mean_daily_amount_yuan"] > 0 for stock_day in following)
