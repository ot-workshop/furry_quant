"""Frozen independent Alpha-GPT searches and a same-candidate horizon comparison."""

from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import asdict
from time import monotonic
from typing import Any

import pandas as pd
from filelock import FileLock

from finance_quant.application.factor_workflow import load_configured_snapshot
from finance_quant.application.rolling_validation import _decision_limits, _test_fold, _window_plan
from finance_quant.checksums import canonical_json_sha256
from finance_quant.provenance import source_provenance
from finance_quant.research.alpha_horizons import HORIZON_RULES_VERSION, horizon_overlap, validate_horizons
from finance_quant.research.factor_expression import FINANCIAL_INPUTS, LEGACY_FIELDS, PRICE_FIELDS
from finance_quant.research.formula_templates import TEMPLATES, WINDOWS
from finance_quant.research.fundamentals import load_fundamentals
from finance_quant.research.manual_formula import ExpressionVersion, read_formula_version
from finance_quant.research.rolling_maturity import (
    MIN_DAYS,
    MIN_STOCKS,
    RULES,
    aware,
    causal_scores,
    diagnostics,
    gated_labels,
    labels_for_pool,
    row_summary,
    with_scores,
)

MODES = ("template", "mutation", "transformer")
BUDGET_LIMITS = {
    "candidates_per_fold": (1, 64),
    "seconds_per_fold": (1, 600),
    "total_seconds": (1, 6000),
}
PLAN_VERSION = "alpha-search-v1"


def _version(expression, allowed_fields):
    if not isinstance(expression, (str, list)) or len(json.dumps(expression, allow_nan=False).encode()) > 4096:
        raise ValueError("候选表达式须在 4 KiB 内")
    version = ExpressionVersion.from_input({"operator": "expression", "expression": expression})
    if not version.expression.logical_fields.issubset(allowed_fields):
        raise ValueError("候选表达式使用了冻结计划以外的字段")
    return version


def _evidence_digest(evidence):
    return canonical_json_sha256(
        [
            [day, instrument, value.isoformat() if value is not None else None]
            for (day, instrument), value in sorted(evidence.items())
        ]
    )


def _bindings(config, frozen, evidence):
    return {
        "snapshot": frozen.binding(),
        "financials": config.financials.as_dict() if config.financials else None,
        "availability_sha256": _evidence_digest(evidence),
        "portfolio": asdict(config.backtest),
        "runtime": source_provenance(),
    }


