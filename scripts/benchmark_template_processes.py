"""Compare local serial and process-parallel searches on the same frozen #68 sample."""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import subprocess
import sys
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from contextlib import ExitStack, redirect_stdout
from dataclasses import replace
from pathlib import Path
from statistics import median
from threading import Event, Thread
from time import perf_counter_ns
from unittest.mock import patch

import psutil
from replay_template_search import StageTimings

from finance_quant.application import rolling_validation as rolling
from finance_quant.application.manual_formula import ManualFormulaError
from finance_quant.application.rolling_trials import TrialJournal
from finance_quant.checksums import canonical_json_sha256
from finance_quant.data.managed import atomic_json
from finance_quant.storage import ResultStore

THREAD_LIMITS = dict.fromkeys(
    ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"), "1"
)
RUN_FOLD = rolling._test_fold
SELECT = rolling._select
WORKER_INPUTS = None
INITIALIZE_NS = 0


class UsageSampler:
    """Sample total process-tree RSS and logical sizes of benchmark workspace files."""

    def __init__(self, path):
        self.path = path
        self.process = psutil.Process()
        self.stopped = Event()
        self.thread = Thread(target=self._sample, daemon=True)
        self.peaks = dict(processes=0, rss_bytes=0, temporary_bytes=0, workspace_bytes=0, samples=0)

    def _snapshot(self):
        group = [self.process, *self.process.children(recursive=True)]
        rss = 0
        for process in group:
            try:
                rss += process.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        temporary, workspace = 0, 0
        for directory, _, files in os.walk(self.path):
            for name in files:
                try:
                    file = Path(directory) / name
                    size = file.stat().st_size
                except FileNotFoundError:
                    continue
                workspace += size
                if file.relative_to(self.path).parts[0] in {"parts", "tmp"}:
                    temporary += size
        for key, value in (
            ("processes", len(group)),
            ("rss_bytes", rss),
            ("temporary_bytes", temporary),
            ("workspace_bytes", workspace),
        ):
            self.peaks[key] = max(self.peaks[key], value)
        self.peaks["samples"] += 1

    def _sample(self):
        while not self.stopped.wait(0.05):
            self._snapshot()

    def __enter__(self):
        self._snapshot()
        self.thread.start()
        return self.peaks

    def __exit__(self, *_):
        self.stopped.set()
        self.thread.join()
        self._snapshot()


def _load_worker(identifier, runs, data, barrier):
    global WORKER_INPUTS, INITIALIZE_NS
    start = perf_counter_ns()
    WORKER_INPUTS = rolling._load_plan(identifier, ResultStore(runs), data, runs)
    INITIALIZE_NS = perf_counter_ns() - start
    if barrier is not None:
        barrier.wait(timeout=45)


def _job(kind, fold_no, key, output, fault=None, *, inline_profile=None):
    if fault == "candidate-error":
        raise RuntimeError("Injected candidate failure")
    plan, config, frozen, sessions, folds, versions, evidence = WORKER_INPUTS
    market = frozen.inputs[0]
    instruments = set(market.instrument)
    fold = folds[fold_no - 1]
    stage = inline_profile or StageTimings()
    scope = stage.scope
    stage.scope = "worker_job"
    with ExitStack() as stack:
        if inline_profile is None:
            stage.install(stack)
        stack.callback(setattr, stage, "scope", scope)
        if kind == "candidate":
            pretest = market.loc[market.date.lt(fold["test"]["days"][0])]
            value = rolling._candidate_scores(
                pretest,
                sessions,
                instruments,
                fold["validation"]["days"][-1],
                versions[key],
                set(fold["train"]["days"] + fold["validation"]["days"]),
            )
        else:
            value = RUN_FOLD(
                rolling._identity(plan),
                fold_no,
                plan,
                fold,
                key,
                replace(config, runs_dir=output),
                frozen,
                sessions,
                instruments,
                versions[key],
                evidence,
                ResultStore(output),
            )
    stages = dict(stage.scopes.pop("worker_job", {}))
    return value, {"pid": os.getpid(), "initialization_ns": INITIALIZE_NS, "stages": stages}


class InlineExecutor:
    def __init__(self, profile):
        self.profile = profile

    def submit(self, function, *args):
        result = Future()
        try:
            result.set_result(function(*args, inline_profile=self.profile))
        except Exception as error:
            result.set_exception(error)
        return result


