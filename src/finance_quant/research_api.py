"""Research submission, data download control and task status endpoints."""

import uuid
from dataclasses import asdict
from functools import partial
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from filelock import Timeout
from starlette.concurrency import run_in_threadpool

from finance_quant.alpha_lab.task_info import add_progress
from finance_quant.application import backup_jobs, data_updates, financial_download, industry_download
from finance_quant.application import market_download as downloads
from finance_quant.application.factor_coverage import factor_coverage
from finance_quant.application.market_download import shared_root, status
from finance_quant.application.research_requests import research_options
from finance_quant.application.strategy_workflow import (
    read_strategy,
    save_strategy,
    strategy_catalog,
    submit_strategy_run,
)
from finance_quant.data.financials import financial_root
from finance_quant.data.industries import industry_root
from finance_quant.research.dynamic_weights import WeightRules
from finance_quant.task_contracts import FinancialVersionChanged, TaskConflict
from finance_quant.web.write_requests import research_json, research_write_gate


def research_router(service, *, result_store=None):
    def write_guard(request: Request):
        engine = getattr(service.store, "engine", None) if request.method == "POST" else None
        with research_write_gate(engine):
            yield

    router = APIRouter(prefix="/api/v1/research", dependencies=[Depends(write_guard)])

    @router.get("/options")
    def options():
        result = research_options(service.data_root, service.runs_root)
        return {
            **result,
            "allocation": {
                "frequency": "weekly",
                "rules": asdict(WeightRules(maximum_weight=1.0)),
                "holding_sessions": 1,
                "limits": {},
            },
        }

    @router.post("/factor-coverage")
    async def preview_factor_coverage(request: Request):
        document = await research_json(request)
        try:
            return await run_in_threadpool(factor_coverage, document, service.data_root)
        except (ValueError, TypeError) as error:
            raise HTTPException(
                422, str(error) if isinstance(error, ValueError) else "因子覆盖参数类型不正确"
            ) from None
        except (OSError, KeyError):
            raise HTTPException(503, "当前数据版本暂不可读，请更新数据列表后重试") from None

    @router.get("/tasks")
    def tasks(
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=100),
        view: Literal["all", "active", "succeeded", "paused", "failed"] | None = None,
    ):
        result = service.store.list(research_activity=True, offset=offset, limit=limit, view=view)
        for item in result["items"]:
            add_progress(item, service.runs_root)
        return result

    @router.get("/market-download")
    def market_download_status():

        try:
            return status(shared_root(service.data_root))
        except (OSError, ValueError, KeyError):
            raise HTTPException(503, "共享下载状态暂不可读，请稍后刷新；现有数据版本保持不变") from None

    @router.get("/data-updates")
    def data_updates_status():

        return data_updates.status(service.data_root)

    @router.get("/backups")
    def backups_status():

        return backup_jobs.status(service.store)

    @router.post("/backups")
    async def backup_operation(request: Request):
        document = await research_json(request)

        try:
            return await run_in_threadpool(backup_jobs.start, service.store, document)
        except (ValueError, TypeError) as error:
            raise HTTPException(422, str(error) if isinstance(error, ValueError) else "备份操作参数类型无效") from None

    @router.post("/data-updates/{action}")
    async def data_updates_action(action: str, request: Request):
        document = await research_json(request)

        try:
            if action == "preview":
                return await run_in_threadpool(data_updates.preview, service.data_root, document)
            if action == "schedule":
                return data_updates.save_schedule(service.data_root, document)
            if action == "start" and isinstance(document, dict) and set(document) == {"plan_id"}:
                return data_updates.start_task(service.data_root, service.store, document["plan_id"])
            if action == "pause" and document == {}:
                data_updates.pause(service.data_root)
                return {"status": "pause_requested"}
            raise ValueError("不支持的统一更新操作")
        except (ValueError, TypeError) as error:
            raise HTTPException(422, str(error) if isinstance(error, ValueError) else "更新参数类型无效") from None
        except (RuntimeError, OSError, Timeout):
            raise HTTPException(409, "数据更新暂不可用，请等待当前任务完成或查看日志") from None

    @router.post("/market-download/{action}")
    async def market_download_action(action: str, request: Request):
        document = await research_json(request)

        root = downloads.shared_root(service.data_root)
        try:
            if action == "preview":
                return await run_in_threadpool(downloads.prepare, root, document)
            if action == "start" and isinstance(document, dict) and set(document) == {"plan_id"}:
                if downloads.active(root):
                    raise ValueError("已有共享下载任务运行，请先暂停或等待完成")
                _, plan = downloads.load_plan(root, document["plan_id"])
                result = service.store.create_download(
                    "market_download",
                    {"name": "共享行情下载", "plan_id": document["plan_id"]},
                    {"root": str(root.resolve()), "plan_id": document["plan_id"]},
                    "download-" + uuid.uuid4().hex,
                    total=len(plan["tasks"]),
                )
                return {"id": document["plan_id"], "task_id": result["id"], "status": "queued"}
            if action == "pause" and document == {}:
                root.mkdir(parents=True, exist_ok=True)
                (root / "PAUSE").write_text("pause", encoding="utf-8")
                return {"status": "pause_requested"}
            raise ValueError("仅支持预览、确认下载、续传和暂停")
        except Timeout:
            raise HTTPException(409, "共享数据管理正在处理，请稍后重试") from None
        except (ValueError, TypeError) as error:
            raise HTTPException(422, str(error) if isinstance(error, ValueError) else "下载参数类型无效") from None
        except (OSError, RuntimeError):
            raise HTTPException(503, "共享下载暂不可用，请查看本机日志；旧版本保持可用") from None

    @router.get("/financial-download")
    def financial_download_status():

        try:
            return financial_download.status(service.data_root)
        except (OSError, ValueError, KeyError):
            raise HTTPException(503, "财务数据状态暂不可读，请稍后刷新；现有版本保持不变") from None

    @router.post("/financial-download/{action}")
    async def financial_download_action(action: str, request: Request):
        document = await research_json(request)

        try:
            if action == "preview":
                return await run_in_threadpool(financial_download.preview, service.data_root, document)
            if action == "start" and isinstance(document, dict) and set(document) == {"plan_id"}:
                if financial_download.active(service.data_root):
                    raise ValueError("已有财务数据下载任务运行，请先暂停或等待完成")
                result = await run_in_threadpool(
                    financial_download.start_task, service.data_root, service.store, document["plan_id"]
                )
                return {"id": document["plan_id"], "task_id": result["id"], "status": "queued"}
            if action == "pause" and document == {}:
                root = financial_root(service.data_root)
                root.mkdir(parents=True, exist_ok=True)
                (root / "PAUSE").write_text("pause", encoding="utf-8")
                return {"status": "pause_requested"}
            raise ValueError("仅支持预览、确认下载、续传和暂停")
        except Timeout:
            raise HTTPException(409, "财务数据管理正在处理，请稍后重试") from None
        except (ValueError, TypeError) as error:
            raise HTTPException(422, str(error) if isinstance(error, ValueError) else "下载参数类型无效") from None
        except (OSError, RuntimeError):
            raise HTTPException(503, "财务数据下载暂不可用，请查看本机日志；旧版本保持可用") from None

    @router.get("/industry-download")
    def industry_download_status():

        try:
            return industry_download.status()
        except (OSError, ValueError, KeyError):
            raise HTTPException(503, "行业数据状态暂不可读，请稍后刷新；现有版本保持不变") from None

    @router.post("/industry-download/{action}")
    async def industry_download_action(action: str, request: Request):
        document = await research_json(request)

        try:
            if action == "preview":
                return await run_in_threadpool(industry_download.preview, document)
            if action == "start" and isinstance(document, dict) and set(document) == {"plan_id"}:
                result = await run_in_threadpool(
                    industry_download.start_task, service.store, plan_id=document["plan_id"]
                )
                return {"id": document["plan_id"], "task_id": result["id"], "status": "queued"}
            if action == "pause" and document == {}:
                root = industry_root()
                root.mkdir(parents=True, exist_ok=True)
                (root / "PAUSE").write_text("pause", encoding="utf-8")
                return {"status": "pause_requested"}
            raise ValueError("仅支持预览、确认下载、续传和暂停")
        except Timeout:
            raise HTTPException(409, "行业数据管理正在处理，请稍后重试") from None
        except (ValueError, TypeError) as error:
            raise HTTPException(422, str(error) if isinstance(error, ValueError) else "下载参数类型无效") from None
        except (OSError, RuntimeError):
            raise HTTPException(503, "行业数据下载暂不可用，请查看本机日志；旧版本保持可用") from None

    @router.get("/tasks/{identifier}")
    def task(identifier: str):
        try:
            return add_progress(service.store.get(identifier), service.runs_root)
        except FileNotFoundError:
            raise HTTPException(404, "研究任务不存在") from None

    async def queue(request: Request, submit):
        document = await research_json(request)
        key = request.headers.get("idempotency-key", "")
        try:
            return await run_in_threadpool(submit, document, key)
        except FinancialVersionChanged as error:
            return JSONResponse({"code": "financial_version_changed", "detail": str(error)}, status_code=409)
        except FileNotFoundError:
            raise HTTPException(404, "指定版本或研究所需数据不存在") from None
        except TaskConflict as error:
            raise HTTPException(409, str(error)) from None
        except (ValueError, TypeError) as error:
            # Only validation messages from our parameter layer are returned;
            # TypeError is kept generic for malformed JSON types.
            raise HTTPException(422, str(error) if isinstance(error, ValueError) else "配置字段类型不正确") from None
        except RuntimeError:
            raise HTTPException(503, "任务服务暂不可用，请检查数据库连接") from None

    @router.get("/strategies")
    def strategies():
        return strategy_catalog(service)

    @router.get("/strategies/{identifier}/revisions/{revision}")
    def strategy(identifier: str, revision: int):
        try:
            return read_strategy(service, identifier, revision)
        except (FileNotFoundError, ValueError):
            raise HTTPException(404, "找不到指定策略版本") from None

    @router.post("/strategies", status_code=201)
    async def save(request: Request):
        return await queue(request, partial(save_strategy, service))

    @router.post("/strategies/{identifier}/revisions/{revision}/runs", status_code=202)
    async def launch(identifier: str, revision: int, request: Request):
        return await queue(request, partial(submit_strategy_run, service, identifier, revision))

    @router.post("/tasks", status_code=202)
    async def submit(request: Request):
        return await queue(request, service.submit)

    @router.post("/experiments", status_code=202)
    async def submit_experiment(request: Request):
        return await queue(request, partial(service.submit_experiment, result_store=result_store))

    @router.post("/tasks/{identifier}/cancel")
    async def cancel(identifier: str, request: Request):
        document = await research_json(request)
        if document != {}:
            raise HTTPException(422, "取消任务不接受额外参数")
        try:
            return await run_in_threadpool(service.store.cancel, identifier)
        except FileNotFoundError:
            raise HTTPException(404, "研究任务不存在") from None
        except TaskConflict as error:
            raise HTTPException(409, str(error)) from None

    return router
