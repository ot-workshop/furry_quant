"""Train the conditioned policy and score the complete candidate archive."""

import shutil
from contextlib import closing
from hashlib import sha256
from time import monotonic

from finance_quant.alpha_lab.artifacts import (
    SCORING_VERSION,
    TRAIN_SELECTION,
    checkpoint,
    create_archive,
    folder,
    write,
)
from finance_quant.alpha_lab.config import GOALS, PROFILE, UPSTREAM, Plan
from finance_quant.alpha_lab.data import (
    context_panel,
    fundamentals,
    load_data,
    snapshot_result_store,
)
from finance_quant.alpha_lab.inputs import check_model_binding, load_model
from finance_quant.alpha_lab.policy import rewards, run_policy
from finance_quant.alpha_lab.resources import publish_model
from finance_quant.alpha_lab.scoring import (
    Scorer,
    build_scorer,
    interval,
    native_validation_account,
    rank_ic,
    score_statistics,
    signal_coverage,
)
from finance_quant.alpha_lab.selection import freeze_candidates, validate_frozen_candidates
from finance_quant.checksums import file_sha256

# Keep the original import surface for existing scripts and saved-model tools.
__all__ = [
    "Scorer",
    "build_scorer",
    "evaluate_archive",
    "execute_training",
    "interval",
    "native_validation_account",
    "rank_ic",
    "rewards",
    "score_statistics",
    "signal_coverage",
    "training_anchors",
]


def training_anchors(options, train):
    left, right = train
    last_anchor = right - options.episode_sessions
    if left > last_anchor or left < options.lookback + 1:
        raise ValueError("训练区间或预热行情不足以容纳评分窗口和上下文")
    anchors = sorted({left + (last_anchor - left) * i // max(1, options.anchors - 1) for i in range(options.anchors)})
    return anchors


def evaluate_archive(
    context, root, archive, scorer, train, validation, snapshot, make_validation, timings, *, source=None
):
    """Never construct a validation scorer until the complete training choice is sealed."""
    start = monotonic()
    plan = scorer.plan
    seal = freeze_candidates(context, root, archive, scorer, plan, train, snapshot, source_model=source)
    timings["selection_seconds"] = monotonic() - start
    timings["validation_seconds"] = 0.0
    if not seal or not seal["selection"]["picks"]:
        return seal, {}, {}, seal is None
    start = monotonic()
    reports, failures, stopped = validate_frozen_candidates(
        context, root, archive, make_validation(), plan, validation, task_id=context.identifier
    )
    timings["validation_seconds"] = monotonic() - start
    return seal, reports, failures, stopped


def execute_training(context, execution):
    begin = monotonic()
    context.stage("prepare", "读取冻结行情和财务数据", 0)
    plan = Plan.model_validate(execution["plan"])
    root = folder(context.runs_root, context.identifier)
    root.mkdir(parents=True, exist_ok=True)
    parent, previous = load_model(context.runs_root, plan.parent) if plan.parent else (None, {})
    if parent:
        check_model_binding(parent, previous, execution)
    saved = checkpoint(parent, previous) if parent else None
    frozen, sessions, instruments, binding, config = load_data(context.data_root, root, plan, execution["snapshot"])
    train, validation = (interval(sessions, getattr(plan.periods, key)) for key in ("train", "validation"))
    financial = fundamentals(plan, binding)
    context.stage("prepare", "构建训练窗口与模型上下文", 0)
    store = snapshot_result_store(context, frozen, plan)
    scorer = build_scorer(plan, frozen, sessions, instruments, financial, config, store, through=train[-1])
    options = plan.training
    anchors = training_anchors(options, train)
    panels = context_panel(
        scorer.evaluator, plan.data.fields, [a - 1 for a in anchors], options.lookback, options.context_tokens
    )
    context_digest = sha256(panels.tobytes()).hexdigest()
    if previous.get("context_sha256") and previous["context_sha256"] != context_digest:
        raise ValueError("续训的上下文摘要与父模型不一致")
    state = {"stage": "training", "updates": 0, "target": options.updates, "batches": []}
    started = monotonic()
    model_path = root / "checkpoint.pt"
    archive_path = root / "candidates.sqlite3"
    if parent:
        shutil.copyfile(parent / "candidates.sqlite3", archive_path)
        if "candidate_sha256" in execution and file_sha256(archive_path) != execution["candidate_sha256"]:
            raise ValueError("父模型候选档案在提交后发生变化，请重新提交")
    timings = {"preparation_seconds": started - begin}
    with closing(create_archive(archive_path, train_selection=True)) as archive, archive:
        runtime, updates, cancelled = run_policy(
            context, root, plan, saved, scorer, train, anchors, panels, archive, state
        )
        timings.update(model_seconds=monotonic() - started, selection_seconds=0.0, validation_seconds=0.0)
        seal, reports, failures = None, {}, {}
        if not cancelled:
            seal, reports, failures, cancelled = evaluate_archive(
                context,
                root,
                archive,
                scorer,
                train,
                validation,
                execution["snapshot"],
                lambda: build_scorer(
                    plan, frozen, sessions, instruments, financial, config, store, through=validation[-1]
                ),
                timings,
            )
        count = archive.execute("SELECT count(*) FROM candidates").fetchone()[0]
    if cancelled and not model_path.exists() and saved:
        shutil.copyfile(saved, model_path)
    counts = dict.fromkeys(GOALS, 0)
    picks = seal["selection"]["picks"] if seal is not None else []
    for pick in picks:
        counts[pick["goal"]] += 1
    state["stage"] = "paused" if cancelled else "published"
    write(root / "progress.json", state)
    publish_model(
        root,
        {
            "id": context.identifier,
            "name": plan.name,
            "source": "trained",
            "status": state["stage"],
            "profile": PROFILE,
            "upstream": UPSTREAM,
            "snapshot": execution["snapshot"],
            "dataset_id": getattr(store, "dataset_id", None),
            "plan": plan.model_dump(mode="json"),
            "runtime": {
                **runtime,
                **timings,
                "total_seconds": monotonic() - begin,
                "updates": updates,
                "training_seconds": monotonic() - started,
            },
            "checkpoint_sha256": file_sha256(model_path) if model_path.exists() else None,
            "candidate_count": count,
            "preflight": execution.get("preflight"),
            "selection_eligible": seal["selection"]["eligible"] if seal else None,
            "selected_ids": [pick["formula_id"] for pick in picks],
            "validation_runs": reports,
            "validation_failures": failures,
            "selection_policy": TRAIN_SELECTION,
            "scoring_version": SCORING_VERSION,
            "selection_sha256": seal["sha256"] if seal is not None else None,
            "portfolio_years": [],
            "selection_counts": counts,
            "context_sha256": context_digest,
        },
        store,
        picks,
    )
    return {"alpha_lab_model": context.identifier, "dataset_id": getattr(store, "dataset_id", None)}, cancelled
