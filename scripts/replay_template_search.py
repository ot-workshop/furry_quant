"""Build the frozen synthetic example, run the search and verify a clean replay."""

from __future__ import annotations

import argparse
import json
import platform
import sys
from collections import defaultdict
from contextlib import ExitStack, redirect_stdout
from functools import wraps
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch

import pandas as pd

from finance_quant.application import real_workflow, rolling_validation
from finance_quant.application.rolling_trials import TrialJournal
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import write_market_snapshot_files
from finance_quant.data.symbols import to_qlib
from finance_quant.integrations import qlib_runner
from finance_quant.research import market_factors, rolling_maturity
from finance_quant.research.formula_templates import TEMPLATES, WINDOWS
from finance_quant.storage import ResultStore

CODES = ("600000.SH", "000001.SZ", "600519.SH", "000002.SZ")
DAYS = pd.bdate_range("2025-07-01", periods=40)
FOLD_STARTS = (8, 25)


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
    version = "template-search-future-v1" if future else "template-search-sample-v1"
    relative_leaf = Path("research", "downloads", "template-search", "snapshots", version)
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
        "source": "synthetic_template_search_v1",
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
    atomic_json(
        plan_path,
        {
            "research": {
                "data": {"root": relative_leaf.as_posix(), "start": dates[0], "end": dates[-1], "codes": list(CODES)},
                "backtest": {"start": dates[16], "end": dates[35], "topk": 1},
            },
            "templates": [
                *({"template": name, "window": window} for name in TEMPLATES for window in WINDOWS),
                {"template": "momentum", "window": 2},
                {"template": "mean_reversion", "window": 5},
            ],
            "trial_budget": 12,
            "folds": [
                {
                    "train": [dates[j - 5], dates[j - 1]],
                    "validation": [dates[j], dates[j + 6]],
                    "test": [dates[j + 7], dates[j + 9]],
                }
                for j in FOLD_STARTS
            ],
            "report_cutoff": f"{dates[-1]}T18:00:00+08:00",
            "evidence": "availability.json",
        },
    )
    return plan_path


class StageTimings:
    """Measure exclusive wall time in named spans, with per-slot and winner attribution."""

    def __init__(self):
        self.scopes = defaultdict(lambda: defaultdict(lambda: {"calls": 0, "ns": 0}))
        self.stack: list[int] = []
        self.scope = "shared"

    def measure(self, fn, stage):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            row = self.scopes[self.scope][stage]
            start = perf_counter_ns()
            self.stack.append(0)
            try:
                return fn(*args, **kwargs)
            finally:
                total = perf_counter_ns() - start
                row["ns"] += total - self.stack.pop()
                row["calls"] += 1
                if self.stack:
                    self.stack[-1] += total

        return wrapper

    def within(self, fn, label):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            previous, self.scope = self.scope, label(*args)
            try:
                return fn(*args, **kwargs)
            finally:
                self.scope = previous

        return wrapper

    def install(self, stack):
        hooks = (
            (rolling_validation, "freeze_market_snapshot", "data_preparation"),
            (rolling_validation, "load_frozen_snapshot", "data_preparation"),
            (rolling_validation, "_evidence", "data_preparation"),
            (rolling_validation, "labels_for_pool", "data_preparation"),
            (rolling_maturity, "_causal_quotes", "data_preparation"),
            (market_factors, "_prepare_frame", "data_preparation"),
            (real_workflow, "adjusted_quotes", "data_preparation"),
            (rolling_maturity, "calculate_factor_values", "factor_calculation"),
            (market_factors, "calculate_factor_values", "factor_calculation"),
            (rolling_maturity, "_score_sections", "cross_sectional_scoring"),
            (market_factors, "rank_section", "cross_sectional_scoring"),
            (market_factors, "section_eligibility", "cross_sectional_scoring"),
            (rolling_validation, "choose", "validation_selection"),
            (qlib_runner, "backtest", "matching"),
            (qlib_runner, "write_features", "disk_writes"),
            (ResultStore, "publish", "disk_writes"),
            (ResultStore, "publish_experiment_record", "disk_writes"),
        )
        for module, name, stage in hooks:
            stack.enter_context(patch.object(module, name, self.measure(getattr(module, name), stage)))
        stack.enter_context(
            patch.object(TrialJournal, "evaluate", self.within(TrialJournal.evaluate, _candidate_scope))
        )
        stack.enter_context(
            patch.object(rolling_validation, "_test_fold", self.within(rolling_validation._test_fold, _test_scope))
        )


def _candidate_scope(journal, fold, slot, *_):
    formula = journal.slots[fold][slot - 1]["formula_id"]
    return f"fold-{fold}/candidate-{slot}/{formula}"


def _test_scope(_, fold, _plan, _window, winner, *_args):
    return f"fold-{fold}/sealed-winner/{winner}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path, help="New directory for fixture, evidence and replay")
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    workspace.mkdir(parents=True)
    data = workspace / "data"
    source = ResultStore(workspace / "runs")
    start = perf_counter_ns()
    request = write_sample(data)
    fixture_ns = perf_counter_ns() - start
    with redirect_stdout(sys.stderr), ExitStack() as stack:
        timings = StageTimings()
        timings.install(stack)
        start = perf_counter_ns()
        experiment = rolling_validation.plan_rolling(request, store=source, data_root=data, templates=True)
        identifier = experiment["rolling_id"]
        plan_ns = perf_counter_ns() - start
        start = perf_counter_ns()
        result = rolling_validation.run_rolling(identifier, store=source, data_root=data)
        run_ns = perf_counter_ns() - start
    replay = workspace / "replay"
    with redirect_stdout(sys.stderr):
        restored = rolling_validation.run_rolling(identifier, store=source, data_root=data, output=replay)
    if result != restored or not all(fold["winner"] for fold in restored["folds"]):
        raise RuntimeError("Expected two sealed winners and identical replay")
    atomic_json(
        workspace / "timings.json",
        {
            "rolling_id": identifier,
            "environment": {"python": platform.python_version(), "platform": platform.platform()},
            "fixture_ns": fixture_ns,
            "plan_ns": plan_ns,
            "run_ns": run_ns,
            "exclusive_wall_time_by_scope": timings.scopes,
        },
    )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
