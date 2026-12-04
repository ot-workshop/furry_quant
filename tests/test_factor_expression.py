"""Synthetic reference inputs and acceptance checks for the local expression workflow."""

import json
import math
from dataclasses import replace
from statistics import mean, stdev

import numpy as np
import pandas as pd
import pytest
from test_manual_formula import CODES, ENTRY, SIGNAL, A, B, C, _prices, _publish, _rows
from test_suspensions import Primary, Secondary

from finance_quant.checksums import canonical_json_sha256, file_sha256
from finance_quant.configuration import BacktestConfig, DataConfig, ResearchConfig
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import write_market_snapshot_files
from finance_quant.data.validation_config import CrosscheckConfig
from finance_quant.manual_formula import main
from finance_quant.research.factor_expression import evaluate_expression, parse_expression
from finance_quant.research.manual_formula import MANUAL_FORMULA, ExpressionVersion, read_formula_version
from finance_quant.research.market_factors import calculate_factor_values
from finance_quant.research.registry import EvaluationConfig, FactorConfig, FactorSpec
from finance_quant.storage import ResultStore
from support.fixed_pool import download_dataset

AMOUNTS = {
    A: [0, 0, 4, 0, None, math.inf, 6, 8, 10, 12, 14, 16],
    B: [2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24],
    C: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13],
}
EXPRESSION = "((2 + 3 * 4) - (4 + 3) * 2) + (rolling_mean(lag(amount, 1), 2) + rolling_std(lag(amount, 1), 2)) / amount"


def _publish_amounts(batch, version, *, perturb_future=False):
    market, benchmark = _prices()
    dates = benchmark.date
    market = market.loc[market.date.isin(dates)].copy()
    for instrument, values in AMOUNTS.items():
        market.loc[market.instrument.eq(instrument), "amount"] = values
    for instrument, rate in ((A, 0.002), (B, 0.005), (C, 0.009)):
        after = market.instrument.eq(instrument) & market.date.gt(SIGNAL)
        fields = ["open", "high", "low", "close"]
        market.loc[after, fields] *= (1 + rate) ** np.arange(1, after.sum() + 1)[:, None]
    if perturb_future:
        market.loc[market.date.gt(SIGNAL), "amount"] = 99
    leaf = batch / "snapshots" / version
    leaf.mkdir(parents=True)
    manifest = {
        "schema_version": "market-v2",
        "id": version,
        "snapshot_path": f"snapshots/{version}",
        "universe_type": "fixed_user_selection",
        "start": dates.iloc[0].strftime("%Y%m%d"),
        "end": dates.iloc[-1].strftime("%Y%m%d"),
        "codes": list(CODES),
        "benchmark": "000300.SH",
        "is_synthetic": True,
        "source": "synthetic_expression_fixture",
        "files": write_market_snapshot_files(leaf, market, benchmark, pd.DataFrame({"date": dates, "is_open": True})),
    }
    atomic_json(leaf / "manifest.json", manifest)
    atomic_json(batch / "manifest.json", manifest)
    return leaf, dates


def _command(capsys, store, *args, error=None):
    capsys.readouterr()
    code = main(["--runs-dir", str(store.root), *args])
    captured = capsys.readouterr()
    if error:
        assert code == 1 and error in captured.err and not captured.out
        return captured.err
    assert code == 0, captured.err
    return json.loads(captured.out.splitlines()[-1])


def _rows_with_reasons(result):
    return {
        (row["date"], row["instrument"]): (row["raw"][MANUAL_FORMULA], row.get("reasons", {}).get(MANUAL_FORMULA))
        for row in result["history"] + result["diagnostics"]
    }


def _golden(instrument, offset):
    values = AMOUNTS[instrument]
    if offset < 2:
        return None, "warmup"
    window = values[offset - 2 : offset]
    if not all(value is not None and math.isfinite(value) for value in window):
        return None, "window_missing"
    current = values[offset]
    if current is None:
        return None, "missing_input"
    if not math.isfinite(current):
        return None, "non_finite_input"
    if current == 0:
        return None, "division_by_zero"
    return (mean(window) + stdev(window)) / current, None


