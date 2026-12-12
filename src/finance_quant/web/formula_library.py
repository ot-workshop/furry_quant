"""Formula library reads, explicit saves and queued use."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from finance_quant.application.alpha_models import training_job
from finance_quant.application.alpha_search_queue import (
    alpha_model_candidate_scores,
    alpha_search_options,
    read_alpha_search,
    submit_alpha_search,
    submit_alpha_training,
)
from finance_quant.application.formula_drafts import MAX_DESCRIPTION, DraftError, FormulaDraftInference
from finance_quant.application.formula_library import (
    PREVIEW,
    REPLAY,
    RUN,
    revision_document,
    revision_number,
    save_alpha_candidate,
    save_search_candidate,
    submit_formula_task,
    validate_draft,
)
from finance_quant.application.formula_search import search_options, submit_search
from finance_quant.application.research_requests import _fields
from finance_quant.persistence.formula_library import active_formulas, formula_history, publish_revision
from finance_quant.research.factor_expression import FIELDS, expression_syntax
from finance_quant.task_contracts import TaskConflict
from finance_quant.web.client_connection import while_connected
from finance_quant.web.write_requests import ResearchMaintenanceRejected, research_json, research_write_gate


def formula_library_router(service, result_store, inference: FormulaDraftInference | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/v1/formulas")
    engine = getattr(service.store, "engine", None)

    @router.get("/draft/status")
    def draft_status():
        return {"available": inference is not None}

    @router.post("/draft")
    async def generate_draft(request: Request):
        document = await research_json(request)
        try:
            _fields(document, ("description",), ("fields",), label="研究想法")
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        description = document["description"]
        fields = document.get("fields")
        if "fields" in document and (
            not isinstance(fields, list)
            or not fields
            or len(fields) > len(FIELDS)
            or any(not isinstance(name, str) or name not in FIELDS for name in fields)
            or len(set(fields)) != len(fields)
        ):
            raise HTTPException(422, "请选择该研究可用的公式字段")
        if not isinstance(description, str) or not description.strip() or len(description) > MAX_DESCRIPTION:
            raise HTTPException(422, f"请输入 1 至 {MAX_DESCRIPTION} 个字符的研究想法")
        if inference is None:
            raise HTTPException(503, "草稿生成尚未配置，可继续手写公式。")
        try:
            draft = await while_connected(
                request.receive, inference.generate(description.strip(), **({"fields": fields} if fields else {}))
            )
            return draft if draft is not None else Response(status_code=204)
        except DraftError as error:
            raise HTTPException(error.status, str(error)) from None

    def require_engine():
        if engine is None:
            raise HTTPException(503, "公式库暂不可用")
        return engine

    @router.get("")
    def formulas():
        try:
            with require_engine().connect() as connection:
                items = active_formulas(connection)
        except SQLAlchemyError:
            raise HTTPException(503, "公式库暂不可读") from None
        return {"items": items}

    @router.get("/search/options")
    def formula_search_options():
        return search_options(service.data_root)

    @router.get("/alpha-search/options")
    def alpha_options():
        return alpha_search_options(service)

    @router.get("/alpha-search")
    def alpha_search_jobs(
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=50)] = 15,
        status: Literal["queued", "running", "succeeded", "cancelled", "failed", "interrupted"] | None = None,
    ):
        require_engine()
        return service.store.alpha_search_jobs(offset=offset, limit=limit, status=status)

    @router.get("/alpha-models")
    def alpha_models():
        require_engine()
        return {"items": service.store.alpha_model_jobs()}

    @router.get("/alpha-models/{identifier}")
    def alpha_model_task(identifier: str):
        try:
            return training_job(service.store, identifier)
        except FileNotFoundError:
            raise HTTPException(404, "模型训练任务不存在") from None

    @router.post("/alpha-models", status_code=202)
    async def start_alpha_model(request: Request):
        return await write(request, lambda connection, body, key: submit_alpha_training(connection, service, body, key))

    @router.get("/alpha-models/{identifier}/candidate-scores")
    def alpha_model_scores(identifier: str):
        try:
            return alpha_model_candidate_scores(service, identifier)
        except FileNotFoundError:
            try:
                training_job(service.store, identifier)
            except FileNotFoundError:
                raise HTTPException(404, "模型训练任务不存在") from None
            raise HTTPException(409, "冻结训练数据缺失，无法复算候选的 Rank IC") from None
        except (ValueError, OSError):
            raise HTTPException(409, "无法核对冻结训练数据，未能复算候选的 Rank IC") from None

    @router.get("/alpha-search/{identifier}")
    def alpha_detail(identifier: str):
        try:
            return read_alpha_search(service, identifier)
        except FileNotFoundError:
            raise HTTPException(404, "搜索任务不存在") from None

    @router.get("/alpha-search/{identifier}/download")
    def alpha_download(identifier: str):
        detail = alpha_detail(identifier)
        if detail["result"] is None:
            raise HTTPException(409, "搜索结果尚未生成")
        return JSONResponse(detail, headers={"Content-Disposition": f'attachment; filename="{identifier}.json"'})

    @router.get("/syntax")
    def syntax():
        return expression_syntax()

    @router.get("/{entry_id}")
    def history(entry_id: str):
        try:
            with require_engine().connect() as connection:
                return {"versions": formula_history(connection, entry_id)}
        except FileNotFoundError:
            raise HTTPException(404, "公式不存在") from None
        except SQLAlchemyError:
            raise HTTPException(503, "公式库暂不可读") from None

    @router.post("/validate")
    async def validate(request: Request):
        document = await research_json(request)
        try:
            _fields(document, ("expression",), label="公式")
            return validate_draft(document["expression"])
        except (ValueError, RecursionError) as error:
            raise HTTPException(422, str(error)) from None

    async def write(request, action):
        document = await research_json(request)
        require_engine()

        def perform():
            with research_write_gate(engine) as connection:
                return action(connection, document, request.headers.get("idempotency-key", ""))

        try:
            return await run_in_threadpool(perform)
        except ResearchMaintenanceRejected as error:
            return JSONResponse({"code": "maintenance", "detail": error.detail}, status_code=409)
        except TaskConflict as error:
            raise HTTPException(409, str(error)) from None
        except FileNotFoundError:
            raise HTTPException(404, "所选公式、行情或评估不存在") from None
        except (ValueError, RecursionError) as error:
            raise HTTPException(422, str(error)) from None
        except (SQLAlchemyError, OSError) as error:
            if getattr(getattr(error, "orig", None), "sqlstate", None) == "25006":
                raise HTTPException(403, "当前服务为只读") from None
            raise HTTPException(503, "公式库暂不可写，请稍后重试") from None

    def mutate(connection, document, key, *, entry_id=None, remove=False):
        if remove:
            _fields(document, ("revision",), label="删除")
            payload = None
        else:
            _fields(
                document,
                ("name", "expression") if entry_id is None else ("name", "expression", "revision"),
                ("source",),
                label="公式",
            )
            payload = revision_document(document)
        expected = None if entry_id is None else revision_number(document["revision"])
        with connection.begin():
            return publish_revision(connection, entry_id=entry_id, expected=expected, document=payload, key=key)

    @router.post("", status_code=201)
    async def save(request: Request):
        def save_formula(connection, body, key):
            if isinstance(body, dict) and "alpha_task_id" in body:
                return save_alpha_candidate(connection, service, body, key)
            if isinstance(body, dict) and "search_task_id" in body:
                return save_search_candidate(connection, service, body, key)
            return mutate(connection, body, key)

        return await write(request, save_formula)

    @router.post("/{entry_id}/edit")
    async def edit(entry_id: str, request: Request):
        return await write(request, lambda conn, body, key: mutate(conn, body, key, entry_id=entry_id))

    @router.post("/{entry_id}/remove")
    async def remove(entry_id: str, request: Request):
        return await write(request, lambda conn, body, key: mutate(conn, body, key, entry_id=entry_id, remove=True))

    async def enqueue(request, mode, entry_id=None):
        return await write(
            request,
            lambda conn, body, key: submit_formula_task(
                conn, service, result_store, mode, body, key, entry_id=entry_id
            ),
        )

    @router.post("/alpha-search", status_code=202)
    async def alpha_start(request: Request):
        return await write(request, lambda connection, body, key: submit_alpha_search(connection, service, body, key))

    @router.post("/alpha-search/{identifier}/stop")
    async def alpha_stop(identifier: str, request: Request):
        def stop(connection, body, _key):
            _fields(body, (), label="停止搜索")
            return service.store.stop_alpha_search(identifier, connection)

        return await write(request, stop)

    @router.post("/search", status_code=202)
    async def search(request: Request):
        return await write(request, lambda connection, body, key: submit_search(connection, service, body, key))

    @router.post("/preview", status_code=202)
    async def preview(request: Request):
        return await enqueue(request, PREVIEW)

    @router.post("/{entry_id}/run", status_code=202)
    async def run(entry_id: str, request: Request):
        return await enqueue(request, RUN, entry_id)

    @router.post("/replay", status_code=202)
    async def replay(request: Request):
        return await enqueue(request, REPLAY)

    return router
