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
    folder,
    read,
)
from finance_quant.alpha_lab.config import (
    DEFAULT_TURNOVER_PENALTY,
    PORTFOLIO,
    RESELECT,
    TRAIN,
    VALIDATION,
    Plan,
)
from finance_quant.alpha_lab.data import version_for
from finance_quant.alpha_lab.evidence import candidate_evidence
from finance_quant.alpha_lab.factor_analysis import analysis_evidence, explain_candidate
from finance_quant.alpha_lab.feasibility import candidate_feasibility
from finance_quant.alpha_lab.inputs import load_model
from finance_quant.alpha_lab.task_info import add_progress
from finance_quant.application.alpha_lab_tasks import submit_alpha_lab, training_preflight
from finance_quant.application.alpha_search_model import _model_python
from finance_quant.application.alpha_search_queue import available_formula_fields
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
            return load_model(service.runs_root, identifier)
        except (FileNotFoundError, ValueError):
            raise HTTPException(404, "训练模型尚未发布或不存在") from None

    def task(identifier):
        try:
            record = service.store.get(identifier, private=True)
        except FileNotFoundError:
            raise HTTPException(404, "任务不存在") from None
        if record["execution"]["mode"] not in (TRAIN, PORTFOLIO, VALIDATION, RESELECT):
            raise HTTPException(404, "任务不属于新版因子工作台")
        return record

    @router.get("/options")
    def options():
        snapshots = []
        summary = financial_summary(service.data_root)
        for identifier, (market, _, _, manifest) in snapshot_registry(service.data_root).items():
            if manifest.get("universe_type", "fixed_user_selection") == "fixed_user_selection":
                snapshots.append(
                    {k: manifest[k] for k in ("codes", "benchmark")}
                    | {k: pd.Timestamp(str(manifest[k])).strftime("%Y-%m-%d") for k in ("start", "end")}
                    | {
                        "fields": available_formula_fields(market.columns, summary),
                        "id": identifier,
                        "is_synthetic": bool(manifest.get("is_synthetic")),
                    }
                )
        snapshots.sort(key=lambda row: (row["is_synthetic"], -len(row["codes"]), row["id"]))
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
        if snapshots:
            defaults["data"]["fields"] = [name for name in defaults["data"]["fields"] if name in snapshots[0]["fields"]]
        else:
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
        page = candidates(
            path,
            goal=goal,
            offset=offset,
            limit=limit,
            selected=selected,
            search=search,
            train_selection=model.get("selection_policy") == TRAIN_SELECTION,
        )

        try:
            page["items"] = [candidate_evidence(model, row, validation_account) for row in page["items"]]
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        return page

    @router.get("/analysis/status")
    def analysis_status():
        return {"available": inference is not None}

    def scoped_candidate(identifier, formula_id, *, validation=False, run_id=None):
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
            row = candidate_evidence(model, row, validation_account, run_id=run_id)
        except (FileNotFoundError, ValueError):
            raise HTTPException(404, "候选公式或指定的验证回测不存在或未通过验证") from None
        return model, row, version

    @router.get("/models/{identifier}/candidates/{formula_id}")
    def candidate(identifier: str, formula_id: str, run_id: str | None = None):
        _, row, _ = scoped_candidate(identifier, formula_id, run_id=run_id)
        return row

    def validation_account(run_id):
        try:
            return artifacts.get("backtests", run_id)
        except HTTPException as error:
            if error.status_code not in (404, 409):
                raise
            return None

    @router.get("/models/{identifier}/candidates/{formula_id}/feasibility")
    def feasibility(identifier: str, formula_id: str, run_id: str | None = None):
        model, row, version = scoped_candidate(identifier, formula_id, validation=True, run_id=run_id)
        return candidate_feasibility(service.data_root, model, row, version, validation_account)

    @router.post("/models/{identifier}/candidates/{formula_id}/analysis")
    async def candidate_analysis(identifier: str, formula_id: str, request: Request, run_id: str | None = None):
        if await research_json(request) != {}:
            raise HTTPException(422, "因子分析使用已保存的候选证据")
        if inference is None:
            raise HTTPException(503, "大模型服务未配置，请在服务端配置模型地址、名称和 Key。")

        def evidence():
            model, row, version = scoped_candidate(identifier, formula_id, validation=True, run_id=run_id)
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
            report = read(folder(service.runs_root, identifier) / "portfolio.json")
            for row in report["accounts"].values():
                if "account_sha256" in row:
                    account_id = row["run_id"]
                    if result_store.digest("backtests", account_id) != row["account_sha256"]:
                        raise HTTPException(409, "组合账户摘要与发布版本不一致")
                    account = artifacts.get("backtests", account_id)
                    row.update(
                        equity=account["equity"], trades=account["trades"], metrics=account["summary"]["metrics"]
                    )
            return report
        except FileNotFoundError:
            task(identifier)
            raise HTTPException(404, "组合回测尚未发布") from None

    async def submit(http_request, mode, *, model_id=None):
        document = await research_json(http_request)
        if engine is None:
            raise HTTPException(503, "该实例未连接任务数据库")
        key = http_request.headers.get("idempotency-key", "")

        try:
            return await run_in_threadpool(submit_alpha_lab, service, mode, document, key, model_id=model_id)
        except FileNotFoundError:
            raise HTTPException(404, "找不到模型或所需归档") from None
        except ValidationError as error:
            raise HTTPException(422, "；".join(str(item["msg"]) for item in error.errors())) from None
        except TaskConflict as error:
            raise HTTPException(409, str(error)) from None
        except (ValueError, OSError) as error:
            raise HTTPException(422, str(error)) from None
        except SQLAlchemyError:
            raise HTTPException(503, "任务数据库暂不可写") from None

    @router.post("/models/{identifier}/reselect", status_code=202)
    async def reselect(identifier: str, http_request: Request):
        return await submit(http_request, RESELECT, model_id=identifier)

    @router.post("/preflight")
    async def preflight(http_request: Request):
        document = await research_json(http_request)
        try:
            return await run_in_threadpool(training_preflight, service, document)
        except ValidationError as error:
            raise HTTPException(422, "；".join(str(item["msg"]) for item in error.errors())) from None
        except FileNotFoundError:
            raise HTTPException(404, "未找到训练所需的冻结行情或模型归档") from None
        except (ValueError, OSError) as error:
            raise HTTPException(422, str(error)) from None

    @router.post("/train", status_code=202)
    async def train(http_request: Request):
        return await submit(http_request, TRAIN)

    @router.post("/portfolios", status_code=202)
    async def build_portfolio(http_request: Request):
        return await submit(http_request, PORTFOLIO)

    @router.post("/models/{identifier}/validation-tasks", status_code=202)
    async def start_validation(identifier: str, http_request: Request):
        return await submit(http_request, VALIDATION, model_id=identifier)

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
