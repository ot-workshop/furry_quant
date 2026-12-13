"""Regression coverage for the conditioned workflow and its native Qlib output."""

from dataclasses import replace
from functools import partial
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from finance_quant.alpha_lab.artifacts import create_archive, folder, read, write
from finance_quant.alpha_lab.config import DEFAULT_TURNOVER_PENALTY, Architecture, Plan, Reward, plan_notices
from finance_quant.alpha_lab.data import load_data, version_for
from finance_quant.alpha_lab.feasibility import candidate_feasibility
from finance_quant.alpha_lab.portfolio import execute_portfolio, periods
from finance_quant.alpha_lab.selection import freeze_candidates, validate_frozen_candidates
from finance_quant.alpha_lab.training import Scorer, interval, rank_ic, rewards
from finance_quant.alpha_lab.validation import execute_candidate_validation, validation_candidates
from finance_quant.application.monthly_weights_sample import CODES, SAMPLE_END, SAMPLE_START, SNAPSHOT_LEAF
from finance_quant.application.real_workflow import run_configured
from finance_quant.data.benchmarks import publish_series
from finance_quant.data.market import freeze_market_snapshot
from finance_quant.research.alpha_batch_rewards import BatchRewards
from finance_quant.research.alpha_formula_grammar import NUMERIC_CONSTANTS, FormulaGrammar
from finance_quant.research.dynamic_weights import month_schedule
from finance_quant.research.manual_formula import MANUAL_FORMULA
from finance_quant.research.registry import FactorConfig, FactorSpec
from finance_quant.storage import ResultStore
from support.monthly_weights_fixture import create_fixture


def test_joint_reward_requires_multiple_valid_metrics_and_rejects_cash():
    samples = [
        ({"sharpe": 2.0, "volatility": 0.5, "drawdown": -0.2}, 0.5),
        ({"sharpe": 1.0, "volatility": 0.15, "drawdown": -0.05}, 0.5),
        (None, 0.0),
    ]
    scores = rewards(samples, {"sharpe": 1.0, "volatility": 1.0, "drawdown": 1.0}, 0.05)
    assert scores[1] > scores[0] > scores[2]
    observed = np.array([[1.0, 2.0, 3.0], [3.0, 4.0, 5.0]])
    assert rank_ic(observed, -observed) == pytest.approx(-1)
    assert rank_ic(observed, np.ones_like(observed)) is None


def test_turnover_penalty_uses_realized_daily_turnover_without_batch_scaling():
    metrics = {"sharpe": 1.2, "volatility": 0.15, "drawdown": -0.08}
    samples = [({**metrics, "turnover": 0.20}, 0.5), ({**metrics, "turnover": 0.50}, 0.5), (None, 0.5), (None, 0.0)]
    previous = Reward.model_validate({"complexity": 0.05})
    assert previous.turnover_penalty == 0
    baseline = rewards(samples, previous.weights, previous.complexity, turnover_penalty=previous.turnover_penalty)
    assert baseline[0] == baseline[1]

    custom = Reward.model_validate({"turnover_penalty": 0.40})
    for coefficient, deductions in [(DEFAULT_TURNOVER_PENALTY, [0.02, 0.05]), (custom.turnover_penalty, [0.08, 0.20])]:
        penalized = rewards(samples, previous.weights, previous.complexity, turnover_penalty=coefficient)
        assert penalized[:2] == pytest.approx([baseline[0] - deductions[0], baseline[1] - deductions[1]])
        assert penalized[0] > penalized[1]
        assert penalized[2:] == baseline[2:]

    with pytest.raises(ValueError):
        Reward.model_validate({"turnover_penalty": -0.01})


def test_configured_layer_sizes_and_causal_weekly_schedule():
    with pytest.raises(ValueError, match="整除"):
        Architecture.model_validate({"width": 64, "layers": [{"heads": 3}]})
    sessions = pd.bdate_range("2025-02-03", periods=15)
    rows = list(periods(sessions, 2, 14, "weekly", 10))
    assert [row["first_execution"] for row in rows] == ["2025-02-06", "2025-02-10", "2025-02-17"]
    assert rows[1]["training_evidence_cutoff_at"] == "2025-02-06T18:00:00+08:00"
    assert rows[1]["window_dates"][-1] < rows[1]["signal_date"]