def test_expression_cli_hand_values_replay_future_and_tamper(tmp_path, capsys):
    data_root = tmp_path / "data"
    batch = data_root / "research" / "downloads" / "expression"
    leaf, dates = _publish_amounts(batch, "original")
    store = ResultStore(tmp_path / "runs")
    config = ResearchConfig(
        DataConfig(batch, dates.iloc[0].strftime("%Y%m%d"), dates.iloc[-1].strftime("%Y%m%d"), CODES),
        BacktestConfig(ENTRY, dates.iloc[-1].strftime("%Y-%m-%d"), topk=1),
        store.root,
        evaluation=EvaluationConfig(horizons=(1,)),
    )
    config_path = tmp_path / "research.json"
    atomic_json(config_path, config.as_dict())
    formula_path = tmp_path / "formula.json"
    atomic_json(formula_path, {"operator": "expression", "expression": EXPRESSION})
    registered = _command(capsys, store, "register", str(formula_path))
    formula_id = registered["formula_id"]
    record = registered["formula_version"]
    assert record["schema_version"] == 2 and record["operation_version"] == "daily-expression-v2"
    old_content = {key: value for key, value in record.items() if key != "sha256"}
    old_content["operation_version"] = "daily-expression-v1"
    assert formula_id != "formula-" + canonical_json_sha256(old_content)
    canonical = tmp_path / "structured.json"
    atomic_json(canonical, {"operator": "expression", "expression": record["expression"]})
    assert _command(capsys, store, "register", str(canonical)) == registered
    different = tmp_path / "different.json"
    atomic_json(different, {"operator": "expression", "expression": EXPRESSION + " + 1"})
    assert _command(capsys, store, "register", str(different))["formula_id"] != formula_id

    run_args = ("run", "--data-root", str(data_root), "--config", str(config_path), "--formula-id", formula_id)
    original = _command(capsys, store, *run_args)
    factor = store.get("factors", original["factor_run_id"])
    descriptor = factor["metadata"]["factor_definitions"][MANUAL_FORMULA]
    assert descriptor["lookback"] == 2 and descriptor["required_fields"] == ["amount"]
    assert descriptor["formula_version"] == record
    rows = _rows_with_reasons(factor)
    assert len(rows) == len(CODES) * len(dates)
    expected_rows = []
    for instrument in AMOUNTS:
        for i, date in enumerate(dates.dt.strftime("%Y-%m-%d")):
            expected, reason = _golden(instrument, i)
            actual, actual_reason = rows[date, instrument]
            assert actual == (pytest.approx(expected, abs=1e-12) if expected is not None else None)
            assert actual_reason == reason
            expected_rows.append({"date": date, "instrument": instrument, "value": expected, "reason": reason})
    atomic_json(tmp_path / "expected-rows.json", expected_rows)
    assert rows["2025-01-06", A] == (0.0, None)
    assert rows[SIGNAL, A] == (None, "division_by_zero")
    assert rows["2025-01-09", A] == (None, "window_missing")
    assert all(row["available_at"] == row["date"] + "T18:00:00+08:00" for row in factor["history"])
    backtest = store.get("backtests", original["backtest_id"])
    assert (backtest["trades"][0]["date"], backtest["trades"][0]["instrument"]) == (ENTRY, C)
    first = store.get("evaluations", original["evaluation_id"])
    evaluation = first["factors"][MANUAL_FORMULA]["horizons"]["1"]
    assert evaluation["summary"]["rank_ic"]["valid_dates"] == 2
    assert evaluation["summary"]["rank_ic"]["mean"] == pytest.approx(1)

    snapshot = first["metadata"]["provenance"]["manual_formula_replay"]["snapshot"]
    assert snapshot["manifest_sha256"] == file_sha256(leaf / "manifest.json")
    assert snapshot["files"] == {name: file_sha256(leaf / name) for name in snapshot["files"]}
    assert factor["metadata"]["provenance"]["frozen_snapshot"] == snapshot
    categories = {"factors": "factor_run_id", "evaluations": "evaluation_id", "backtests": "backtest_id"}
    original_digests = {kind: store.digest(kind, original[key]) for kind, key in categories.items()}
    atomic_json(tmp_path / "original.json", original)

    _publish_amounts(batch, "future-changed", perturb_future=True)
    future = _command(capsys, store, *run_args)
    future_rows = _rows_with_reasons(store.get("factors", future["factor_run_id"]))
    assert {key: value for key, value in future_rows.items() if key[0] <= SIGNAL} == {
        key: value for key, value in rows.items() if key[0] <= SIGNAL
    }
    assert future_rows["2025-01-10", B] != rows["2025-01-10", B]
    replay_args = ("replay", "--data-root", str(data_root), "--evaluation-id", original["evaluation_id"], "--output")
    output = tmp_path / "replay"
    assert _command(capsys, store, *replay_args, str(output)) == original
    replayed = ResultStore(output)
    assert _rows_with_reasons(replayed.get("factors", original["factor_run_id"])) == rows
    assert replayed.get("evaluations", original["evaluation_id"])["factors"] == first["factors"]
    replay_backtest = replayed.get("backtests", original["backtest_id"])
    assert all(replay_backtest[key] == backtest[key] for key in ("trades", "positions", "equity"))

    formula_record = store.path("formulas", formula_id)
    failures = tmp_path / "failed"
    for path, error in (
        (formula_record, "formula_version_unavailable"),
        (leaf / "market.parquet", "snapshot_unavailable"),
        (leaf / "calendar.parquet", "snapshot_unavailable"),
        (leaf / "manifest.json", "snapshot_unavailable"),
    ):
        old = path.read_bytes()
        try:
            if path == formula_record:
                atomic_json(path, {**record, "operation_version": "daily-expression-v1"})
            else:
                path.write_bytes(old + b"tampered")
            _command(capsys, store, *replay_args, str(failures), error=error)
            assert not failures.exists()
        finally:
            path.write_bytes(old)
    assert {kind: store.digest(kind, original[key]) for kind, key in categories.items()} == original_digests
    early = tmp_path / "early.json"
    atomic_json(early, replace(config, backtest=replace(config.backtest, start="2025-01-06")).as_dict())
    assert "2 earlier exchange session(s)" in _command(
        capsys, store, *run_args[:3], "--config", str(early), *run_args[5:], error="insufficient_expression_warmup"
    )


