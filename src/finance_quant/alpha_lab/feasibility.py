"""Measure candidate feasibility from frozen signals and single-formula account records."""

from dataclasses import replace
from math import isfinite

import numpy as np
import pandas as pd

from finance_quant.alpha_lab.config import Plan
from finance_quant.alpha_lab.scoring import interval
from finance_quant.data.financials import FinancialBinding, financial_root
from finance_quant.data.market import load_frozen_snapshot
from finance_quant.data.symbols import to_qlib
from finance_quant.research.factor_expression import MAX_WINDOW, WINDOW_MINIMUM
from finance_quant.research.fundamentals import fundamentals_for
from finance_quant.research.manual_formula import MANUAL_FORMULA, ExpressionVersion
from finance_quant.research.market_factors import calculate_factor_values
from finance_quant.research.registry import FactorConfig, FactorSpec
from finance_quant.research.rolling_maturity import _causal_quotes

WEIGHTS = {"data": 30, "signal": 25, "execution": 30, "robustness": 15}


def _dimension(key, points, evidence):
    return {"id": key, "points": points, "maximum": WEIGHTS[key], "evidence": evidence}


def _pct(value):
    return f"{value:.1%}"


def _shift_windows(tree):
    value = tree.value
    if tree.operator in WINDOW_MINIMUM:
        value = value + 1 if value < MAX_WINDOW else value - 1
    return replace(tree, args=tuple(_shift_windows(arg) for arg in tree.args), value=value)


def _top_overlap(baseline, perturbed, topk):
    overlaps = []
    for original, changed in zip(baseline, perturbed, strict=True):
        available = np.isfinite(original)
        if available.sum() < topk or np.unique(original[available]).size < 2:
            continue
        left = np.argsort(-np.where(available, original, -np.inf), kind="stable")[:topk]
        right = np.argsort(-np.where(np.isfinite(changed), changed, -np.inf), kind="stable")[:topk]
        overlap = np.intersect1d(left, right[np.isfinite(changed[right])]).size
        overlaps.append(overlap / topk)
    return float(np.mean(overlaps)) if overlaps else None


def _measure_signals(data_root, model, plan, version):
    market, benchmark, calendar, _ = load_frozen_snapshot(data_root, model["snapshot"]).inputs
    instruments = tuple(sorted(map(to_qlib, plan.data.codes)))
    if not instruments or set(instruments) - set(market.instrument):
        raise ValueError("冻结行情缺少股票池成分")
    sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open & calendar.date.isin(benchmark.date), "date"])
    if not sessions.equals(pd.DatetimeIndex(benchmark.date)):
        raise ValueError("冻结行情与基准日期不一致")
    binding = (
        FinancialBinding(financial_root(data_root), plan.data.financial_version)
        if plan.data.financial_version
        else None
    )
    left, right = interval(sessions, plan.periods.validation)
    market, days = _causal_quotes(market, sessions, instruments, sessions[right - 1])
    changed = _shift_windows(version.expression)
    versions = {"baseline": version}
    if changed != version.expression:
        versions["perturbed"] = ExpressionVersion(changed)
    config = FactorConfig(
        tuple(
            FactorSpec(MANUAL_FORMULA, 1 / len(versions), id=key, formula_version=value)
            for key, value in versions.items()
        )
    )
    frame, _, _ = calculate_factor_values(
        market, config, exchange_calendar=days, financials=fundamentals_for(binding, config, market)
    )
    signals = frame["factor_baseline"].to_numpy().reshape(len(instruments), len(days))[:, left:right].T
    reason = frame["expression_reason_baseline"].to_numpy().reshape(len(instruments), len(days))[:, left:right].T
    finite = np.isfinite(signals).sum(axis=1)
    covered = finite >= plan.selection.coverage * len(instruments)
    coverage = float(np.mean(covered))
    distinct = np.array([np.unique(row[np.isfinite(row)]).size for row in signals])
    ranked = float(np.mean(distinct >= 2))
    distinct_ratio = float(np.mean(np.where(distinct >= 2, distinct / np.maximum(1, finite), 0)))
    invalid_math = float(
        np.mean(np.isin(reason, ["division_by_zero", "non_finite_result", "invalid_log_domain", "invalid_sqrt_domain"]))
    )
    data = _dimension(
        "data",
        round(WEIGHTS["data"] * coverage),
        [
            f"{_pct(coverage)} 的验证信号日达到 {_pct(plan.selection.coverage)} 的股票覆盖门槛",
            f"验证信号共 {len(signals)} 日，股票池 {len(instruments)} 只，日均有效值覆盖 {_pct(float(finite.mean()) / len(instruments))}",
        ],
    )
    signal = _dimension(
        "signal",
        round(WEIGHTS["signal"] * (0.6 * ranked + 0.4 * distinct_ratio)),
        [
            f"可形成截面排序的信号日占 {_pct(ranked)}",
            f"日均不同分值占有效股票 {_pct(distinct_ratio)}，公式输出因数值错误排除的股票日占 {_pct(invalid_math)}",
        ],
    )
    if "perturbed" in versions:
        alternative = frame["factor_perturbed"].to_numpy().reshape(len(instruments), len(days))[:, left:right].T
        overlap = _top_overlap(signals, alternative, plan.backtest.topk)
        robust = _dimension(
            "robustness",
            round(WEIGHTS["robustness"] * overlap) if overlap is not None else None,
            [
                f"滚动和滞后窗口逐项调整 1 个交易日后，Top {plan.backtest.topk} 日均重合 {_pct(overlap)}"
                if overlap is not None
                else "可比较的排序日期不足",
            ],
        )
    else:
        robust = _dimension("robustness", None, ["公式没有可调整的窗口，待做其他扰动检验"])
    blockers = []
    if ranked == 0:
        blockers.append("验证期没有形成有效截面排序")
    elif np.mean(covered & (distinct >= 2)) < plan.selection.valid_days:
        blockers.append(f"同时满足覆盖与截面排序的信号日不足 {_pct(plan.selection.valid_days)}")
    return (data, signal, robust), blockers


