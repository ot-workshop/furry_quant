"""Install the opt-in, frozen synthetic input shared with the offline replay."""

from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from filelock import FileLock

from finance_quant.checksums import file_sha256
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import write_market_snapshot_files
from finance_quant.data.symbols import to_qlib
from finance_quant.paths import data_root
from finance_quant.research.formula_templates import TEMPLATES, WINDOWS

CODES = ("600000.SH", "000001.SZ", "600519.SH", "000002.SZ")
DAYS = pd.bdate_range("2025-07-01", periods=40)
FOLD_STARTS = (8, 25)
SAMPLE_ID = "template-search-sample-v2"
SAMPLE_DIRECTORY = Path("formula-search", SAMPLE_ID)
SAMPLE_SOURCE = "synthetic_template_search_v1"
TRIALS = 12


def snapshot_leaf(version: str = SAMPLE_ID) -> Path:
    return Path("research", "downloads", "template-search", "snapshots", version)


def _row(code, day, opening, close):
    return {
        "instrument": to_qlib(code),
        "name": code,
        "industry": "Synthetic",
        "date": day,
        "open": opening,
        "close": close,
        "high": max(opening, close) * 1.01,
        "low": min(opening, close) * 0.99,
        "volume": 1_000_000.0,
        "adj_factor": 1.0,
        "up_limit": opening * 1.10,
        "down_limit": opening * 0.90,
    }


def write_sample(root: Path, *, future: bool = False) -> Path:
    """Publish generated bars, label availability and a plan request under a fresh root."""
    version = "template-search-future-v2" if future else SAMPLE_ID
    relative_leaf = snapshot_leaf(version)
    leaf = root / relative_leaf
    leaf.mkdir(parents=True)
    rows = []
    for stock, code in enumerate(CODES):
        for step, day in enumerate(DAYS):
            base = 1000 * (stock + 1) + 2 * step
            opening = base + (step * (7 + stock) + 13 * stock) % 31
            close = base + (step * (11 + stock) + 19 * stock) % 43
            if future and step >= FOLD_STARTS[-1] + 7:
                opening += (stock + 1) * (12 if step % 2 else -8)
                close += (stock + 1) * (18 if step % 2 else -12)
            rows.append(_row(code, day, opening / 100, close / 100))
    market = pd.DataFrame(rows)
    benchmark = pd.DataFrame([_row("000300.SH", day, 100 + i / 10, 100 + i / 10) for i, day in enumerate(DAYS)])
    files = write_market_snapshot_files(leaf, market, benchmark, pd.DataFrame({"date": DAYS, "is_open": True}))
    dates = DAYS.strftime("%Y-%m-%d").tolist()
    manifest = {
        "schema_version": "market-v2",
        "id": version,
        "universe_type": "fixed_user_selection",
        "source": SAMPLE_SOURCE,
        "is_synthetic": True,
        "start": DAYS[0].strftime("%Y%m%d"),
        "end": DAYS[-1].strftime("%Y%m%d"),
        "codes": list(CODES),
        "benchmark": "000300.SH",
        "files": files,
    }
    atomic_json(leaf / "manifest.json", manifest)
    atomic_json(
        root / "availability.json",
        {
            "schema_version": 1,
            "data_version": version,
            "market_sha256": files["market.parquet"],
            "certification": "synthetic",
            "rows": [
                {
                    "date": day,
                    "instrument": to_qlib(code),
                    "open_available_at": f"{day}T09:30:00+08:00",
                    "adjustment_available_at": f"{day}T15:00:00+08:00",
                }
                for i, day in enumerate(dates)
                for code in CODES
                if (i, code) != (FOLD_STARTS[0] + 2, CODES[0])
            ],
        },
    )
    plan_path = root / "plan.json"
    atomic_json(plan_path, sample_plan(relative_leaf))
    return plan_path


def sample_plan(relative_leaf: Path) -> dict:
    dates = DAYS.strftime("%Y-%m-%d").tolist()
    return {
        "research": {
            "data": {"root": relative_leaf.as_posix(), "start": dates[0], "end": dates[-1], "codes": list(CODES)},
            "backtest": {"start": dates[16], "end": dates[35], "topk": 1},
        },
        "templates": [
            *({"template": name, "window": window} for name in TEMPLATES for window in WINDOWS),
            {"template": "momentum", "window": 2},
            {"template": "mean_reversion", "window": 5},
        ],
        "trial_budget": TRIALS,
        "folds": [
            {
                # Earlier sessions are lookback history, outside the seven signal days scored per fold.
                "train": [dates[j], dates[j + 6]],
                "validation": [dates[j + 7], dates[j + 9]],
            }
            for j in FOLD_STARTS
        ],
        "report_cutoff": f"{dates[-1]}T18:00:00+08:00",
        "evidence": "availability.json",
    }


def install_sample(root: Path) -> Path:
    target = root.resolve() / SAMPLE_DIRECTORY
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.resolve() != target.parent:
        raise ValueError("The sample directory must be within the configured data root")
    with FileLock(target.parent / ".install.lock", timeout=0):
        if target.exists() or target.is_symlink():
            raise FileExistsError("The frozen sample is already installed")
        with TemporaryDirectory(dir=target.parent, prefix=".sample-") as temporary:
            stage = Path(temporary) / SAMPLE_ID
            plan = write_sample(stage)
            atomic_json(
                stage / "registration.json",
                {
                    "sample_id": SAMPLE_ID,
                    "plan_sha256": file_sha256(plan),
                    "evidence_sha256": file_sha256(stage / "availability.json"),
                    "manifest_sha256": file_sha256(stage / snapshot_leaf() / "manifest.json"),
                },
            )
            stage.rename(target)
    return target


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(install_sample(data_root()))


if __name__ == "__main__":
    main()
