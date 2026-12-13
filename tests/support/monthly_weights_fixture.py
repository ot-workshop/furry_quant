"""Create the deterministic local monthly factor weights fixture."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from finance_quant.application.monthly_weight_tasks import LABEL
from finance_quant.application.monthly_weights_sample import PLAN_FILE, SCENARIOS, SNAPSHOT_LEAF, registered_sample
from finance_quant.application.monthly_weights_sample import create_fixture as create_fixture
from finance_quant.application.research_requests import lookup_snapshot_meta
from finance_quant.configuration import BacktestConfig
from finance_quant.data.managed import atomic_json, coverage_report
from finance_quant.data.market import write_market_snapshot_files
from finance_quant.data.shared_market import validation_counts
from finance_quant.research.dynamic_weights import WeightRules
from finance_quant.task_contracts import DYNAMIC_WEIGHT_MODE, MONTHLY_WEIGHT_MODE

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


def queue_legacy_monthly(service, document, key):
    """Recreate the old queue payload, including its registered file pins."""
    sample, pins = registered_sample(service.data_root, document["sample_id"])
    backtest = json.loads((sample / PLAN_FILE).read_bytes())["research"]["backtest"]
    return service.store.create(
        {"name": LABEL, **document},
        {"mode": MONTHLY_WEIGHT_MODE, "registration": pins, "backtest": asdict(BacktestConfig(**backtest))},
        key,
    )


def queue_legacy_dynamic(service, document, key):
    data = document["data"]
    relative, manifest, digest = lookup_snapshot_meta(service.data_root, data["snapshot_id"])
    weights = {spec["name"]: spec["weight"] for spec in document["factors"]}
    return service.store.create(
        document,
        {
            "mode": DYNAMIC_WEIGHT_MODE,
            "snapshot_dir": relative.as_posix(),
            "data_version": manifest["id"],
            "files": manifest["files"],
            "manifest_sha256": digest,
            "codes": sorted(data["codes"]),
            "backtest": asdict(BacktestConfig(**document["backtest"])),
            "factors": document["factors"],
            "rules": asdict(WeightRules.parse(document["rules"], weights)),
            "holding_sessions": 1,
            "holdout_start": None,
        },
        key,
    )
