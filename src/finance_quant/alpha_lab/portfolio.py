"""Execute frozen candidate pools through the existing Qlib account service."""

from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pandas as pd

from finance_quant.alpha_lab.artifacts import folder, write
from finance_quant.alpha_lab.config import Plan, Portfolio
from finance_quant.alpha_lab.data import execution_market, load_data, snapshot_result_store
from finance_quant.alpha_lab.inputs import check_model_binding, load_model, validate_portfolio
from finance_quant.alpha_lab.resources import register_archive
from finance_quant.alpha_lab.scoring import interval
from finance_quant.application.benchmark_workflow import publish_benchmark_view
from finance_quant.application.monthly_weights import execute_weight_variants
from finance_quant.checksums import canonical_json_sha256
from finance_quant.research.dynamic_weights import (
    WeightRules,
    fit_weight_schedule,
    market_evidence,
    parse_limits,
    score_history,
    weight_schedule,
)
from finance_quant.research.evaluation import forward_open_labels
from finance_quant.research.fundamentals import fundamentals_for
from finance_quant.research.manual_formula import MANUAL_FORMULA
from finance_quant.research.monthly_weights import build_test_signals
from finance_quant.research.performance import apply_reporting_rate
from finance_quant.research.registry import FactorConfig, FactorSpec


def periods(sessions, left, right, frequency, window, *, holdout_index=None, limits=None):
    # AlphaLab left is the signal date. The shared schedule starts on execution.
    yield from weight_schedule(
        sessions,
        left + 1,
        right,
        window,
        frequency="monthly" if frequency == "fixed" else frequency,
        holdout_index=holdout_index,
        limits=limits,
    )


def _receipt(row, aliases):
    return {
        **{
            key: row[key]
            for key in (
                "month",
                "first_execution",
                "last_execution",
                "signal_date",
                "cutoff_at",
                "training_evidence_cutoff_at",
                "valid_signal_days",
                "fallback_reason",
            )
        },
        "valid_days": row["valid_signal_days"],
        "due": [key for key, alias in aliases.items() if alias in row.get("due", ())],
        "weights": {formula: row["weights"][alias] for formula, alias in aliases.items()},
    }


