"""Signal ranking and evidence maturity shared by research and candidate validation."""

import pandas as pd

from finance_quant.data.point_in_time import EXCHANGE_TZ, daily_label_maturity

MIN_IC_STD = 1e-12
EVIDENCE_UNAVAILABLE = "evidence_unavailable_at_cutoff"


def clock(day: str, hour: int, minute: int = 0) -> pd.Timestamp:
    return pd.Timestamp(f"{day}T{hour:02d}:{minute:02d}:00", tz=EXCHANGE_TZ)


def label_receipt(row, evidence, statuses, cutoff, *, boundary: str | None, embargo: str | None) -> dict:
    entry, exit_ = row.entry_date, row.exit_date
    available = None
    reason = None
    if exit_ is None:
        reason = "no_exit_session"
    elif boundary is not None and exit_ >= boundary:
        reason = "out_of_training_boundary"
    elif embargo is not None and exit_ >= embargo:
        reason = "embargo_exit"
    else:
        stamps = [
            stamp for day in (entry, exit_) for stamp in evidence.get((day, row.instrument), (None, None, None))[::2]
        ]
        maturity = (
            max(pd.Timestamp(daily_label_maturity(pd.Timestamp(exit_).date())), *stamps) if None not in stamps else None
        )
        unknown_status = any(statuses.get((day, row.instrument)) is None for day in (entry, exit_))
        # A sealed training decision cannot distinguish absent evidence from a later arrival.
        if boundary is not None and (maturity is None or maturity > cutoff or unknown_status):
            reason = EVIDENCE_UNAVAILABLE
        elif row.exclusion:
            reason = row.exclusion
        elif unknown_status:
            reason = "unknown_endpoint_trading_status"
        elif maturity is None:
            reason = "unknown_label_availability"
        elif maturity > cutoff:
            reason = "late_label"
        else:
            available = maturity.isoformat()
    return {
        "date": row.date,
        "instrument": row.instrument,
        "entry_date": entry,
        "exit_date": exit_,
        "label_available_at": available,
        "forward_return": None if reason else float(row.forward_return),
        "label_exclusion": reason,
    }


def weighted_rows(rows, weights, execution):
    ranked = []
    for row in rows:
        contributions = {key: row["scores"][key] * weight for key, weight in weights.items()}
        ranked.append(
            {
                **row,
                "contributions": contributions,
                "composite": sum(contributions.values()),
                "weights": weights,
                "execution_date": execution,
            }
        )
    if ranked:
        ranks = pd.Series([row["composite"] for row in ranked]).rank(method="min", ascending=False)
        for row, rank in zip(ranked, ranks, strict=True):
            row["rank"] = int(rank)
    return ranked