def test_expression_adjusted_return_matches_legacy_on_split_data(tmp_path, capsys):
    data = tmp_path / "data"
    batch = data / "research" / "downloads" / "split"
    _, manifest = _publish(batch, "original", 7)
    store = ResultStore(tmp_path / "runs")
    config = ResearchConfig(
        DataConfig(batch, manifest["start"], manifest["end"], CODES),
        BacktestConfig(ENTRY, "2025-01-10", topk=1),
        store.root,
        evaluation=EvaluationConfig(horizons=(1,)),
    )
    atomic_json(tmp_path / "research.json", config.as_dict())
    results = []
    for document in (
        {"operator": "price_return", "window": 2},
        {"operator": "expression", "expression": "+(adjusted_close / lag(adjusted_close, +2)) - -(-1)"},
    ):
        formula = tmp_path / f"{document['operator']}.json"
        atomic_json(formula, document)
        registered = _command(capsys, store, "register", str(formula))
        results.append(
            _command(
                capsys,
                store,
                "run",
                "--data-root",
                str(data),
                "--config",
                str(tmp_path / "research.json"),
                "--formula-id",
                registered["formula_id"],
            )
        )
    legacy, expression = results
    assert legacy["formula_id"] != expression["formula_id"]
    factors = [store.get("factors", result["factor_run_id"]) for result in results]
    assert _rows(factors[0], MANUAL_FORMULA) == _rows(factors[1], MANUAL_FORMULA)
    assert _rows(factors[1], MANUAL_FORMULA)[SIGNAL, A][0] == pytest.approx(10 / 9.60 - 1)
    backtests = [store.get("backtests", result["backtest_id"]) for result in results]
    for key in ("trades", "equity", "positions"):
        assert backtests[0][key] == backtests[1][key]
    evaluations = [store.get("evaluations", result["evaluation_id"]) for result in results]
    assert evaluations[0]["factors"] == evaluations[1]["factors"]


