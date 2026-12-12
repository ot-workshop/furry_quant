"""Small task-center projections. Never expose the worker snapshot or private execution document."""

from finance_quant.alpha_lab.artifacts import folder, read
from finance_quant.alpha_lab.config import PORTFOLIO, TRAIN


def add_plan_summary(item, execution):
    if execution.get("mode") == PORTFOLIO and execution.get("portfolio"):
        plan = execution["portfolio"]
        item["portfolio_summary"] = {
            "dates": plan["dates"],
            "count": len(plan["candidate_ids"]),
            "variants": plan.get("variants", []),
        }
    if execution.get("mode") != TRAIN or not execution.get("plan"):
        return
    plan = execution["plan"]
    training = plan["training"]
    item["training_summary"] = {
        "snapshot_id": plan["data"]["snapshot_id"],
        "stock_count": len(plan["data"]["codes"]),
        "parent": plan.get("parent"),
        "vocabulary": training.get("vocabulary", "legacy"),
        **{key: training[key] for key in ("device", "batch_size", "updates")},
        **{key: plan["periods"][key] for key in ("train", "validation", "holdout")},
    }


def add_progress(item, root):
    summary = item.get("training_summary")
    if not summary:
        return item
    path = folder(root, item["id"])
    # These files are atomically replaced by the worker. A missing file is normal during preparation.
    for name in ("progress", "model"):
        try:
            record = read(path / f"{name}.json")
        except (OSError, ValueError):
            continue
        if name == "progress":
            summary.update(
                completed=record.get("updates", 0),
                target=record.get("target"),
                candidate_count=record.get("candidate_count", 0),
            )
        elif record.get("id") == item["id"]:
            summary.update(
                completed=record["runtime"]["updates"],
                candidate_count=record["candidate_count"],
                selected_count=len(record["selected_ids"]),
                checkpoint=bool(record.get("checkpoint_sha256")),
            )
    return item
