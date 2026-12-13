"""Bind frozen AlphaGPT candidates to the ordinary fixed-pool research account."""

from dataclasses import replace

import pandas as pd

from finance_quant.alpha_lab.artifacts import folder, write
from finance_quant.alpha_lab.config import Plan, Portfolio
from finance_quant.alpha_lab.data import load_data, snapshot_result_store
from finance_quant.alpha_lab.inputs import check_model_binding, load_model, validate_portfolio
from finance_quant.alpha_lab.resources import register_archive
from finance_quant.alpha_lab.scoring import interval
from finance_quant.application.monthly_weights import period_metrics
from finance_quant.application.real_workflow import PortfolioSource, run_configured
from finance_quant.research.dynamic_weights import weight_schedule
from finance_quant.research.manual_formula import MANUAL_FORMULA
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


def _progress(context, label, first):
    def update(step, done, total):
        if step == "execution":
            context.stage("backtest", f"{label} · Qlib 撮合与扣费", 2)
            return
        if done in (1, total) or done % max(1, (total + 19) // 20) == 0:
            title = {"factors": "历史因子计算", "sessions": "交易日截面排名", "allocation": "估计权重（含预热）"}[step]
            context.stage(
                "factors" if first else "backtest", f"{label} · {title} · 已完成 {done} / {total}", 1 if first else 2
            )

    return update


def _account(run, identifier, aliases, fixed):
    allocation = run["metadata"].get("allocation")
    if allocation:
        schedule = allocation["periods"]
        warmup = [_receipt(row, aliases) for row in allocation.get("warmup_periods", ())]
        receipts = [_receipt(row, aliases) for row in schedule]
        for receipt, summary in zip(receipts, period_metrics(run, schedule), strict=True):
            receipt.update({k: summary[k] for k in ("cost_yuan", "average_daily_turnover", "net_return")})
    else:
        schedule = fixed
        receipts, warmup = [], []
    return {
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
    frozen, sessions, _, _, configured = load_data(context.data_root, root, plan, model["snapshot"])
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
    policy = requested.allocation_policy(weights)
    limits = {aliases[key]: entry for key, entry in policy["limits"].items()}
    params = requested.backtest.configured(sessions[left + 1].date(), sessions[right].date())
    if params.benchmark == configured.data.benchmark:
        params = replace(params, benchmark=None)
    base = replace(configured, runs_dir=context.runs_root, backtest=params, factors=factors)
    start = sessions[warm_left + 1].date().isoformat()
    binding = {**policy, "limits": limits, "weight_start": start}
    if requested.evidence_policy == "pre_holdout":
        boundary = sessions.searchsorted(pd.Timestamp(plan.periods.holdout[0]))
        binding["holdout_start"] = sessions[boundary].date().isoformat()
    store = snapshot_result_store(context, frozen, plan)
    accounts = {}
    names = {"daily": "按日调权", "fixed": "固定权重", "monthly": "按月调权", "weekly": "按周调权"}
    context.stage("factors", f"计算历史因子值 · {len(candidates)} 条公式", 1)
    for index, frequency in enumerate(requested.variants, 1):
        label = f"方案 {index}/{len(requested.variants)} · {names[frequency]}"
        fixed = []
        allocation = None
        if frequency == "fixed":
            fixed = [
                {**row, "weights": factors.weights}
                for row in periods(sessions, left, right, frequency, policy["rules"]["window_sessions"])
            ]
        else:
            allocation = {**binding, "frequency": frequency}
        result = run_configured(
            replace(base, allocation=allocation),
            result_store=store,
            frozen_snapshot=frozen,
            risk_free_rate=plan.reward.risk_free_rate,
            portfolio_source=PortfolioSource(
                context.identifier, requested.model_id, model["name"], frequency, requested.evidence_policy
            ),
            on_progress=_progress(context, label, index == 1),
        )
        identifier = result["run_id"]
        context.stage("backtest", f"{label} · 核对账户和分期费用", 2)
        accounts[frequency] = _account(store.get("backtests", identifier), identifier, aliases, fixed)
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
            "weight_start": start,
            "evidence_policy": requested.evidence_policy,
            "model_binding": execution.get("model_binding"),
            "accounts": accounts,
            "candidate_ids": requested.candidate_ids,
            "rules": policy["rules"],
            "holding_sessions": policy["holding_sessions"],
            "limits": {key: limits[alias] for key, alias in aliases.items()},
            "backtest": requested.backtest.model_dump(),
        },
    )
    return {
        "dataset_id": getattr(store, "dataset_id", None),
        "alpha_lab_portfolio": context.identifier,
        "alpha_lab_model": requested.model_id,
    }