def test_weight_windows_match_ordinary_research_and_distinguish_rolling_evidence():

    sessions = pd.bdate_range("2025-01-02", "2025-03-31")
    holdout = sessions.get_loc("2025-02-05")
    shared = month_schedule(sessions, "2025-01-06", "2025-03-31", "2025-02-05", 15)
    for frequency in ("monthly", "weekly"):
        frozen = list(periods(sessions, 1, len(sessions) - 1, frequency, 15, holdout_index=holdout))
        rolling = list(periods(sessions, 1, len(sessions) - 1, frequency, 15))
        if frequency == "monthly":
            assert frozen == shared
        assert frozen[-1]["window_dates"][-1] == "2025-02-04"
        assert frozen[-1]["training_evidence_cutoff_at"][:10] == "2025-02-04"
        assert rolling[-1]["window_dates"][-1] > "2025-02-05"
        assert all(row["window_dates"][-1] < row["signal_date"] < row["first_execution"] for row in rolling)


def test_feasibility_uses_frozen_signals_and_requires_candidate_execution_evidence(tmp_path):
    data, _ = create_fixture(tmp_path / "fixture")
    frozen = freeze_market_snapshot(data, data / SNAPSHOT_LEAF)
    plan = Plan.model_validate(
        {
            "data": {"snapshot_id": frozen.inputs[3]["id"], "codes": CODES, "fields": ["close", "volume"]},
            "periods": {
                "train": ["2024-09-03", "2024-11-22"],
                "validation": ["2024-11-26", "2025-02-04"],
                "holdout": [SAMPLE_START, SAMPLE_END],
            },
            "backtest": {"topk": 3},
        }
    )
    model = {"plan": plan.model_dump(mode="json"), "snapshot": frozen.binding()}
    store = ResultStore(tmp_path / "runs")
    read_backtest = partial(store.get, "backtests")
    version = version_for("rolling_mean(close, 5)", plan.data.fields)
    candidate = {"formula_id": version.id, "average_invested": 0.0019}
    measured = candidate_feasibility(data, model, candidate, version, read_backtest)
    assert measured["status"] == "pending" and measured["score"] is None
    assert measured["checked_maximum"] == 70
    assert measured["dimensions"][0]["points"] == 30
    assert measured["dimensions"][2]["points"] is None
    assert "0.2%" in measured["dimensions"][2]["evidence"][0]

    order, unfilled = {"amount": 100}, {"amount": 0}
    account = {"metadata": {"engine": "qlib"}, "trades": [order], "orders": [order, unfilled]}
    store.publish("backtests", "saved-validation", account)
    model["validation_runs"] = {version.id: "saved-validation"}
    measured = candidate_feasibility(data, model, candidate, version, read_backtest)
    assert measured["status"] == "checked" and measured["checked_maximum"] == 100
    assert measured["dimensions"][2]["points"] == 15
    assert measured["score"] == sum(item["points"] for item in measured["dimensions"])

    constant = version_for("close - close", plan.data.fields)
    blocked = candidate_feasibility(data, model, {"formula_id": constant.id}, constant, read_backtest)
    assert blocked["status"] == "blocked" and blocked["score"] is None
    assert "验证期没有形成有效截面排序" in blocked["blockers"]