def freeze_alpha_search(
    config,
    frozen,
    evidence,
    *,
    horizon_ids,
    mode,
    folds,
    observation_cutoffs,
    budget,
    field_names=None,
    seeds=(),
    min_valid_days=MIN_DAYS,
    certification="synthetic",
    model=None,
    seed_overrides=None,
) -> dict:
    """Return the wire plan to save with a task before admission to any Worker."""
    horizons = validate_horizons(horizon_ids)
    if model is not None and (mode != "transformer" or not isinstance(model, dict)):
        raise ValueError("模型绑定只适用于 Transformer 搜索")
    if mode not in MODES:
        raise ValueError("未知的 Alpha-GPT 搜索模式")
    if (
        not isinstance(budget, dict)
        or set(budget) != set(BUDGET_LIMITS)
        or any(
            type(budget[key]) is not int or not minimum <= budget[key] <= maximum
            for key, (minimum, maximum) in BUDGET_LIMITS.items()
        )
    ):
        raise ValueError("搜索预算超出允许范围")
    if type(min_valid_days) is not int or min_valid_days < MIN_DAYS:
        raise ValueError("有效日门槛至少为两个交易日")
    if certification not in ("synthetic", "unverified"):
        raise ValueError("可用时点证据类型无效")
    market, _, calendar, manifest = load_configured_snapshot(config, frozen_snapshot=frozen)
    sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open, "date"])
    try:
        windows = _window_plan(folds, sessions, config.backtest)
    except (KeyError, TypeError) as error:
        raise ValueError("训练、验证和留出范围必须使用冻结日历中的交易日") from error
    if not isinstance(observation_cutoffs, (list, tuple)) or len(observation_cutoffs) != len(windows):
        raise ValueError("每折都须冻结观察截止")
    cutoffs = [aware(item) for item in observation_cutoffs]
    for cutoff, window in zip(cutoffs, windows, strict=True):
        # Test selections are sealed before these observations are read.
        first_test = window["test"]["days"][0]
        if cutoff.tz_localize(None).normalize() < pd.Timestamp(first_test):
            raise ValueError("留出观察截止早于留出信号起点")

    allowed = [
        field
        for field, columns in LEGACY_FIELDS.items()
        if (field in FINANCIAL_INPUTS and config.financials is not None)
        or (field not in FINANCIAL_INPUTS and set(columns).issubset(market.columns))
    ]
    names = allowed if field_names is None else field_names
    if (
        not isinstance(names, (list, tuple))
        or not names
        or any(not isinstance(field, str) or field not in allowed for field in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("所选字段在冻结行情或财务版本中不可用")
    allowed_fields = set(names)
    if not isinstance(seeds, (list, tuple)) or len(seeds) > budget["candidates_per_fold"]:
        raise ValueError("种子数不能超过每折候选预算")
    for seed in seeds:
        _version(seed, allowed_fields)
    overrides = {} if seed_overrides is None else seed_overrides
    segments = {f"{horizon}:{fold}" for horizon in horizons for fold in range(1, len(windows) + 1)}
    if not isinstance(overrides, dict) or not set(overrides).issubset(segments):
        raise ValueError("子轮种子必须与原周期和折相对应")
    for expressions in overrides.values():
        if not isinstance(expressions, list) or len(expressions) > budget["candidates_per_fold"]:
            raise ValueError("子轮种子数不能超过本折预算")
        for expression in expressions:
            _version(expression, allowed_fields)
    if manifest.get("universe_type", "fixed_user_selection") != "fixed_user_selection":
        raise ValueError("Alpha-GPT 搜索需要受管固定股票池")
    if certification == "synthetic" and manifest.get("is_synthetic") is not True:
        raise ValueError("仅合成行情可采用合成可用时点证据")
    return {
        "version": PLAN_VERSION,
        "horizon_rules": HORIZON_RULES_VERSION,
        "horizon_ids": list(horizons),
        "mode": mode,
        "folds": [
            {section: [stage["days"][0], stage["days"][-1]] for section, stage in window.items()} for window in windows
        ],
        "observation_cutoffs": [cutoff.isoformat() for cutoff in cutoffs],
        "budget": dict(budget),
        "field_names": list(names),
        "seeds": list(seeds),
        "min_valid_days": min_valid_days,
        "min_cross_section": MIN_STOCKS,
        "reward": "mean_mature_training_rank_ic",
        "maturity": RULES,
        "certification": certification,
        "model": model,
        **({"seed_overrides": overrides} if overrides else {}),
        **_bindings(config, frozen, evidence),
    }


def _builtin_seeds(plan, *, segment=None):
    configured = set(plan["field_names"])
    standard = [
        TEMPLATES[family].format(window=window) for family in TEMPLATES for window in WINDOWS if "close" in configured
    ]
    fields = [field for field in PRICE_FIELDS if field in configured]
    variations = [
        f"{field} / rolling_mean({field}, {window}) - 1" for window in (3, 5, 10, 20, 40, 60) for field in fields
    ]
    if {"ttm_net_profit", "total_mv"}.issubset(configured):
        financial = "ttm_net_profit / total_mv"
        standard = [financial, *standard]
        if "adjusted_close" in configured:
            standard.insert(1, financial + " + adjusted_close / lag(adjusted_close, 5) - 1")
    ordered = [*plan.get("seed_overrides", {}).get(segment, plan["seeds"]), *standard, *variations]
    if not ordered:
        ordered = [f"rolling_mean({field}, {window})" for field in plan["field_names"] for window in (2, 3, 5)]
    return ordered


def _builtin_proposal(plan, seeds, slot, attempts):
    if plan["mode"] == "template" or slot <= max(len(plan["seeds"]), min(3, len(seeds))):
        return {"expression": seeds[(slot - 1) % len(seeds)], "parent_id": None, "operator": "seed"}
    trained = [attempt for attempt in attempts if attempt["status"] == "evaluated"]
    if not trained:
        return {"expression": seeds[(slot - 1) % len(seeds)], "parent_id": None, "operator": "seed"}
    # Children are chosen from training rewards. Validation and holdout are absent here.
    parent = min(trained, key=lambda item: (-item["reward"], item["slot"]))
    source = parent["expression"]
    if not isinstance(source, str):
        return {"expression": seeds[(slot - 1) % len(seeds)], "parent_id": None, "operator": "seed"}
    return {
        "expression": f"rolling_mean(({source}), {slot})",
        "parent_id": parent["formula_id"],
        "operator": "smooth_parent",
    }


def _stage_rows(market, sessions, instruments, evidence, horizon, days, cutoff, *, next_start=None, previous_day=None):
    scope = market if next_start is None else market.loc[market.date.lt(pd.Timestamp(next_start))]
    labels = labels_for_pool(scope, sessions, instruments, horizon_id=horizon)
    return gated_labels(
        labels,
        days,
        evidence,
        aware(cutoff),
        next_start=next_start,
        previous_day=previous_day,
    )


def _coverage(rows):
    return {
        **row_summary([{**row, "exclusion": row["label_exclusion"]} for row in rows]),
        "valid_signal_days": len({row["date"] for row in rows if row["label_exclusion"] is None}),
        "first_entry": min((row["entry_date"] for row in rows if row["label_exclusion"] is None), default=None),
        "last_exit": max((row["exit_date"] for row in rows if row["label_exclusion"] is None), default=None),
        "last_maturity": max(
            (row["label_available_at"] for row in rows if row["label_exclusion"] is None), default=None
        ),
    }


def _summary(rows, formula_id, *, signal_days=None):
    if signal_days is not None:
        rows = [
            row if row["date"] in signal_days else {**row, "exclusion": "outside_common_signal_days"} for row in rows
        ]
    result = diagnostics(rows, formula_id, min_std=0)
    return {**result["summary"], "groups": result["groups"], "daily_sha256": canonical_json_sha256(result["daily"])}


def _search_fold(
    plan,
    horizon,
    number,
    fold,
    market,
    sessions,
    instruments,
    evidence,
    financials,
    deadline,
    proposer_factory,
    cancelled,
):
    stages = _decision_limits(fold, sessions.strftime("%Y-%m-%d").tolist())
    labels = {
        name: _stage_rows(
            market,
            sessions,
            instruments,
            evidence,
            horizon,
            fold[name]["days"],
            limits["cutoff"],
            next_start=limits["next_start"],
            previous_day=limits["previous_day"],
        )
        for name, limits in stages.items()
    }
    coverage = {name: _coverage(rows) for name, rows in labels.items()}
    attempts: list[dict[str, Any]] = []
    base = {"fold": number, "coverage": coverage, "attempts": attempts, "winner": None, "holdout": None}
    model_calls = 0
    if any(item["valid_signal_days"] < plan["min_valid_days"] for item in coverage.values()):
        return {**base, "status": "no_qualified_candidate", "reason": "insufficient_mature_labels"}
    if plan["mode"] == "transformer" and proposer_factory is None:
        return {**base, "status": "failed", "reason": "model_unavailable"}
    segment = f"{horizon}:{number}"
    seeds = _builtin_seeds(plan, segment=segment)
    configured_seeds = plan.get("seed_overrides", {}).get(segment, plan["seeds"])
    allowed_fields = set(plan["field_names"])
    scores = {}
    accepted = set()
    stop = None
    try:
        factory = (
            proposer_factory(plan, horizon, number, deadline)
            if plan["mode"] == "transformer" and proposer_factory
            else nullcontext(None)
        )
        with factory as proposer:
            for slot in range(1, plan["budget"]["candidates_per_fold"] + 1):
                if cancelled() or monotonic() >= deadline:
                    stop = "cancelled" if cancelled() else "budget_exhausted"
                    break
                attempt = {"slot": slot, "reward": None, "formula_id": None, "status": "rejected"}
                try:
                    from_model = proposer is not None and slot > len(configured_seeds)
                    if from_model:
                        model_calls += 1
                        proposal = proposer.propose(slot, attempts, deadline=deadline)
                    elif slot <= len(configured_seeds):
                        proposal = {"expression": configured_seeds[slot - 1], "parent_id": None, "operator": "seed"}
                    else:
                        proposal = _builtin_proposal(plan, seeds, slot, attempts)
                    if "model_evidence" in proposal:
                        attempt["model_evidence"] = proposal["model_evidence"]
                    expression = proposal["expression"]
                    version = _version(expression, allowed_fields)
                    attempt.update(
                        {
                            "expression": expression,
                            "formula_id": version.id,
                            "formula_version": version.as_dict(),
                            "parent_id": proposal.get("parent_id"),
                            "operator": proposal.get("operator"),
                        }
                    )
                    if version.id in accepted:
                        attempt.update(reason="duplicate_formula")
                    else:
                        accepted.add(version.id)
                        through = fold["train"]["days"][-1]
                        predicted = causal_scores(
                            market, sessions, instruments, through, version, financials=financials
                        )
                        measured = _summary(with_scores(labels["train"], {version.id: predicted}), version.id)
                        attempt.update({"training": measured, "reward": measured["rank_ic"]["mean"]})
                        if measured["rank_ic"]["valid_dates"] < plan["min_valid_days"]:
                            attempt.update(reason="insufficient_training_coverage", reward=None)
                        elif monotonic() >= deadline:
                            raise TimeoutError("训练超出预算")
                        else:
                            through = fold["validation"]["days"][-1]
                            predicted = causal_scores(
                                market, sessions, instruments, through, version, financials=financials
                            )
                            if monotonic() >= deadline:
                                raise TimeoutError("验证超出预算")
                            attempt.update(status="evaluated", reason=None)
                    if cancelled():
                        stop = "cancelled"
                    elif monotonic() >= deadline:
                        raise TimeoutError("候选超出预算")
                    elif attempt["status"] == "evaluated":
                        scores[version.id] = predicted
                except (KeyError, TypeError, ValueError) as error:
                    attempt.update(status="rejected", reason="invalid_candidate", message=str(error)[:200])
                except TimeoutError:
                    if attempt.get("reason") != "duplicate_formula":
                        attempt.update(status="rejected", reason="budget_exhausted")
                    stop = "cancelled" if cancelled() else "budget_exhausted"
                attempts.append(attempt)
                if stop:
                    break
                if from_model:
                    proposer.observe(attempt["reward"] if attempt["status"] == "evaluated" else -1.0, deadline=deadline)
    except TimeoutError:
        stop = "cancelled" if cancelled() else "budget_exhausted"
    except (OSError, RuntimeError, ValueError):
        return {**base, "status": "failed", "reason": "proposal_source_failed", "model_calls": model_calls}
    base["model_calls"] = model_calls
    if stop == "cancelled":
        return {**base, "status": "cancelled", "reason": stop}
    if not scores:
        return {**base, "status": "no_qualified_candidate", "reason": stop or "no_evaluated_candidates"}
    common = with_scores(labels["validation"], scores)
    common_days = set.intersection(
        *(
            {row["date"] for row in diagnostics(common, formula, min_std=0)["daily"] if row["rank_ic"] is not None}
            for formula in scores
        )
    )
    evidence_by_formula = {identifier: _summary(common, identifier, signal_days=common_days) for identifier in scores}
    eligible = {
        identifier: item["rank_ic"]["mean"]
        for identifier, item in evidence_by_formula.items()
        if item["rank_ic"]["valid_dates"] >= plan["min_valid_days"] and item["rank_ic"]["mean"] is not None
    }
    winner = min(eligible, key=lambda identifier: (-eligible[identifier], identifier)) if eligible else None
    for candidate in attempts:
        if candidate["status"] == "evaluated":
            identifier = candidate["formula_id"]
            candidate["can_preview"] = identifier in eligible
            candidate["selection_status"] = "selected" if identifier == winner else "not_selected"
    return {
        **base,
        "status": "selected" if winner else "no_qualified_candidate",
        "reason": stop if winner else "insufficient_common_validation",
        "winner": winner,
        "validation": evidence_by_formula,
        "validation_coverage": {**row_summary(common), "common_rank_ic_days": sorted(common_days)},
        "validation_sha256": canonical_json_sha256(common),
    }


def _held_out(plan, fold, result, horizon, config, frozen, sessions, instruments, evidence, financials, store, run_id):
    winner = result["winner"]
    if not winner:
        return result
    selected = next(attempt for attempt in result["attempts"] if attempt["formula_id"] == winner)
    version = read_formula_version(selected["formula_version"])
    replay_plan = {
        "report_cutoff": plan["observation_cutoffs"][result["fold"] - 1],
        "evidence": {"certification": plan["certification"], "sha256": plan["availability_sha256"]},
    }
    evaluation_key = f"{run_id}-{horizon}"
    cutoff = aware(replay_plan["report_cutoff"])
    first_entry = sessions[fold["test"]["start_index"] + 1]
    if first_entry > cutoff.tz_localize(None).normalize():
        return {**result, "status": "no_qualified_candidate", "reason": "insufficient_holdout_coverage"}
    try:
        returned = _test_fold(
            evaluation_key,
            result["fold"],
            replay_plan,
            fold,
            winner,
            config,
            frozen,
            sessions,
            instruments,
            version,
            evidence,
            store,
            horizon_id=horizon,
            financials=financials,
        )
    except (ValueError, OSError, RuntimeError) as error:
        return {**result, "status": "failed", "reason": "held_out_execution_failed", "message": str(error)[:200]}
    evaluated = store.get("evaluations", returned["evaluation_id"])
    measured = evaluated["rank_ic"]["summary"]
    qualified = measured["rank_ic"]["valid_dates"] >= plan["min_valid_days"]
    signal = fold["test"]
    execution = {
        **plan["portfolio"],
        "start": sessions[signal["start_index"] + 1].strftime("%Y-%m-%d"),
        "end": min(sessions[signal["end_index"] + 1], cutoff.tz_localize(None)).strftime("%Y-%m-%d"),
        "holding_policy": "score_rank_topk_dropout",
    }
    return {
        **result,
        "status": "completed" if qualified else "no_qualified_candidate",
        "reason": result["reason"] if qualified else "insufficient_holdout_coverage",
        "holdout": {
            **returned,
            "diagnostics": measured,
            "coverage": {
                **_coverage(evaluated["rows"]),
                "scored_stock_days": sum(row["exclusion"] is None for row in evaluated["rows"]),
                "observation_cutoff": replay_plan["report_cutoff"],
            },
            "portfolio": execution,
        },
    }


def _compare_fixed(plan, seal, windows, market, sessions, instruments, evidence, financials):
    ready = [item["horizon_id"] for item in seal if any(fold["winner"] for fold in item["folds"])]
    if not ready:
        return []
    fields = set(plan["field_names"])
    seeds = _builtin_seeds(plan)[:2]
    candidates: dict[str, tuple[str | list, ExpressionVersion]] = {}
    for expression in seeds:
        version = _version(expression, fields)
        candidates.setdefault(version.id, (expression, version))
    reports = []
    for index, fold in enumerate(windows):
        days = fold["test"]["days"]
        observed = {}
        predicted = {
            key: causal_scores(market, sessions, instruments, days[-1], version, financials=financials)
            for key, (_, version) in candidates.items()
        }
        for horizon in ready:
            labels = _stage_rows(
                market, sessions, instruments, evidence, horizon, days, plan["observation_cutoffs"][index]
            )
            observed[horizon] = with_scores(labels, predicted)
        grid = set.intersection(
            *(
                {(row["date"], row["instrument"]) for row in rows if row["exclusion"] is None}
                for rows in observed.values()
            )
        )
        common = {
            horizon: [
                row if (row["date"], row["instrument"]) in grid else {**row, "exclusion": "outside_horizon_overlap"}
                for row in rows
            ]
            for horizon, rows in observed.items()
        }
        reports.append(
            {
                "fold": index + 1,
                "candidates": [
                    {"formula_id": key, "expression": expression, "formula_version": version.as_dict()}
                    for key, (expression, version) in candidates.items()
                ],
                "overlap": horizon_overlap(observed),
                "by_horizon": {
                    horizon: {key: _summary(rows, key) for key in candidates} for horizon, rows in observed.items()
                },
                "on_common_rows": {
                    horizon: {key: _summary(rows, key) for key in candidates} for horizon, rows in common.items()
                },
            }
        )
    return reports


def _horizon_result(horizon_id, folds):
    statuses = {fold["status"] for fold in folds}
    productive = {"completed", "selected"}
    incomplete = statuses.difference(productive)
    if statuses.intersection(productive) and incomplete:
        status = "partially_completed"
        reason = next(
            (fold.get("reason") for fold in folds if fold["status"] in incomplete and fold.get("reason")), None
        )
    else:
        status = next(
            name
            for name in ("completed", "selected", "cancelled", "failed", "no_qualified_candidate", "not_run")
            if name in statuses
        )
        reason = next((fold.get("reason") for fold in folds if fold["status"] == status and fold.get("reason")), None)
    return {
        "horizon_id": horizon_id,
        "status": status,
        "folds": folds,
        "reason": reason,
        "coverage": [fold.get("coverage", {}) for fold in folds],
    }


def run_alpha_search(
    plan,
    *,
    config,
    frozen,
    evidence,
    store,
    proposer_factory=None,
    progress=None,
    cancelled=None,
    attempt_id=None,
    selection_only=False,
    holdout_only=False,
    expected_selection_sha256=None,
) -> dict:
    """Execute or read back an immutable attempt. Holdout starts only after every search is sealed."""
    if holdout_only and (selection_only or not expected_selection_sha256):
        raise ValueError("留出评价必须绑定已封存的选优摘要")
    expected = freeze_alpha_search(
        config,
        frozen,
        evidence,
        horizon_ids=plan["horizon_ids"],
        mode=plan["mode"],
        folds=plan["folds"],
        observation_cutoffs=plan["observation_cutoffs"],
        budget=plan["budget"],
        field_names=plan["field_names"],
        seeds=plan["seeds"],
        min_valid_days=plan["min_valid_days"],
        certification=plan["certification"],
        model=plan["model"],
        seed_overrides=plan.get("seed_overrides"),
    )
    if expected != plan:
        raise ValueError("搜索计划与冻结行情、财务、预算或运行版本不一致")
    run_id = "alpha-search-" + canonical_json_sha256({"plan": plan, "attempt_id": attempt_id})
    lock = store.root / ".locks" / (run_id + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    cancelled = cancelled or (lambda: False)
    progress = progress or (lambda done, total, message: None)
    with FileLock(lock, timeout=0):
        store.publish_experiment_record(run_id, "plan", plan)
        if not selection_only:
            try:
                cached = store.read_experiment_record(run_id, "trials")
            except FileNotFoundError:
                pass
            else:
                if holdout_only and cached["selection_sha256"] != expected_selection_sha256:
                    raise ValueError("留出结果与已确认的选优摘要不一致")
                return cached
        market, _, calendar, _ = frozen.inputs
        sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open, "date"])
        windows = _window_plan(plan["folds"], sessions, config.backtest)
        instruments = tuple(sorted(market.instrument.unique()))
        financials = load_fundamentals(config.financials, config.data.codes) if config.financials else None
        try:
            selection = store.read_experiment_record(run_id, "selection")
        except FileNotFoundError:
            if holdout_only:
                raise ValueError("封存选优记录不可用，无法评价原留出窗口") from None
            seal: list[dict[str, Any]] = []
            start = monotonic()
            overall_deadline = start + plan["budget"]["total_seconds"]
            total = len(plan["horizon_ids"]) * len(windows)
            for horizon in plan["horizon_ids"]:
                results = []
                for number, fold in enumerate(windows, 1):
                    now = monotonic()
                    if cancelled() or now >= overall_deadline:
                        result = {
                            "fold": number,
                            "status": "not_run",
                            "winner": None,
                            "holdout": None,
                            "reason": "cancelled" if cancelled() else "total_budget_exhausted",
                        }
                    else:
                        progress(len(seal) * len(windows) + number - 1, total, f"搜索 {horizon} 第 {number} 折")
                        result = _search_fold(
                            plan,
                            horizon,
                            number,
                            fold,
                            market,
                            sessions,
                            instruments,
                            evidence,
                            financials,
                            min(overall_deadline, now + plan["budget"]["seconds_per_fold"]),
                            proposer_factory,
                            cancelled,
                        )
                    results.append(result)
                seal.append(_horizon_result(horizon, results))
            selection = {
                "horizons": seal,
                "usage": {
                    "proposals": sum(len(fold.get("attempts", [])) for item in seal for fold in item["folds"]),
                    "model_calls": sum(fold.get("model_calls", 0) for item in seal for fold in item["folds"]),
                    "search_seconds": round(monotonic() - start, 3),
                },
            }
            store.publish_experiment_record(run_id, "selection", selection)

        seal = selection["horizons"]
        selection_sha256 = canonical_json_sha256(seal)
        if holdout_only and selection_sha256 != expected_selection_sha256:
            raise ValueError("封存选优记录与已确认的摘要不一致")
        receipt = {
            "run_id": run_id,
            "plan": plan,
            "selection_sha256": selection_sha256,
            "usage": selection["usage"],
        }
        if selection_only:
            return {
                **receipt,
                "horizons": seal,
                "cross_horizon": [],
                "holdout_state": "cancelled" if cancelled() else "sealed",
            }

        horizons = []
        for candidate in seal:
            horizon = candidate["horizon_id"]
            results = [
                _held_out(
                    plan,
                    fold,
                    entry,
                    horizon,
                    config,
                    frozen,
                    sessions,
                    instruments,
                    evidence,
                    financials,
                    store,
                    run_id,
                )
                if not cancelled()
                else {
                    **entry,
                    "status": "cancelled" if entry["status"] != "not_run" else "not_run",
                    "reason": "cancelled",
                }
                for fold, entry in zip(windows, candidate["folds"], strict=True)
            ]
            horizons.append(_horizon_result(horizon, results))
        result = {
            **receipt,
            "horizons": horizons,
            "holdout_state": "cancelled" if cancelled() else "evaluated",
            "cross_horizon": []
            if cancelled()
            else _compare_fixed(plan, seal, windows, market, sessions, instruments, evidence, financials),
        }
        store.publish_experiment_record(run_id, "trials", result)
        return result
