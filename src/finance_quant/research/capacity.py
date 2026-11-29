"""Audit opening fills against frozen, pre-execution market turnover."""

from __future__ import annotations

from collections import Counter, defaultdict
from math import fsum, isclose, isfinite

import pandas as pd

from finance_quant.data.market import CAPACITY_HALT_EVIDENCE
from finance_quant.data.point_in_time import EXCHANGE_TZ

WINDOW = 20
SOURCE = "synthetic"
TURNOVER_POLICY = {
    "window_sessions": WINDOW,
    "minimum_observations": WINDOW,
    "signal_cutoff": "18:00 Asia/Shanghai",
    "currency": "CNY",
    "unit": "yuan",
    "amount_field": "raw_market.amount",
    "source": SOURCE,
}

_STYLE_METHODOLOGY = {
    "industry": "按估值日有效且当时可用的历史行业映射汇总实际持仓权重，未知行业单列。",
    "market_cap": "按估值日可用的市值证据与实际持仓权重统计，缺失部分披露覆盖。",
    "volatility": "按当日及此前可用的复权收益估计历史波动，以实际持仓权重观察暴露并保留覆盖。",
    "status": "methodology_only",
}


def _observation(quote, cutoff) -> dict:
    if quote is None:
        return {"status": "missing_quote"}
    amount, source, known_at, suspended, volume, halt_evidence = quote
    try:
        known_at = pd.Timestamp(known_at)
    except (TypeError, ValueError):
        return {"status": "unknown_availability"}
    if pd.isna(known_at) or known_at.tzinfo is None:
        return {"status": "unknown_availability"}
    if known_at > cutoff:
        return {"status": "not_available_at_signal"}
    if pd.isna(amount):
        return {"status": "missing_amount"}
    if pd.isna(source) or source != SOURCE or not isfinite(amount) or amount < 0:
        return {"status": "invalid_amount_or_source"}
    if suspended is True and amount != 0:
        return {"status": "invalid_amount_or_source"}
    if amount == 0 and (
        suspended is not True
        or pd.isna(volume)
        or volume != 0
        or pd.isna(halt_evidence)
        or halt_evidence != CAPACITY_HALT_EVIDENCE
    ):
        return {"status": "unproven_zero", "source": source, "available_at": known_at.isoformat()}
    return {
        "status": "observed_zero" if amount == 0 else "observed",
        "amount_yuan": float(amount),
        **({"halt_evidence": halt_evidence} if amount == 0 else {}),
        "source": source,
        "available_at": known_at.isoformat(),
    }


def turnover_participation(
    market: pd.DataFrame, sessions: pd.DatetimeIndex, trades: list[dict], signals: list[dict]
) -> dict:
    """Use only reported amounts for the last 20 frozen sessions through the signal day."""

    fills: dict[tuple[str, str], list[float]] = defaultdict(list)
    for trade in trades:
        amount = abs(trade["value"])
        size, price = trade["amount"], trade["price"]
        if not (size > 0 and price > 0 and isfinite(amount) and isclose(size * price, amount, abs_tol=1e-7)):
            raise ValueError("Actual fill value does not reconcile with filled shares and price")
        fills[trade["date"], trade["instrument"]].append(amount)

    dates = sessions.strftime("%Y-%m-%d").tolist()
    locations = {day: index for index, day in enumerate(dates)}
    signal_times: dict[str, set[pd.Timestamp]] = defaultdict(set)
    for row in signals:
        signal_times[row["date"]].add(pd.Timestamp(row["available_at"]))
    columns = [
        "date",
        "instrument",
        "amount",
        "amount_source",
        "amount_available_at",
        "is_suspended",
        "volume",
        "halt_evidence",
    ]
    quotes = {
        (day.strftime("%Y-%m-%d"), instrument): fields
        for day, instrument, *fields in market.reindex(columns=columns).itertuples(index=False, name=None)
    }

    rows = []
    for (day, instrument), values in sorted(fills.items()):
        stop = locations.get(day, 0)
        if stop == 0:
            raise ValueError("Execution has no prior signal session in the frozen calendar")
        window = dates[max(0, stop - WINDOW) : stop]
        signal_day = window[-1]
        cutoff = pd.Timestamp(f"{signal_day}T18:00:00", tz=EXCHANGE_TZ)
        if signal_times.get(signal_day) != {cutoff}:
            raise ValueError("Execution does not match the frozen signal day and cutoff")
        history = [{"date": past, **_observation(quotes.get((past, instrument)), cutoff)} for past in window]
        amounts = [row["amount_yuan"] for row in history if "amount_yuan" in row]
        mean = fsum(amounts) / WINDOW if len(amounts) == WINDOW else None
        reason = "insufficient_history" if mean is None else "zero_history_mean" if mean == 0 else None
        trade_value = fsum(values)
        rows.append(
            {
                "execution_date": day,
                "signal_date": signal_day,
                "signal_cutoff": cutoff.isoformat(),
                "instrument": instrument,
                "fill_count": len(values),
                "trade_value_yuan": trade_value,
                "history": history,
                "coverage": {
                    "required_sessions": WINDOW,
                    "calendar_sessions": len(window),
                    "observed_sessions": len(amounts),
                    "statuses": dict(Counter(row["status"] for row in history)),
                },
                "mean_daily_amount_yuan": mean,
                "participation_rate": trade_value / mean if mean else None,
                "unavailable_reason": reason,
            }
        )

    rates = [row["participation_rate"] for row in rows if row["participation_rate"] is not None]
    return {
        "stock_days": rows,
        "coverage": {
            "filled_stock_days": len(rows),
            "known_participation_stock_days": len(rates),
            "unknown_participation_stock_days": len(rows) - len(rates),
        },
        "max_participation_rate": max(rates, default=None),
    }


def market_audit(market: pd.DataFrame, sessions: pd.DatetimeIndex) -> dict:
    """Record frozen-array gaps and changes to the model's adjustment input."""

    rows = []
    changes = []
    for instrument, observations in market.groupby("instrument", sort=True):
        ordered = observations.sort_values("date")
        gaps = sessions.difference(pd.DatetimeIndex(ordered["date"]))
        rows.append(
            {
                "instrument": instrument,
                "missing_quote_sessions": gaps.strftime("%Y-%m-%d").tolist(),
                "confirmed_halt_sessions": ordered.loc[ordered["is_suspended"], "date"]
                .dt.strftime("%Y-%m-%d")
                .tolist(),
            }
        )
        previous = ordered["adj_factor"].shift()
        events = ordered.loc[previous.notna() & ordered["adj_factor"].ne(previous)]
        for index, event in events.iterrows():
            changes.append(
                {
                    "instrument": instrument,
                    "date": event["date"].strftime("%Y-%m-%d"),
                    "previous_adj_factor": float(previous.at[index]),
                    "adj_factor": float(event["adj_factor"]),
                }
            )
    return {"quotes": rows, "adjustment_factor_changes": changes, "style_exposure": _STYLE_METHODOLOGY}
