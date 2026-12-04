"""Versioned Alpha-GPT label horizons on an immutable exchange calendar."""

from __future__ import annotations

import pandas as pd

from finance_quant.research.evaluation import _forward_open_labels, _sessions, forward_open_labels

HORIZON_RULES_VERSION = "alpha-horizons-v1"
_HORIZONS = {
    "d1": ("1 个交易日", "sessions", 1),
    "d3": ("3 个交易日", "sessions", 3),
    "d5": ("5 个交易日", "sessions", 5),
    "w1_calendar": ("自然一周", "calendar_days", 7),
    "m1_calendar": ("自然一月", "calendar_months", 1),
}
HORIZON_IDS = tuple(_HORIZONS)


def horizon_options() -> list[dict]:
    return [
        {"id": identifier, "label": label, "unit": unit, "count": count}
        for identifier, (label, unit, count) in _HORIZONS.items()
    ]


def validate_horizons(value) -> tuple[str, ...]:
    """A single horizon or the complete comparison, preserving requested order."""
    if (
        not isinstance(value, (list, tuple))
        or len(value) not in {1, len(HORIZON_IDS)}
        or any(not isinstance(item, str) or item not in _HORIZONS for item in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError("请选择一个持有周期，或选择全部五个持有周期")
    return tuple(value)


def horizon_exit_dates(sessions, identifier: str) -> pd.DatetimeIndex:
    """Actual scheduled exit for each signal date, with NaT at the sample tail."""
    if not isinstance(identifier, str) or identifier not in _HORIZONS:
        raise ValueError("未知的 Alpha-GPT 持有周期")
    dates = _sessions(sessions)
    _, unit, count = _HORIZONS[identifier]
    if unit == "sessions":
        return pd.DatetimeIndex(pd.Series(dates).shift(-1 - count))
    entries = pd.Series(dates).shift(-1)
    if unit == "calendar_days":
        targets = entries + pd.Timedelta(days=count)
    else:
        targets = entries + pd.DateOffset(months=count)
    positions = dates.searchsorted(targets, side="left")
    # Extending the scheduled target past the snapshot keeps the exit unknown.
    valid = targets.notna() & (positions < len(dates))
    exits = pd.Series(pd.NaT, index=entries.index, dtype="datetime64[ns]")
    exits.loc[valid] = dates[positions[valid]]
    return pd.DatetimeIndex(exits)


def horizon_labels(market, sessions, identifier: str, end: str, *, instruments=None) -> pd.DataFrame:
    """Compute open-to-open returns at scheduled endpoints without replacing absent prices."""
    if not isinstance(identifier, str) or identifier not in _HORIZONS:
        raise ValueError("未知的 Alpha-GPT 持有周期")
    _, unit, count = _HORIZONS[identifier]
    if unit == "sessions":
        return forward_open_labels(market, sessions, count, end, instruments=instruments)
    dates = _sessions(sessions)
    exits = pd.Series(horizon_exit_dates(dates, identifier), index=dates)
    return _forward_open_labels(market, dates, exits, end, instruments=instruments)


def horizon_overlap(rows_by_horizon: dict[str, list[dict]]) -> dict:
    """Count observed stock-days per horizon and on their shared label grid."""
    grids = {
        identifier: {
            (row["date"], row["instrument"]) for row in rows if row.get("exclusion", row["label_exclusion"]) is None
        }
        for identifier, rows in rows_by_horizon.items()
    }
    common = set.intersection(*grids.values()) if grids else set()
    return {
        "by_horizon": {identifier: len(grid) for identifier, grid in grids.items()},
        "common_stock_days": len(common),
        "common_signal_days": len({day for day, _ in common}),
    }
