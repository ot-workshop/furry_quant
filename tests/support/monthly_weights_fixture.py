"""Deterministic synthetic market for isolated research and training tests."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import pandas as pd

from finance_quant.data.managed import atomic_json, coverage_report
from finance_quant.data.market import write_market_snapshot_files
from finance_quant.data.shared_market import validation_counts
from finance_quant.data.symbols import to_qlib
from finance_quant.research.market_factors import calculate_factor_values
from finance_quant.research.registry import FactorConfig, FactorSpec

SPECS = {"momentum": FactorSpec("momentum", 4 / 7, 20), "volatility": FactorSpec("volatility", 3 / 7, 10)}
CODES = [f"{600000 + index:06d}.SH" for index in range(12)]
SCENARIOS = ("baseline", "holdout-perturbation", "mature-perturbation", "fallback")
SAMPLE_ID = "monthly-weights-sample-v1"
SAMPLE_DIRECTORY = Path("monthly-weights", SAMPLE_ID)
SNAPSHOT_LEAF = Path("research", "subsets", "synthetic-monthly-weights")
PLAN_FILE = "monthly-weights-plan.json"
EVIDENCE_FILE = "availability.json"
SAMPLE_START, SAMPLE_END = "2025-02-05", "2025-03-31"
HISTORY_START, HISTORY_END = "2024-06-03", "2025-04-04"
RULE_VERSION = "monthly-weights-v1"
SAMPLE_BACKTEST = {"topk": 4, "n_drop": 1, "cost_mode": "itemized", "initial_cash": 100_000}
CLOSED = [
    "2024-06-10",
    "2024-09-16",
    "2024-09-17",
    "2024-10-01",
    "2024-10-02",
    "2024-10-03",
    "2024-10-04",
    "2024-10-07",
    "2025-01-01",
    "2025-01-28",
    "2025-01-29",
    "2025-01-30",
    "2025-01-31",
    "2025-02-03",
    "2025-02-04",
]


def create_fixture(root: Path, scenario: str = "baseline") -> tuple[Path, Path]:
    if scenario not in SCENARIOS:
        raise ValueError("Unknown monthly weights fixture scenario")
    data = root / "data"
    leaf = data / SNAPSHOT_LEAF
    root.mkdir(parents=True, exist_ok=False)
    leaf.mkdir(parents=True)
    sessions = pd.bdate_range(HISTORY_START, HISTORY_END).difference(pd.DatetimeIndex(CLOSED))
    instruments = [to_qlib(code) for code in CODES]
    test_start = pd.Timestamp("2025-02-05")
    quotes = []
    for index, instrument in enumerate(instruments):
        for step, day in enumerate(sessions):
            baseline = (20 + index) * (
                1
                + 0.0003 * (index + 2) * step
                + (0.012 + 0.004 * index) * math.sin(step * (0.18 + 0.01 * index) + 2 * index)
            )
            close = (
                baseline * (1 + 0.008 * math.sin(step * 0.8 + index))
                if (scenario == "holdout-perturbation" and day >= test_start)
                else baseline
            )
            quotes.append(
                {
                    "date": day,
                    "instrument": instrument,
                    "name": f"Synthetic {index + 1}",
                    "industry": "Synthetic",
                    "close": close,
                    "adj_factor": 1.0,
                    "volume": 1_000_000.0,
                    "is_suspended": False,
                }
            )
    market = pd.DataFrame(quotes).astype({"is_suspended": "boolean"})
    market.loc[
        market["date"].eq(pd.Timestamp("2025-02-14")) & market["instrument"].eq(instruments[0]),
        "is_suspended",
    ] = pd.NA
    factors, _, _ = calculate_factor_values(market, FactorConfig(tuple(SPECS.values())), exchange_calendar=sessions)
    by_day = {day: group.set_index("instrument") for day, group in factors.groupby("date")}
    opens: dict = {}
    last = {instrument: 20.0 + i for i, instrument in enumerate(instruments)}
    for index, day in enumerate(sessions):
        if index >= 22:
            signal = by_day[sessions[index - 2]]
            momentum = signal["factor_momentum"].rank(pct=True) - 13 / 24
            low_vol = signal["factor_volatility"].rank(pct=True, ascending=False) - 13 / 24
            # Deliberately encode different IC regimes in synthetic adjusted opens.
            early = sessions[index - 2] < pd.Timestamp("2024-10-07")
            tilt = 0.15 if early else 0.85
            if scenario == "mature-perturbation" and day < pd.Timestamp("2025-01-24"):
                tilt = 1 - tilt
            for i, instrument in enumerate(instruments):
                shock = 0.002 * (tilt * momentum[instrument] + (1 - tilt) * low_vol[instrument]) + 0.00035 * math.sin(
                    index + i * 1.2
                )
                if scenario == "holdout-perturbation" and day >= test_start:
                    shock += 0.003 * math.sin(index * 0.7 + i)
                last[instrument] *= 1 + shock
        opens.update({(day, instrument): value for instrument, value in last.items()})
    market["open"] = [opens[row.date, row.instrument] for row in market.itertuples(index=False)]
    market["high"] = market[["open", "close"]].max(axis=1) * 1.01
    market["low"] = market[["open", "close"]].min(axis=1) * 0.99
    market["up_limit"] = market["open"] * 1.10
    market["down_limit"] = market["open"] * 0.90
    prices = [100.0 + index * 0.025 for index in range(len(sessions))]
    benchmark = pd.DataFrame(
        {
            "date": sessions,
            "instrument": "SH000300",
            "open": prices,
            "close": prices,
            "high": prices,
            "low": prices,
            "volume": 10_000_000.0,
        }
    )
    files = write_market_snapshot_files(leaf, market, benchmark, pd.DataFrame({"date": sessions, "is_open": True}))
    version = f"monthly-weights-fixture-{scenario}"
    first_day, last_day = (sessions[index].strftime("%Y%m%d") for index in (0, -1))
    atomic_json(
        leaf / "manifest.json",
        {
            "id": version,
            "schema_version": "market-v2",
            "source": "synthetic_monthly_weights",
            "is_synthetic": True,
            "universe_type": "fixed_user_selection",
            "codes": CODES,
            "benchmark": "000300.SH",
            "start": first_day,
            "end": last_day,
            "files": files,
        },
    )
    availability = [
        {
            "date": f"{row.date:%Y-%m-%d}",
            "instrument": row.instrument,
            "open_available_at": None if scenario == "fallback" else f"{row.date:%Y-%m-%d}T09:31:00+08:00",
            "close_available_at": f"{row.date:%Y-%m-%d}T15:30:00+08:00",
            "adjustment_available_at": f"{row.date:%Y-%m-%d}T15:45:00+08:00",
        }
        for row in market.itertuples(index=False)
    ]
    atomic_json(
        data / EVIDENCE_FILE,
        {
            "schema_version": 1,
            "certification": "synthetic",
            "data_version": version,
            "market_sha256": files["market.parquet"],
            "rows": availability,
        },
    )
    request = root / PLAN_FILE
    atomic_json(
        request,
        {
            "research": {
                "data": {
                    "root": leaf.relative_to(data).as_posix(),
                    "start": first_day,
                    "end": last_day,
                    "codes": CODES,
                },
                "backtest": {
                    "start": SAMPLE_START,
                    "end": SAMPLE_END,
                    **SAMPLE_BACKTEST,
                },
            },
            "evidence": EVIDENCE_FILE,
        },
    )
    return data, request


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--scenario", choices=SCENARIOS, default="baseline")
    args = parser.parse_args()
    data, request = create_fixture(args.directory, args.scenario)
    print(f"data root: {data}\nplan request: {request}")


def published_fixed_pool(tmp_path, data):
    fixture_root, _ = create_fixture(tmp_path / "fixed-pool-fixture")
    # The prices are deterministic test inputs. Use the published historical
    # snapshot contract to exercise the real-data branch without a vendor call.
    destination = data / "research" / "downloads" / "archive" / "snapshots" / "a-share-history"
    destination.parent.mkdir(parents=True)
    (fixture_root / SNAPSHOT_LEAF).rename(destination)
    manifest_path = destination / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    market = pd.read_parquet(destination / "market.parquet")
    benchmark = pd.read_parquet(destination / "benchmark.parquet")
    calendar = pd.read_parquet(destination / "calendar.parquet")
    # The monthly-weight fixture has one intentionally unknown suspension status.
    market["is_suspended"] = False
    market["pre_close"] = market.groupby("instrument").close.shift().fillna(market.close)
    market["change"] = market.close / market.pre_close - 1
    market["pe_ttm"] = float("nan")
    for field in ("price", "adjustment", "valuation", "limit"):
        market[f"{field}_source"] = "tushare"
    market["validation_level"] = "single_source_passed"
    market["reviewed_unbounded_session"] = False
    coverage = coverage_report(
        market,
        benchmark,
        pd.DatetimeIndex(calendar.date),
        manifest["codes"],
        manifest["benchmark"],
        validated_shared=True,
    )
    assert coverage["status"] == "complete"
    manifest.update(
        id="a-share-history",
        schema_version="market-v4-shared",
        source="official_tushare_shared",
        is_synthetic=False,
        trading_days=len(calendar),
        coverage=coverage,
        validation_counts=validation_counts(market),
        files=write_market_snapshot_files(destination, market, benchmark, calendar),
    )
    atomic_json(manifest_path, manifest)

    return manifest_path, manifest
