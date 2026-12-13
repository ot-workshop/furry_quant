"""Backtest summaries, account series and execution detail routes."""

from __future__ import annotations

from datetime import date as Date
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from finance_quant.application.mixed_research import research_sources
from finance_quant.data.snapshot_sources import is_synthetic_snapshot, snapshot_benchmark_name
from finance_quant.persistence.backtest_lifecycle import change_lifecycle, read_lifecycle
from finance_quant.persistence.backtest_purge import enqueue_purge
from finance_quant.persistence.purge_files import supported
from finance_quant.persistence.results import PgResultStore
from finance_quant.persistence.tasks import PgTaskStore
from finance_quant.research.performance import enrich_backtest
from finance_quant.storage import ID_PATTERN
from finance_quant.storage_tables import read_rows
from finance_quant.web.artifacts import ArtifactReader, page
from finance_quant.web.write_requests import research_json, research_write_gate


def backtest_router(store, *, retention_days: int = 7) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    artifacts = ArtifactReader(store)
    engine = store.engine if isinstance(store, PgResultStore) else None
    tasks = PgTaskStore(store.root, engine=engine) if engine is not None else None

    @router.get("/backtests")
    def backtests(state: Literal["active", "soft_deleted"] = "active"):
        if engine is not None:
            records, unavailable = store.list_metadata("backtests", state=state)
        elif state == "active":
            records, unavailable = store.list_metadata("backtests")
        else:
            records, unavailable = [], []
        items = [result["summary"] for result in records]
        items.sort(key=lambda item: item["created_at"], reverse=True)
        return {
            "items": items,
            "total": len(items),
            **({"lifecycle_available": True} if engine is not None else {}),
            **({"unavailable": unavailable} if unavailable else {}),
        }

    def require_lifecycle(run_id: str):
        if engine is None or not ID_PATTERN.fullmatch(run_id):
            raise HTTPException(404, "回测结果不存在或管理不可用")
        return engine

    @router.get("/backtests/{run_id}/lifecycle")
    def lifecycle(
        run_id: str,
        audit_before: Annotated[int | None, Query(gt=0, le=9_223_372_036_854_775_807)] = None,
        audit_actions_only: bool = False,
    ):
        try:
            with require_lifecycle(run_id).connect().execution_options(isolation_level="REPEATABLE READ") as connection:
                current = read_lifecycle(
                    connection, run_id, audit_before=audit_before, audit_actions_only=audit_actions_only
                )
        except SQLAlchemyError:
            raise HTTPException(503, "回测状态暂不可读") from None
        if current is None:
            raise HTTPException(404, "回测结果不存在")
        return {**current, "purge_available": supported()}

    async def mutate(run_id: str, request: Request, action: str):
        document = await research_json(request)
        database = require_lifecycle(run_id)
        if (
            not isinstance(document, dict)
            or document.keys() != {"run_id", "version"}
            or document["run_id"] != run_id
            or type(document["version"]) is not int
            or not 0 <= document["version"] <= 2_147_483_647
        ):
            raise HTTPException(422, "请确认回测编号和当前状态版本")

        def perform():
            with research_write_gate(database) as connection, connection.begin():
                if action == "purge":
                    return enqueue_purge(connection, store, tasks, run_id, document["version"])
                return change_lifecycle(
                    connection, run_id, action, document["version"], retention_days, root=store.root
                )

        try:
            status, body = await run_in_threadpool(perform)
        except SQLAlchemyError as error:
            if getattr(getattr(error, "orig", None), "sqlstate", None) == "25006":
                raise HTTPException(403, "当前服务为只读") from None
            raise HTTPException(503, "暂时无法更新回测状态，请稍后重试") from None
        if status == 200 and not body["idempotent"]:
            request.app.state.invalidate_dashboard_summary()
        return JSONResponse(jsonable_encoder(body), status_code=status)

    @router.post("/backtests/{run_id}/hide")
    async def hide(run_id: str, request: Request):
        return await mutate(run_id, request, "hide")

    @router.post("/backtests/{run_id}/restore")
    async def restore(run_id: str, request: Request):
        return await mutate(run_id, request, "restore")

    @router.post("/backtests/{run_id}/purge")
    async def purge(run_id: str, request: Request):
        return await mutate(run_id, request, "purge")

    @router.get("/backtests/{run_id}")
    def backtest(run_id: str):
        result = read_backtest(run_id)
        summary, metadata = result["summary"], result["metadata"]
        # An independent view replaces the equity series; its own binding takes priority.
        view = metadata.get("benchmark")
        if isinstance(view, dict) and view.get("series_sha256"):
            name, code = view.get("name"), view.get("code")
            if isinstance(name, str) and isinstance(code, str):
                metadata = {**metadata, "benchmark_name": f"{name}（{code}）"}
        elif metadata.get("data_snapshot"):
            provenance = metadata.get("provenance") or {}
            code = provenance.get("benchmark")
            if isinstance(code, str):
                manifest = artifacts.snapshot_manifest(metadata)
                if manifest is None and is_synthetic_snapshot(
                    {"source": metadata.get("source"), "is_synthetic": summary.get("is_synthetic")}
                ):
                    manifest = {"is_synthetic": True}
                if manifest is not None:
                    metadata = {**metadata, "benchmark_name": snapshot_benchmark_name(manifest, code)}
        return {**summary, **metadata, "performance": result.get("performance")}

    def read_backtest(run_id):
        return enrich_backtest(artifacts.with_warehouse_source(artifacts.get("backtests", run_id)))

    @router.get("/backtests/{run_id}/research-sources")
    def sources(run_id: str):
        read_backtest(run_id)
        try:
            items = research_sources(tasks, run_id) if tasks is not None else []
        except (ValueError, KeyError, TypeError):
            raise HTTPException(422, "原回测配置不完整，请从来源任务核对。") from None
        if not items:
            raise HTTPException(404, "未找到与此回测绑定的可复用研究任务，请从来源模型或评估查看。")
        return {"items": items}

    @router.get("/backtests/{run_id}/equity")
    def equity(run_id: str):
        return {"items": artifacts.get("backtests", run_id)["equity"]}

    @router.get("/backtests/{run_id}/industries")
    def backtest_industries(run_id: str, date: Date | None = None):
        result = artifacts.get("backtests", run_id)
        report = result.get("industry_exposure")
        if not report:
            return {
                "items": [],
                "available": False,
                "note": "旧结果未保存历史行业诊断，请复用配置重新运行；原结果保留。",
            }
        day = date.isoformat() if date else result["equity"][-1]["date"]
        selected = next((row for row in report["days"] if row["date"] == day), None)
        if selected is None:
            raise HTTPException(422, "所选日期没有行业暴露记录")
        payload = {
            **{key: value for key, value in report.items() if key != "days"},
            **selected,
            "available": True,
        }
        metadata = result["metadata"]
        code = (
            metadata.get("benchmark", {}).get("code")
            or metadata.get("benchmark_code")
            or metadata.get("provenance", {}).get("benchmark")
            or "000300.SH"
        )
        if code not in {"000300.SH", "H00300.CSI"}:
            payload["benchmark_available"] = False
            payload["benchmark_note"] = "当前基准无历史行业权重，不进行替代比较。"
            payload["items"] = [{**row, "benchmark_weight": None, "active_weight": None} for row in payload["items"]]
        return payload

    @router.get("/backtests/{run_id}/positions")
    def positions(
        run_id: str,
        date: Date | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ):
        result = artifacts.get("backtests", run_id)
        rows, total = read_rows(
            store,
            "backtests",
            run_id,
            result,
            "positions",
            filters={"date": date.isoformat()} if date else None,
            offset=offset,
            limit=limit,
        )
        return {"items": rows, "total": total, "offset": offset, "limit": limit}

    @router.get("/backtests/{run_id}/trades")
    def trades(
        run_id: str,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ):
        return page(artifacts.get("backtests", run_id)["trades"], offset, limit)

    @router.get("/backtests/{run_id}/orders")
    def orders(
        run_id: str,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ):
        result = artifacts.get("backtests", run_id)
        if not isinstance(result.get("orders"), list):
            raise HTTPException(404, "该回测未归档委托记录")
        return page(result["orders"], offset, limit)

    @router.get("/backtests/{run_id}/download")
    def download(run_id: str):
        result = read_backtest(run_id)
        return JSONResponse(
            result,
            headers={"Content-Disposition": f'attachment; filename="{run_id}.json"'},
        )

    @router.get("/backtests/{run_id}/execution-events")
    def execution_events(
        run_id: str,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ):
        events = artifacts.get("backtests", run_id).get("execution_events", [])
        return page(events, offset, limit)

    return router
