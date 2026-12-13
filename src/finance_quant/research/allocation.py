"""Apply portfolio allocation to ordinary factor sections before publication."""

from dataclasses import asdict
from datetime import date

import pandas as pd

from finance_quant.research.dynamic_weights import (
    WeightRules,
    fit_weight_schedule,
    market_evidence,
    parse_limits,
    signal_visibility,
    weight_schedule,
)
from finance_quant.research.evaluation import forward_open_labels
from finance_quant.research.execution_policy import validate_frequency


def execution_market(market, manifest):
    """Use the same retrospective close clock for Qlib validation and portfolio signals."""
    if "is_suspended" not in market and "volume" in market:
        # The same conservative rule used by the legacy fixed-pool loader.
        market = market.assign(is_suspended=~market.volume.gt(0))
    if manifest.get("is_synthetic", False):
        return market
    availability = ("open_available_at", "close_available_at", "adjustment_available_at")
    missing = [name for name in availability if name not in market]
    if not missing:
        return market
    times = market.date.dt.strftime("%Y-%m-%dT18:00:00+08:00")
    return market.assign(**dict.fromkeys(missing, times))


def allocation_config(value, static, start, end):
    """Freeze the clock, factor identities, label horizon and optional evidence boundary."""
    if not isinstance(value, dict) or value.keys() - {
        "frequency",
        "limits",
        "rules",
        "holding_sessions",
        "holdout_start",
        "weight_start",
    }:
        raise ValueError("动态权重配置包含未知字段")
    settings = value.get("rules", {})
    if not isinstance(settings, dict):
        raise ValueError("动态权重规则无效")
    rules = WeightRules.parse({"maximum_weight": 1.0, **settings}, static)
    horizon = value.get("holding_sessions", 1)
    if (
        type(horizon) is not int
        or not 1 <= horizon <= 252
        or horizon + rules.minimum_common_days + 1 > rules.window_sessions
    ):
        raise ValueError("训练窗口需容纳最少有效天数、1 至 252 日的持有期和成交间隔")
    warm = value.get("weight_start", start)
    holdout = value.get("holdout_start")
    for day in (warm, holdout if holdout is not None else start):
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("调权日期须为 YYYY-MM-DD")
    if warm > start:
        raise ValueError("调权起点不能晚于回测开始")
    if holdout and holdout > end:
        raise ValueError("留出起点不能晚于回测结束")
    return {
        "frequency": validate_frequency(value.get("frequency", "weekly")),
        "rules": asdict(rules),
        "holding_sessions": horizon,
        "limits": parse_limits(value.get("limits", {}), static, rules.maximum_weight),
        **({"weight_start": warm} if warm < start else {}),
        **({"holdout_start": holdout} if holdout else {}),
    }


def account_allocation(history, start):
    """Clip execution dates for reports while keeping the actual decision timestamps."""
    # Factor history includes warm-up. Account periods begin at the first actual execution.
    periods = history["periods"]
    return {
        **history,
        "periods": [
            {**row, "first_execution": max(start, row["first_execution"])}
            for row in periods
            if row["last_execution"] >= start
        ],
        "warmup_periods": [row for row in periods if row["last_execution"] < start],
    }


class SectionAllocation:
    """Consume past score rows only. Publish the same scores to evaluation and Qlib."""

    def __init__(self, market, sessions, config, binding, manifest, *, on_progress=None):
        sessions = pd.DatetimeIndex(sessions)
        start, end = binding["start"], binding["end"]
        policy = allocation_config(binding["policy"], config.weights, start, end)
        rules = WeightRules(**policy["rules"])
        holdout = policy.get("holdout_start")
        if holdout and pd.Timestamp(holdout) not in sessions:
            raise ValueError("留出起点须为交易日")
        warm = policy.get("weight_start", start)
        if warm not in sessions or start not in sessions or end not in sessions:
            raise ValueError("调权及回测起止须为快照内交易日")
        self.on_progress = on_progress
        self.schedule = weight_schedule(
            sessions,
            int(sessions.get_loc(warm)),
            int(sessions.get_loc(end)),
            rules.window_sessions,
            frequency=policy["frequency"],
            limits=policy["limits"],
            holdout_index=int(sessions.get_loc(holdout)) if holdout else None,
        )
        self.receipts: list[dict] = []
        self.metadata = {**binding, "policy": policy, "initial_weights": config.weights, "periods": self.receipts}
        self.weights = config.weights
        self.history: dict = {}
        self.days: dict[str, list] = {}
        evidence, statuses = market_evidence(execution_market(market, manifest))
        # Keep ordinary fixed-pool ranking unchanged. Signal-day suspensions
        # remain in that cross section but cannot train the allocator.
        self.visible = signal_visibility(
            market.instrument.unique(), sessions, config, evidence, statuses, include_suspended=True
        )
        self.statuses = statuses
        labels = forward_open_labels(market, sessions, policy["holding_sessions"], end)
        self.fitted = fit_weight_schedule(
            self.schedule,
            labels,
            self.history,
            {},
            evidence,
            statuses,
            config,
            rules,
            limits=policy["limits"],
            compact=True,
        )
        self.index = 0

    def advance(self, day):
        while self.index < len(self.schedule) and self.schedule[self.index]["signal_date"] <= day:
            row = next(self.fitted)
            self.weights = row["weights"]
            self.receipts.append(
                {
                    key: row[key]
                    for key in (
                        "month",
                        "cutoff_at",
                        "signal_date",
                        "first_execution",
                        "last_execution",
                        "training_evidence_cutoff_at",
                        "valid_signal_days",
                        "fallback_reason",
                        "due",
                        "weights",
                        "previous_weights",
                        "statistics",
                    )
                }
            )
            self.index += 1
            if self.on_progress:
                self.on_progress("allocation", self.index, len(self.schedule))
            for expired in [d for d in self.days if d < row["window_dates"][0]]:
                for key in self.days.pop(expired):
                    del self.history[key]

    def record(self, day, rows):
        if (
            self.index < len(self.schedule)
            and self.schedule[0]["window_dates"][0] <= day <= self.schedule[-1]["embargo_exit_from"]
        ):
            keys = self.days[day] = []
            for row in rows:
                key = day, row["instrument"]
                if self.statuses.get(key) is not False:
                    continue
                keys.append(key)
                self.history[key] = {"raw": row["raw"], "aligned_scores": row["scores"]}