def test_new_portfolio_publishes_three_real_synthetic_accounts(tmp_path):
    data, _ = create_fixture(tmp_path / "fixture")
    frozen = freeze_market_snapshot(data, data / SNAPSHOT_LEAF)
    manifest = frozen.inputs[3]
    plan = Plan.model_validate(
        {
            "data": {"snapshot_id": manifest["id"], "codes": CODES, "fields": ["close", "volume"]},
            "periods": {
                "train": ["2024-09-03", "2024-11-22"],
                "validation": ["2024-11-26", "2025-02-04"],
                "holdout": [SAMPLE_START, SAMPLE_END],
            },
            "backtest": {"topk": 3},
        }
    )
    runs = tmp_path / "runs"
    store = ResultStore(runs)
    source = folder(runs, "model-test")
    source.mkdir(parents=True)
    write(
        source / "model.json", {"plan": plan.model_dump(mode="json"), "snapshot": frozen.binding(), "name": "回归样例"}
    )
    ids = []
    expressions = ["rolling_mean(close, 5)", "(close / lag(close, 5))", "rolling_std(volume, 3)"]
    with create_archive(source / "candidates.sqlite3") as archive:
        for expression in expressions:
            identifier = version_for(expression, plan.data.fields).id
            ids.append(identifier)
            archive.execute(
                "INSERT INTO candidates (formula_id, expression,sample_count,validation_net) VALUES (?,?,?,?)",
                (identifier, expression, 1, 0.03),
            )
    stages = []
    context = SimpleNamespace(
        identifier="portfolio-test",
        runs_root=runs,
        data_root=data,
        result_store_factory=lambda: store,
        stage=lambda *args: stages.append(args),
    )
    execution = {
        "portfolio": {
            "model_id": "model-test",
            "candidate_ids": ids,
            "backtest": {"topk": 3},
            "dates": [SAMPLE_START, SAMPLE_END],
            "rules": {"minimum_common_days": 8},
            "evidence_policy": "pre_holdout",
        }
    }
    result = execute_portfolio(context, execution)
    assert list(dict.fromkeys(phase for phase, _, _ in stages)) == ["prepare", "factors", "backtest", "publish"]
    assert [n for _, _, n in stages] == sorted(n for _, _, n in stages)
    assert any(f"历史因子计算 · 已完成 {len(ids)} / {len(ids)}" in message for _, message, _ in stages)
    assert any("交易日截面排名 · 已完成" in message for _, message, _ in stages)
    assert sum("Qlib 撮合与扣费" in message for _, message, _ in stages) == 3
    saved = read(folder(runs, result["alpha_lab_portfolio"]) / "portfolio.json")
    assert set(saved["accounts"]) == {"fixed", "monthly", "weekly"}
    for frequency in ("monthly", "weekly"):
        account = saved["accounts"][frequency]
        count = len(account["warmup_adjustments"]) + len(account["adjustments"])
        label = {"monthly": "按月调权", "weekly": "按周调权"}[frequency]
        assert any(label in message and message.endswith(f"已完成 {count} / {count}") for _, message, _ in stages)
        assert account["warmup_adjustments"] and all(
            r["last_execution"] < SAMPLE_START for r in account["warmup_adjustments"]
        )
        assert sum(r["cost_yuan"] for r in account["adjustments"]) == pytest.approx(
            account["metrics"]["total_cost_amount"]
        )
        for receipt, schedule in zip(account["adjustments"], account["weights"], strict=True):
            assert receipt["first_execution"] == schedule["first_execution"]
            assert receipt["weights"] == schedule["weights"]
            assert receipt["training_evidence_cutoff_at"][:10] < receipt["first_execution"]
            assert receipt["training_evidence_cutoff_at"][:10] < SAMPLE_START
            assert isinstance(receipt["valid_days"], int)
    for account in saved["accounts"].values():
        ledger = store.get("backtests", account["run_id"])
        assert ledger["metadata"]["engine"] == "qlib"
        assert account["trade_count"] == len(ledger["trades"]) > 0
        assert account["equity"] == ledger["equity"]
        assert account["metrics"]["total_return"] == pytest.approx(ledger["equity"][-1]["equity"] - 1)
        assert set(account["weights"][0]["weights"]) == set(ids)
        assert ledger["metadata"]["alpha_lab_model"] == "model-test"
        assert ledger["metadata"]["alpha_lab_task"] == context.identifier

    # Build a separate ordinary account directly from the expressions and dates.
    # No portfolio receipts, score artifacts, or cached accounts are reused.
    other = tmp_path / "ordinary"
    ref_store = ResultStore(other)
    _, _, _, _, base = load_data(data, other, plan, frozen.binding())
    factors = FactorConfig(
        tuple(
            FactorSpec(MANUAL_FORMULA, 1 / 3, id=f"alpha_{index}", formula_version=version_for(expr, plan.data.fields))
            for index, expr in enumerate(expressions, 1)
        )
    )
    reference = replace(
        base,
        backtest=plan.backtest.configured(*plan.periods.holdout),
        factors=factors,
        allocation={
            "frequency": "weekly",
            "weight_start": "2024-11-26",
            "rules": {"minimum_common_days": 8, "maximum_weight": 0.35},
            "holdout_start": SAMPLE_START,
        },
    )
    match = run_configured(
        reference, result_store=ref_store, frozen_snapshot=frozen, risk_free_rate=plan.reward.risk_free_rate
    )
    weekly = saved["accounts"]["weekly"]
    assert not match["reused"] and match["run_id"] != weekly["run_id"]
    native = ref_store.get("backtests", match["run_id"])
    actual = store.get("backtests", weekly["run_id"])
    policy = native["metadata"]["allocation"]
    assert policy == actual["metadata"]["allocation"]
    assert policy["periods"][0]["first_execution"] == SAMPLE_START
    assert policy["warmup_periods"][-1]["last_execution"] < SAMPLE_START
    assert [row["weights"] for row in policy["periods"]] == [
        {f"alpha_{i}": receipt["weights"][key] for i, key in enumerate(ids, 1)} for receipt in weekly["adjustments"]
    ]
    for field in ("orders", "trades", "positions", "equity", "qlib_report"):
        assert actual[field] == native[field]
    rows = store.get("factors", actual["metadata"]["factor_run_id"])["history"]
    assert rows == ref_store.get("factors", match["factor_run_id"])["history"]
    assert any(r["date"] == SAMPLE_START for r in rows)
    for row in rows:
        if row["date"] == policy["periods"][0]["signal_date"]:
            weights = policy["periods"][0]["weights"]
            assert row["composite"] == pytest.approx(sum(row["scores"][k] * w for k, w in weights.items()))