class Benchmark:
    def __init__(self, workspace, data, workers, fault):
        self.workspace = workspace
        self.data = data
        self.workers = workers
        self.fault = fault
        self.jobs = {}
        self.phases = {}
        self.winners = {}

    def executor(self, stack, identifier, store, profile):
        init = (identifier, store.root, self.data)
        if self.workers == 1:
            _load_worker(*init, None)
            return InlineExecutor(profile)
        spawn = multiprocessing.get_context("spawn")
        return stack.enter_context(
            ProcessPoolExecutor(
                self.workers,
                mp_context=spawn,
                initializer=_load_worker,
                initargs=(*init, spawn.Barrier(self.workers)),
            )
        )

    def evaluate_slots(self, journal: TrialJournal):
        remaining = []
        for fold, slots in journal.slots.items():
            for slot, row in enumerate(slots, 1):
                started, outcome = journal.state(fold, slot)
                if outcome is None:
                    if started:
                        journal._finish(fold, slot, "interrupted", "candidate_execution_interrupted")
                    else:
                        remaining.append((fold, slot, row["formula_id"]))
        queue = iter(remaining)
        pending = {}
        error = None
        completed = 0
        while True:
            while error is None and len(pending) < self.workers and (entry := next(queue, None)) is not None:
                fold, slot, key = entry
                name, identity = journal._slot(fold, slot)
                journal.publish(name + "-started", identity)
                fault = self.fault if fold == 1 and slot == 5 else None
                pending[self.pool.submit(_job, "candidate", fold, key, None, fault)] = (fold, slot)
            if not pending:
                break
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in sorted(done, key=pending.__getitem__):
                fold, slot = pending.pop(future)
                if self.fault == "coordinator-stop" and completed == 3:
                    raise KeyboardInterrupt("Injected coordinator stop after three committed checkpoints")
                try:
                    scores, self.jobs[f"candidate-{fold}-{slot}"] = future.result()
                except BrokenProcessPool as failure:
                    # Started slots remain visible as interrupted after a worker exits.
                    error = failure
                except Exception as failure:
                    journal._finish(fold, slot, "failed", "candidate_execution_failed")
                    error = failure
                else:
                    encoded = [[day, stock, score] for (day, stock), score in sorted(scores.items())]
                    journal._finish(fold, slot, "evaluated", None, encoded)
                    completed += 1
        if error is not None:
            raise error

    def select(self, folds, market, sessions, instruments, versions, evidence, journal=None, original=None):
        start = perf_counter_ns()
        self.evaluate_slots(journal)
        self.phases["candidate_batch_ns"] = perf_counter_ns() - start
        start = perf_counter_ns()
        result = SELECT(folds, market, sessions, instruments, versions, evidence, journal, original)
        self.phases["selection_ns"] = perf_counter_ns() - start
        return result

    def holdout(
        self, identifier, index, plan, fold, winner, config, frozen, sessions, instruments, version, evidence, store
    ):
        if not self.winners:
            start = perf_counter_ns()
            selected = store.read_experiment_record(identifier, "selection")
            trials = store.read_experiment_record(identifier, "trials")
            if any(row["checkpoint_sha256"] is None for row in trials["candidates"]):
                raise ValueError("Holdout requires all candidate checkpoints")
            if selected["folds"][index - 1]["choice"]["winner"] != winner:
                raise ValueError("Holdout winner differs from the sealed selection")
            pending = {}
            for number, chosen in enumerate(selected["folds"], 1):
                if key := chosen["choice"]["winner"]:
                    part = self.workspace / "parts" / str(number)
                    pending[number] = (self.pool.submit(_job, "holdout", number, key, part), ResultStore(part))
            for number, (future, result_store) in pending.items():
                result, self.jobs[f"holdout-{number}"] = future.result()
                publish_winner(store, result_store, result)
                self.winners[number] = result
            self.phases["holdout_batch_ns"] = perf_counter_ns() - start
        return self.winners[index]


def publish_winner(destination, worker, result):
    for category, field in (
        ("factors", "factor_run_id"),
        ("backtests", "backtest_id"),
        ("evaluations", "evaluation_id"),
    ):
        key = result[field]
        record = worker.get(category, key, hydrate=False)
        if category == "factors" and destination.exists(category, key):
            # Both folds can reuse one formula. Keep the original creation time.
            record["metadata"]["created_at"] = destination.get(category, key, hydrate=False)["metadata"]["created_at"]
        destination.publish(category, key, record)


