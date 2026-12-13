"""Split experiment calendars and causal candidate coverage checks."""

from __future__ import annotations

from collections import defaultdict

import pandas as pd

from finance_quant.application.historical_workflow import load_research_input
from finance_quant.data.symbols import from_qlib, to_qlib
from finance_quant.research.experiments import ExperimentPlan
from finance_quant.research.fundamentals import fundamentals_for
from finance_quant.research.market_factors import market_factors
from finance_quant.research.neutralization import industry_context

_SCORE_REASON_LABELS = {
    "missing_or_stale_ttm_profit": "缺少当时可用的 TTM 净利润（财报）",
    "missing_or_nonpositive_total_mv": "缺少可用的正市值",
}


class FixedPoolMissingScores(ValueError):
    """A valid fixed pool is missing observed scores on required decision dates."""

    def __init__(self, candidate, stocks):
        self.details = {"candidate_id": candidate.id, "candidate_name": candidate.name, "stocks": stocks}
        first = stocks[0]
        reasons = "，".join(f"{item['factor']}：{item['message']}" for item in first["reasons"])
        summary = (
            f"候选方案 {candidate.name}（{candidate.id}）缺少固定股票池评分："
            f"{first['code']} 在 {first['first_date']} 至 {first['last_date']} "
            f"共 {first['missing_days']} 个决策日无评分"
        )
        if reasons:
            summary += f"（{reasons}）"
        if len(stocks) > 1:
            summary += f"；共 {len(stocks)} 只股票缺分"
        super().__init__(summary + "。")


def period_decisions(config, plan, calendar):
    sessions = pd.DatetimeIndex(calendar.loc[calendar["is_open"], "date"])
    decisions = {}
    previous_index = None
    for period in plan.periods:
        if period.start < config.backtest.start or period.end > config.backtest.end:
            raise ValueError("实验区间须位于回测区间之内")
        start, end = pd.Timestamp(period.start), pd.Timestamp(period.end)
        if start not in sessions or end not in sessions:
            raise ValueError("实验区间起止日期须为实际交易日")
        left, right = sessions.get_loc(start), sessions.get_loc(end)
        if left == 0:
            raise ValueError("训练区间开始前至少需要一个交易日用于生成首个信号")
        if previous_index is not None and left <= previous_index:
            raise ValueError("训练和验证区间不得重叠")
        previous_index = right
        days = list(sessions[left - 1 : right].strftime("%Y-%m-%d"))
        if len(days) <= max(config.evaluation.horizons):
            raise ValueError("每个区间的交易日数须超过最长评估持有期")
        decisions[period.name] = days
    # Check both calendars, but defer validation coverage until a winner is frozen.
    return {"train": decisions["train"]} if "train" in decisions else decisions


def _missing_stocks(missing, factors):
    evidence = {}
    for row in factors["diagnostics"]:
        known = {(key, reason) for key, reason in row["reasons"].items() if reason in _SCORE_REASON_LABELS}
        if known:
            evidence[row["instrument"], row["date"]] = known
    descriptions = factors["metadata"]["factor_definitions"]
    stocks = []
    for instrument, days in sorted(missing.items(), key=lambda item: from_qlib(item[0])):
        # Only name causes evidenced on every missing day for this stock.
        reasons = set.intersection(*(evidence.get((instrument, day), set()) for day in days))
        stocks.append(
            {
                "code": from_qlib(instrument),
                "first_date": days[0],
                "last_date": days[-1],
                "missing_days": len(days),
                "reasons": [
                    {"factor": descriptions[key]["label"], "message": _SCORE_REASON_LABELS[reason]}
                    for key, reason in sorted(reasons)
                ],
            }
        )
    return stocks


def _coverage(eligible, declared):
    return {
        "signal_days": len(eligible),
        "scored_days": sum(value >= 2 for value in eligible),
        "min_pool": min(declared),
        "max_pool": max(declared),
        "min_scored": min(eligible),
        "max_scored": max(eligible),
    }


