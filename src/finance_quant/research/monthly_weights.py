"""Causal training and daily signals for the local monthly weighting experiment."""

from __future__ import annotations

from collections import Counter
from math import fsum
from statistics import stdev

import pandas as pd

from finance_quant.data.point_in_time import EXCHANGE_TZ, daily_label_maturity
from finance_quant.research.evaluation import forward_open_labels
from finance_quant.research.factor_sections import rank_section, section_eligibility
from finance_quant.research.market_factors import calculate_factor_values
from finance_quant.research.registry import FACTOR_DIRECTIONS, FactorConfig, FactorSpec
from finance_quant.research.rolling_maturity import PRICE_ONLY, aware, signal_day

FACTORS = ("momentum", "volatility")
STATIC = dict(zip(FACTORS, (4 / 7, 3 / 7), strict=True))
EQUAL = dict.fromkeys(FACTORS, 0.5)
FIXED_WEIGHTS = {"equal": EQUAL, "static": STATIC}
SPECS = {name: FactorSpec(name, STATIC[name], window) for name, window in zip(FACTORS, (20, 10), strict=True)}
WINDOW = 126
MIN_DAYS = 60
MIN_STOCKS = 8
MIN_IC_STD = 1e-12
EVIDENCE_UNAVAILABLE = "evidence_unavailable_at_cutoff"
SIGNAL_EVIDENCE_EXCLUSIONS = {
    "unknown_signal_input_availability",
    "late_signal_input",
    "unknown_signal_trading_status",
}
RULES = {
    "window_sessions": WINDOW,
    "minimum_common_days": MIN_DAYS,
    "minimum_common_stocks": MIN_STOCKS,
    "ic_std_floor": MIN_IC_STD,
    "weights": {**FIXED_WEIGHTS, "static_share": 0.5, "momentum_bounds": [0.3, 0.7]},
    "signal_clock": "18:00 Asia/Shanghai",
    "training_seal": "first_month_cutoff",
    "exit_maturity": "15:00 Asia/Shanghai or later endpoint evidence",
    "holding_sessions": 1,
    "embargo_sessions": 1,
}


def clock(day: str, hour: int, minute: int = 0) -> pd.Timestamp:
    return pd.Timestamp(f"{day}T{hour:02d}:{minute:02d}:00", tz=EXCHANGE_TZ)


def schedule(sessions: pd.DatetimeIndex, start: str, end: str) -> list[dict]:
    """Each month starts at the first open; reserve the prior open for its signal."""
    days = sessions.strftime("%Y-%m-%d").tolist()
    months = pd.period_range(start, end, freq="M")
    if len(months) != 2:
        raise ValueError("Select two consecutive full test months")
    output: list[dict] = []
    for month in months:
        indexes = [i for i, day in enumerate(days) if day[:7] == str(month)]
        if not indexes or indexes[0] < WINDOW + 1 or indexes[-1] == len(days) - 1:
            raise ValueError("Frozen calendar needs both full months, the lookback and a later open session")
        first, last = indexes[0], indexes[-1]
        previous = first - 2
        output.append(
            {
                "month": str(month),
                "first_execution": days[first],
                "last_execution": days[last],
                "signal_date": days[first - 1],
                "cutoff_day": days[previous],
                "cutoff_at": clock(days[previous], 18).isoformat(),
                "window_dates": days[previous - WINDOW + 1 : previous + 1],
                "executions": {days[i - 1]: days[i] for i in indexes},
            }
        )
    if (start, end) != (output[0]["first_execution"], output[-1]["last_execution"]):
        raise ValueError("Backtest must use the first and last exchange sessions of the two test months")
    return output


def parse_availability(document, *, versions, instruments, days) -> dict:
    fields = ("open_available_at", "close_available_at", "adjustment_available_at")
    if (
        not isinstance(document, dict)
        or set(document) != {"schema_version", "certification", "data_version", "market_sha256", "rows"}
        or type(document["schema_version"]) is not int
        or document["schema_version"] != 1
        or document["certification"] != "synthetic"
        or document["data_version"] != versions["data_version"]
        or document["market_sha256"] != versions["files"]["market.parquet"]
        or not isinstance(document["rows"], list)
    ):
        raise ValueError("Availability evidence must bind the same synthetic market version and file")
    limits_by_day = {day: (clock(day, 9, 30), clock(day, 15), clock(day, 0)) for day in days}
    output: dict = {}
    for row in document["rows"]:
        if not isinstance(row, dict) or set(row) != {"date", "instrument", *fields}:
            raise ValueError("Invalid availability row fields")
        day, instrument = signal_day(row["date"]), row["instrument"]
        if day not in days or instrument not in instruments or (day, instrument) in output:
            raise ValueError("Availability rows must be unique and inside the frozen calendar and pool")
        stamps = tuple(aware(row[field]) if row[field] is not None else None for field in fields)
        limits = limits_by_day[day]
        if any(stamp is not None and stamp < limit for stamp, limit in zip(stamps, limits, strict=True)):
            raise ValueError("Availability evidence predates the corresponding observation")
        output[day, instrument] = stamps
    return output