def _once(data, workspace, workers, fault=None):
    store = ResultStore(workspace / "runs")
    # The per-trial result directory also confines Qlib and interpreter temporaries.
    tmp = workspace / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = {**THREAD_LIMITS, "TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp)}
    bench = Benchmark(workspace, data, workers, fault)
    stage = StageTimings()
    with patch.dict(os.environ, env), UsageSampler(workspace) as peaks, ExitStack() as stack:
        stage.install(stack)
        start = perf_counter_ns()
        identifier = rolling.plan_rolling(data / "plan.json", store=store, data_root=data, templates=True)["rolling_id"]
        bench.phases["plan_ns"] = perf_counter_ns() - start
        run_start = perf_counter_ns()
        bench.pool = bench.executor(stack, identifier, store, stage)
        stack.enter_context(patch.object(rolling, "_select", bench.select))
        stack.enter_context(patch.object(rolling, "_test_fold", bench.holdout))
        result = rolling.run_rolling(identifier, store=store, data_root=data)
        bench.phases["rolling_run_ns"] = perf_counter_ns() - run_start
    elapsed = perf_counter_ns() - start
    report = {
        "workers": workers,
        "wall_ns": elapsed,
        "phases": bench.phases,
        "resources": peaks,
        "coordinator_stages": stage.scopes,
        "jobs": bench.jobs,
    }
    return result["metadata"]["id"], report


def signatures(store, identifier):
    result = store.get("experiments", identifier)
    receipts = rolling.read_rolling_trials(identifier, store=store)
    folds = []
    for fold in result["folds"]:
        if not fold["winner"]:
            folds.append(fold)
            continue
        scores = store.get("factors", fold["factor_run_id"])["history"]
        backtest = store.get("backtests", fold["backtest_id"])
        evaluation = store.get("evaluations", fold["evaluation_id"])
        folds.append(
            {
                **fold,
                "scores": canonical_json_sha256(scores),
                **{key: canonical_json_sha256(backtest[key]) for key in ("trades", "positions", "equity")},
                "evaluation": canonical_json_sha256({key: evaluation[key] for key in ("rows", "summary", "rank_ic")}),
            }
        )
    return {
        "rolling_id": identifier,
        **{key: result[key] for key in ("selection_sha256", "trials_sha256", "result_sha256")},
        "receipts": receipts,
        "folds": folds,
    }


def _trial(data, workspace, workers):
    workspace.mkdir()
    identifier, report = _once(data, workspace, workers)
    report["signatures"] = signatures(ResultStore(workspace / "runs"), identifier)
    atomic_json(workspace / "measurement.json", report)


def _check_recovery(data, workspace):
    workspace.mkdir()
    report = {}
    for fault, expected_status in (("candidate-error", "failed"), ("coordinator-stop", "interrupted")):
        folder = workspace / fault
        store = ResultStore(folder / "runs")
        try:
            _once(data, folder, 2, fault)
        except ManualFormulaError as error:
            if fault != "candidate-error" or error.code != "selection_failed":
                raise
        except KeyboardInterrupt:
            if fault != "coordinator-stop":
                raise
        else:
            raise AssertionError(f"Did not observe {fault}")
        (plan_file,) = (store.root / "experiments").glob("rolling-*/plan.json")
        identifier = plan_file.parent.name
        before = rolling.read_rolling_trials(identifier, store=store)
        counts = Counter(row["status"] for row in before["candidates"])
        if not counts[expected_status] or not counts["evaluated"] or not counts["not_executed"]:
            raise ValueError(f"Missing expected checkpoints after {fault}: {counts}")
        if any((store.root / "backtests").glob("*/result.json")):
            raise ValueError("Holdout ran before selection was complete")
        resumed, _ = _once(data, folder, 2)
        after = rolling.read_rolling_trials(resumed, store=store)
        if identifier != resumed or before["budget"] != after["budget"]:
            raise ValueError("Resume changed the fixed budget")
        for previous, current in zip(before["candidates"], after["candidates"], strict=True):
            if previous["checkpoint_sha256"] and previous["checkpoint_sha256"] != current["checkpoint_sha256"]:
                raise ValueError("Resume changed a completed candidate checkpoint")
            if previous["status"] in {"failed", "interrupted"} and previous["status"] != current["status"]:
                raise ValueError("Resume changed a stopped candidate status")
            if current["checkpoint_sha256"] is None:
                raise ValueError("Resume left an unfinished slot")
        ends = signatures(store, identifier)
        report[fault] = {"before": before, "after": after, "folds": ends["folds"]}
    atomic_json(workspace / "recovery.json", report)


def _span_totals(report):
    totals = Counter()
    jobs = report["jobs"].values()
    for spans in [*report["coordinator_stages"].values(), *(job["stages"] for job in jobs)]:
        totals.update({stage: row["ns"] for stage, row in spans.items()})
    worker_loads = {job["pid"]: job["initialization_ns"] for job in jobs}
    totals["worker_input_loading"] = sum(worker_loads.values())
    return totals


def _summarize(reports):
    rows = {}
    for tier in sorted({report["workers"] for report in reports}):
        group = [row for row in reports if row["workers"] == tier]
        totals = [_span_totals(row) for row in group]
        rows[tier] = {
            "trials": len(group),
            "median_wall_ms": median(row["wall_ns"] for row in group) / 1e6,
            "median_end_to_end_ms": median(row["end_to_end_ns"] for row in group) / 1e6,
            "median_stage_work_ms": {
                stage: median(row[stage] for row in totals) / 1e6 for stage in sorted(set().union(*totals))
            },
            "median_candidates_per_second": median(
                sum(name.startswith("candidate-") for name in row["jobs"]) * 1e9 / row["phases"]["candidate_batch_ns"]
                for row in group
            ),
            "median_phase_ms": {
                name.removesuffix("_ns"): median(row["phases"][name] for row in group) / 1e6
                for name in group[0]["phases"]
            },
            "peak_rss_bytes": max(row["resources"]["rss_bytes"] for row in group),
            "peak_temporary_bytes": max(row["resources"]["temporary_bytes"] for row in group),
            "peak_workspace_bytes": max(row["resources"]["workspace_bytes"] for row in group),
            "worker_pids_per_trial": [len({value["pid"] for value in row["jobs"].values()}) for row in group],
        }
    if baseline := rows.get(1):
        for row in rows.values():
            row["wall_speedup_vs_serial"] = baseline["median_wall_ms"] / row["median_wall_ms"]
    return rows


def _subprocess(args, log):
    start = perf_counter_ns()
    with log.open("w", encoding="utf-8") as stream:
        subprocess.run(
            [sys.executable, __file__, *map(str, args)],
            env={**os.environ, **THREAD_LIMITS},
            stdout=stream,
            stderr=subprocess.STDOUT,
            check=True,
        )
    return perf_counter_ns() - start


def _matrix(data, reference, workspace, tiers, repeats, recovery):
    workspace.mkdir(parents=True)
    environment = {
        "python": sys.version.split()[0],
        "physical_cores": psutil.cpu_count(logical=False),
        "logical_cpus": psutil.cpu_count(),
        "affinity": getattr(psutil.Process(), "cpu_affinity", lambda: [])(),
        "memory_available_bytes": psutil.virtual_memory().available,
        "disk_free_bytes": psutil.disk_usage(str(workspace)).free,
        "native_threads": THREAD_LIMITS,
    }
    identifiers = sorted((reference / "experiments").glob("rolling-*/result.json"))
    (path,) = identifiers
    expected = signatures(ResultStore(reference), path.parent.name)
    reports = []
    for repetition in range(repeats):
        offset = repetition % len(tiers)
        for tier in tiers[offset:] + tiers[:offset]:
            folder = workspace / f"repeat-{repetition + 1}-workers-{tier}"
            elapsed = _subprocess([data, folder, "--trial", tier], workspace / f"{folder.name}.log")
            evidence = folder / "measurement.json"
            report = json.loads(evidence.read_text(encoding="utf-8"))
            if report["signatures"] != expected:
                raise ValueError(f"Worker tier {tier} differs from the frozen serial reference")
            report["end_to_end_ns"] = elapsed
            atomic_json(evidence, report)
            reports.append(report)
    if recovery:
        folder = workspace / "recovery"
        _subprocess([data, folder, "--probe"], workspace / "recovery.log")
        probes = json.loads((folder / "recovery.json").read_text(encoding="utf-8"))
        for name, result in probes.items():
            if result["folds"][0]["winner"] is not None or result["folds"][1] != expected["folds"][1]:
                raise ValueError(f"Recovery after {name} changed the unaffected fold")
    summary = {
        "environment": environment,
        "recovery_checked": recovery,
        "signatures": expected,
        "tiers": _summarize(reports),
    }
    atomic_json(workspace / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path, help="Frozen data directory with plan.json and availability evidence")
    parser.add_argument("workspace", type=Path, help="Fresh output directory")
    parser.add_argument("--reference", type=Path, help="Serial runs directory from the frozen sample")
    parser.add_argument("--workers", type=int, choices=(1, 2, 4), nargs="+", default=[1, 2, 4])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--check-recovery", action="store_true", help="Also verify failure and interruption recovery")
    parser.add_argument("--trial", type=int, choices=(1, 2, 4), help=argparse.SUPPRESS)
    parser.add_argument("--probe", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    data, workspace = args.data.resolve(strict=True), args.workspace.resolve()
    if args.trial or args.probe:
        with redirect_stdout(sys.stderr):
            if args.probe:
                _check_recovery(data, workspace)
            else:
                _trial(data, workspace, args.trial)
        return
    if args.reference is None or args.repeats < 1 or len(set(args.workers)) != len(args.workers):
        parser.error("Provide a serial reference, at least one repeat and distinct worker tiers.")
    result = _matrix(
        data, args.reference.resolve(strict=True), workspace, args.workers, args.repeats, args.check_recovery
    )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