def _counter(context, phase, label, completed):
    # Limit writes to the task store for long histories.
    def update(done, total):
        if done in (1, total) or done % max(1, (total + 19) // 20) == 0:
            context.stage(phase, f"{label} · 已完成 {done} / {total}", completed)

    return update


def execute_portfolio(context, execution):
    context.stage("prepare", "核对来源模型与候选公式", 0)
    # Jobs already queued before the policy was introduced used rolling evidence.
    requested = Portfolio.model_validate({"evidence_policy": "rolling", **execution["portfolio"]})
    model_path, model = load_model(context.runs_root, requested.model_id)
    check_model_binding(model_path, model, execution)
    plan = Plan.model_validate(model["plan"])
    candidates = validate_portfolio(model_path, model, requested)
    root = folder(context.runs_root, context.identifier)
    root.mkdir(parents=True, exist_ok=True)
    context.stage("prepare", f"读取冻结行情和财务数据 · {len(candidates)} 条公式", 0)
    frozen, sessions, instruments, financial, configured = load_data(context.data_root, root, plan, model["snapshot"])
    market, benchmark, _, manifest = frozen.inputs
    market = execution_market(market, manifest)
    if requested.dates[0] < sessions[0].date() or requested.dates[1] > sessions[-1].date():
        raise ValueError("组合区间超出冻结行情覆盖范围")
    left, right = interval(sessions, requested.dates)
    warm_start = requested.weight_start or plan.periods.validation[0]
    warm_left, _ = interval(sessions, (warm_start, requested.dates[1]))
    if min(warm_left, left) < 1:
        raise ValueError("动态调权需要回测前两个交易日")
    weights = requested.weights or dict.fromkeys(requested.candidate_ids, 1 / len(requested.candidate_ids))
    aliases = {identifier: f"alpha_{index + 1}" for index, identifier in enumerate(requested.candidate_ids)}
    factors = FactorConfig(
        tuple(
            FactorSpec(
                MANUAL_FORMULA,
                weights[row["formula_id"]],
                id=aliases[row["formula_id"]],
                formula_version=version,
            )
            for row, version in candidates
        )
    )
    rules = WeightRules.parse(requested.rules, factors.weights)
    limits = parse_limits(
        {aliases[key]: value for key, value in requested.limits.items()}, factors.weights, rules.maximum_weight
    )
    context.stage("prepare", f"核对行情可见时间和交易状态 · {len(instruments)} 只股票", 0)
    evidence, statuses = market_evidence(market)
    context.stage("factors", f"计算历史因子值 · {len(candidates)} 条公式", 1)
    history, exclusions = score_history(
        market,
        sessions,
        factors,
        fundamentals_for(financial, factors, market),
        evidence,
        statuses,
        on_factor=_counter(context, "factors", "历史因子计算", 1),
        on_session=_counter(context, "factors", "交易日截面排名", 1),
    )
    context.stage("factors", "对齐收益标签与调权证据截止日", 1)
    labels = forward_open_labels(market, sessions, 1, sessions[right].strftime("%Y-%m-%d"))
    holdout = (
        int(sessions.searchsorted(pd.Timestamp(plan.periods.holdout[0])))
        if requested.evidence_policy == "pre_holdout"
        else None
    )
    params = requested.backtest.configured(sessions[left + 1].date(), sessions[right].date())

    store = snapshot_result_store(context, frozen, plan)
    accounts = {}
    with TemporaryDirectory(prefix="qlib-", dir=root, ignore_cleanup_errors=True) as temporary:
        names = {"daily": "按日调权", "fixed": "固定权重", "monthly": "按月调权", "weekly": "按周调权"}
        for index, frequency in enumerate(requested.variants, 1):
            label = f"方案 {index}/{len(requested.variants)} · {names[frequency]}"
            context.stage("backtest", f"{label} · 构建调权日历", 2)
            schedule = list(
                periods(
                    sessions,
                    left if frequency == "fixed" else warm_left,
                    right,
                    frequency,
                    rules.window_sessions,
                    holdout_index=holdout,
                    limits=limits if frequency != "fixed" else None,
                )
            )
            progress = _counter(context, "backtest", f"{label} · 估计权重（含预热）", 2)
            total = len(schedule)
            if frequency != "fixed":
                schedule = fit_weight_schedule(
                    schedule,
                    labels,
                    history,
                    exclusions,
                    evidence,
                    statuses,
                    factors,
                    rules,
                    limits=limits,
                    compact=True,
                )
            active, warmup, receipts = [], [], []
            for number, fitted in enumerate(schedule, 1):
                if frequency != "fixed":
                    progress(number, total)
                row = {
                    k: fitted[k] for k in ("month", "signal_date", "first_execution", "last_execution", "executions")
                }
                row["weights"] = fitted.get("weights", factors.weights)
                executions = {
                    day: execution
                    for day, execution in row["executions"].items()
                    if params.start <= execution <= params.end
                }
                if executions:
                    active.append(
                        {
                            **row,
                            "executions": executions,
                            "signal_date": next(iter(executions)),
                            "first_execution": next(iter(executions.values())),
                            "last_execution": list(executions.values())[-1],
                        }
                    )
                if frequency != "fixed":
                    receipt = _receipt(fitted, aliases)
                    if executions:
                        receipt.update({key: active[-1][key] for key in ("first_execution", "last_execution")})
                        receipts.append(receipt)
                    else:
                        warmup.append(receipt)
            schedule = active
            context.stage("backtest", f"{label} · 生成 {right - left} 个交易日的组合信号", 2)
            signals, _, _ = build_test_signals(
                history, exclusions, schedule, instruments, params.topk, fixed={"static": factors.weights}
            )
            key = "static" if frequency == "fixed" else "dynamic"
            chosen = {key: signals[key]}
            board = {"months": schedule, "signal_sha256": {key: canonical_json_sha256(chosen[key])}}
            config = SimpleNamespace(backtest=params, data=configured.data)
            inputs = market, benchmark, sessions, instruments, schedule, None, None
            context.stage("backtest", f"{label} · Qlib 撮合与扣费", 2)
            _, _, _, _, run, summaries = next(
                execute_weight_variants(
                    f"{context.identifier}-{frequency}",
                    board,
                    config,
                    inputs,
                    chosen,
                    Path(temporary) / frequency,
                    fixed={"static": factors.weights},
                )
            )
            if frequency != "fixed":
                for receipt, summary in zip(receipts, summaries, strict=True):
                    receipt.update({k: summary[k] for k in ("cost_yuan", "average_daily_turnover", "net_return")})
            identifier = f"alpha-lab-{context.identifier}-{frequency}"
            run = apply_reporting_rate(run, plan.reward.risk_free_rate)
            run["summary"].update(
                id=identifier, name=f"{model['name']} · {frequency}", is_synthetic=bool(manifest.get("is_synthetic"))
            )
            run["metadata"].update(
                data_version=manifest["id"],
                alpha_lab_model=requested.model_id,
                evidence_policy=requested.evidence_policy,
                alpha_lab_task=context.identifier,
            )
            context.stage("backtest", f"{label} · 保存账户和基准数据", 2)
            store.publish("backtests", identifier, run)
            if params.benchmark and params.benchmark != manifest["benchmark"]:
                view = publish_benchmark_view(
                    context.runs_root, identifier, params.benchmark, calendar=sessions, result_store=store
                )
                identifier = view["run_id"]
                run = store.get("backtests", identifier)
            accounts[frequency] = {
                "metrics": run["summary"]["metrics"],
                "equity": run["equity"],
                "run_id": identifier,
                "weights": [
                    {
                        **{k: row[k] for k in ("first_execution", "last_execution")},
                        "weights": {formula: row["weights"][alias] for formula, alias in aliases.items()},
                    }
                    for row in schedule
                ],
                "adjustments": receipts,
                "warmup_adjustments": warmup,
                "trade_count": len(run["trades"]),
                "trades": run["trades"],
            }
    context.stage("publish", f"汇总 {len(accounts)} 份账户并关联回测报告", 3)
    archive_id = register_archive(
        store,
        "portfolio",
        context.identifier,
        requested.model_id,
        "因子组合回测",
        [(key, key, row["run_id"]) for key, row in accounts.items()],
        candidate_ids=requested.candidate_ids,
        model_binding=execution.get("model_binding"),
    )
    if getattr(store, "engine", None) is not None:
        for row in accounts.values():
            row["account_sha256"] = store.digest("backtests", row["run_id"])
            for field in ("trades", "equity", "metrics"):
                row.pop(field)
    write(
        root / "portfolio.json",
        {
            "id": context.identifier,
            "model_id": requested.model_id,
            "source": "qlib",
            "archive_id": archive_id,
            "dataset_id": getattr(store, "dataset_id", None),
            "dates": [params.start, params.end],
            "weight_start": str(warm_start),
            "evidence_policy": requested.evidence_policy,
            "model_binding": execution.get("model_binding"),
            "accounts": accounts,
            "candidate_ids": requested.candidate_ids,
            "rules": asdict(rules),
            "limits": {key: limits[alias] for key, alias in aliases.items()},
            "backtest": requested.backtest.model_dump(),
        },
    )
    return {
        "dataset_id": getattr(store, "dataset_id", None),
        "alpha_lab_portfolio": context.identifier,
        "alpha_lab_model": requested.model_id,
    }
