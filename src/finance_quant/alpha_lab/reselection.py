"""Archive-only selection. Training inputs are pinned without opening model weights."""

import shutil
from collections import Counter
from contextlib import closing
from time import monotonic

from filelock import FileLock

from finance_quant.alpha_lab.artifacts import TRAIN_SELECTION, create_archive, folder, read
from finance_quant.alpha_lab.config import Plan, Reselection, Selection
from finance_quant.alpha_lab.data import fundamentals, load_data, snapshot_result_store
from finance_quant.alpha_lab.inputs import check_model_binding, load_model, model_binding
from finance_quant.alpha_lab.resources import publish_model
from finance_quant.alpha_lab.scoring import build_scorer, interval
from finance_quant.alpha_lab.training import evaluate_archive
from finance_quant.checksums import file_sha256


def prepare_reselection(runs, source_id, document):
    settings = Reselection.model_validate(document)
    source, original = load_model(runs, source_id)
    if (
        original.get("status") not in ("published", "succeeded")
        or not original.get("snapshot")
        or not original.get("candidate_count")
    ):
        raise ValueError("只能重选已有冻结行情和候选档案的已发布模型")
    plan = Plan.model_validate(original["plan"])
    if settings.selection is not None:
        plan.selection = Selection.model_validate(
            {
                **plan.selection.model_dump(),
                **settings.selection.model_dump(exclude_unset=True),
            }
        )
    return {
        "model_id": source_id,
        "model_binding": model_binding(source, original),
        "candidate_sha256": file_sha256(source / "candidates.sqlite3"),
        "plan": plan.model_dump(mode="json"),
        "snapshot": original["snapshot"],
        "name": f"{original['name']} · 训练段重选",
    }


def execute_reselection(context, execution):
    start = monotonic()
    source_id, identifier = execution["model_id"], context.identifier
    source, original = load_model(context.runs_root, source_id)
    check_model_binding(source, original, execution)
    target = folder(context.runs_root, identifier)
    if source == target:
        raise ValueError("重选结果须使用独立的归档标识")
    plan = Plan.model_validate(execution["plan"])
    snapshot = execution["snapshot"]
    target.mkdir(parents=True, exist_ok=True)
    with FileLock(target / ".reselect.lock", timeout=0):
        model_path = target / "model.json"
        if model_path.exists():
            previous = read(model_path)
            if (
                previous.get("selection_source") != source_id
                or previous.get("selection_policy") != TRAIN_SELECTION
                or previous.get("source_sha256") != execution["candidate_sha256"]
                or previous.get("plan") != execution["plan"]
            ):
                raise ValueError("归档标识已被其他任务使用")
            return previous
        context.stage("prepare", "核对原始候选、行情与财务版本", 0)
        archive_path = target / "candidates.sqlite3"
        if archive_path.exists() or (target / "checkpoint.pt").exists() or (target / "selection-freeze.json").exists():
            raise ValueError("该标识已有未完成的归档，请使用新标识")
        copying = archive_path.with_suffix(".copying")
        shutil.copyfile(source / "candidates.sqlite3", copying)
        if file_sha256(copying) != execution["candidate_sha256"]:
            raise ValueError("候选档案在提交后发生变化，请重新提交")
        copying.replace(archive_path)
        frozen, sessions, instruments, binding, config = load_data(context.data_root, target, plan, snapshot)
        train, validation = (interval(sessions, getattr(plan.periods, key)) for key in ("train", "validation"))
        store = snapshot_result_store(context, frozen, plan)
        financial = fundamentals(plan, binding)
        with closing(create_archive(archive_path, train_selection=True)) as archive:
            if archive.execute("SELECT count(*) FROM candidates").fetchone()[0] != original["candidate_count"]:
                raise ValueError("归档候选数量与原模型记录不一致")
            scorer = build_scorer(plan, frozen, sessions, instruments, financial, config, store, through=train[-1])
            timings = {"preparation_seconds": monotonic() - start}
            seal, reports, failures, stopped = evaluate_archive(
                context,
                target,
                archive,
                scorer,
                train,
                validation,
                snapshot,
                lambda: build_scorer(
                    plan, frozen, sessions, instruments, financial, config, store, through=validation[-1]
                ),
                timings,
                source=source_id,
            )
            if stopped:
                raise ValueError("重选已中止，未发布结果")
            picks = seal["selection"]["picks"]
        context.stage("publish", f"已冻结 {len(picks)} 条，验证完成 {len(reports)} 条", 3)
        result = {
            "id": identifier,
            "name": execution["name"],
            "source": "reselected",
            "status": "published",
            "profile": original.get("profile", "legacy"),
            "upstream": original.get("upstream", "unknown"),
            "runtime": original.get("runtime", {}),
            "reselection_runtime": {**timings, "total_seconds": monotonic() - start},
            "dataset_id": getattr(store, "dataset_id", None),
            "source_sha256": execution["candidate_sha256"],
            "plan": plan.model_dump(mode="json"),
            "snapshot": snapshot,
            "candidate_count": seal["selection"]["considered"],
            "selection_eligible": seal["selection"]["eligible"],
            "selected_ids": [pick["formula_id"] for pick in picks],
            "selection_counts": dict(Counter(pick["goal"] for pick in picks)),
            "selection_policy": TRAIN_SELECTION,
            "scoring_version": seal["basis"]["scoring_version"],
            "selection_sha256": seal["sha256"],
            "selection_source": source_id,
            "validation_runs": reports,
            "validation_failures": failures,
            "portfolio_years": [],
        }
        publish_model(target, result, store, picks)
        return result
