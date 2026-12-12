"""Queue AlphaLab jobs with client request identity separate from immutable execution inputs."""

from finance_quant.alpha_lab.config import (
    DEFAULT_TURNOVER_PENALTY,
    PORTFOLIO,
    RESELECT,
    TRAIN,
    VALIDATION,
    CandidateValidation,
    Plan,
    Portfolio,
)
from finance_quant.alpha_lab.data import pin, version_for
from finance_quant.alpha_lab.inputs import load_model, model_binding, parent_binding, validate_portfolio
from finance_quant.alpha_lab.preflight import inspect_training
from finance_quant.alpha_lab.reselection import prepare_reselection
from finance_quant.alpha_lab.validation import validation_candidates
from finance_quant.application.alpha_search_model import _model_python
from finance_quant.persistence.maintenance import MaintenanceBusy, write_gate
from finance_quant.task_contracts import TaskConflict


def _training(service, document):
    plan = Plan.model_validate(document)
    vocabulary_provided = "vocabulary" in plan.training.model_fields_set
    if not plan.parent and not vocabulary_provided:
        plan.training.vocabulary = "constants-v1"
    if not plan.parent and "turnover_penalty" not in plan.reward.model_fields_set:
        plan.reward.turnover_penalty = DEFAULT_TURNOVER_PENALTY
    plan, snapshot = pin(service.data_root, plan)
    if _model_python(plan.training.device) is None:
        raise ValueError("当前设备的训练环境未配置")
    for formula in plan.seeds:
        version_for(formula, plan.data.fields)
    pins = {}
    if plan.parent:
        parent_path, parent = load_model(service.runs_root, plan.parent)
        pins = parent_binding(parent_path, parent)
        original = Plan.model_validate(parent["plan"])
        if not vocabulary_provided:
            plan.training.vocabulary = original.training.vocabulary
        same_training = original.training.model_dump(exclude={"updates"}) == plan.training.model_dump(
            exclude={"updates"}
        )
        if not (
            same_training
            and original.architecture == plan.architecture
            and original.reward == plan.reward
            and original.data == plan.data
            and original.backtest == plan.backtest
            and original.periods == plan.periods
            and parent["snapshot"] == snapshot
        ):
            raise ValueError("续训须沿用父模型的网络、数据、奖励、回测口径与随机设置")
    return {"name": plan.name, "formula_action": TRAIN}, {
        **pins,
        "mode": TRAIN,
        "plan": plan.model_dump(mode="json"),
        "snapshot": snapshot,
    }


def training_preflight(service, document):
    _, execution = _training(service, document)
    return inspect_training(service, execution)


def _prepare(service, mode, document, model_id):
    if mode == TRAIN:
        request, execution = _training(service, document)
        execution["preflight"] = inspect_training(service, execution)
        return request, execution
    if mode == RESELECT and model_id:
        resolved = prepare_reselection(service.runs_root, model_id, document)
        return {"name": resolved["name"], "formula_action": mode, "model_id": model_id}, {"mode": mode, **resolved}
    if mode == PORTFOLIO:
        portfolio = Portfolio.model_validate(document)
        path, model = load_model(service.runs_root, portfolio.model_id)
        validate_portfolio(path, model, portfolio)
        return {"name": f"{model['name']} · 组合回测", "formula_action": mode, "model_id": portfolio.model_id}, {
            "mode": mode,
            "model_binding": model_binding(path, model),
            "portfolio": portfolio.model_dump(mode="json"),
        }
    if mode != VALIDATION or not model_id:
        raise ValueError("无效的工作台任务")
    request = CandidateValidation.model_validate(document)
    path, model = load_model(service.runs_root, model_id)
    Plan.model_validate(model["plan"])
    if not model.get("snapshot"):
        raise ValueError("该模型没有可复用的冻结行情版本")
    validation_candidates(path, model, request.candidate_ids)
    requested = {"model_id": model_id, "candidate_ids": request.candidate_ids}
    return {"name": f"{model['name']} · 单因子 Qlib 补跑", "formula_action": mode, **requested}, {
        "mode": mode,
        **requested,
        "model_binding": model_binding(path, model),
        "plan": model["plan"],
        "snapshot": model["snapshot"],
    }


def submit_alpha_lab(service, mode, document, key, *, model_id=None):
    submission = {"mode": mode, "model_id": model_id, "document": document}
    # Resolve retries before opening mutable catalogs. PgTaskStore.create repeats
    # the comparison under its submission lock to handle concurrent requests.
    existing = service.store.find_research_replay(submission, key)
    if existing is not None:
        return existing
    try:
        with write_gate(service.store.engine) as connection:
            request, execution = _prepare(service, mode, document, model_id)
            with connection.begin():
                return service.store.create(request, execution, key, connection=connection, submission=submission)
    except MaintenanceBusy as error:
        raise TaskConflict(str(error)) from error