def score_sections(market, sessions, instruments, evidence) -> tuple[dict, dict, dict]:
    """Compute raw values, then rank the same eligible cross-section for every strategy."""
    keys = pd.MultiIndex.from_product([instruments, sessions], names=["instrument", "date"])
    grid = market.set_index(["instrument", "date"]).reindex(keys).reset_index()
    frame, calendar, _ = calculate_factor_values(grid, FactorConfig(tuple(SPECS.values())), exchange_calendar=sessions)
    days = sessions.strftime("%Y-%m-%d").tolist()
    history: dict = {}
    exclusions: dict = {}
    statuses = {
        (row.date.strftime("%Y-%m-%d"), row.instrument): (None if pd.isna(row.is_suspended) else bool(row.is_suspended))
        for row in market.itertuples(index=False)
    }
    for index, (date, section) in enumerate(frame.groupby("date", sort=True)):
        day = days[index]
        signal_at = clock(day, 18)
        eligible, assigned, *_ = section_eligibility(
            section,
            date,
            SPECS,
            len(instruments),
            dynamic=False,
            industry_history=None,
            actual_calendar=calendar,
            neutralization=PRICE_ONLY,
        )
        ready = []
        for row, valid in zip(section.itertuples(index=False), eligible, strict=True):
            instrument = row.instrument
            status = statuses.get((day, instrument))
            reason: str | None
            if index < 20:
                reason = "missing_factor_value"
            else:
                # Momentum needs T-20 and T. Ten daily returns additionally need T-10 through T.
                input_days = [days[index - 20], *days[index - 10 : index + 1]]
                stamps = [
                    stamp
                    for input_day in input_days
                    for stamp in evidence.get((input_day, instrument), (None, None, None))[1:]
                ]
                # Check the as-of proof before using the final snapshot's value or status.
                if None in stamps:
                    reason = "unknown_signal_input_availability"
                elif max(stamps) > signal_at:
                    reason = "late_signal_input"
                elif status is None:
                    reason = "unknown_signal_trading_status"
                elif status:
                    reason = "suspended_signal"
                else:
                    reason = None if valid else "missing_factor_value"
            ready.append(reason is None)
            if reason:
                exclusions[day, instrument] = reason
        for row in rank_section(section.loc[ready], date, SPECS, assigned=assigned, neutralization=PRICE_ONLY).rows:
            history[day, row["instrument"]] = row
    return history, exclusions, statuses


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


def choose_weights(dates, rows) -> dict:
    daily: list[dict] = []
    by_day: dict[str, list[dict]] = {day: [] for day in dates}
    for row in rows:
        by_day[row["date"]].append(row)
    for day, items in by_day.items():
        common = [row for row in items if row["exclusion"] is None]
        count = len(common)
        values = pd.DataFrame([row["aligned_factors"] | {"label": row["forward_return"]} for row in common])
        reason = None
        daily_ic: dict[str, float | None] = dict.fromkeys(FACTORS)
        if count < MIN_STOCKS:
            reason = "insufficient_common_stocks"
        elif values["label"].nunique() < 2:
            reason = "constant_label"
        elif (values[list(FACTORS)].nunique() < 2).any():
            reason = "constant_factor"
        else:
            ranks = values.rank(method="average")
            daily_ic = {factor: float(ranks[factor].corr(ranks["label"])) for factor in FACTORS}
        daily.append(
            {
                "date": day,
                "common_stocks": count,
                "instruments": [row["instrument"] for row in common],
                "rank_ic": daily_ic,
                "exclusion": reason,
            }
        )
    valid = [row for row in daily if row["exclusion"] is None]
    statistics: dict = {}
    for key in FACTORS:
        coefficients = [row["rank_ic"][key] for row in valid]
        mean = fsum(coefficients) / len(coefficients) if coefficients else None
        std = stdev(coefficients) if len(coefficients) >= 2 else None
        statistics[key] = {
            "mean_rank_ic": mean,
            "sample_std": std,
            "icir": mean / std if mean is not None and std is not None and std > MIN_IC_STD else None,
        }
    positive = {key: max(0.0, statistics[key]["mean_rank_ic"] or 0.0) for key in FACTORS}
    total = fsum(positive.values())
    reason = "insufficient_common_days" if len(valid) < MIN_DAYS else "zero_positive_rank_ic" if total == 0 else None
    weights = STATIC.copy()
    if reason is None:
        blended = (positive["momentum"] / total + STATIC["momentum"]) / 2
        momentum = min(0.7, max(0.3, blended))
        weights = {"momentum": momentum, "volatility": 1.0 - momentum}
    return {
        "weights": weights,
        "fallback_reason": reason,
        "valid_signal_days": len(valid),
        "statistics": statistics,
        "daily": daily,
        "row_exclusions": dict(sorted(Counter(row["exclusion"] for row in rows if row["exclusion"]).items())),
    }


