"""Execute frozen candidate pools through the existing Qlib account service."""

from dataclasses import asdict
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pandas as pd

from finance_quant.alpha_lab.artifacts import TRAIN_SELECTION, candidate_rows, folder, read, write
from finance_quant.alpha_lab.config import Plan, Portfolio
from finance_quant.alpha_lab.data import load_data, version_for
from finance_quant.alpha_lab.training import interval
from finance_quant.application.benchmark_workflow import publish_benchmark_view
from finance_quant.application.monthly_weights import execute_weight_variants
from finance_quant.checksums import canonical_json_sha256
from finance_quant.research.dynamic_weights import WeightRules, estimate_month, market_evidence, score_history
from finance_quant.research.evaluation import forward_open_labels
from finance_quant.research.fundamentals import fundamentals_for
from finance_quant.research.manual_formula import MANUAL_FORMULA
from finance_quant.research.monthly_weights import build_test_signals, clock
from finance_quant.research.registry import FactorConfig, FactorSpec


def periods(sessions, left, right, frequency, window):
    dates = sessions.strftime("%Y-%m-%d").tolist()
    group = (lambda i: pd.Period(dates[i], freq="W-FRI")) if frequency == "weekly" else (lambda i: dates[i][:7])
    for key, indices in groupby(range(left + 1, right + 1), key=group):
        days = list(indices)
        first, last = days[0], days[-1]
        cutoff = first - 2
        stamp = clock(dates[cutoff], 18).isoformat()
        yield {
            "month": str(key),
            "first_execution": dates[first],
            "last_execution": dates[last],
            "signal_date": dates[first - 1],
            "cutoff_at": stamp,
            "training_evidence_cutoff_at": stamp,
            "embargo_exit_from": dates[cutoff],
            "window_dates": dates[max(0, cutoff - window + 1) : cutoff + 1],
            "executions": {dates[i - 1]: dates[i] for i in days},
        }


def execute_portfolio(context, execution):
    requested = Portfolio.model_validate(execution["portfolio"])
    model_path = folder(context.runs_root, requested.model_id)
    model = read(model_path / "model.json")
    plan = Plan.model_validate(model["plan"])
    train_selection = model.get("selection_policy") == TRAIN_SELECTION
    if train_selection and not set(requested.candidate_ids) <= set(model["selected_ids"]):
        raise ValueError("组合只接受冻结名单内的公式")
    candidates = candidate_rows(model_path, requested.candidate_ids, train_selection=train_selection)
    root = folder(context.runs_root, context.identifier)
    root.mkdir(parents=True, exist_ok=True)
    frozen, sessions, instruments, financial, configured = load_data(context.data_root, root, plan, model["snapshot"])
    market, benchmark, _, manifest = frozen.inputs
    market = market.copy()
    if not manifest.get("is_synthetic", False):
        for name in ("open_available_at", "close_available_at", "adjustment_available_at"):
            if name not in market:
                market[name] = market.date.dt.strftime("%Y-%m-%dT18:00:00+08:00")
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
                formula_version=version_for(row["expression"], plan.data.fields),
            )
            for row in candidates
        )
    )
    rules = WeightRules.parse(requested.rules, factors.weights)
    evidence, statuses = market_evidence(market)
    history, exclusions = score_history(
        market, sessions, factors, fundamentals_for(financial, factors, market), evidence, statuses
    )
    labels = forward_open_labels(market, sessions, 1, sessions[right].strftime("%Y-%m-%d"))
    specs = {spec.key: spec for spec in factors.specs}
    params = requested.backtest.configured(sessions[left + 1].date(), sessions[right].date())

    accounts = {}
    with TemporaryDirectory(prefix="qlib-", dir=root, ignore_cleanup_errors=True) as temporary:
        for frequency in requested.variants:
            context.stage("backtest", f"Qlib · {frequency}", 2)
            schedule = list(
                periods(sessions, left if frequency == "fixed" else warm_left, right, frequency, rules.window_sessions)
            )
            previous = factors.weights
            receipts = []
            for period in schedule:
                if frequency != "fixed":
                    fitted = estimate_month(
                        period, labels, history, exclusions, evidence, statuses, specs, rules, factors.weights, previous
                    )
                    previous = fitted["weights"]
                    receipts.append({key: fitted.get(key) for key in ("fallback_reason", "valid_days")})
                period["weights"] = previous
            active = []
            for row in schedule:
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
            schedule = active
            signals, _, _ = build_test_signals(
                history, exclusions, schedule, instruments, params.topk, fixed={"static": factors.weights}
            )
            key = "static" if frequency == "fixed" else "dynamic"
            chosen = {key: signals[key]}
            board = {"months": schedule, "signal_sha256": {key: canonical_json_sha256(chosen[key])}}
            config = SimpleNamespace(backtest=params, data=configured.data)
            inputs = market, benchmark, sessions, instruments, schedule, None, None
            _, _, _, _, run, _ = next(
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
            identifier = f"alpha-lab-{context.identifier}-{frequency}"
            run["summary"].update(
                id=identifier, name=f"{model['name']} · {frequency}", is_synthetic=bool(manifest.get("is_synthetic"))
            )
            run["metadata"].update(data_version=manifest["id"], alpha_lab_model=requested.model_id)
            store = context.result_store_factory()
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
                "trade_count": len(run["trades"]),
                "trades": run["trades"],
            }
    write(
        root / "portfolio.json",
        {
            "id": context.identifier,
            "model_id": requested.model_id,
            "source": "qlib",
            "dates": [params.start, params.end],
            "weight_start": str(warm_start),
            "accounts": accounts,
            "candidate_ids": requested.candidate_ids,
            "rules": asdict(rules),
            "backtest": requested.backtest.model_dump(),
        },
    )
    return {"alpha_lab_portfolio": context.identifier, "alpha_lab_model": requested.model_id}
