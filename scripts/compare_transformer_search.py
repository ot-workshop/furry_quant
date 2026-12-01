"""Run the frozen offline CPU comparison against the archived template fixture."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from contextlib import ExitStack, redirect_stdout
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import perf_counter_ns

import pandas as pd
from benchmark_template_processes import UsageSampler
from replay_template_search import StageTimings
from threadpoolctl import threadpool_limits
from transformer_cpu.protocol import (
    ARCHITECTURE,
    DIRECTIONS,
    FAMILIES,
    FIXED_ORDER,
    FROZEN_PLAN,
    LEGAL,
    PENALTY,
    SEARCH_SECONDS,
    SEEDS,
    SLOTS,
    THREAD_ENV,
    TOKEN_GROUPS,
    TORCH_VERSION,
    WINDOWS,
)

from finance_quant.application import rolling_validation as rolling
from finance_quant.checksums import canonical_json_sha256, file_sha256
from finance_quant.data.managed import atomic_json
from finance_quant.research.formula_templates import TEMPLATES
from finance_quant.research.manual_formula import ExpressionVersion
from finance_quant.research.rolling_maturity import (
    aware,
    causal_scores,
    gated_labels,
    labels_for_pool,
    row_summary,
    with_scores,
)
from finance_quant.storage import ResultStore

ARMS = ("fixed", "transformer")
WORKER = Path(__file__).resolve().parent / "transformer_cpu" / "model_worker.py"
RUN_FOLD = rolling._test_fold


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def publish(path, value):
    if path.exists():
        raise FileExistsError(path)
    atomic_json(path, value)


def seconds_left(deadline):
    remaining = (deadline - perf_counter_ns()) / 1e9
    if remaining <= 0:
        raise TimeoutError("Search deadline reached")
    return remaining


class Worker:
    """Send only actions and scalar training rewards to the separate model process."""

    def __init__(self, stack, python, seed, log):
        self.responses = Queue()
        self.in_flight = True
        self.process = subprocess.Popen(
            [str(python), "-u", str(WORKER), str(seed)],
            stderr=stack.enter_context(log.open("w", encoding="utf-8")),
            stdout=subprocess.PIPE,
            stdin=subprocess.PIPE,
            encoding="utf-8",
            env={**os.environ, **THREAD_ENV},
        )
        stack.callback(self.close)
        self.reader = Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        for line in self.process.stdout:
            self.responses.put(line)
        self.responses.put(None)

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self.reader.join()
        self.process.stdin.close()
        self.process.stdout.close()

    def receive(self, deadline):
        try:
            line = self.responses.get(timeout=seconds_left(deadline))
        except Empty as error:
            raise TimeoutError("Model response exceeded the search deadline") from error
        if line is None:
            raise RuntimeError("Model process exited before a response")
        response = json.loads(line)
        self.in_flight = False
        return response

    def call(self, action, deadline, **details):
        seconds_left(deadline)
        if self.in_flight:
            raise RuntimeError("Previous model response is outstanding")
        self.in_flight = True
        self.process.stdin.write(json.dumps({"action": action, **details}, allow_nan=False) + "\n")
        self.process.stdin.flush()
        return self.receive(deadline)


def describe(tokens):
    if (
        not isinstance(tokens, (tuple, list))
        or len(tokens) != 3
        or any(type(value) is not int for value in tokens)
        or tuple(tokens) not in LEGAL
    ):
        raise ValueError("Proposal does not follow the frozen token grammar")
    family, window, direction = (
        options[allowed.index(token)]
        for options, allowed, token in zip((FAMILIES, WINDOWS, DIRECTIONS), TOKEN_GROUPS, tokens, strict=True)
    )
    expression = TEMPLATES[family].format(window=window)
    if direction == "reverse":
        expression = f"-({expression})"
    version = ExpressionVersion.from_input({"operator": "expression", "expression": expression})
    return {"family": family, "window": window, "direction": direction, "formula_id": version.id}, version


@dataclass(frozen=True)
class Segment:
    market: pd.DataFrame
    through: str
    days: tuple[str, ...]
    labels: list


def _segments(fold, market, sessions, instruments, evidence):
    limits = rolling._decision_limits(fold, sessions.strftime("%Y-%m-%d").tolist())
    phases = {}
    for name, limit in limits.items():
        days = tuple(fold[name]["days"])
        eligible = market.loc[market.date.lt(pd.Timestamp(limit["next_start"]))]
        labels = gated_labels(
            labels_for_pool(eligible, sessions, instruments),
            days,
            evidence,
            aware(limit["cutoff"]),
            next_start=limit["next_start"],
            previous_day=limit["previous_day"],
        )
        phases[name] = Segment(eligible, days[-1], days, labels)
    return phases


def _scores(segment, sessions, instruments, version):
    scores = causal_scores(segment.market, sessions, instruments, segment.through, version)
    return {key: value for key, value in scores.items() if key[0] in segment.days}


def _training(segment, sessions, instruments, version):
    predictions = _scores(segment, sessions, instruments, version)
    scored = with_scores(segment.labels, {version.id: predictions})
    rank = rolling.choose(scored, (version.id,))
    reward = rank["mean_rank_ic"][version.id] if rank["winner"] else PENALTY
    return max(-1.0, min(1.0, reward)), {
        "mature_rows": row_summary(scored),
        "valid_dates": rank["valid_dates"],
        "mean_rank_ic": rank["mean_rank_ic"][version.id],
        "scored_rows_sha256": canonical_json_sha256(scored),
    }


def _search(arm, fold, phases, sessions, instruments, model_python, output):
    output.mkdir(parents=True)
    start = perf_counter_ns()
    deadline = start + SEARCH_SECONDS * 1_000_000_000
    slots = []
    scores = {}
    seen = set()
    times = Counter()
    model = None
    worker = None
    stopped = None
    with ExitStack() as stack:
        if arm == "transformer":
            try:
                started = perf_counter_ns()
                worker = Worker(stack, model_python, SEEDS[fold - 1], output / "model.stderr")
                hello = worker.receive(deadline)
                times["startup_ns"] = perf_counter_ns() - started
                times["initialization_ns"] = hello.pop("elapsed_ns")
                if hello["torch"] != TORCH_VERSION or hello["seed"] != SEEDS[fold - 1]:
                    raise RuntimeError("Model startup did not match frozen configuration")
                model = hello
            except TimeoutError:
                stopped = "budget_exhausted"
            except (OSError, RuntimeError, ValueError, KeyError):
                stopped = "model_startup_failed"
        for slot in range(1, SLOTS + 1):
            if stopped is None and perf_counter_ns() >= deadline:
                stopped = "budget_exhausted"
            if stopped is not None:
                record = {"slot": slot, "status": "not_started", "reason": stopped}
            else:
                record, version_scores, failure = _attempt(
                    slot, phases, sessions, instruments, deadline, worker, seen, times, output
                )
                if version_scores is not None:
                    key, predictions = version_scores
                    scores[key] = predictions
                if failure:
                    stopped = failure
            publish(output / f"slot-{slot}.json", record)
            slots.append(record)
        times["search_wall_ns"] = perf_counter_ns() - start
        if worker is not None and model is not None:
            started = perf_counter_ns()
            try:
                seal = worker.call("seal", started + 5_000_000_000)
                times["model_seal_ns"] = seal.pop("elapsed_ns")
                if set(seal) != {"weights", "weights_sha256", "updates"}:
                    raise ValueError("Invalid model seal response")
                model.update(seal)
            except (OSError, RuntimeError, TimeoutError, ValueError, KeyError):
                model["seal_status"] = "failed"
                stopped = stopped or "model_seal_failed"
                scores.clear()

    started = perf_counter_ns()
    validation = with_scores(phases["validation"].labels, scores)
    choice = (
        rolling.choose(validation, tuple(scores))
        if scores
        else {
            "winner": None,
            "reason": "no_completed_candidates",
            "valid_dates": [],
            "mean_rank_ic": {},
            "daily": {},
        }
    )
    if model is not None and "weights" in model:
        weights = model.pop("weights")
        if canonical_json_sha256(weights) != model["weights_sha256"]:
            raise ValueError("Sealed model weights do not match their digest")
        publish(output / "weights.json", weights)
    validation_record = {"rows": validation, "summary": row_summary(validation), "choice": choice}
    publish(output / "validation.json", validation_record)
    times["selection_ns"] = perf_counter_ns() - started
    summary = {
        "fold": fold,
        "arm": arm,
        "attempted": sum(row["status"] != "not_started" for row in slots),
        "status_counts": dict(Counter(row["status"] for row in slots)),
        "stop_reason": stopped,
        "ledger_sha256": canonical_json_sha256(slots),
        "validation_sha256": canonical_json_sha256(validation_record),
        "choice": choice,
        "model": model,
    }
    publish(output / "seal.json", summary)
    return summary, dict(times)


def _attempt(slot, phases, sessions, instruments, deadline, worker, seen, times, output):
    record = {"slot": slot, "tokens": None, "formula": None, "training": None, "feedback": None}
    predictions = None
    key = None
    stopped = None
    status, reason, reward = "evaluated", None, PENALTY
    try:
        publish(output / f"slot-{slot}-started.json", {"slot": slot})
        if worker is None:
            tokens = list(FIXED_ORDER[slot - 1])
        else:
            proposal = worker.call("propose", deadline)
            times["proposal_ns"] += proposal["elapsed_ns"]
            tokens = proposal["tokens"]
        record["tokens"] = tokens
        try:
            record["formula"], version = describe(tokens)
        except ValueError:
            status, reason = "rejected", "illegal_formula"
        else:
            key = version.id
            if key in seen:
                status, reason = "duplicate", "already_attempted_formula"
            else:
                seen.add(key)
                started = perf_counter_ns()
                try:
                    reward, record["training"] = _training(phases["train"], sessions, instruments, version)
                except Exception as error:
                    status, reason = "failed", f"training_{type(error).__name__}"
                finally:
                    times["training_evaluation_ns"] += perf_counter_ns() - started
        if worker is not None:
            feedback = worker.call("feedback", deadline, reward=reward)
            times["training_update_ns"] += feedback["elapsed_ns"]
            record["feedback"] = {"reward": reward, "loss": feedback["loss"]}
        if status == "evaluated":
            seconds_left(deadline)
            started = perf_counter_ns()
            try:
                predictions = _scores(phases["validation"], sessions, instruments, version)
            except Exception as error:
                status, reason = "failed", f"validation_{type(error).__name__}"
            finally:
                times["validation_evaluation_ns"] += perf_counter_ns() - started
        seconds_left(deadline)
    except TimeoutError:
        status, reason, stopped = "failed", "budget_exhausted", "budget_exhausted"
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        status, reason, stopped = "failed", f"model_{type(error).__name__}", "model_protocol_failed"
    record.update(status=status, reason=reason)
    result = None
    if status == "evaluated":
        record["validation_scores"] = sorted([day, stock, score] for (day, stock), score in predictions.items())
        result = key, predictions
    return record, result, stopped


def _recipe(plan):
    scripts = [Path(__file__), WORKER, WORKER.with_name("protocol.py")]
    return {
        "schema_version": 1,
        "frozen_plan": FROZEN_PLAN,
        "snapshot": plan["snapshot"],
        "evidence": plan["evidence"],
        "runtime": plan["runtime"],
        "rules": plan["rules"],
        "folds": plan["folds"],
        "decision_limits": plan["template_search"]["decision_limits"],
        "report_cutoff": plan["report_cutoff"],
        "backtest": plan["research"]["backtest"],
        "candidate_catalog": [{**describe(tokens)[0], "tokens": list(tokens)} for tokens in LEGAL],
        "fixed_order": [list(tokens) for tokens in FIXED_ORDER],
        "model": {
            **ARCHITECTURE,
            "device": "cpu",
            "torch": TORCH_VERSION,
            "optimizer": "AdamW",
            "seeds": list(SEEDS),
            "penalty": PENALTY,
            "reward": "training_only_mature_rank_ic",
            "worker_lock_sha256": file_sha256(WORKER.with_name("uv.lock")),
        },
        "budget": {"attempts_per_fold": SLOTS, "seconds_per_fold": SEARCH_SECONDS, "threads": 1},
        "script_sha256": {path.name: file_sha256(path) for path in scripts},
    }


def _test(workspace, sealed, plan, config, frozen, sessions, folds, instruments, evidence, timings, stage):
    versions = (describe(tokens)[1] for tokens in LEGAL)
    keys = {version.id: version for version in versions}
    results = {}
    # The global seal contains every arm and fold before any held-out matching.
    if read_json(workspace / "sealed.json") != sealed:
        raise ValueError("Holdout selection seal changed")
    for arm in ARMS:
        # Independently match both arms even when they select the same formula.
        store = ResultStore(workspace / "holdout" / arm)
        execution = replace(config, runs_dir=store.root)
        identifier = "rolling-" + canonical_json_sha256({"seal": sealed, "arm": arm})
        results[arm] = []
        for index, fold in enumerate(folds, 1):
            chosen = sealed["search"][arm][index - 1]["choice"]
            winner = chosen["winner"]
            stage.scope = key = f"{arm}/fold-{index}/holdout"
            started = perf_counter_ns()
            result = (
                RUN_FOLD(
                    identifier,
                    index,
                    plan,
                    fold,
                    winner,
                    execution,
                    frozen,
                    sessions,
                    instruments,
                    keys[winner],
                    evidence,
                    store,
                )
                if winner
                else {"winner": None, "reason": chosen["reason"]}
            )
            timings[key] = {"wall_ns": perf_counter_ns() - started}
            results[arm].append(result)
    return results


def run(args):
    workspace = args.output.resolve()
    workspace.mkdir(parents=True)
    timings = {}
    full_start = perf_counter_ns()
    stage = StageTimings()
    with threadpool_limits(limits=1), ExitStack() as stack:
        stage.install(stack)
        stage.scope = "shared_data"
        started = perf_counter_ns()
        source = ResultStore(args.reference)
        plan, config, frozen, sessions, folds, _, evidence = rolling._load_plan(
            FROZEN_PLAN, source, args.data, workspace
        )
        recipe = _recipe(plan)
        publish(workspace / "recipe.json", recipe)
        market = frozen.inputs[0]
        instruments = set(market.instrument)
        phases = [_segments(fold, market, sessions, instruments, evidence) for fold in folds]
        timings["shared_data"] = {"wall_ns": perf_counter_ns() - started}
        sealed = {"recipe_sha256": canonical_json_sha256(recipe), "search": {arm: [] for arm in ARMS}}
        for arm in ARMS:
            for index, phase in enumerate(phases, 1):
                stage.scope = key = f"{arm}/fold-{index}/search"
                with UsageSampler(workspace) as peaks:
                    summary, timing = _search(
                        arm, index, phase, sessions, instruments, args.model_python, workspace / key
                    )
                timings[key] = {**timing, "peaks": peaks}
                sealed["search"][arm].append(summary)
        publish(workspace / "sealed.json", sealed)
        with UsageSampler(workspace) as holdout_peaks:
            result = _test(
                workspace, sealed, plan, config, frozen, sessions, folds, instruments, evidence, timings, stage
            )
    report = {
        "sealed_sha256": canonical_json_sha256(sealed),
        "search": sealed["search"],
        "holdout": result,
        "holdout_sha256": canonical_json_sha256(result),
    }
    publish(workspace / "report.json", report)
    publish(
        workspace / "timings.json",
        {
            "wall_ns": perf_counter_ns() - full_start,
            "stages": stage.scopes,
            "phases": timings,
            "holdout_peaks": holdout_peaks,
        },
    )
    if args.replay_reference and canonical_json_sha256(report) != canonical_json_sha256(
        read_json(args.replay_reference)
    ):
        raise ValueError("Replay report differs from the reference")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path, help="Exact extracted frozen data folder")
    parser.add_argument("reference", type=Path, help="Archived serial result folder with the frozen plan")
    parser.add_argument("output", type=Path, help="Fresh output directory")
    parser.add_argument("--model-python", type=Path, required=True, help="Locked CPU PyTorch interpreter")
    parser.add_argument("--replay-reference", type=Path, help="Optional report.json from an earlier same-runtime run")
    args = parser.parse_args()
    args.model_python = args.model_python.resolve(strict=True)
    with redirect_stdout(sys.stderr):
        report = run(args)
    print(json.dumps(report, allow_nan=False))


if __name__ == "__main__":
    main()
