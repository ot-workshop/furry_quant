"""Freeze and replay a local, synthetic three-tier capacity experiment."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, replace
from datetime import datetime, timezone
from math import fsum, isclose
from pathlib import Path
from uuid import uuid4

import pandas as pd
from filelock import FileLock

from finance_quant.application.factor_workflow import load_configured_snapshot, publish_factor_run
from finance_quant.application.real_workflow import run_configured
from finance_quant.checksums import canonical_json_sha256
from finance_quant.configuration import parse_config, unique_json_fields
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import freeze_capacity_snapshot
from finance_quant.data.symbols import to_qlib
from finance_quant.provenance import source_provenance
from finance_quant.research.capacity import TURNOVER_POLICY, market_audit, turnover_participation
from finance_quant.research.neutralization import NeutralizationConfig
from finance_quant.storage import ResultStore

CAPACITY_ID = re.compile(r"capacity-[0-9a-f]{64}")
CAPACITY_DIRECTORY = ".capacity"


def _identity(plan):
    return "capacity-" + canonical_json_sha256(plan)


def _receipt_dir(store: ResultStore, identifier: str) -> Path:
    if not CAPACITY_ID.fullmatch(identifier):
        raise ValueError("Invalid capacity plan identifier")
    directory = store.root / CAPACITY_DIRECTORY / identifier
    if directory.resolve() != directory:
        raise ValueError("Capacity receipt path must remain inside its dedicated directory")
    return directory


def _read_record(path: Path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_json_fields)


def _runtime():
    runtime = source_provenance()
    if runtime["dependency_lock_sha256"] is None:
        raise ValueError("Capacity experiment requires the dependency lock")
    return runtime


def _validate_snapshot(config, frozen):
    market, benchmark, calendar, manifest = load_configured_snapshot(config, frozen_snapshot=frozen)
    if (
        manifest.get("universe_type") != "fixed_user_selection"
        or manifest.get("amount_unit") != TURNOVER_POLICY["unit"]
        or set(market["instrument"]) != {to_qlib(code) for code in config.data.codes}
        or set(benchmark["instrument"]) != {to_qlib(config.data.benchmark)}
    ):
        raise ValueError("Capacity experiment requires a fixed synthetic pool and yuan turnover")
    if (
        config.neutralization != NeutralizationConfig(allow_latest=False)
        or config.financials is not None
        or config.backtest.benchmark is not None
    ):
        raise ValueError("The local experiment uses the frozen price benchmark and no external references")
    sessions = pd.DatetimeIndex(calendar.loc[calendar["is_open"], "date"])
    if (
        not sessions.is_monotonic_increasing
        or not sessions.is_unique
        or sessions.hasnans
        or sessions.tz is not None
        or not sessions.equals(sessions.normalize())
        or market.duplicated(["instrument", "date"]).any()
        or not pd.DatetimeIndex(market["date"]).isin(sessions).all()
    ):
        raise ValueError("Expected unique dated quotes on the frozen exchange calendar")
    for field in ("amount", "amount_source", "amount_available_at"):
        if field not in market:
            raise ValueError(f"Frozen market is missing {field}")
    if not pd.api.types.is_numeric_dtype(market["amount"]) or pd.api.types.is_bool_dtype(market["amount"]):
        raise ValueError("Frozen amount must be numeric or null")
    return market, manifest, sessions


def _config(document, root, store):
    config = parse_config({**document, "runs_dir": str(store.root)}, root.resolve())
    return replace(config, neutralization=replace(config.neutralization, allow_latest=False))


def _freeze_signals(config, frozen, market, manifest, store):
    factors = publish_factor_run(
        market,
        manifest,
        store.root,
        config.factors,
        config.neutralization,
        result_store=store,
        frozen_snapshot=frozen,
    )
    return _signal_binding(factors)


def _signal_binding(factors):
    return {"factor_run_id": factors["metadata"]["id"], "history_sha256": canonical_json_sha256(factors["history"])}


def _initial_cash_tiers(backtest, values):
    if not isinstance(values, list) or len(values) != 3:
        raise ValueError("Provide exactly three increasing initial cash amounts")
    cash = [replace(backtest, initial_cash=value).initial_cash for value in values]
    if cash != sorted(set(cash)):
        raise ValueError("Provide exactly three increasing initial cash amounts")
    return cash


def plan_capacity(path: Path, *, data_root: Path, store: ResultStore) -> str:
    raw = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_json_fields)
    if not isinstance(raw, dict) or set(raw) != {"research", "initial_cash_tiers"}:
        raise ValueError("Expected a research configuration and initial_cash_tiers")
    research = raw["research"]
    config = _config(research, data_root, store)
    if "initial_cash" in research["backtest"]:
        raise ValueError("Specify initial cash only in initial_cash_tiers")
    cash = _initial_cash_tiers(config.backtest, raw["initial_cash_tiers"])
    runtime = _runtime()
    frozen = freeze_capacity_snapshot(data_root, config.data.root)
    config = replace(config, data=replace(config.data, root=frozen.root))
    market, manifest, sessions = _validate_snapshot(config, frozen)
    shared = config.as_dict()
    del shared["runs_dir"], shared["backtest"]["initial_cash"]
    shared["data"]["root"] = frozen.relative_path.as_posix()
    plan = {
        "schema_version": 1,
        "runtime": runtime,
        "shared_research": shared,
        "initial_cash_tiers": cash,
        "snapshot": frozen.binding(),
        "signals": _freeze_signals(config, frozen, market, manifest, store),
        "market_audit": market_audit(market, sessions),
        "turnover_policy": TURNOVER_POLICY,
    }
    identifier = _identity(plan)
    directory = _receipt_dir(store, identifier)
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(directory / ".lock", timeout=0):
        path = directory / "plan.json"
        if not path.exists():
            atomic_json(path, plan)
        elif _read_record(path) != plan:
            raise ValueError("Existing capacity plan content differs")
    return identifier


def _tier_receipt(run, config, frozen, market, sessions, signals, store) -> dict:
    result = store.get("backtests", run["run_id"])
    factor_id = signals["factor_run_id"]
    factors = store.get("factors", factor_id)
    provenance = result["metadata"]["provenance"]
    if (
        run["factor_run_id"] != factor_id
        or provenance["factor_run_id"] != factor_id
        or provenance["frozen_snapshot"] != frozen.binding()
        or provenance["initial_cash"] != config.backtest.initial_cash
        or _signal_binding(factors) != signals
    ):
        raise ValueError("Backtest does not reference the frozen inputs and tier capital")

    trades = result["trades"]
    metrics = result["summary"]["metrics"]
    amount = fsum(abs(fill["value"]) for fill in trades)
    fee = fsum(fill["cost"] for fill in trades)
    if not isclose(fee, metrics["total_cost_amount"], rel_tol=1e-9, abs_tol=1e-7):
        raise ValueError("Recorded fills do not reconcile with account costs")
    participation = turnover_participation(market, sessions, trades, factors["history"])
    return {
        "status": "succeeded",
        "factor_run_id": factor_id,
        "backtest_sha256": store.digest("backtests", run["run_id"]),
        "account_summary_sha256": canonical_json_sha256(
            {key: result[key] for key in ("trades", "orders", "equity", "positions")}
        ),
        "actual_trade_value_yuan": amount,
        "cost_yuan": metrics["total_cost_amount"],
        "cost_breakdown_yuan": result["metadata"]["cost_summary"],
        "net_return": metrics["total_return"],
        "benchmark_return": metrics["benchmark_return"],
        "net_excess_return": metrics["excess_return"],
        "participation": participation,
    }


def _summary_digest(rows):
    # Raw artifact bytes contain creation time. Compare account data and receipts across fresh replays.
    return canonical_json_sha256(
        [{key: value for key, value in row.items() if key != "backtest_sha256"} for row in rows]
    )


def _run_tiers(identifier, plan, config, frozen, market, sessions, output, experiment_dir):
    rows = []
    for index, cash in enumerate(plan["initial_cash_tiers"], start=1):
        tier = replace(config, backtest=replace(config.backtest, initial_cash=cash))
        row = {
            "tier": index,
            "plan_id": identifier,
            "input_sha256": canonical_json_sha256({"plan": identifier, "backtest": asdict(tier.backtest)}),
            "initial_cash_yuan": cash,
        }
        try:
            run = run_configured(tier, frozen_snapshot=frozen, result_store=output)
            row["backtest_run_id"] = run["run_id"]
            row.update(_tier_receipt(run, tier, frozen, market, sessions, plan["signals"], output))
        except Exception as error:
            stage = "reconciliation" if "backtest_run_id" in row else "execution"
            row.update(
                status="failed", stage=stage, error_type=type(error).__name__, reason=str(error) or type(error).__name__
            )
        atomic_json(experiment_dir / f"tier-{index}.json", row)
        rows.append(row)
    return rows


def run_capacity(identifier: str, *, data_root: Path, store: ResultStore, replay: ResultStore | None = None) -> dict:
    original_dir = _receipt_dir(store, identifier)
    plan = _read_record(original_dir / "plan.json")
    if _identity(plan) != identifier or plan["schema_version"] != 1 or plan["turnover_policy"] != TURNOVER_POLICY:
        raise ValueError("Frozen capacity plan does not match its identifier or rules")
    if _runtime() != plan["runtime"]:
        raise ValueError("Capacity runtime differs from the frozen plan")
    frozen = freeze_capacity_snapshot(data_root, Path(plan["snapshot"]["snapshot_dir"]), expected=plan["snapshot"])
    if frozen.binding() != plan["snapshot"]:
        raise ValueError("Frozen snapshot binding changed")

    output = replay or store
    original_digest = None
    if replay is not None:
        if replay.root == store.root:
            raise ValueError("Replay requires a different output directory")
        if _signal_binding(store.get("factors", plan["signals"]["factor_run_id"])) != plan["signals"]:
            raise ValueError("Original factor signals differ from the frozen plan")
        original = _read_record(original_dir / "result.json")
        original_digest = original["summary_sha256"]
        if original_digest != _summary_digest(original["tiers"]):
            raise ValueError("Original capacity summary has changed")
        for row in original["tiers"]:
            if (
                row["status"] == "succeeded"
                and store.digest("backtests", row["backtest_run_id"]) != row["backtest_sha256"]
            ):
                raise ValueError("Original backtest artifact has changed")

    config = _config(plan["shared_research"], data_root, output)
    market, manifest, sessions = _validate_snapshot(config, frozen)
    if replay is not None:
        # A fresh directory ensures Qlib executes every tier instead of reusing cached results.
        output.root.mkdir(parents=True, exist_ok=False)
    experiment_dir = _receipt_dir(output, identifier)
    experiment_dir.mkdir(parents=True, exist_ok=True)
    with FileLock(experiment_dir / ".lock", timeout=0):
        result_path = experiment_dir / "result.json"
        if result_path.exists() or any(experiment_dir.glob("tier-*.json")):
            raise ValueError("Capacity receipts already exist in the output directory")
        if _freeze_signals(config, frozen, market, manifest, output) != plan["signals"]:
            raise ValueError("Recomputed factor signals differ from the frozen plan")
        if replay is not None:
            atomic_json(experiment_dir / "plan.json", plan)
        rows = _run_tiers(identifier, plan, config, frozen, market, sessions, output, experiment_dir)
        summary = _summary_digest(rows)
        if original_digest is not None and summary != original_digest:
            raise ValueError("Replayed capacity summary differs from the original")
        succeeded = sum(row["status"] == "succeeded" for row in rows)
        status = "succeeded" if succeeded == 3 else "partial" if succeeded else "failed"
        result = {
            "metadata": {
                "id": identifier,
                "name": "固定池三档资金容量情景",
                "is_synthetic": True,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "validation_kind": "capacity_experiment",
            },
            "status": status,
            "summary_sha256": summary,
            "snapshot": plan["snapshot"],
            "signals": plan["signals"],
            "market_audit": plan["market_audit"],
            "turnover_policy": TURNOVER_POLICY,
            "tiers": rows,
        }
        atomic_json(result_path, result)
    return result


def write_failure(store: ResultStore, operation: str, identifier: str | None, error: Exception) -> Path:
    """Record failures before a tier could begin without altering any previous receipts."""
    directory = store.root / CAPACITY_DIRECTORY / "failures"
    if directory.resolve() != directory:
        raise ValueError("Capacity failure receipt path must remain inside its dedicated directory")
    path = directory / f"{uuid4().hex}.json"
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
