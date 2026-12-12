"""Durable model inputs shared by queue admission and worker execution."""

from finance_quant.alpha_lab.artifacts import TRAIN_SELECTION, candidate_rows, checkpoint, folder, read
from finance_quant.alpha_lab.config import Plan
from finance_quant.alpha_lab.data import version_for
from finance_quant.alpha_lab.selection import selection_basis
from finance_quant.checksums import canonical_json_sha256, file_sha256


def load_model(runs_root, identifier):
    path = folder(runs_root, identifier)
    model = read(path / "model.json")
    if model.get("id", identifier) != identifier:
        raise ValueError("模型标识与归档目录不一致")
    return path, model


def model_binding(path, model):
    # Exclude mutable backfill reports and progress. A subsequent successful
    # validation must not invalidate a queued portfolio or continued training.
    return canonical_json_sha256(
        {
            "id": path.name,
            **{
                key: model.get(key)
                for key in (
                    "plan",
                    "snapshot",
                    "checkpoint_sha256",
                    "context_sha256",
                    "selection_policy",
                    "selection_source",
                    "selection_sha256",
                    "scoring_version",
                    "selected_ids",
                )
            },
        }
    )


def check_model_binding(path, model, execution):
    # Already queued jobs from older releases have no digest.
    if "model_binding" in execution and model_binding(path, model) != execution["model_binding"]:
        raise ValueError("模型、冻结名单或回测口径在提交后发生变化，请重新提交")


def parent_binding(path, model):
    checkpoint(path, model)
    return {
        "model_binding": model_binding(path, model),
        "candidate_sha256": file_sha256(path / "candidates.sqlite3"),
    }


def _verified_picks(path, model):
    seal = read(path / "selection-freeze.json")
    payload = seal["selection"]
    plan = Plan.model_validate(model["plan"])
    expected = selection_basis(plan, model["snapshot"], model.get("selection_source") or path.name)
    if "scoring_version" not in model:
        expected.pop("scoring_version")  # Original train-only-v1 seals predate this field.
    if (
        seal["basis"] != expected
        or seal["sha256"] != model.get("selection_sha256")
        or canonical_json_sha256(payload) != seal["sha256"]
        or [pick["formula_id"] for pick in payload["picks"]] != model["selected_ids"]
    ):
        raise ValueError("冻结名单、模型计划或选优摘要不一致")
    return {pick["formula_id"]: pick for pick in payload["picks"]}


def bound_candidates(path, model, identifiers):
    train_only = model.get("selection_policy") == TRAIN_SELECTION
    picks = _verified_picks(path, model) if train_only else None
    if picks is not None and not set(identifiers) <= picks.keys():
        raise ValueError("只接受训练段冻结名单内的公式")
    rows = candidate_rows(path, identifiers, train_selection=train_only)
    pairs = []
    for row in rows:
        version = version_for(row["expression"], model["plan"]["data"]["fields"])
        if version.id != row["formula_id"]:
            raise ValueError("候选公式与归档标识不一致")
        if picks is not None:
            pick = picks[version.id]
            if pick["expression"] != row["expression"] or pick["goal"] != row["selected_goal"]:
                raise ValueError("候选档案与冻结名单不一致")
        pairs.append((row, version))
    return pairs


def validate_portfolio(path, model, requested):
    first, last = Plan.model_validate(model["plan"]).periods.holdout
    if requested.dates[0] < first or requested.dates[1] > last:
        raise ValueError(f"组合回测须位于模型留出期内（{first} 至 {last}）")
    return bound_candidates(path, model, requested.candidate_ids)