def test_native_scoring_works_without_the_report_benchmark(tmp_path, monkeypatch):
    data, _ = create_fixture(tmp_path / "fixture")
    original = freeze_market_snapshot(data, data / SNAPSHOT_LEAF)
    code = "H00300.CSI"
    plan = Plan.model_validate(
        {
            "data": {"snapshot_id": original.inputs[3]["id"], "codes": CODES, "fields": ["close", "volume"]},
            "periods": {
                "train": ["2024-09-03", "2024-11-22"],
                "validation": ["2024-11-26", "2025-02-04"],
                "holdout": [SAMPLE_START, SAMPLE_END],
            },
            "backtest": {"topk": 3, "initial_cash": 200000, "benchmark": code},
            "reward": {"risk_free_rate": 0.052},
        }
    )
    benchmark_root = tmp_path / "official-indices"
    monkeypatch.setenv("FINANCE_QUANT_BENCHMARK_ROOT", str(benchmark_root))

    def forbid_download(*_args, **_kwargs):
        pytest.fail("The native training scorer tried to download the evaluation benchmark")

    monkeypatch.setattr("finance_quant.data.benchmarks.TushareProvider", forbid_download)
    monkeypatch.setenv("TUSHARE_TOKEN", "test-only")
    runs = tmp_path / "runs"
    runs.mkdir()
    frozen, sessions, instruments, _, config = load_data(data, runs, plan, original.binding())
    left, right = interval(sessions, plan.periods.validation)
    evaluator = BatchRewards(
        frozen.inputs[0], sessions, instruments, sessions[right].strftime("%Y-%m-%d"), plan.data.fields, [], None, 2
    )
    store = ResultStore(runs)
    scorer = Scorer(plan, frozen, sessions, instruments, evaluator, config, store)
    version = version_for("rolling_mean(close, 5)", plan.data.fields)
    assert scorer.tape is None
    baseline_stats = scorer.measure(version, left, right, selection=True)
    assert baseline_stats is not None
    assert not benchmark_root.exists()

    dates = sessions[left : right + 1]
    close = 100.0 + np.arange(len(dates))
    publish_series(code, pd.DataFrame({"date": dates, "close": close, "pre_close": close - 1}), root=benchmark_root)
    reported_stats, report_id = scorer.native(version, left, right)
    report = store.get("backtests", report_id)
    assert report["metadata"]["benchmark"]["code"] == code
    assert report["performance"]["methodology"]["annual_risk_free_rate"] == 0.052
    assert report["summary"]["metrics"]["sharpe_ratio"] == pytest.approx(baseline_stats["sharpe"])
    assert len(report["trades"]) > 0
    assert reported_stats == pytest.approx(baseline_stats)

    # The same constant-bearing expression is accepted as a hand-entered seed
    # and from a sampled prefix tree. Its increasing transform preserves ranks.
    legacy = FormulaGrammar(plan.data.fields)
    grammar = FormulaGrammar(plan.data.fields, max_tokens=12, constants=NUMERIC_CONSTANTS)
    assert grammar.vocabulary[: len(legacy.vocabulary)] == legacy.vocabulary
    assert all(operator != "number" for operator, _, _ in legacy.vocabulary)
    indices = {token: index for index, token in enumerate(grammar.vocabulary)}
    prefix = [
        ("div", 2, None),
        ("mul", 2, None),
        ("sub", 2, None),
        ("add", 2, None),
        ("rolling_mean", 1, 5),
        ("field", 0, "close"),
        ("number", 0, 1),
        ("number", 0, 0.01),
        ("number", 0, 2),
        ("number", 0, 100),
    ]
    sampled = version_for(grammar.decode([indices[token] for token in prefix]), plan.data.fields)
    seed = version_for("((rolling_mean(close, 5) + 1 - 0.01) * 2) / 100", plan.data.fields)
    assert sampled.id == seed.id
    values = scorer.predictions(version.expression, left, right)
    actual = scorer.predictions(seed.expression, left, right)
    np.testing.assert_allclose(actual, (values + 0.99) / 50, equal_nan=True)
    for expression in ("close / 0", "1 + 2"):
        assert scorer.measure(version_for(expression, plan.data.fields), left, right) is None
    stats, constant_id = scorer.native(sampled, left, right)
    assert stats == pytest.approx(reported_stats)
    assert store.get("backtests", constant_id)["trades"] == report["trades"]


