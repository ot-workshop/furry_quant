"""Point-in-time rules shared by numeric PE factors and stock screens."""

import numpy as np
import pandas as pd


def timestamp(value):
    """Parse stored evidence without assigning a time zone to untimed records."""
    if value is None or pd.isna(value):
        return None
    try:
        stamp = pd.Timestamp(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return None if pd.isna(stamp) else stamp


def aware_timestamp(value):
    stamp = timestamp(value)
    return stamp if stamp is not None and stamp.tzinfo is not None else None


def pe_date_column(frame):
    return "pe_ttm_asof" if "pe_ttm_asof" in frame else "valuation_asof"


def pe_observation_reason(pe, observed, available, day, cutoff):
    if pe is None or not np.isfinite(pe):
        return "missing_pe"
    if pe <= 0:
        return "nonpositive_pe"
    if observed is None or observed.tzinfo is not None or observed != observed.normalize() or available is None:
        return "unverified_pe_time"
    if observed.date() != day:
        return "pe_not_for_signal_day"
    if available > cutoff:
        return "late_pe"
    return None


_VALUATION_REASONS = {
    "missing_pe": "missing_valuation",
    "nonpositive_pe": "nonpositive_valuation",
    "unverified_pe_time": "unverified_valuation_time",
    "pe_not_for_signal_day": "valuation_not_for_signal_day",
    "late_pe": "late_valuation",
}


def valuation_observations(frame, field):
    missing = pd.Series(None, index=frame.index, dtype=object)
    asof = pe_date_column(frame) if field == "pe_ttm" else f"{field}_asof"
    return frame.get(asof, missing), frame.get(f"{field}_available_at", missing)


def valuation_observation_reasons(frame, field, values):
    dates = frame["date"]
    cutoffs = dates.dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=18)
    observed, available = valuation_observations(frame, field)
    reasons = [
        pe_observation_reason(value, timestamp(asof), aware_timestamp(known), day.date(), cutoff)
        for value, asof, known, day, cutoff in zip(values, observed, available, dates, cutoffs, strict=True)
    ]
    if field != "pe_ttm":
        reasons = [_VALUATION_REASONS[reason] if reason else None for reason in reasons]
    return pd.Series(reasons, index=frame.index, dtype=object)