def prepare(market, sessions, instruments, evidence, months):
    history, signal_exclusions, statuses = score_sections(market, sessions, instruments, evidence)
    observed = market.dropna(subset=["open", "adj_factor"]).copy()
    observed["is_suspended"] = observed["is_suspended"].eq(True)
    labels = forward_open_labels(observed, sessions, 1, sessions[-1].strftime("%Y-%m-%d"), instruments=instruments)
    training = []
    holdout = months[0]["signal_date"]
    # Both estimates seal together. Only the session windows and exit embargoes advance.
    cutoff = aware(months[0]["cutoff_at"])
    for month in months:
        embargo = month["cutoff_day"]
        rows = []
        for row in labels.loc[labels["date"].isin(month["window_dates"])].itertuples(index=False):
            label = label_receipt(row, evidence, statuses, cutoff, boundary=holdout, embargo=embargo)
            key = (row.date, row.instrument)
            signal_reason = signal_exclusions.get(key)
            if signal_reason in SIGNAL_EVIDENCE_EXCLUSIONS:
                signal_reason = EVIDENCE_UNAVAILABLE
            reason = label["label_exclusion"] or signal_reason
            raw = history[key]["raw"] if reason is None else None
            rows.append(
                {
                    **label,
                    "signal_exclusion": signal_reason if not label["label_exclusion"] else None,
                    "exclusion": reason,
                    "aligned_factors": {
                        name: raw[name] * (-1 if FACTOR_DIRECTIONS[name] == "lower" else 1) for name in FACTORS
                    }
                    if raw is not None
                    else None,
                }
            )
        training.append(
            {
                **month,
                "training_evidence_cutoff_at": cutoff.isoformat(),
                "holdout_signal_start": holdout,
                "embargo_exit_from": embargo,
                **choose_weights(month["window_dates"], rows),
                "observations": rows,
            }
        )
    return history, signal_exclusions, labels, statuses, training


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


def build_test_signals(history, exclusions, months, instruments, topk, *, fixed=FIXED_WEIGHTS, rebalances=None):
    variants: dict[str, list[dict]] = {"equal": [], "static": [], "dynamic": []}
    changes = []
    coverage = []
    for index, month in enumerate(months):
        for day, execution in month["executions"].items():
            rows = [history[day, code] for code in instruments if (day, code) in history]
            if len(rows) < topk and (rebalances is None or execution in rebalances):
                raise ValueError(f"Signal {day} has fewer than TopK causally eligible stocks")
            coverage.append(
                {
                    "date": day,
                    "execution_date": execution,
                    "eligible": len(rows),
                    "exclusions": {code: exclusions[day, code] for code in instruments if (day, code) in exclusions},
                }
            )
            for variant, weights in {**fixed, "dynamic": month["weights"]}.items():
                variants[variant].extend(weighted_rows(rows, weights, execution))
            if day == month["signal_date"]:
                previous = months[index - 1]["weights"] if index else fixed["static"]
                # The signal is sorted by instrument before the engine's score selection.
                before = top_codes(weighted_rows(rows, previous, execution), topk)
                after = top_codes(weighted_rows(rows, month["weights"], execution), topk)
                changes.append(
                    {
                        "month": month["month"],
                        "signal_date": day,
                        "execution_date": execution,
                        "prior_weights": previous,
                        "effective_weights": month["weights"],
                        "prior_topk": before,
                        "effective_topk": after,
                        "added": [code for code in after if code not in before],
                        "removed": [code for code in before if code not in after],
                    }
                )
    return variants, changes, coverage


def top_codes(rows, k):
    return [row["instrument"] for row in sorted(rows, key=lambda row: (-row["composite"], row["instrument"]))[:k]]
