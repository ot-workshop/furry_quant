"""Seal a pool on training evidence, then test that fixed pool on later data."""

import numpy as np

from finance_quant.alpha_lab.artifacts import SCORING_VERSION, TRAIN_SELECTION, read, write
from finance_quant.alpha_lab.config import GOALS
from finance_quant.alpha_lab.data import version_for
from finance_quant.checksums import canonical_json_sha256
from finance_quant.data.benchmarks import ensure_series
from finance_quant.research.evaluation import daily_rank_correlations


def correlation(first, second):
    minimum = min(50, max(3, first.shape[1] // 2))
    daily, counts = daily_rank_correlations(first, second, minimum)
    good = np.isfinite(daily)
    if (counts >= minimum).mean() < 0.8 or not good.any():
        return 1.0
    return float(np.mean(np.abs(daily[good])))


def _passes_selection(stats, settings):
    return (
        stats is not None
        and stats["invested"] >= settings.minimum_invested
        and (settings.minimum_net is None or stats["net"] >= settings.minimum_net)
    )


def selection_basis(plan, snapshot, source_model):
    return {
        "policy": TRAIN_SELECTION,
        "scoring_version": SCORING_VERSION,
        "source_model": source_model,
        "snapshot": snapshot,
        "fields": plan.data.fields,
        "codes": plan.data.codes,
        "financial_version": plan.data.financial_version,
        "train_dates": [str(day) for day in plan.periods.train],
        "selection": plan.selection.model_dump(mode="json"),
        "backtest": plan.backtest.model_dump(mode="json"),
        "risk_free_rate": plan.reward.risk_free_rate,
    }


def freeze_candidates(context, path, archive, scorer, plan, train, snapshot, *, source_model=None):
    """Read formula identities only. Every selection decision uses the training interval."""
    seal_path = path / "selection-freeze.json"
    basis = selection_basis(plan, snapshot, source_model or context.identifier)
    if seal_path.exists():
        saved = read(seal_path)
        if saved["basis"] != basis or saved["sha256"] != canonical_json_sha256(saved["selection"]):
            raise ValueError("冻结名单与训练选优口径或摘要不一致")
        return saved

    records = archive.execute("SELECT formula_id,expression FROM candidates ORDER BY formula_id").fetchall()
    archive.execute(
        "UPDATE candidates SET training_rank_ic=NULL,training_rank_ic_days=NULL,training_rank_ic_observations=NULL,"
        "validation_net=NULL,validation_rank_ic=NULL,"
        "turnover=NULL,sharpe=NULL,volatility=NULL,drawdown=NULL,average_invested=NULL,selected_goal=NULL,"
        "selection_net=NULL,selection_sharpe=NULL,selection_volatility=NULL,selection_drawdown=NULL,selection_order=NULL"
    )
    eligible = {}
    for index, (identifier, expression) in enumerate(records, 1):
        if index == 1 or index % 128 == 0:
            context.stage("evaluation", f"训练段重评候选 {index} / {len(records)}", 2)
            if context.store.alpha_search_stop_requested(context.identifier):
                archive.commit()
                return None
        version = version_for(expression, plan.data.fields)
        if identifier != version.id:
            raise ValueError("候选表达式与归档标识不一致")
        stats = scorer.measure(version, *train, selection=True)
        if not _passes_selection(stats, plan.selection):
            continue
        ic = scorer.ic_summary(version.expression, *train)
        archive.execute(
            "UPDATE candidates SET selection_net=?,selection_sharpe=?,selection_volatility=?,selection_drawdown=?,"
            "training_rank_ic=?,training_rank_ic_days=?,training_rank_ic_observations=? WHERE formula_id=?",
            (*(stats[key] for key in ("net", *GOALS)), ic.mean, ic.days, ic.observations, identifier),
        )
        eligible[identifier] = (expression, version, stats, ic)

    picks, selected = [], set()
    signals: list[np.ndarray] = []
    for goal in GOALS:
        limit = plan.selection.picks.get(goal, 0)
        direction = 1 if goal == "volatility" else -1
        ordered = sorted(
            eligible,
            key=lambda identifier: (
                direction * eligible[identifier][2][goal],
                -eligible[identifier][2]["net"],
                identifier,
            ),
        )
        count = 0
        for identifier in ordered:
            if count >= limit:
                break
            if identifier in selected:
                continue
            if context.store.alpha_search_stop_requested(context.identifier):
                archive.commit()
                return None
            expression, version, stats, ic = eligible[identifier]
            predicted = scorer.predictions(version.expression, *train)
            if any(correlation(predicted, prior) >= plan.selection.max_correlation for prior in signals):
                continue
            native, run_id = scorer.native(version, *train, report=False)
            if not _passes_selection(native, plan.selection):
                continue
            picks.append(
                {
                    "formula_id": identifier,
                    "expression": expression,
                    "goal": goal,
                    "rank_ic": ic.mean,
                    "rank_ic_days": ic.days,
                    "rank_ic_observations": ic.observations,
                    "training_score": stats,
                    "training_qlib": native,
                    "training_run_id": run_id,
                }
            )
            selected.add(identifier)
            signals.append(predicted)
            count += 1
    archive.executemany(
        "UPDATE candidates SET selected_goal=?,selection_order=? WHERE formula_id=?",
        ((pick["goal"], index, pick["formula_id"]) for index, pick in enumerate(picks)),
    )
    archive.commit()
    payload = {"considered": len(records), "eligible": len(eligible), "picks": picks}
    seal = {"basis": basis, "selection": payload, "sha256": canonical_json_sha256(payload)}
    write(seal_path, seal)
    return seal


def validate_frozen_candidates(context, path, archive, scorer, plan, validation, *, task_id=None):
    """The sealed IDs are the only Qlib validation inputs. Failures keep their slots."""
    seal = read(path / "selection-freeze.json")
    payload = seal["selection"]
    if seal["sha256"] != canonical_json_sha256(payload):
        raise ValueError("冻结名单摘要不一致")
    picks = payload["picks"]
    archive_ids = [
        row[0]
        for row in archive.execute(
            "SELECT formula_id FROM candidates WHERE selected_goal IS NOT NULL ORDER BY selection_order"
        )
    ]
    if archive_ids != [pick["formula_id"] for pick in picks]:
        raise ValueError("候选档案与冻结名单不一致")
    runs, failures = {}, {}
    benchmark_issue = None
    if picks and (code := plan.backtest.benchmark):
        left, right = validation
        context.stage("evaluation", f"检查验证报告基准 {code}", 2)
        try:
            ensure_series(code, scorer.sessions[left : right + 1])
        except ValueError as error:
            benchmark_issue = f"验证报告基准 {code} 不可用。{error}"
    stopped = False
    for index, pick in enumerate(picks, 1):
        if context.store.alpha_search_stop_requested(context.identifier):
            stopped = True
            break
        context.stage("evaluation", f"验证冻结公式 {index} / {len(picks)}", 2)
        identifier = pick["formula_id"]
        version = version_for(pick["expression"], plan.data.fields)
        ic = scorer.ic(version.expression, *validation)
        archive.execute("UPDATE candidates SET validation_rank_ic=? WHERE formula_id=?", (ic, identifier))
        if benchmark_issue:
            failures[identifier] = benchmark_issue
            continue
        source = {"kind": "candidate_validation", "model_id": context.identifier, "formula_id": identifier}
        if task_id is not None:
            source["task_id"] = task_id
        try:
            stats, run_id = scorer.native(version, *validation, formula_source=source)
        except (ValueError, FileNotFoundError) as error:
            failures[identifier] = str(error)
            continue
        if run_id:
            runs[identifier] = run_id
        if stats is None:
            failures[identifier] = "验证段缺少有效的成交或收益序列"
            continue
        archive.execute(
            "UPDATE candidates SET validation_net=?,turnover=?,sharpe=?,volatility=?,drawdown=?,"
            "average_invested=? WHERE formula_id=?",
            (*(stats[key] for key in ("net", "turnover", *GOALS, "invested")), identifier),
        )
    archive.commit()
    return runs, failures, stopped