def test_validation_failures_cannot_change_the_sealed_pool(tmp_path):
    plan = Plan.model_validate(
        {
            "data": {"snapshot_id": "sealed", "fields": ["close", "volume"]},
            "periods": {
                "train": ["2020-01-01", "2020-12-31"],
                "validation": ["2021-01-04", "2021-12-31"],
                "holdout": ["2022-01-04", "2022-12-31"],
            },
            "selection": {"picks": {"sharpe": 1, "drawdown": 1}},
        }
    )
    versions = {name: version_for(name, plan.data.fields) for name in ("close", "volume", "rolling_mean(close, 2)")}
    training_window, validation_window = (0, 4), (5, 9)
    scores = {
        versions["close"]: {"net": 0.2, "sharpe": 3, "drawdown": -0.3},
        versions["volume"]: {"net": 0.1, "sharpe": 1, "drawdown": -0.1},
        versions["rolling_mean(close, 2)"]: {"net": 0.3, "sharpe": 2, "drawdown": -0.2},
    }
    calls = []

    def measure(version, *days, selection):
        assert days == training_window and selection
        return {**scores[version], "volatility": 0.5, "invested": 0.9, "turnover": 0.3}

    def predictions(tree, *days):
        assert days == training_window
        return np.tile([1, 2, 3, 4] if tree == versions["close"].expression else [2, 1, 4, 3], (4, 1))

    def train_native(version, *days, report):
        assert not report
        return measure(version, *days, selection=True), f"train-{version.id}"

    def test_native(version, *days, formula_source):
        assert days == validation_window
        assert (formula_source["model_id"], formula_source["formula_id"]) == ("train-test", version.id)
        calls.append(version.id)
        return (
            (None, None)
            if version == versions["close"]
            else (
                {**measure(version, *training_window, selection=True), "net": -0.8},
                "second-report",
            )
        )

    context = SimpleNamespace(
        identifier="train-test",
        stage=lambda *_: None,
        store=SimpleNamespace(alpha_search_stop_requested=lambda _: False),
    )

    def summary(tree, *days):
        assert days == training_window
        return SimpleNamespace(
            mean=0.12 if tree != versions["rolling_mean(close, 2)"].expression else 0.33, days=3, observations=12
        )

    training = SimpleNamespace(measure=measure, predictions=predictions, native=train_native, ic_summary=summary)
    testing = SimpleNamespace(native=test_native, ic=lambda *_: -0.42)
    with create_archive(tmp_path / "candidates.sqlite3", train_selection=True) as archive:
        archive.executemany(
            "INSERT INTO candidates (formula_id,expression,sample_count,validation_net) VALUES (?,?,1,?)",
            [(version.id, name, float(index)) for index, (name, version) in enumerate(versions.items())],
        )
        seal = freeze_candidates(context, tmp_path, archive, training, plan, training_window, {"id": "sealed"})
        expected = [versions["close"].id, versions["volume"].id]
        assert [pick["formula_id"] for pick in seal["selection"]["picks"]] == expected
        report, failures, stopped = validate_frozen_candidates(
            context, tmp_path, archive, testing, plan, validation_window
        )
        assert calls == expected
        assert report == {expected[1]: "second-report"} and set(failures) == {expected[0]} and not stopped
        assert read(tmp_path / "selection-freeze.json") == seal
        assert archive.execute(
            "SELECT formula_id,training_rank_ic,validation_rank_ic,validation_net FROM candidates "
            "WHERE selected_goal IS NOT NULL ORDER BY selection_order"
        ).fetchall() == [(expected[0], 0.12, -0.42, None), (expected[1], 0.12, -0.42, -0.8)]
        assert archive.execute(
            "SELECT training_rank_ic,training_rank_ic_days,training_rank_ic_observations,validation_rank_ic "
            "FROM candidates WHERE selected_goal IS NULL"
        ).fetchall() == [(0.33, 3, 12, None)]
        assert archive.execute("SELECT validation_net FROM candidates WHERE selected_goal IS NULL").fetchall() == [
            (None,)
        ]