def preflight(config, plan: ExperimentPlan, market, calendar):
    decisions = period_decisions(config, plan, calendar)
    counts = {period: len(days) for period, days in decisions.items()}
    if "train" in decisions:
        market = market.loc[market.date <= pd.Timestamp(plan.periods[0].end)]
    all_decisions = {day for days in decisions.values() for day in days}
    # Use the declared universe even when a symbol has disappeared from the input.
    universe = {to_qlib(code) for code in config.data.codes}
    candidate_coverage = {}
    for candidate in plan.candidates:
        try:
            factors = market_factors(
                market,
                "preflight",
                candidate.factors,
                neutralization=config.neutralization,
                industry_history=industry_context(config.neutralization),
                financials=fundamentals_for(config.financials, candidate.factors, market),
                allow_empty_scores=True,
            )
        except ValueError as exc:
            raise ValueError(f"候选方案 {candidate.id} 无法计算评分：{exc}") from None
        scored: dict[str, set[str]] = defaultdict(set)
        for row in factors["history"]:
            if row["date"] in all_decisions:
                scored[row["date"]].add(row["instrument"])
        missing: dict[str, list[str]] = defaultdict(list)
        for day in sorted(all_decisions):
            for instrument in universe - scored[day]:
                missing[instrument].append(day)
        if missing:
            raise FixedPoolMissingScores(candidate, _missing_stocks(missing, factors))
        if any(scored[day] != universe for day in all_decisions):
            raise ValueError(f"候选方案 {candidate.id} 的评分包含共同股票池以外的股票")
        candidate_coverage[candidate.id] = {
            period: _coverage([len(scored[day]) for day in days], [len(universe)] * len(days))
            for period, days in decisions.items()
        }
    return counts, candidate_coverage


def dynamic_preflight(config, plan, request, *, expected_sha=None, frozen_snapshot=None):
    """Check each candidate against its own history requirement and the same pool rules.

    Inactive/new/suspended members may legitimately be unscorable. Unlike a fixed
    pool, the union of all historical constituents is never required every day.
    """
    industry = industry_context(config.neutralization)
    coverage: dict[str, dict[str, dict[str, int]]] = {}
    metadata = None
    counts = None
    for candidate in plan.candidates:
        market, _, sessions, meta = load_research_input(
            {**request, "allocation": candidate.allocation} if candidate.allocation else request,
            config.data.root,
            candidate.factors,
            config.backtest,
            expected_sha=expected_sha,
            frozen_snapshot=frozen_snapshot,
        )
        calendar = pd.DataFrame({"date": sessions, "is_open": True})
        decisions = period_decisions(config, plan, calendar)
        counts = {period: len(days) for period, days in decisions.items()}
        if "train" in decisions:
            sessions = sessions[sessions <= pd.Timestamp(plan.periods[0].end)]
            market = market.loc[market.date <= sessions[-1]]
        factors = market_factors(
            market,
            meta["id"],
            candidate.factors,
            dynamic_context=meta,
            exchange_calendar=sessions,
            neutralization=config.neutralization,
            industry_history=industry,
            financials=fundamentals_for(config.financials, candidate.factors, market),
        )
        coverage[candidate.id] = {}
        available = factors["metadata"]["coverage_by_date"]
        for period, signals in decisions.items():
            eligible = [available.get(day, {}).get("eligible", 0) for day in signals]
            declared = [meta["declared_universe"].get(day, 0) for day in signals]
            if not any(value >= 2 for value in eligible):
                label = {"train": "训练", "validation": "验证"}[period]
                raise ValueError(f"候选方案 {candidate.id} 在{label}区间没有可用评分，请检查筛选条件与预热")
            coverage[candidate.id][period] = _coverage(eligible, declared)
            if config.evaluation.auto_max_groups is not None and period == "train":
                coverage[candidate.id][period]["first_scored"] = next(
                    (n for n in eligible if n >= config.evaluation.min_cross_section), 0
                )
        metadata = meta
    return metadata, counts, coverage
