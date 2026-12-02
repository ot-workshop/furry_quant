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

from finance_quant.application import real_workflow, rolling_validation
from finance_quant.application.formula_search_sample import CODES as CODES
from finance_quant.application.formula_search_sample import DAYS as DAYS
from finance_quant.application.formula_search_sample import FOLD_STARTS as FOLD_STARTS
from finance_quant.application.formula_search_sample import write_sample
from finance_quant.application.rolling_trials import TrialJournal
from finance_quant.data.managed import atomic_json
from finance_quant.integrations import qlib_runner
from finance_quant.research import market_factors, rolling_maturity
from finance_quant.storage import ResultStore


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