def test_candidate_validation_backfill_publishes_real_individual_qlib_accounts(tmp_path):
    data, _ = create_fixture(tmp_path / "fixture")
    frozen = freeze_market_snapshot(data, data / SNAPSHOT_LEAF)
    plan = Plan.model_validate(
        {
            "data": {"snapshot_id": frozen.inputs[3]["id"], "codes": CODES, "fields": ["close", "volume"]},
            "periods": {
                "train": ["2024-09-03", "2024-11-22"],
                "validation": ["2024-11-26", "2025-02-04"],
                "holdout": [SAMPLE_START, SAMPLE_END],
            },
            "backtest": {"topk": 3, "open_cost": 0.002},
        }
    )
    runs = tmp_path / "runs"
    store = ResultStore(runs)
    root = folder(runs, "tested-model")
    model = {"plan": plan.model_dump(mode="json"), "snapshot": frozen.binding(), "validation_runs": {}}
    write(root / "model.json", model)
    variants = [("rolling_mean(close, 5)", "sharpe"), ("close / lag(close, 5)", "drawdown"), ("close", None)]
    ids = [version_for(expression, plan.data.fields).id for expression, _ in variants]
    with create_archive(root / "candidates.sqlite3") as archive:
        archive.executemany(
            "INSERT INTO candidates (formula_id,expression,sample_count,validation_net,selected_goal) VALUES (?,?,1,0.01,?)",
            [(identifier, expression, goal) for identifier, (expression, goal) in zip(ids, variants, strict=True)],
        )
    with pytest.raises(ValueError, match="已入池"):
        validation_candidates(root, model, [ids[0], ids[2]])
    context = SimpleNamespace(
        identifier="candidate-test",
        runs_root=runs,
        data_root=data,
        result_store_factory=lambda: store,
        stage=lambda *_: None,
    )
    execution = {
        "model_id": "tested-model",
        "candidate_ids": ids[:2],
        "plan": model["plan"],
        "snapshot": model["snapshot"],
    }
    result = execute_candidate_validation(context, execution)
    assert result["validation_failures"] == {}
    assert set(result["validation_runs"]) == set(ids[:2])
    assert len(set(result["validation_runs"].values())) == 2
    updated = read(root / "model.json")
    assert updated["plan"] == model["plan"]
    assert updated["validation_runs"] == result["validation_runs"]
    for formula, run_id in result["validation_runs"].items():
        account = store.get("backtests", run_id)
        assert account["metadata"]["engine"] == "qlib"
        assert account["metadata"]["formula_source"]["formula_id"] == formula
        assert account["metadata"]["execution_costs"]["open_cost"] == 0.002
        assert (account["equity"][1]["date"], account["equity"][-1]["date"]) == ("2024-11-26", "2025-01-27")
        assert len(account["orders"]) >= len(account["trades"]) > 0
        assert updated["validation_execution"][formula]["run_id"] == run_id
    assert execute_candidate_validation(context, execution) == result


def test_plan_notices_explain_independent_rewards_without_changing_legacy_picks():
    plan = Plan.model_validate(
        {
            "data": {"snapshot_id": "archive"},
            "periods": {
                "train": ["2020-01-01", "2024-12-31"],
                "validation": ["2025-01-02", "2025-12-31"],
                "holdout": ["2026-01-02", "2026-10-31"],
            },
            "reward": {"weights": {"sharpe": 1, "turnover": 0.1}, "turnover_penalty": 0.1},
        }
    )
    before = plan.model_dump()
    messages = plan_notices(plan)
    assert all(any(part in notice for notice in messages) for part in ("低波动", "低回撤", "换手", "仓位", "净收益"))
    assert plan.model_dump() == before
    plan.selection.minimum_invested = 0.8
    plan.selection.minimum_net = 0
    plan.reward.weights = {"sharpe": 1, "volatility": 1, "drawdown": 1}
    assert not plan_notices(plan)
