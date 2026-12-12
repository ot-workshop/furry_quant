"""The conditioned AlphaGPT workbench HTTP contract."""

import re
import sqlite3
from datetime import date
from typing import Literal

import pandas as pd
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from finance_quant.alpha_lab.artifacts import (
    TRAIN_SELECTION,
    artifact_root,
    candidate_rows,
    candidates,
    checkpoint,
    folder,
    read,
)
from finance_quant.alpha_lab.config import (
    DEFAULT_TURNOVER_PENALTY,
    PORTFOLIO,
    TRAIN,
    VALIDATION,
    CandidateValidation,
    Plan,
    Portfolio,
)
from finance_quant.alpha_lab.data import pin, version_for
from finance_quant.alpha_lab.factor_analysis import analysis_evidence, explain_candidate
from finance_quant.alpha_lab.feasibility import candidate_feasibility
from finance_quant.alpha_lab.task_info import add_progress
from finance_quant.alpha_lab.validation import validation_candidates
from finance_quant.application.alpha_search_model import _model_python
from finance_quant.application.formula_drafts import DraftError, FormulaDraftInference
from finance_quant.application.research_requests import financial_summary, snapshot_registry
from finance_quant.research.alpha_formula_grammar import NUMERIC_CONSTANTS
from finance_quant.research.factor_expression import FIELDS
from finance_quant.task_contracts import TaskConflict
from finance_quant.web.artifacts import ArtifactReader
from finance_quant.web.client_connection import while_connected
from finance_quant.web.write_requests import research_json, research_write_gate


