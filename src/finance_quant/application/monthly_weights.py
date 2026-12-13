"""Freeze and replay a local experiment with a monthly factor-weight schedule."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, replace
from math import fsum, isclose
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory
from uuid import uuid4

import pandas as pd
from filelock import FileLock

from finance_quant.application.factor_workflow import load_configured_snapshot
from finance_quant.application.real_workflow import adjusted_quotes
from finance_quant.checksums import canonical_json_sha256, sha256_bytes
from finance_quant.configuration import parse_config, unique_json_fields
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import freeze_market_snapshot, load_frozen_snapshot
from finance_quant.data.symbols import to_qlib
from finance_quant.integrations.qlib_runner import run_qlib
from finance_quant.provenance import source_provenance
from finance_quant.research.monthly_weights import (
    FIXED_WEIGHTS,
    RULES,
    SPECS,
    build_test_signals,
    clock,
    label_receipt,
    parse_availability,
    prepare,
    schedule,
)
from finance_quant.storage import ResultStore

DIRECTORY = ".monthly-weights"
ID = re.compile(r"monthly-weights-[0-9a-f]{64}")


def _json(payload):
    return json.loads(payload, object_pairs_hook=unique_json_fields)


def _path(root: Path, name: str) -> Path:
    path = root / name
    if not path.is_relative_to(root) or path.resolve() != path:
        raise ValueError("Experiment path must stay in its declared local directory")
    return path


def _read(path: Path) -> bytes:
    if not S_ISREG(path.lstat().st_mode) or path.resolve(strict=True) != path:
        raise ValueError("Expected a regular experiment evidence file")
    return path.read_bytes()


def _directory(store: ResultStore, identifier: str) -> Path:
    if not ID.fullmatch(identifier):
        raise ValueError("Invalid monthly weights plan identifier")
    return _path(store.root, f"{DIRECTORY}/{identifier}")


def _runtime() -> dict:
    current = source_provenance()
    if current["dependency_lock_sha256"] is None:
        raise ValueError("A dependency lock is required for the local experiment")
    return current


def _config(document, root, store):
    if not isinstance(document, dict) or set(document) != {"data", "backtest"}:
        raise ValueError("The experiment accepts only shared data and backtest configuration")
    return parse_config(
        {**document, "runs_dir": str(store.root), "factors": [spec.as_dict() for spec in SPECS.values()]},
        root,
    )


def _inputs(config, frozen, evidence_path: Path, expected: str | None = None) -> tuple:
    market, benchmark, calendar, manifest = load_configured_snapshot(config, frozen_snapshot=frozen)
    instruments = sorted(to_qlib(code) for code in config.data.codes)
    if (
        manifest.get("is_synthetic") is not True
        or manifest.get("universe_type") != "fixed_user_selection"
        or len(instruments) != 12
        or set(market["instrument"]) != set(instruments)
        or set(benchmark["instrument"]) != {to_qlib(config.data.benchmark)}
        or config.backtest.benchmark is not None
        or config.backtest.topk < 2
        or config.backtest.rebalance_frequency not in {"daily", "monthly"}
    ):
        raise ValueError("Use a synthetic 12-stock fixed pool, its frozen benchmark and daily or monthly TopK")
    sessions = pd.DatetimeIndex(calendar.loc[calendar["is_open"], "date"])
    if (
        sessions.hasnans
        or sessions.tz is not None
        or not sessions.equals(sessions.normalize())
        or not sessions.is_unique
        or not sessions.is_monotonic_increasing
        or not pd.DatetimeIndex(market["date"]).isin(sessions).all()
        or market.duplicated(["date", "instrument"]).any()
    ):
        raise ValueError("Expected ordered open sessions with unique dated market observations")
    if "is_suspended" not in market or not pd.api.types.is_bool_dtype(market["is_suspended"]):
        raise ValueError("Provide explicit boolean or nullable trading status")
    months = schedule(sessions, config.backtest.start, config.backtest.end)
    payload = _read(evidence_path)
    digest = sha256_bytes(payload)
    if expected is not None and digest != expected:
        raise ValueError("Frozen availability evidence digest changed")
    evidence = parse_availability(
        _json(payload),
        versions=frozen.binding(),
        instruments=set(instruments),
        days=set(sessions.strftime("%Y-%m-%d")),
    )
    return market, benchmark, sessions, instruments, months, evidence, digest


def _derive(inputs, topk):
    market, _, sessions, instruments, months, evidence, _ = inputs
    history, exclusions, labels, statuses, training = prepare(market, sessions, instruments, evidence, months)
    signals, changes, coverage = build_test_signals(history, exclusions, training, instruments, topk)
    signal_digests = {name: canonical_json_sha256(rows) for name, rows in signals.items()}
    return training, signals, signal_digests, changes, coverage, labels, statuses


def _plan_id(plan: dict) -> str:
    return "monthly-weights-" + canonical_json_sha256(plan)


def prepare_monthly_weights(
    request: dict, *, data_root: Path, store: ResultStore, manifest_sha256=None, evidence_sha256=None
) -> tuple:
    """Validate frozen inputs and derive the plan used by the CLI and research Worker."""
    root = data_root.resolve()
    if not isinstance(request, dict) or set(request) != {"research", "evidence"}:
        raise ValueError("Expected a research configuration and availability evidence")
    config = _config(request["research"], root, store)
    runtime = _runtime()
    frozen = freeze_market_snapshot(root, config.data.root)
    if manifest_sha256 is not None and frozen.manifest_sha256 != manifest_sha256:
        raise ValueError("排队期间月度权重样例快照发生变化")
    config = replace(config, data=replace(config.data, root=frozen.root))
    evidence_path = _path(root, request["evidence"])
    inputs = _inputs(config, frozen, evidence_path, evidence_sha256)
    training, signals, signal_digests, changes, coverage, _, _ = _derive(inputs, config.backtest.topk)
    shared = config.as_dict()
    plan = {
        "schema_version": 1,
        "runtime": runtime,
        "rules": RULES,
        "snapshot": frozen.binding(),
        "evidence": {"path": evidence_path.relative_to(root).as_posix(), "sha256": inputs[-1]},
        "research": {
            "data": {**shared["data"], "root": frozen.relative_path.as_posix()},
            "backtest": shared["backtest"],
        },
        "factor_config": shared["factors"],
        "months": training,
        "signal_coverage": coverage,
        "signal_sha256": signal_digests,
        "weight_switch_topk": changes,
    }
    return _plan_id(plan), plan, config, inputs, signals


def seal_monthly_plan(store: ResultStore, identifier: str, plan: dict) -> None:
    directory = _directory(store, identifier)
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(_path(directory, ".lock"), timeout=0):
        target = _path(directory, "plan.json")
        if not target.exists():
            atomic_json(target, plan)
        elif _json(_read(target)) != plan:
            raise ValueError("Existing monthly weights plan has changed")


def plan_monthly_weights(path: Path, *, data_root: Path, store: ResultStore) -> str:
    request = _json(path.read_text(encoding="utf-8-sig"))
    identifier, plan, *_ = prepare_monthly_weights(request, data_root=data_root, store=store)
    seal_monthly_plan(store, identifier, plan)
    return identifier


def _month_metrics(result, first: str, last: str) -> dict:
    curve = result["equity"]
    # Start at the previous session's closing valuation to preserve the month-open trade and its fees.
    anchor = next(index for index, point in enumerate(curve) if point["date"] == first) - 1
    previous = curve[anchor]
    block = [point for point in curve[anchor + 1 :] if point["date"] <= last]
    opening_equity = previous["equity"]
    equity = [opening_equity, *(point["equity"] for point in block)]
    peak = equity[0]
    drawdown = 0.0
    for value in equity:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1)
    strategy_return = equity[-1] / opening_equity - 1
    benchmark_return = block[-1]["benchmark"] / previous["benchmark"] - 1
    fills = [row for row in result["trades"] if first <= row["date"] <= last]
    return {
        "first_execution": first,
        "last_execution": last,
        "anchor_date": previous["date"],
        "opening_account_yuan": previous.get("account_value", result["metadata"]["config"]["account"]),
        "opening_cash_yuan": previous.get("cash", result["metadata"]["config"]["account"]),
        "opening_positions": [row for row in result["positions"] if row["date"] == previous["date"]],
        "closing_account_yuan": block[-1]["account_value"],
        "closing_cash_yuan": block[-1]["cash"],
        "closing_positions": [row for row in result["positions"] if row["date"] == last],
        "net_return": strategy_return,
        "benchmark_return": benchmark_return,
        "net_excess_return": strategy_return - benchmark_return,
        "max_drawdown": drawdown,
        "cost_yuan": fsum(row["cost"] for row in fills),
        "traded_value_yuan": fsum(row["value"] for row in fills),
        "average_daily_turnover": fsum(row["turnover"] for row in result["qlib_report"] if first <= row["date"] <= last)
        / len(block),
    }


def period_metrics(run, periods):
    """Value disjoint execution periods and reconcile fills to the same native account."""
    summaries = [_month_metrics(run, row["first_execution"], row["last_execution"]) for row in periods]
    if not isclose(
        fsum(row["cost_yuan"] for row in summaries), run["summary"]["metrics"]["total_cost_amount"], abs_tol=1e-7
    ):
        raise ValueError("Monthly trade costs do not reconcile with the Qlib account")
    return summaries


def execute_weight_variants(identifier, plan, config, inputs, signals, scratch, *, fixed=FIXED_WEIGHTS):
    """Execute each requested weight regime in one continuous Qlib account."""
    market, benchmark, sessions, _, months, _, _ = inputs
    # Unknown trading status is excluded from scoring/labels and blocks fills.
    execution_market = market.copy()
    unknown = execution_market["is_suspended"].isna()
    execution_market.loc[unknown, "is_suspended"] = True
    execution_market.loc[unknown, "volume"] = 0.0
    quotes = adjusted_quotes(execution_market, benchmark)
    names = market.drop_duplicates("instrument").set_index("instrument")["name"].to_dict()
    options = asdict(config.backtest)
    del options["benchmark"]
    for variant, rows in signals.items():
        signal_sha = canonical_json_sha256(rows)
        if signal_sha != plan["signal_sha256"][variant]:
            raise ValueError("Execution signals differ from the frozen signals")
        execution_binding = {
            "plan_id": identifier,
            "variant": variant,
            "signal_sha256": signal_sha,
            "weights": [row["weights"] for row in plan["months"]] if variant == "dynamic" else fixed[variant],
        }
        factor_id = "monthly-signal-" + canonical_json_sha256(execution_binding)
        run = run_qlib(
            quotes,
            {"history": rows, "metadata": {"id": factor_id, "signal_uses_close": True}},
            scratch / variant,
            calendar=sessions,
            initial_date=months[0]["signal_date"],
            names=names,
            limit_expressions=("$open >= $up_limit - 0.0001", "$open <= $down_limit + 0.0001"),
            require_availability=True,
            benchmark=to_qlib(config.data.benchmark),
            **options,
        )
        summaries = period_metrics(run, months)
        yield variant, execution_binding, factor_id, rows, run, summaries


def _execute(identifier, plan, config, inputs, signals, scratch) -> dict:
    variants = {}
    for variant, execution_binding, factor_id, rows, run, summaries in execute_weight_variants(
        identifier, plan, config, inputs, signals, scratch
    ):
        accounts = {key: run[key] for key in ("equity", "positions", "trades", "orders", "qlib_report")}
        variants[variant] = {
            "binding": execution_binding,
            "factor_run_id": factor_id,
            "signals": rows,
            "account_sha256": canonical_json_sha256(accounts),
            "execution_sha256": canonical_json_sha256({"binding": execution_binding, "accounts": accounts}),
            "metadata": _json(json.dumps(run["metadata"], allow_nan=False)),
            "metrics": run["summary"]["metrics"],
            "months": summaries,
            **accounts,
        }
    return variants


def _checked_result(path: Path, identifier: str) -> dict:
    result = _json(_read(path))
    if result["report"]["plan_id"] != identifier or result["summary_sha256"] != canonical_json_sha256(result["report"]):
        raise ValueError("Original monthly result does not match its frozen digest")
    return result


def run_monthly_weights(
    identifier: str, *, data_root: Path, store: ResultStore, replay: ResultStore | None = None
) -> dict:
    root = data_root.resolve()
    source = _directory(store, identifier)
    plan = _json(_read(_path(source, "plan.json")))
    if _plan_id(plan) != identifier or plan["schema_version"] != 1 or plan["rules"] != RULES:
        raise ValueError("Frozen monthly weights plan does not match its identifier or rules")
    if _runtime() != plan["runtime"]:
        raise ValueError("Runtime differs from the frozen monthly weights plan")
    original = None
    if replay is not None:
        if replay.root.exists():
            raise ValueError("Replay requires a fresh output directory")
        original = _checked_result(_path(source, "result.json"), identifier)
    output = replay or store
    frozen = load_frozen_snapshot(root, plan["snapshot"])
    config = _config(plan["research"], root, output)
    evidence_path = _path(root, plan["evidence"]["path"])
    inputs = _inputs(config, frozen, evidence_path, plan["evidence"]["sha256"])
    training, signals, digests, changes, coverage, labels, statuses = _derive(inputs, config.backtest.topk)
    if (training, digests, changes, coverage) != (
        plan["months"],
        plan["signal_sha256"],
        plan["weight_switch_topk"],
        plan["signal_coverage"],
    ):
        raise ValueError("Recomputed training and signals differ from the frozen plan")
    with FileLock(_path(source, ".lock"), timeout=0):
        target = _path(source, "result.json")
        if replay is None and target.exists():
            return _checked_result(target, identifier)
        with TemporaryDirectory(prefix="fq-monthly-") as scratch:
            variants = _execute(identifier, plan, config, inputs, signals, Path(scratch))
        report_cutoff = clock(inputs[2][-1].strftime("%Y-%m-%d"), 18)
        test_days = set().union(*(month["executions"] for month in training))
        diagnostics = [
            label_receipt(row, inputs[5], statuses, report_cutoff, boundary=None, embargo=None)
            for row in labels.loc[labels["date"].isin(test_days)].itertuples(index=False)
        ]
        report = {
            "plan_id": identifier,
            "snapshot": plan["snapshot"],
            "availability_evidence": plan["evidence"],
            "engine": "qlib",
            "is_synthetic": True,
            "diagnostic_cutoff": report_cutoff.isoformat(),
            "evaluation_labels": diagnostics,
            "weight_switch_topk": plan["weight_switch_topk"],
            "variants": variants,
        }
        result = {"summary_sha256": canonical_json_sha256(report), "report": report}
        if original is not None:
            if result != original:
                raise ValueError("Replayed result differs from the original")
            output.root.mkdir(parents=True, exist_ok=False)
            destination = _directory(output, identifier)
            destination.mkdir(parents=True)
            atomic_json(destination / "plan.json", plan)
            target = destination / "result.json"
        atomic_json(target, result)
    return result


def write_failure(store: ResultStore, operation: str, identifier: str | None, error: Exception) -> Path:
    path = _path(store.root, f"{DIRECTORY}/failures/{uuid4().hex}.json")
    atomic_json(
        path,
        {
            "operation": operation,
            "plan_id": identifier,
            "status": "failed",
            "error_type": type(error).__name__,
            "reason": str(error) or type(error).__name__,
        },
    )
    return path
