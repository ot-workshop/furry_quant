"""Daily account performance, derived from saved after-cost NAV, never signals."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import date

import numpy as np

VERSION = "daily-nav-performance-v3"
TRADING_DAYS = 252
MIN_OUTCOME_DAYS = 5
RISK_FREE_RATE = 0.03  # Explicit annual assumption retained from the old project.
METRIC_KEYS = (
    "total_return",
    "annualized_return",
    "volatility",
    "sharpe_ratio",
    "max_drawdown",
    "calmar_ratio",
    "win_rate",
    "profit_loss_ratio",
    "total_days",
    "years",
)


def _valid(value) -> bool:
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)


def _finite(value):
    return float(value) if _valid(value) else None


@dataclass(frozen=True)
class DailyNav:
    """One after-cost account, independent of the report calendar and trading engine."""

    metrics: dict
    returns: np.ndarray
    log_payoff: float | None
    peak: int | None
    trough: int | None

    def reward(self, turnover: float, invested: float) -> dict | None:
        m = self.metrics
        # Cash-only and degenerate paths remain valid reports, but not training samples.
        if not turnover or m["sharpe_ratio"] is None or m["annualized_return"] is None or m["total_return"] <= -1:
            return None
        return {
            "net": m["total_return"],
            "annual": m["annualized_return"],
            "sharpe": m["sharpe_ratio"],
            "volatility": m["volatility"],
            "drawdown": m["max_drawdown"],
            "log_payoff": self.log_payoff,
            "turnover": float(turnover),
            "invested": float(invested),
        }


def daily_nav(values, risk_free_rate: float = RISK_FREE_RATE) -> DailyNav | None:
    """Value 0 is the account anchor. Later values include all execution costs."""
    nav = np.asarray(values, dtype=float)
    if nav.ndim != 1 or len(nav) < 2 or not np.isfinite(nav).all() or nav[-1] < 0 or (nav[:-1] <= 0).any():
        return None
    with np.errstate(over="ignore", invalid="ignore"):
        returns = nav[1:] / nav[:-1] - 1
        total = _finite(nav[-1] / nav[0] - 1)
    if not np.isfinite(returns).all() or total is None:
        return None
    n = len(returns)
    try:
        annual = math.expm1(math.log(float(nav[-1]) / float(nav[0])) * TRADING_DAYS / n) if nav[-1] else -1.0
    except (OverflowError, ValueError):
        annual = None
    with np.errstate(over="ignore", invalid="ignore"):
        vol = _finite(returns.std(ddof=1) * math.sqrt(TRADING_DAYS)) if n >= 2 else None
    drawdowns = nav / np.maximum.accumulate(nav) - 1
    bottom = int(drawdowns.argmin())
    worst = float(drawdowns[bottom])
    # On a plateau the most recent equal peak starts the drawdown.
    peak = bottom - int(nav[bottom::-1].argmax()) if worst < 0 else None
    positive, negative = returns[returns > 0], returns[returns < 0]
    wins, losses = len(positive), len(negative)
    payoff = _finite(float(positive.mean()) / -float(negative.mean())) if wins and losses else None
    metrics = {
        "total_return": total,
        "annualized_return": _finite(annual),
        "volatility": vol,
        "sharpe_ratio": _finite((float(returns.mean()) * TRADING_DAYS - risk_free_rate) / vol)
        if vol is not None and vol > 1e-12
        else None,
        "max_drawdown": worst,
        "calmar_ratio": _finite(annual / abs(worst)) if annual is not None and worst < -1e-12 else None,
        "win_rate": wins / (wins + losses) if wins or losses else None,
        "profit_loss_ratio": payoff,
        "total_days": n,
        "years": n / TRADING_DAYS,
    }
    log_payoff = math.log(payoff) if payoff and min(wins, losses) >= MIN_OUTCOME_DAYS else None
    return DailyNav(metrics, returns, log_payoff, peak, bottom if worst < 0 else None)


def _stats(values, dates, risk_free_rate):
    stats = daily_nav(values, risk_free_rate) if all(_valid(v) for v in values) else None
    if stats is None:
        return dict.fromkeys(METRIC_KEYS), {"peak_date": None, "trough_date": None}, None
    drawdown = {
        "peak_date": dates[stats.peak] if stats.peak is not None else None,
        "trough_date": dates[stats.trough] if stats.trough is not None else None,
    }
    return stats.metrics, drawdown, stats.returns.tolist()


def calculate_performance(equity: list[dict], *, risk_free_rate: float = RISK_FREE_RATE) -> dict:
    """The first NAV is the opening anchor; each subsequent row is one session.

    Missing/invalid NAV invalidates the series; observations are never dropped
    or forward-filled. A missing benchmark does not invalidate strategy metrics.
    """
    if not isinstance(equity, list) or any(not isinstance(point, dict) for point in equity):
        raise ValueError("Performance requires a saved list of NAV observations")
    dates = [point.get("date", "") for point in equity]
    try:
        parsed = [date.fromisoformat(d) for d in dates]
    except (ValueError, TypeError):
        raise ValueError("Performance dates must be ISO calendar dates") from None
    if len(set(parsed)) != len(parsed) or parsed != sorted(parsed):
        raise ValueError("Performance dates must be unique and ordered")
    metrics, drawdown, returns = _stats([point.get("equity") for point in equity], dates, risk_free_rate)
    benchmark, benchmark_drawdown, benchmark_returns = _stats(
        [point.get("benchmark") for point in equity], dates, risk_free_rate
    )
    annual = []
    if returns is not None:
        grouped: dict[int, list[tuple[int, float]]] = {}
        for index, value in enumerate(returns, 1):
            grouped.setdefault(parsed[index].year, []).append((index, value))
        for year, group in grouped.items():
            indices = [index for index, _ in group]
            annual.append(
                {
                    "year": year,
                    "start_date": dates[indices[0]],
                    "end_date": dates[indices[-1]],
                    "trading_days": len(indices),
                    "strategy_return": _finite(math.prod(1 + value for _, value in group) - 1),
                    "benchmark_return": _finite(math.prod(1 + benchmark_returns[index - 1] for index in indices) - 1)
                    if benchmark_returns is not None
                    else None,
                }
            )
    relative = {
        "relative_return": None,
        "tracking_error": None,
        "information_ratio": None,
        "annualized_active_return": None,
    }
    if returns is not None and benchmark_returns is not None:
        active = [a - b for a, b in zip(returns, benchmark_returns, strict=True)]
        average = statistics.fmean(active) * TRADING_DAYS
        tracking = statistics.stdev(active) * math.sqrt(TRADING_DAYS) if len(active) >= 2 else None
        relative.update(
            annualized_active_return=_finite(average),
            tracking_error=_finite(tracking),
            information_ratio=_finite(average / tracking) if tracking is not None and tracking > 1e-12 else None,
            relative_return=_finite((1 + metrics["total_return"]) / (1 + benchmark["total_return"]) - 1)
            if benchmark["total_return"] > -1
            else None,
        )
    return {
        "version": VERSION,
        "available": returns is not None,
        "methodology": {
            "trading_days_per_year": TRADING_DAYS,
            "annual_risk_free_rate": risk_free_rate,
            "std_ddof": 1,
            "return_source": "saved_after_cost_account_nav",
            "annualized_return": "(last_nav / initial_nav) ** (252 / return_observations) - 1",
            "sharpe_ratio": "(mean(daily_return) * 252 - annual_risk_free_rate) / annualized_volatility",
            "calmar_ratio": "annualized_return / abs(max_drawdown)",
            "win_rate": "positive_return_days / nonzero_return_days",
            "profit_loss_ratio": "mean(positive_daily_returns) / abs(mean(negative_daily_returns))",
            "annual_returns": "compound actual observed daily returns in each calendar year; not annualized",
            "relative_return": "(1 + strategy_total_return) / (1 + benchmark_total_return) - 1",
            "tracking_error": "sample_std(strategy_daily_return - benchmark_daily_return) * sqrt(252)",
            "information_ratio": "mean(strategy_daily_return - benchmark_daily_return) * 252 / tracking_error",
        },
        "metrics": metrics,
        "benchmark_metrics": benchmark,
        "drawdown": drawdown,
        "benchmark_drawdown": benchmark_drawdown,
        "annual_returns": annual,
        "relative_metrics": relative,
    }


def apply_reporting_rate(result: dict, risk_free_rate: float) -> dict:
    """Reprice Sharpe only for a nonstandard assumption. Persist it for benchmark views."""
    if risk_free_rate == RISK_FREE_RATE:
        return result
    if not _valid(risk_free_rate) or not 0 <= risk_free_rate < 1:
        raise ValueError("无风险利率须在 0 至 1 之间")
    report = {**result, "metadata": {**result["metadata"], "annual_risk_free_rate": risk_free_rate}}
    report.pop("performance", None)
    return enrich_backtest(report)


def enrich_backtest(result: dict) -> dict:
    """A derived API view for old artifacts; never mutates the input or disk."""
    if result.get("summary", {}).get("status") != "succeeded":
        return result
    if isinstance(result.get("performance"), dict) and result["performance"].get("version") == VERSION:
        return result
    rate = (result.get("metadata") or {}).get("annual_risk_free_rate", RISK_FREE_RATE)
    try:
        performance = calculate_performance(result.get("equity", []), risk_free_rate=rate)
    except (ValueError, TypeError, OverflowError, ZeroDivisionError):
        performance = calculate_performance([], risk_free_rate=rate)
    original = result.get("summary", {}).get("metrics") or {}
    metrics = {**original, **performance["metrics"], **performance["relative_metrics"]}
    metrics["benchmark_return"] = performance["benchmark_metrics"]["total_return"]
    metrics["excess_return"] = (
        metrics["total_return"] - metrics["benchmark_return"]
        if metrics["total_return"] is not None and metrics["benchmark_return"] is not None
        else None
    )
    metrics["trade_count"] = len(result["trades"]) if isinstance(result.get("trades"), list) else None
    return {**result, "summary": {**result["summary"], "metrics": metrics}, "performance": performance}