def alpha_lab_router(service, inference: FormulaDraftInference | None = None, *, result_store):
    router = APIRouter(prefix="/api/v1/alpha-lab")
    engine = getattr(service.store, "engine", None)
    artifacts = ArtifactReader(result_store)

    def model_dir(identifier):
        try:
            path = folder(service.runs_root, identifier)
            return path, read(path / "model.json")
        except FileNotFoundError:
            raise HTTPException(404, "训练模型尚未发布或不存在") from None

    def task(identifier):
        try:
            record = service.store.get(identifier, private=True)
        except FileNotFoundError:
            raise HTTPException(404, "任务不存在") from None
        if record["execution"]["mode"] not in (TRAIN, PORTFOLIO, VALIDATION):
            raise HTTPException(404, "任务不属于新版因子工作台")
        return record

    @router.get("/options")
    def options():
        snapshots = []
        for identifier, (_, _, _, manifest) in snapshot_registry(service.data_root).items():
            if manifest.get("universe_type", "fixed_user_selection") == "fixed_user_selection":
                snapshots.append(
                    {k: manifest[k] for k in ("codes", "benchmark")}
                    | {k: pd.Timestamp(str(manifest[k])).strftime("%Y-%m-%d") for k in ("start", "end")}
                    | {"id": identifier, "is_synthetic": bool(manifest.get("is_synthetic"))}
                )
        snapshots.sort(key=lambda row: (row["is_synthetic"], -len(row["codes"]), row["id"]))
        summary = financial_summary(service.data_root)
        preset = Plan.model_validate(
            {
                "data": {"snapshot_id": snapshots[0]["id"] if snapshots else "unselected"},
                "training": {"vocabulary": "constants-v1"},
                "reward": {"turnover_penalty": DEFAULT_TURNOVER_PENALTY},
                "periods": {
                    "train": [date(2020, 1, 3), date(2024, 12, 31)],
                    "validation": [date(2025, 1, 7), date(2026, 1, 5)],
                    "holdout": [date(2026, 1, 9), date(2026, 10, 30)],
                },
            }
        )
        defaults = preset.model_dump(mode="json")
        if not snapshots:
            defaults["data"]["snapshot_id"] = ""
        return {
            "fields": list(FIELDS),
            "numeric_constants": NUMERIC_CONSTANTS,
            "defaults": defaults,
            "snapshots": snapshots,
            "financial_version": summary["version"] if summary else None,
            "devices": {device: _model_python(device) is not None for device in ("cpu", "cuda")},
        }

    @router.get("/models")
    def models():
        jobs = service.store.conditioned_alpha_jobs() if engine is not None else []
        for job in jobs:
            add_progress(job, service.runs_root)
        created = {job["id"]: job["created_at"] for job in jobs}
        items = [read(p) for p in artifact_root(service.runs_root).glob("*/model.json")]
        items.sort(key=lambda item: (created.get(item["id"], ""), item["name"]), reverse=True)
        return {"items": items, "tasks": jobs}

    @router.get("/models/{identifier}")
    def model(identifier: str):
        return model_dir(identifier)[1]

    @router.get("/models/{identifier}/progress")
    def progress(identifier: str):
        path = folder(service.runs_root, identifier)
        try:
            return read(path / "progress.json")
        except FileNotFoundError:
            return {"stage": "pending", "updates": 0, "batches": []}

    @router.get("/models/{identifier}/candidates")
    def list_candidates(
        identifier: str,
        goal: Literal["net", "sharpe", "volatility", "drawdown"] = "net",
        offset: int = Query(0, ge=0),
        limit: int = Query(30, ge=1, le=100),
        selected: bool = False,
        search: str = Query("", max_length=200),
    ):
        path, model = model_dir(identifier)
        return candidates(
            path,
            goal=goal,
            offset=offset,
            limit=limit,
            selected=selected,
            search=search,
            train_selection=model.get("selection_policy") == TRAIN_SELECTION,
        )

    @router.get("/analysis/status")
    def analysis_status():
        return {"available": inference is not None}

    def scoped_candidate(identifier, formula_id, *, validation=False):
        if not re.fullmatch(r"formula-[a-f0-9]{64}", formula_id):
            raise HTTPException(404, "候选公式不存在")
        path, model = model_dir(identifier)
        train_selection = model.get("selection_policy") == TRAIN_SELECTION
        if validation and train_selection and formula_id not in model["selected_ids"]:
            raise HTTPException(409, "该公式未进入冻结名单，验证段不评估")
        try:
            (row,) = candidate_rows(path, (formula_id,), train_selection=train_selection)
            version = version_for(row["expression"], model["plan"]["data"]["fields"])
            if version.id != formula_id:
                raise ValueError("公式与已保存的标识不一致")
        except (FileNotFoundError, ValueError):
            raise HTTPException(404, "候选公式不存在或未通过验证") from None
        return model, row, version

    @router.get("/models/{identifier}/candidates/{formula_id}")
    def candidate(identifier: str, formula_id: str):
        _, row, _ = scoped_candidate(identifier, formula_id)
        return row

    def validation_account(run_id):
        try:
            return artifacts.get("backtests", run_id)
        except HTTPException as error:
            if error.status_code not in (404, 409):
                raise
            return None

    @router.get("/models/{identifier}/candidates/{formula_id}/feasibility")
    def feasibility(identifier: str, formula_id: str):
        model, row, version = scoped_candidate(identifier, formula_id, validation=True)
        return candidate_feasibility(service.data_root, model, row, version, validation_account)

    @router.post("/models/{identifier}/candidates/{formula_id}/analysis")
    async def candidate_analysis(identifier: str, formula_id: str, request: Request):
        if await research_json(request) != {}:
            raise HTTPException(422, "因子分析使用已保存的候选证据")
        if inference is None:
            raise HTTPException(503, "大模型服务未配置，请在服务端配置模型地址、名称和 Key。")

        def evidence():
            model, row, version = scoped_candidate(identifier, formula_id, validation=True)
            report = candidate_feasibility(service.data_root, model, row, version, validation_account)
            return analysis_evidence(model, row, version, report)

        scoped = await run_in_threadpool(evidence)
        try:
            result = await while_connected(request.receive, explain_candidate(inference, scoped))
        except DraftError as error:
            raise HTTPException(error.status, str(error)) from None
        return result if result is not None else Response(status_code=204)

    @router.get("/models/{identifier}/portfolios/{year}")
    def archived_portfolio(identifier: str, year: Literal["2024", "2026"]):
        path, _ = model_dir(identifier)
        try:
            return read(path / f"portfolio-{year}.json")
        except FileNotFoundError:
            raise HTTPException(404, "该区间未导入组合回测") from None

    @router.get("/tasks/{identifier}")
    def status(identifier: str):
        item = task(identifier)
        execution = item.pop("execution")
        if execution["mode"] == VALIDATION:
            try:
                path, model = model_dir(execution["model_id"])
                rows = candidate_rows(
                    path, execution["candidate_ids"], train_selection=model.get("selection_policy") == TRAIN_SELECTION
                )
                item["expressions"] = {row["formula_id"]: row["expression"] for row in rows}
            except (ValueError, sqlite3.Error, HTTPException):
                # The receipt and original result links remain usable without the candidate archive.
                pass
        return add_progress(item, service.runs_root)

    @router.get("/tasks/{identifier}/plan")
    def training_plan(identifier: str):
        execution = task(identifier)["execution"]
        if execution["mode"] != TRAIN:
            raise HTTPException(404, "这不是训练任务")
        return Plan.model_validate(execution["plan"]).model_dump(mode="json")

    @router.get("/models/{identifier}/validation-tasks")
    def validation_tasks(identifier: str):
        model_dir(identifier)
        return {"items": service.store.candidate_validation_jobs(identifier) if engine is not None else []}

    @router.get("/portfolios/{identifier}")
    def portfolio(identifier: str):
        try:
            return read(folder(service.runs_root, identifier) / "portfolio.json")
        except FileNotFoundError:
            task(identifier)
            raise HTTPException(404, "组合回测尚未发布") from None

    async def submit(http_request, verify):
        document = await research_json(http_request)
        if engine is None:
            raise HTTPException(503, "该实例未连接任务数据库")
        key = http_request.headers.get("idempotency-key", "")

        def perform():
            request, execution = verify(document)
            with research_write_gate(engine) as connection, connection.begin():
                return service.store.create(request, execution, key, connection=connection)

        try:
            return await run_in_threadpool(perform)
        except ValidationError as error:
            raise HTTPException(422, "；".join(str(item["msg"]) for item in error.errors())) from None
        except TaskConflict as error:
            raise HTTPException(409, str(error)) from None
        except (ValueError, FileNotFoundError, OSError) as error:
            raise HTTPException(422, str(error)) from None
        except SQLAlchemyError:
            raise HTTPException(503, "任务数据库暂不可写") from None

    @router.post("/train", status_code=202)
    async def train(http_request: Request):
        def verify(document):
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
            if plan.parent:
                parent_path, parent = model_dir(plan.parent)
                checkpoint(parent_path, parent)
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
                "mode": TRAIN,
                "plan": plan.model_dump(mode="json"),
                "snapshot": snapshot,
            }

        return await submit(http_request, verify)

    @router.post("/portfolios", status_code=202)
    async def build_portfolio(http_request: Request):
        def verify(document):
            plan = Portfolio.model_validate(document)
            path, model = model_dir(plan.model_id)
            train_selection = model.get("selection_policy") == TRAIN_SELECTION
            if train_selection and not set(plan.candidate_ids) <= set(model["selected_ids"]):
                raise ValueError("组合只接受冻结名单内的公式")
            candidate_rows(path, plan.candidate_ids, train_selection=train_selection)
            frozen = Plan.model_validate(model["plan"])
            if plan.dates[0] < frozen.periods.holdout[0]:
                raise ValueError("新组合回测须从所选模型的留出期开始")
            return {"name": f"{model['name']} · 组合回测", "formula_action": PORTFOLIO, "model_id": plan.model_id}, {
                "mode": PORTFOLIO,
                "portfolio": plan.model_dump(mode="json"),
            }

        return await submit(http_request, verify)

    @router.post("/models/{identifier}/validation-tasks", status_code=202)
    async def start_validation(identifier: str, http_request: Request):
        def verify(document):
            request = CandidateValidation.model_validate(document)
            path, model = model_dir(identifier)
            Plan.model_validate(model["plan"])
            if not model.get("snapshot"):
                raise ValueError("该模型没有可复用的冻结行情版本")
            validation_candidates(path, model, request.candidate_ids)
            requested = {"model_id": identifier, "candidate_ids": request.candidate_ids}
            return {"name": f"{model['name']} · 单因子 Qlib 补跑", "formula_action": VALIDATION, **requested}, {
                "mode": VALIDATION,
                **requested,
                "plan": model["plan"],
                "snapshot": model["snapshot"],
            }

        return await submit(http_request, verify)

    @router.post("/tasks/{identifier}/pause")
    async def pause(identifier: str, http_request: Request):
        await research_json(http_request)
        task_item = task(identifier)
        if task_item["execution"]["mode"] != TRAIN:
            raise HTTPException(409, "只能暂停训练任务")

        def perform():
            with research_write_gate(engine) as connection:
                return service.store.stop_alpha_search(identifier, connection, mode=TRAIN)

        return await run_in_threadpool(perform)

    return router