def test_expression_rolling_std_extreme_in_frozen_cli_sample(tmp_path, capsys):
    data = tmp_path / "data"
    batch = data / "research" / "downloads" / "split"
    _, manifest = _publish(batch, "original", 7)
    store = ResultStore(tmp_path / "runs")
    config = ResearchConfig(
        DataConfig(batch, manifest["start"], manifest["end"], CODES),
        BacktestConfig(ENTRY, "2025-01-10", topk=1),
        store.root,
        evaluation=EvaluationConfig(horizons=(1,)),
    )
    config_path = tmp_path / "research.json"
    atomic_json(config_path, config.as_dict())
    formula = tmp_path / "formula.json"
    atomic_json(
        formula,
        {
            "operator": "expression",
            "expression": "rolling_std(1 / ((close - 9.6) * (close - 9.6) + 1e-155), 2)",
        },
    )
    registered = _command(capsys, store, "register", str(formula))
    result = _command(
        capsys,
        store,
        "run",
        "--data-root",
        str(data),
        "--config",
        str(config_path),
        "--formula-id",
        registered["formula_id"],
    )
    rows = _rows_with_reasons(store.get("factors", result["factor_run_id"]))
    value, reason = rows[SIGNAL, A]
    assert value == pytest.approx(17.644252385, abs=1e-8) and reason is None
    assert rows["2025-01-06", A][0] == pytest.approx(1e155 / math.sqrt(2))
    first = store.get("backtests", result["backtest_id"])["trades"][0]
    assert (first["date"], first["instrument"]) == (ENTRY, A)


@pytest.mark.parametrize(
    ("operator", "extreme", "recent"),
    [
        ("rolling_mean", (1e308, 1e308), (1.5, 2.5)),
        ("rolling_std", (1e16, 1), (math.sqrt(0.5), math.sqrt(0.5))),
        ("rolling_std", (1e155, 1), (math.sqrt(0.5), math.sqrt(0.5))),
        ("rolling_std", (1.7e308, -1.7e308), (math.sqrt(0.5), math.sqrt(0.5))),
    ],
)
def test_expression_rolling_windows_forget_extreme_values(operator, extreme, recent):
    market, _ = _prices()
    market["amount"] = 1.0
    market.loc[market.instrument.eq(A), "amount"] = [1, *extreme, 1, 2, 3, 0, 0, None, None, 2, 4]
    version = ExpressionVersion.from_input({"operator": "expression", "expression": f"{operator}(amount, 2)"})
    frame, *_ = calculate_factor_values(market, FactorConfig((FactorSpec(MANUAL_FORMULA, 1, formula_version=version),)))
    stock = frame[frame.instrument.eq(A)].reset_index(drop=True)
    assert stock.factor_manual_formula.iloc[4:6].tolist() == pytest.approx(recent)
    assert stock.expression_reason_manual_formula.iloc[4:8].isna().all()
    assert stock.factor_manual_formula.iloc[7] == 0
    assert stock.factor_manual_formula.iloc[8:11].isna().all()
    assert stock.expression_reason_manual_formula.iloc[8:11].tolist() == ["window_missing"] * 3
    assert stock.factor_manual_formula.iloc[11] == pytest.approx(3 if operator == "rolling_mean" else math.sqrt(2))
    if operator == "rolling_std" and extreme[0] == 1.7e308:
        assert pd.isna(stock.factor_manual_formula.iloc[2])
        assert stock.expression_reason_manual_formula.iloc[2] == "non_finite_result"
    else:
        inside = 1e308 if operator == "rolling_mean" else abs(extreme[0] - extreme[1]) / math.sqrt(2)
        assert stock.factor_manual_formula.iloc[2] == pytest.approx(inside)