def _measure_execution(model, candidate, plan, read_backtest):
    run_id = candidate.get("validation_run_id", (model.get("validation_runs") or {}).get(candidate["formula_id"]))
    invested = candidate.get("average_invested")
    summary = [f"验证摘要记录的平均股票仓位为 {_pct(invested)}"] if invested is not None else []
    try:
        account = read_backtest(run_id) if run_id else None
    except FileNotFoundError:
        account = None
    if (
        not account
        or account.get("metadata", {}).get("engine") != "qlib"
        or not isinstance(account.get("trades"), list)
    ):
        return _dimension("execution", None, [*summary, "缺少单因子 Qlib 成交记录"]), []
    trades = account["trades"]
    orders = account.get("orders")
    if not trades:
        return _dimension("execution", 0, ["单因子 Qlib 账户没有实际成交"]), ["单因子 Qlib 回测零成交"]
    metrics = account.get("summary", {}).get("metrics", {})
    binding = (model.get("validation_execution") or {}).get(candidate["formula_id"], {})
    if binding.get("run_id") == run_id and binding.get("average_invested") is not None:
        invested = binding["average_invested"]
        summary = [f"本次单因子 Qlib 的平均股票仓位为 {_pct(invested)}"]
    evidence = [*summary, f"单因子 Qlib 实际成交 {len(trades)} 笔"]
    if metrics.get("avg_turnover") is not None and metrics.get("total_cost_amount") is not None:
        evidence.append(f"日均换手 {_pct(metrics['avg_turnover'])}，总费用 {metrics['total_cost_amount']:.2f} 元")
    if not orders or len(trades) > len(orders):
        return _dimension("execution", None, [*evidence, "缺少完整委托记录，无法核算成交比例"]), []
    fill_rate = len(trades) / len(orders)
    evidence.append(f"已记录委托中有成交的比例为 {_pct(fill_rate)}")
    minimum = plan.selection.minimum_invested
    if minimum and (invested is None or not isfinite(invested)):
        return _dimension("execution", None, [*evidence, "缺少实际仓位，无法核验最低仓位约束"]), []
    exposure = min(1.0, max(0.0, invested) / minimum) if minimum else 1.0
    if minimum:
        evidence.append(f"该任务设定的最低验证期平均股票仓位为 {_pct(minimum)}")
    else:
        evidence.append("该任务未设最低平均股票仓位，仓位仅作观察")
    return _dimension("execution", round(WEIGHTS["execution"] * fill_rate * exposure), evidence), []


def candidate_feasibility(data_root, model, candidate, version, read_backtest):
    plan = Plan.model_validate(model["plan"])
    try:
        (data, signal, robust), blockers = _measure_signals(data_root, model, plan, version)
    except (KeyError, OSError, ValueError):
        data = _dimension("data", None, ["冻结行情或财务证据未能通过复核"])
        signal = _dimension("signal", None, ["缺少可复算的验证信号"])
        robust = _dimension("robustness", None, ["缺少可复算的验证信号"])
        blockers = []
    execution, execution_blockers = _measure_execution(model, candidate, plan, read_backtest)
    blockers.extend(execution_blockers)
    dimensions = [data, signal, execution, robust]
    checked = [dimension for dimension in dimensions if dimension["points"] is not None]
    points = sum(dimension["points"] for dimension in checked)
    checked_maximum = sum(dimension["maximum"] for dimension in checked)
    status = "blocked" if blockers else "checked" if checked_maximum == 100 else "pending"
    return {
        "status": status,
        "score": points if status == "checked" else None,
        "validation_run_id": candidate.get(
            "validation_run_id", (model.get("validation_runs") or {}).get(candidate["formula_id"])
        ),
        "checked_points": points,
        "checked_maximum": checked_maximum,
        "dimensions": dimensions,
        "blockers": blockers,
        "effect_evidence": "该候选已存验证期摘要。请结合单因子 Qlib 成交证据判断可行性",
    }
