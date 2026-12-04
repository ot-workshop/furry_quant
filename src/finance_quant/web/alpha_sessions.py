"""HTTP entry points for persisted Alpha-GPT research sessions."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from finance_quant.application.alpha_forward import confirm_candidate
from finance_quant.application.alpha_retrieval import propose_seeds, review_round_context, search_references
from finance_quant.application.alpha_sessions import (
    cancel_session,
    create_session,
    get_session,
    list_sessions,
    request_holdout,
    submit_round,
)
from finance_quant.task_contracts import TaskConflict
from finance_quant.web.write_requests import ResearchMaintenanceRejected, research_json, research_write_gate


def _prepare_round(service, search):
    # The standalone endpoint uses the same preparation and the same worker execution mode.
    from finance_quant.application.alpha_search_queue import prepare_alpha_search  # noqa: PLC0415

    return prepare_alpha_search(service, search)


def alpha_sessions_router(service) -> APIRouter:
    router = APIRouter(prefix="/api/v1/formulas/alpha-sessions")
    engine = getattr(service.store, "engine", None)

    def require_engine():
        if engine is None:
            raise HTTPException(503, "研究会话暂不可用")
        return engine

    def read(action):
        try:
            with require_engine().connect() as connection:
                return action(connection)
        except FileNotFoundError:
            raise HTTPException(404, "研究会话不存在") from None
        except SQLAlchemyError:
            raise HTTPException(503, "研究会话暂不可读") from None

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
        except FileNotFoundError as error:
            raise HTTPException(404, str(error)) from None
        except (ValueError, RecursionError) as error:
            raise HTTPException(422, str(error)) from None
        except (SQLAlchemyError, OSError) as error:
            if getattr(getattr(error, "orig", None), "sqlstate", None) == "25006":
                raise HTTPException(403, "当前服务为只读") from None
            raise HTTPException(503, "研究会话暂不可写，请稍后重试") from None

    @router.get("")
    def index():
        return read(list_sessions)

    @router.post("", status_code=201)
    async def create(request: Request):
        return await write(request, create_session)

    @router.get("/references")
    def references(q: str = ""):
        try:
            return search_references(q)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @router.post("/seeds")
    async def seeds(request: Request):
        document = await research_json(request)
        try:
            return propose_seeds(document)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @router.get("/{session_id}")
    def detail(session_id: str):
        return read(lambda connection: get_session(connection, service.store, session_id))

    @router.get("/{session_id}/download")
    def download(session_id: str):
        document = detail(session_id)
        return JSONResponse(document, headers={"Content-Disposition": f'attachment; filename="{session_id}.json"'})

    @router.post("/{session_id}/rounds", status_code=202)
    async def enqueue(session_id: str, request: Request):
        return await write(
            request,
            lambda connection, document, key: submit_round(
                connection,
                service,
                session_id,
                document,
                key,
                prepare=_prepare_round,
                review_context=review_round_context,
            ),
        )

    @router.post("/{session_id}/rounds/{round_id}/holdout", status_code=202)
    async def evaluate_holdout(session_id: str, round_id: str, request: Request):
        return await write(
            request,
            lambda connection, document, key: request_holdout(
                connection, service.store, session_id, round_id, document, key
            ),
        )

    @router.post("/{session_id}/cancel")
    async def cancel(session_id: str, request: Request):
        return await write(request, lambda connection, _, key: cancel_session(connection, service.store, session_id))

    @router.post("/{session_id}/forward", status_code=201)
    async def confirm_forward(session_id: str, request: Request):
        def confirm(connection, document, key):
            receipt = confirm_candidate(connection, service, session_id, document, key)
            return {"registration_id": receipt.registration_id, "confirmed_at": receipt.confirmed_at.isoformat()}

        return await write(request, confirm)

    return router