def test_expression_managed_suspension_preserves_window_and_prevents_trading(tmp_path, capsys):
    data = tmp_path / "data"
    batch = data / "research" / "downloads" / "halt"
    source = DataConfig(batch, "20241202", "20250124", CODES, validation=CrosscheckConfig("fallback"))
    download_dataset(source, provider=Primary(), secondary_provider=Secondary())
    store = ResultStore(tmp_path / "runs")
    config = ResearchConfig(source, BacktestConfig("2025-01-09", "2025-01-24", topk=1), store.root)
    atomic_json(tmp_path / "research.json", config.as_dict())
    formula = tmp_path / "formula.json"
    atomic_json(formula, {"operator": "expression", "expression": "rolling_mean(adjusted_close, 2)"})
    registered = _command(capsys, store, "register", str(formula))
    result = _command(
        capsys,
        store,
        "run",
        "--data-root",
        str(data),
        "--config",
        str(tmp_path / "research.json"),
        "--formula-id",
        registered["formula_id"],
    )
    rows = _rows_with_reasons(store.get("factors", result["factor_run_id"]))
    for day in ("2025-01-13", "2025-01-14", "2025-01-15"):
        assert rows[day, A] == (None, "suspended")
    assert rows["2025-01-16", A] == (None, "window_missing")
    assert rows["2025-01-17", A][0] is not None
    assert all(
        not (row["instrument"] == A and "2025-01-13" <= row["date"] <= "2025-01-15")
        for row in store.get("backtests", result["backtest_id"])["trades"]
    )


def test_expression_nonfinite_result_and_adjustment_do_not_leak_from_future():
    market, _ = _prices()
    first = market.date.min()
    market.loc[market.instrument.eq(A) & market.date.eq(first), "adj_factor"] = np.inf
    market.loc[market.instrument.eq(A) & market.date.gt(first), "adj_factor"] = 2
    market["amount"] = 1e308
    market.loc[market.instrument.eq(A) & market.date.eq(first), "amount"] = np.inf
    adjusted = ExpressionVersion.from_input({"operator": "expression", "expression": "lag(adjusted_close, 0)"})
    overflow = ExpressionVersion.from_input({"operator": "expression", "expression": "amount * 1e308"})
    factors = FactorConfig(
        (
            FactorSpec(MANUAL_FORMULA, 0.5, id="adj", formula_version=adjusted),
            FactorSpec(MANUAL_FORMULA, 0.5, id="overflow", formula_version=overflow),
        )
    )
    frame, *_ = calculate_factor_values(market, factors)
    stock = frame[frame.instrument.eq(A)].reset_index(drop=True)
    assert stock.expression_reason_adj.iloc[0] == "non_finite_input" and pd.isna(stock.factor_adj.iloc[0])
    assert stock.factor_adj.iloc[1] == stock.close.iloc[1]
    assert stock.expression_reason_overflow.iloc[:2].tolist() == ["non_finite_input", "non_finite_result"]
    assert stock.factor_overflow.isna().all()
    record = adjusted.as_dict()
    with pytest.raises(ValueError, match="operation version"):
        read_formula_version({**record, "operation_version": "daily-expression-v1"})
    with pytest.raises(ValueError, match="checksum"):
        read_formula_version({**record, "schema_version": 2.0})


