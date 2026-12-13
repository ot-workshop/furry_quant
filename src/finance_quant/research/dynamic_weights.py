"""Causal Rank ICIR allocation shared by research and formula portfolios."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, fields
from numbers import Real

import numpy as np
import pandas as pd

from finance_quant.research.evaluation import forward_open_labels
from finance_quant.research.execution_policy import rebalance_dates, validate_frequency
from finance_quant.research.factor_sections import rank_section, section_eligibility
from finance_quant.research.market_factors import calculate_factor_values
from finance_quant.research.registry import FACTOR_DIRECTIONS
from finance_quant.research.rolling_maturity import PRICE_ONLY, aware
from finance_quant.research.weight_evidence import MIN_IC_STD, clock, label_receipt

MIN_DYNAMIC_FACTORS = 2
RULE_VERSION = "monthly-weights-v2"
AVAILABILITY_POLICY = "synthetic-session-clock-v1"


@dataclass(frozen=True)
class WeightRules:
    window_sessions: int = 126
    minimum_common_days: int = 60
    minimum_common_stocks: int = 8
    half_life: float = 42
    static_share: float = 0.5
    smoothing: float = 0.5
    maximum_weight: float | None = None
    maximum_change: float = 0.1

    def __post_init__(self):
        if type(self.minimum_common_stocks) is not int or self.minimum_common_stocks < 2:
            raise ValueError("每日至少共同股票数须为不小于 2 的整数")
        for name, minimum, maximum in (
            ("window_sessions", 2, 504),
            ("minimum_common_days", 2, 504),
        ):
            value = getattr(self, name)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{RULE_LABELS[name]}须为 {minimum} 至 {maximum} 的整数")
        for name, minimum, maximum in (
            ("half_life", 1, 504),
            ("static_share", 0, 1),
            ("smoothing", 0, 1),
            ("maximum_change", 0, 1),
            ("maximum_weight", 0, 1),
        ):
            value = getattr(self, name)
            if name == "maximum_weight" and value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, Real) or not minimum <= float(value) <= maximum:
                raise ValueError(f"{RULE_LABELS[name]}须在 {minimum} 至 {maximum} 之间")
        if self.minimum_common_days > self.window_sessions:
            raise ValueError("最少共同有效训练日不能超过训练窗口")

    @classmethod
    def parse(cls, value, static):
        if not isinstance(value, dict) or value.keys() - {field.name for field in fields(cls)}:
            raise ValueError("动态权重规则包含未知参数")
        count = len(static)
        if count < MIN_DYNAMIC_FACTORS:
            raise ValueError("动态权重至少选择两个因子")
        supplied = value.get("maximum_weight")
        maximum = (0.7 if count == 2 else 0.35) if supplied is None else supplied
        rules = cls(**{**value, "maximum_weight": maximum})
        if maximum * count < 1 - 1e-12 or any(weight > maximum + 1e-12 for weight in static.values()):
            raise ValueError("单项上限与因子数量或静态权重不相容，请调整上限或分配静态权重")
        return rules


RULE_LABELS = {
    "window_sessions": "训练窗口",
    "minimum_common_days": "最少共同有效训练日",
    "minimum_common_stocks": "每日至少共同股票数",
    "half_life": "衰减半衰期",
    "static_share": "静态先验占比",
    "smoothing": "沿用上期权重的比例",
    "maximum_weight": "单项上限",
    "maximum_change": "单期最大变动",
}


def parse_limits(limits, static, maximum):
    """Normalize per-instance limits. Omitted frequency inherits the portfolio clock."""
    if not isinstance(limits, dict) or (limits and limits.keys() != static.keys()):
        raise ValueError("因子权重限制必须与已选因子逐一对应")
    result = {}
    for key, weight in static.items():
        item = limits.get(key, {})
        if not isinstance(item, dict) or item.keys() - {"minimum", "maximum", "frequency"}:
            raise ValueError(f"{key} 的调权限制含未知字段")
        low, high = item.get("minimum", 0), item.get("maximum", maximum)
        if any(isinstance(x, bool) or not isinstance(x, Real) or not 0 <= float(x) <= maximum for x in (low, high)):
            raise ValueError(f"{key} 上下限必须在 0 与全局上限之间")
        if not low <= weight <= high:
            raise ValueError(f"{key} 初始权重必须位于上下限内")
        result[key] = {"minimum": low, "maximum": high}
        if "frequency" in item:
            result[key]["frequency"] = validate_frequency(item["frequency"])
    return result


def project_weights(target, previous, maximum, movement, *, limits=None, due=None):
    """Euclidean projection onto the sum-one box around the previous allocation."""
    keys = list(previous)
    array = np.array([target[key] for key in keys])
    anchor = np.array(list(previous.values()))
    lower = np.maximum(0.0, anchor - movement)
    upper = np.minimum(maximum, anchor + movement)
    if limits:
        for i, key in enumerate(keys):
            lower[i] = max(lower[i], limits[key]["minimum"])
            upper[i] = min(upper[i], limits[key]["maximum"])
    if due is not None:
        for i, key in enumerate(keys):
            if key not in due:
                lower[i] = upper[i] = anchor[i]
    if np.any(lower > upper) or lower.sum() > 1 + 1e-12 or upper.sum() < 1 - 1e-12:
        raise ValueError("无法同时满足权重和、单项上限与单期变动限制")
    if np.count_nonzero(upper > lower) < 2 and np.all((lower <= anchor) & (anchor <= upper)):
        return previous.copy()
    lo, hi = float(np.min(array - upper)), float(np.max(array - lower))
    for _ in range(64):
        middle = (lo + hi) / 2
        if np.clip(array - middle, lower, upper).sum() > 1.0:
            lo = middle
        else:
            hi = middle
    projected = np.clip(array - (lo + hi) / 2, lower, upper)
    return {key: float(value) for key, value in zip(keys, projected, strict=True)}


def month_schedule(sessions, start, end, holdout_start, window):
    dates = sessions.strftime("%Y-%m-%d").tolist()
    if start not in dates or end not in dates or holdout_start not in dates:
        raise ValueError("回测起止和留出起点必须为快照内交易日")
    left, right, holdout = (dates.index(day) for day in (start, end, holdout_start))
    if left < 2 or not left < holdout <= right:
        raise ValueError("回测前须有两个交易日，留出起点须晚于回测开始且位于回测区间")
    return weight_schedule(sessions, left, right, window, holdout_index=holdout)


def weight_schedule(sessions, left, right, window, *, frequency="monthly", holdout_index=None, limits=None):
    """Inclusive execution indices. Evidence ends before the signal and optional holdout."""
    if not 2 <= left <= right < len(sessions) or (holdout_index is not None and not 0 < holdout_index < len(sessions)):
        raise ValueError("调权区间必须有前置交易日并位于交易日历内")
    dates = sessions.strftime("%Y-%m-%d").tolist()
    frequency = validate_frequency(frequency)
    clocks = {key: item.get("frequency", frequency) for key, item in (limits or {}).items()}
    due_dates = {
        freq: set(rebalance_dates(sessions, dates[left], dates[right], freq))
        for freq in set(clocks.values()) or {frequency}
    }
    output: list[dict] = []
    for day in range(left, right + 1):
        if any(dates[day] in days for days in due_dates.values()):
            month = dates[day]
            if len(due_dates) == 1:
                freq = next(iter(due_dates))
                if freq == "weekly":
                    month = str(pd.Period(dates[day], freq="W-FRI"))
                elif freq == "monthly":
                    month = dates[day][:7]
            cutoff_index = min(day - 2, holdout_index - 1) if holdout_index is not None else day - 2
            first = max(0, cutoff_index - window + 1)
            output.append(
                {
                    "month": month,
                    **(
                        {"due": [key for key, freq in clocks.items() if dates[day] in due_dates[freq]]}
                        if clocks
                        else {}
                    ),
                    "first_execution": dates[day],
                    "signal_date": dates[day - 1],
                    "cutoff_at": clock(dates[day - 2], 18).isoformat(),
                    "training_evidence_cutoff_at": clock(dates[cutoff_index], 18).isoformat(),
                    "embargo_exit_from": dates[cutoff_index],
                    "window_dates": dates[first : cutoff_index + 1],
                    "executions": {},
                }
            )
        output[-1]["executions"][dates[day - 1]] = dates[day]
        output[-1]["last_execution"] = dates[day]
    return output


def market_evidence(market):
    """Availability is declared by the synthetic fixture or its explicit timestamps."""
    fields = ("open_available_at", "close_available_at", "adjustment_available_at")
    days = market.date.dt.strftime("%Y-%m-%d")
    schedules = {day: (clock(day, 9, 30), clock(day, 15), clock(day, 15)) for day in days.unique()}
    observed = market.reindex(columns=["instrument", "is_suspended", *fields]).assign(day=days)
    declared = tuple(field in market for field in fields)
    evidence = {}
    statuses = {}
    for instrument, halted, opening, closing, adjustment, day in observed.itertuples(index=False, name=None):
        values = tuple(
            (None if pd.isna(value) else aware(value)) if explicit else default
            for value, default, explicit in zip((opening, closing, adjustment), schedules[day], declared, strict=True)
        )
        if any(
            stamp is not None and stamp < lower
            for stamp, lower in zip(values, (*schedules[day][:2], clock(day, 0)), strict=True)
        ):
            raise ValueError("行情可用时间早于对应的观察时刻")
        evidence[day, instrument] = values
        statuses[day, instrument] = None if pd.isna(halted) else bool(halted)
    return evidence, statuses


def signal_visibility(instruments, sessions, factors, evidence, statuses, *, include_suspended=False):
    """Check the whole lookback against each signal close, independently of future quotes."""
    days = sessions.strftime("%Y-%m-%d").tolist()
    cutoffs = np.array([clock(day, 18).value for day in days], dtype="int64")
    lookback = max(spec.lookback for spec in factors.specs)
    known = set()
    unknown = np.iinfo(np.int64).max
    for instrument in instruments:
        close_adjustment = [evidence.get((day, instrument), (None, None, None))[1:] for day in days]
        visibility = np.array(
            [max(stamp.value for stamp in stamps) if None not in stamps else unknown for stamps in close_adjustment],
            dtype="int64",
        )
        if len(visibility) < lookback + 1:
            continue
        latest = np.lib.stride_tricks.sliding_window_view(visibility, lookback + 1).max(axis=1)
        for day, ok in zip(days[lookback:], latest <= cutoffs[lookback:], strict=True):
            suspended = statuses.get((day, instrument))
            if ok and suspended is not None and (include_suspended or not suspended):
                known.add((day, instrument))
    return known


def score_history(market, sessions, factors, financials, evidence, statuses, *, on_factor=None, on_session=None):
    """Apply execution missing policies only after the causal market eligibility checks."""
    frame, _, _ = calculate_factor_values(
        market, factors, exchange_calendar=sessions, financials=financials, on_factor=on_factor
    )
    specs = {spec.key: spec for spec in factors.specs}
    columns = [f"factor_{key}" for key in specs]
    frame[columns] = frame[columns].where(np.isfinite(frame[columns]))
    known = signal_visibility(frame.instrument.unique(), sessions, factors, evidence, statuses)
    history, exclusions = {}, {}
    sections = frame.groupby("date", sort=True)
    for index, (date, section) in enumerate(sections, 1):
        day = date.strftime("%Y-%m-%d")
        causal = []
        for instrument in section.instrument:
            key = day, instrument
            status = statuses.get(key)
            reason = (
                "unknown_signal_trading_status"
                if status is None
                else "suspended_signal"
                if status
                else "unknown_or_late_signal_input"
                if key not in known
                else None
            )
            causal.append(reason is None)
            if reason:
                exclusions[key] = reason
        visible = section.loc[causal]
        eligible, assigned, _, _ = section_eligibility(
            visible,
            date,
            specs,
            len(visible),
            dynamic=False,
            industry_history=None,
            actual_calendar=sessions,
            neutralization=PRICE_ONLY,
        )
        exclusions.update(
            {(day, instrument): "missing_factor_value" for instrument in visible.loc[~eligible, "instrument"]}
        )
        for row in rank_section(visible.loc[eligible], date, specs, assigned=assigned, neutralization=PRICE_ONLY).rows:
            history[day, row["instrument"]] = row
        if on_session is not None:
            on_session(index, sections.ngroups)
    return history, exclusions


def rank_ics(common, keys, minimum):
    if len(common) < minimum:
        return None, "insufficient_common_stocks"
    values = pd.DataFrame(common)
    distinct = values.nunique()
    if distinct["label"] < 2:
        return None, "constant_label"
    if distinct[list(keys)].lt(2).any():
        return None, "constant_factor"
    ranks = values.rank(method="average")
    return {key: float(ranks[key].corr(ranks["label"])) for key in keys}, None


def weighted_statistics(daily, keys, half_life):
    valid = [(i, day["rank_ic"]) for i, day in enumerate(daily) if day["rank_ic"] is not None]
    kernels = np.array([2 ** (-(len(daily) - 1 - i) / half_life) for i, _ in valid])
    statistics = {}
    if not len(kernels):
        return {key: dict.fromkeys(("mean_rank_ic", "sample_std", "icir")) for key in keys}, 0.0
    probability = kernels / kernels.sum()
    squared = float(np.dot(probability, probability))
    for key in keys:
        coefficients = np.array([row[key] for _, row in valid])
        mean = float(np.dot(probability, coefficients))
        std = (
            math.sqrt(float(np.dot(probability, (coefficients - mean) ** 2)) / (1 - squared))
            if len(valid) > 1
            else None
        )
        statistics[key] = {
            "mean_rank_ic": mean,
            "sample_std": std,
            "icir": mean / std if std is not None and std > MIN_IC_STD else None,
        }
    return statistics, 1 / squared


def estimate_month(
    month,
    labels,
    history,
    signal_exclusions,
    evidence,
    statuses,
    specs,
    rules,
    static,
    previous,
    *,
    limits=None,
    daily_cache=None,
):
    dates = month["window_dates"]
    cutoff = aware(month["training_evidence_cutoff_at"])
    daily = []
    reasons: Counter[str] = Counter()
    observations = []
    if isinstance(labels, pd.DataFrame):
        labels = {day: list(group.itertuples(index=False)) for day, group in labels.groupby("date", sort=False)}
    for day in dates:
        if day not in labels:
            continue
        if daily_cache is not None and day in daily_cache:
            daily.append(daily_cache[day])
            continue
        part = labels[day]
        cacheable = True
        common, members = [], []
        for row in part:
            receipt = label_receipt(row, evidence, statuses, cutoff, boundary=None, embargo=month["embargo_exit_from"])
            if receipt["label_exclusion"] in ("late_label", "embargo_exit"):
                cacheable = False
            key = day, row.instrument
            reason = receipt["label_exclusion"] or signal_exclusions.get(
                key, None if key in history else "missing_factor_value"
            )
            if reason is not None:
                reasons[reason] += 1
                continue
            raw = history[key]["raw"]
            if any(value is None for value in raw.values()):
                reasons["missing_factor_value"] += 1
                continue
            aligned = history[key].get("aligned_scores") or {
                key: raw[key] * (-1 if FACTOR_DIRECTIONS[spec.name] == "lower" else 1) for key, spec in specs.items()
            }
            common.append({**aligned, "label": receipt["forward_return"]})
            members.append(row.instrument)
            if daily_cache is None:
                observations.append({**receipt, "aligned_factors": aligned})
        rank_ic, reason = rank_ics(common, static, rules.minimum_common_stocks)
        daily.append(
            {
                "date": day,
                "common_stocks": len(members),
                "instruments": members,
                "rank_ic": rank_ic,
                "exclusion": reason,
            }
        )
        if daily_cache is not None and cacheable:
            daily_cache[day] = daily[-1]
    valid = sum(item["rank_ic"] is not None for item in daily)
    stats, effective = weighted_statistics(daily, static, rules.half_life)
    positive = {key: max(0.0, stats[key]["icir"] or 0.0) for key in static}
    total = math.fsum(positive.values())
    fallback = (
        "insufficient_common_days" if valid < rules.minimum_common_days else "no_positive_icir" if total == 0 else None
    )
    target = (
        static.copy()
        if fallback
        else {
            key: rules.static_share * weight + (1 - rules.static_share) * positive[key] / total
            for key, weight in static.items()
        }
    )
    smoothed = {key: rules.smoothing * previous[key] + (1 - rules.smoothing) * target[key] for key in static}
    if target == static and previous == static:
        final = static.copy()
    else:
        final = project_weights(
            smoothed, previous, rules.maximum_weight, rules.maximum_change, limits=limits, due=month.get("due")
        )
    return {
        **month,
        "static_weights": static,
        "positive_icir": positive,
        "target_weights": target,
        "previous_weights": previous,
        "smoothed_weights": smoothed,
        "weights": final,
        "fallback_reason": fallback,
        "valid_signal_days": valid,
        "effective_sample_size": effective,
        "statistics": stats,
        "daily": daily,
        "row_exclusions": dict(reasons),
        "observations": observations,
    }


def train_schedule(market, sessions, factors, financials, months, horizon, rules):
    evidence, statuses = market_evidence(market)
    history, exclusions = score_history(market, sessions, factors, financials, evidence, statuses)
    labels = forward_open_labels(market, sessions, horizon, sessions[-1].strftime("%Y-%m-%d"))
    trained = fit_weight_schedule(months, labels, history, exclusions, evidence, statuses, factors, rules)
    return history, exclusions, list(trained)


def fit_weight_schedule(
    months, labels, history, exclusions, evidence, statuses, factors, rules, *, limits=None, compact=False
):
    """Share the previous-weight chain without retaining daily observations in every consumer."""
    static = factors.weights
    specs = {spec.key: spec for spec in factors.specs}
    previous = static
    daily_cache: dict | None = {} if compact else None
    by_date = {day: list(group.itertuples(index=False)) for day, group in labels.groupby("date", sort=False)}
    for month in months:
        result = estimate_month(
            month,
            by_date,
            history,
            exclusions,
            evidence,
            statuses,
            specs,
            rules,
            static,
            previous,
            limits=limits,
            daily_cache=daily_cache,
        )
        previous = result["weights"]
        yield result