@pytest.mark.parametrize(
    ("expression", "detail"),
    [
        ("1 + unknown", "column 5: unknown field"),
        ("lag(close, -1)", "column 12: negative lag would reference future data"),
        ("lag(close, 2.0)", "integer window"),
        ("rolling_std(close, 1)", "window must be 2"),
        ("rolling_mean(close, 253)", "window must be 1"),
        ("lead(close, 1)", "unsupported operator"),
        ("close ** 2", "unsupported expression syntax"),
        ("close[0]", "unsupported expression syntax"),
        ("lambda: close", "unsupported expression syntax"),
        ("True", "finite real number"),
        ("1e309", "finite real number"),
        (["add", ["field", "close"], ["lag", ["field", "open"], -2]], "expression[2][2]: negative lag"),
        (["rolling_mean", ["field", "amount"], True], "integer window"),
        ("+".join(["close"] * 25), "exceeds 24 levels"),
    ],
)
def test_expression_rejection_is_locatable_and_persists_failure(tmp_path, capsys, expression, detail):
    store = ResultStore(tmp_path / "runs")
    formula = tmp_path / "formula.json"
    atomic_json(formula, {"operator": "expression", "expression": expression})
    assert detail in _command(capsys, store, "register", str(formula), error="invalid_formula")
    (receipt,) = store.root.glob("formula_failures/*/result.json")
    assert detail in json.loads(receipt.read_text(encoding="utf-8"))["detail"]
    assert not (store.root / "formulas").exists()


@pytest.mark.parametrize(
    "source, expected, reasons",
    [
        ("abs(close)", [4.0, 0.0, 9.0, 16.0], [None] * 4),
        ("log(close)", [None, None, math.log(9), math.log(16)], ["invalid_log_domain"] * 2 + [None] * 2),
        ("sqrt(close)", [None, 0.0, 3.0, 4.0], ["invalid_sqrt_domain"] + [None] * 3),
        ("rolling_min(close, 2)", [None, -4.0, 0.0, 9.0], ["warmup"] + [None] * 3),
        ("rolling_max(close, 2)", [None, 0.0, 9.0, 16.0], ["warmup"] + [None] * 3),
        ("rolling_sum(close, 2)", [None, -4.0, 9.0, 25.0], ["warmup"] + [None] * 3),
    ],
)
def test_extended_expression_math_windows_and_version(source, expected, reasons):
    expr = parse_expression(source)
    frame = pd.DataFrame({"instrument": [A] * 4, "close": [-4.0, 0.0, 9.0, 16.0]})
    values, diagnostics = evaluate_expression(frame, expr)
    assert [float(value) if math.isfinite(value) else None for value in values] == expected
    assert diagnostics.where(diagnostics.notna(), None).tolist() == reasons

    version = ExpressionVersion(expr)
    record = version.as_dict()
    assert record["operation_version"] == "daily-expression-v3"
    assert read_formula_version(record) == version
    legacy = {key: value for key, value in record.items() if key != "sha256"}
    legacy["operation_version"] = "daily-expression-v2"
    with pytest.raises(ValueError, match="recorded operation version"):
        read_formula_version({**legacy, "sha256": canonical_json_sha256(legacy)})


def test_extended_sum_resets_after_suspended_and_overflowing_windows():
    frame = pd.DataFrame(
        {
            "instrument": [A] * 7,
            "close": [1e308, 1e308, -1e308, 4.0, 5.0, 6.0, 7.0],
            "is_suspended": [False, False, False, True, False, False, False],
        }
    )
    values, reasons = evaluate_expression(frame, parse_expression("rolling_sum(close, 3)"))
    assert values.iloc[2] == 1e308
    assert reasons.iloc[3:6].tolist() == ["suspended", "window_missing", "window_missing"]
    assert values.iloc[6] == 18
    pair, pair_reasons = evaluate_expression(frame, parse_expression("rolling_sum(close, 2)"))
    assert pair_reasons.iloc[1] == "non_finite_result"
    assert pair.iloc[2] == 0.0
