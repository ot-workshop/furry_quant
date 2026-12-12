"""Durable, explicitly requested cleanup of one PostgreSQL backtest."""

from __future__ import annotations

import re
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import func, select, text

from finance_quant.storage import ID_PATTERN
from finance_quant.task_contracts import BACKTEST_PURGE_KIND, TaskConflict

from .backtest_lifecycle import (
    PUBLICATION_NAMESPACE,
    backtest_references,
    lifecycle_state,
    lock_backtests,
    lock_publication,
    purge_plan,
    purge_progress,
    record_lifecycle_action,
)
from .purge_files import PurgeDirectory, PurgeRejected, supported
from .schema import backtest_lifecycle as lifecycle
from .schema import backtest_purge as plan_table
from .schema import backtest_purge_item as item_table
from .schema import research_run, research_task, run_artifact, run_equity, run_metrics, run_trade

PURGE_SUBMISSION_NAMESPACE = 663420124
DETAIL_TABLES = (run_equity, run_trade, run_metrics)
LEAF = "positions.parquet"


def _backtest(run_id):
    return (research_run.c.id == run_id, research_run.c.category == "backtests")


def _artifacts(run_id):
    return (run_artifact.c.run_id == run_id, run_artifact.c.category == "backtests")


def _ownership(connection, store, run_id):
    if not ID_PATTERN.fullmatch(run_id) or not store.root.is_relative_to(store.storage_root):
        raise PurgeRejected("无法确认回测目录位于存储根目录内。")
    relative = (store.root.relative_to(store.storage_root) / "backtests" / run_id).as_posix()
    owner = connection.execute(
        select(research_run.c.category, research_run.c.payload["tables"], research_run.c.document_sha256).where(
            research_run.c.id == run_id
        )
    ).all()
    if len(owner) != 1 or owner[0][0] != "backtests":
        raise PurgeRejected("同一编号存在其他研究类别，无法确认数据库附表归属。")
    _, tables, digest = owner[0]
    if tables is None:
        tables = {}
    artifacts = connection.execute(select(run_artifact).where(*_artifacts(run_id))).mappings().all()
    if tables == {} and not artifacts:
        positions = None
    elif isinstance(tables, dict) and set(tables) == {"positions"} and len(artifacts) == 1:
        reference = tables["positions"]
        artifact = artifacts[0]
        relative_path = f"{relative}/{LEAF}"
        if (
            not isinstance(reference, dict)
            or reference.get("file") != LEAF
            or type(reference.get("rows")) is not int
            or reference["rows"] <= 0
            or not isinstance(reference.get("sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", reference["sha256"])
            or artifact["name"] != "positions"
            or artifact["relative_path"] != relative_path
            or artifact["format"] != "parquet"
            or artifact["row_count"] != reference["rows"]
            or artifact["sha256"] != reference["sha256"]
        ):
            raise PurgeRejected("持仓文件的文档、登记清单或规范路径不一致。")
        positions = {"relative_path": relative_path, "sha256": artifact["sha256"], "rows": artifact["row_count"]}
    else:
        raise PurgeRejected("工件清单包含未登记或不支持的回测文件。")
    # Repository publication stores resolved, canonical relative paths. Two
    # content-identical files at different paths are separately owned.
    if connection.scalar(
        select(run_artifact.c.run_id)
        .where(
            run_artifact.c.relative_path == f"{relative}/{LEAF}",
            ~((run_artifact.c.run_id == run_id) & (run_artifact.c.category == "backtests")),
        )
        .limit(1)
    ):
        raise PurgeRejected("同一持仓路径已登记给其他研究结果。")
    counts = {
        table.name: connection.scalar(select(func.count()).select_from(table).where(table.c.run_id == run_id))
        for table in DETAIL_TABLES
    }
    return {"directory": relative, "positions": positions, "counts": counts, "document_sha256": digest}


def _receipt(connection, current, outcome, status, version, *, plan=None, **fields):
    run_id = current["run_id"]
    live_version = current["version"] if status != 404 else None
    details = {"purge_id": plan["purge_id"], "attempt": plan["attempt"], "task_id": plan["task_id"]} if plan else {}
    details.update(fields)
    record_lifecycle_action(connection, run_id, "purge", outcome, version, live_version, details=details)
    if status < 300:
        return status, {
            **current,
            "idempotent": outcome == "idempotent",
            "purge": purge_progress(connection, run_id, plan=plan),
        }
    return status, {"code": outcome, **fields}


def enqueue_purge(connection, store, tasks, run_id: str, version: int):
    # A running Child owns the session lock until it has finished file and SQL work.
    # An HTTP duplicate can read its original receipt without waiting for file I/O.
    connection.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, hashtext(:run_id))"),
        {"namespace": PURGE_SUBMISSION_NAMESPACE, "run_id": run_id},
    )
    available = lock_publication(connection, run_id, wait=False)
    if available:
        found = lock_backtests(connection, [run_id])
    else:
        found = None
    current = lifecycle_state(connection, run_id)
    plan = purge_plan(connection, run_id)
    state = current["state"]
    if state == "purged":
        return _receipt(connection, current, "idempotent", 200, version, plan=plan)
    if state == "purging" and plan is not None and version == plan["requested_version"]:
        return _receipt(connection, current, "idempotent", 202, version, plan=plan)
    if not available:
        return _receipt(
            connection,
            current,
            "publication_busy",
            409,
            version,
            plan=plan,
            detail="该编号仍有进程在处理，请刷新状态后重试。",
        )
    if not found:
        return _receipt(connection, current, "not_found", 404, version, detail="回测结果不存在。")
    if version != current["version"]:
        return _receipt(
            connection,
            current,
            "stale_state",
            409,
            version,
            plan=plan,
            detail="回测状态已变化，请刷新后重试。",
        )
    if state not in {"soft_deleted", "purge_failed"}:
        return _receipt(
            connection,
            current,
            "invalid_state",
            409,
            version,
            plan=plan,
            detail="请先移出回测，或等待当前删除任务完成。",
        )
    if references := backtest_references(connection, run_id, store.root):
        return _receipt(
            connection,
            current,
            "referenced",
            409,
            version,
            plan=plan,
            detail="此回测被因子研究档案引用，无法彻底删除。"
            if any("model_id" in item for item in references)
            else "此回测已被存档的方案比较引用，无法彻底删除。",
            references=references,
        )
    if not supported():
        return _receipt(
            connection,
            current,
            "purge_unavailable",
            409,
            version,
            plan=plan,
            detail="当前平台不支持安全的彻底删除。",
        )
    try:
        binding = _ownership(connection, store, run_id)
        if plan is not None and binding != plan["binding"]:
            raise PurgeRejected("回测的登记工件或数据库归属已发生变化。")
    except PurgeRejected as error:
        return _receipt(
            connection,
            current,
            "ownership_conflict",
            409,
            version,
            plan=plan,
            detail=str(error),
        )

    connection.execute(text("SET LOCAL synchronous_commit = on"))
    purge_id = plan["purge_id"] if plan else uuid4().hex
    attempt = plan["attempt"] + 1 if plan else 1
    execution = {"run_id": run_id, "purge_id": purge_id, "attempt": attempt}
    try:
        queued = tasks.create_backtest_purge(
            {"run_id": run_id, "name": "彻底删除回测"}, execution, f"purge-{purge_id}-{attempt}", connection=connection
        )
    except TaskConflict as error:
        return _receipt(connection, current, "queue_rejected", 409, version, plan=plan, detail=str(error))
    values = dict(task_id=queued["id"], attempt=attempt, requested_version=version, error=None)
    if plan is None:
        connection.execute(
            plan_table.insert().values(
                run_id=run_id, purge_id=purge_id, document_sha256=binding["document_sha256"], binding=binding, **values
            )
        )
    else:
        connection.execute(plan_table.update().where(plan_table.c.run_id == run_id).values(**values))
    current.update(state="purging", version=version + 1)
    connection.execute(
        lifecycle.update().where(lifecycle.c.run_id == run_id).values(state="purging", version=version + 1)
    )
    return _receipt(connection, current, "applied", 202, version, plan=purge_plan(connection, run_id))


def record_purge_failure(connection, identifier, status, error):
    run_id = connection.scalar(select(plan_table.c.run_id).where(plan_table.c.task_id == identifier))
    if run_id is None:
        return
    lock_backtests(connection, [run_id])
    plan = purge_plan(connection, run_id)
    current = lifecycle_state(connection, run_id)
    if plan is None or plan["task_id"] != identifier or current["state"] != "purging":
        return
    version = current["version"] + 1
    reason = error or "删除任务已中断，确认后可继续。"
    connection.execute(
        lifecycle.update().where(lifecycle.c.run_id == run_id).values(state="purge_failed", version=version)
    )
    connection.execute(plan_table.update().where(plan_table.c.run_id == run_id).values(error=reason))
    record_lifecycle_action(
        connection,
        run_id,
        "purge_failed",
        status,
        plan["requested_version"],
        version,
        actor="system",
        details={"purge_id": plan["purge_id"], "attempt": plan["attempt"], "task_id": identifier, "detail": reason},
    )


@contextmanager
def _execution_lock(connection, run_id):
    params = {"namespace": PUBLICATION_NAMESPACE, "run_id": run_id}
    acquired = connection.scalar(text("SELECT pg_try_advisory_lock(:namespace, hashtext(:run_id))"), params)
    connection.commit()
    if not acquired:
        raise PurgeRejected("该编号仍有进程在处理，请在进程退出后重试。")
    try:
        yield
    finally:
        if not connection.invalidated:
            connection.execute(text("SELECT pg_advisory_unlock(:namespace, hashtext(:run_id))"), params)
            connection.commit()


@contextmanager
def _durable_change(connection):
    # An intent must survive a crash before it is safe to unlink a file.
    with connection.begin():
        connection.execute(text("SET LOCAL synchronous_commit = on"))
        yield


def _current_attempt(connection, task, *, check_ownership=None):
    pinned = task["execution"]
    run_id = pinned["run_id"]
    if check_ownership is not None:
        lock_backtests(connection, [run_id])
    plan = purge_plan(connection, run_id)
    current = lifecycle_state(connection, run_id)
    task_status = connection.scalar(
        select(research_task.c.status).where(
            research_task.c.id == task["id"], research_task.c.kind == BACKTEST_PURGE_KIND
        )
    )
    if (
        plan is None
        or (plan["purge_id"], plan["attempt"], plan["task_id"]) != (pinned["purge_id"], pinned["attempt"], task["id"])
        or current["state"] != "purging"
        or task_status != "running"
    ):
        raise TaskConflict("删除任务身份或状态已变化。")
    if check_ownership is not None:
        if backtest_references(connection, run_id, check_ownership.root):
            raise PurgeRejected("回测已有研究档案引用，已停止彻底删除。")
        if _ownership(connection, check_ownership, run_id) != plan["binding"]:
            raise PurgeRejected("回测的登记工件或数据库归属已发生变化。")
    return current, plan


def _audit_progress(connection, current, plan, action, outcome, **details):
    record_lifecycle_action(
        connection,
        current["run_id"],
        action,
        outcome,
        plan["requested_version"],
        current["version"],
        actor="system",
        details={"purge_id": plan["purge_id"], "attempt": plan["attempt"], "task_id": plan["task_id"], **details},
    )


def _assert_entries(folder, allowed):
    if folder is not None and folder.entries() - set(allowed):
        raise PurgeRejected("回测目录含有未登记或已经处理的同名文件。")


def _process_files(connection, task, plan, folder):
    with connection.begin():
        items = purge_progress(connection, plan["run_id"], plan=plan)["items"]
    expected = plan["binding"]["positions"]
    if (plan["sealed_at"] is not None) and (
        len(items) != int(expected is not None)
        or (items and any(items[0][field] != expected[field] for field in ("relative_path", "sha256")))
        or (items and items[0]["name"] != LEAF)
    ):
        raise PurgeRejected("持久删除清单与登记工件不一致。")
    if plan["sealed_at"] is None:
        _assert_entries(folder, (LEAF,) if expected else ())
        initial = []
        if expected:
            if folder is None or LEAF not in folder.entries():
                raise PurgeRejected("登记的持仓文件在删除前已经缺失。")
            identity = folder.verify(LEAF, expected["sha256"])
            initial.append(
                {
                    "purge_id": plan["purge_id"],
                    "name": LEAF,
                    "relative_path": expected["relative_path"],
                    "sha256": expected["sha256"],
                    "size": identity[2],
                    "state": "pending",
                }
            )
        with _durable_change(connection):
            current, _ = _current_attempt(connection, task)
            if initial:
                connection.execute(
                    item_table.insert().values([{**item, "updated_at": func.clock_timestamp()} for item in initial])
                )
            connection.execute(
                plan_table.update()
                .where(plan_table.c.purge_id == plan["purge_id"])
                .values(sealed_at=func.clock_timestamp())
            )
            _audit_progress(connection, current, plan, "purge_seal", "applied", files=len(initial))
        items = initial

    _remove_items(connection, task, plan, folder, items)


def _remove_items(connection, task, plan, folder, items):
    pending = [item for item in items if item["state"] != "done"]
    entries = folder.entries() if folder is not None else set()
    _assert_entries(folder, (item["name"] for item in pending))
    verified = {}
    for item in pending:
        name = item["name"]
        if name in entries:
            verified[name] = folder.verify(name, item["sha256"], item["size"])
        elif item["state"] != "removing":
            raise PurgeRejected("登记的持仓文件在删除前已经缺失。")
    for index, item in enumerate(pending):
        name = item["name"]
        _assert_entries(folder, (later["name"] for later in pending[index:]))
        key = (item_table.c.purge_id == plan["purge_id"], item_table.c.name == name)
        if name in verified:
            identity = verified[name]
            with _durable_change(connection):
                current, _ = _current_attempt(connection, task)
                connection.execute(
                    item_table.update().where(*key).values(state="removing", updated_at=func.clock_timestamp())
                )
                _audit_progress(
                    connection, current, plan, "purge_intent", "applied", relative_path=item["relative_path"]
                )
            folder.unlink(name, identity)
            outcome = "deleted"
        else:
            if folder is not None:
                folder.sync()
            outcome = "recovered_absent"
        with _durable_change(connection):
            current, _ = _current_attempt(connection, task)
            connection.execute(
                item_table.update().where(*key).values(state="done", outcome=outcome, updated_at=func.clock_timestamp())
            )
            _audit_progress(connection, current, plan, "purge_file", outcome, relative_path=item["relative_path"])


def _complete(connection, task, tasks, store):
    current, plan = _current_attempt(connection, task, check_ownership=store)
    run_id = current["run_id"]
    progress = purge_progress(connection, run_id, plan=plan)
    if (
        plan["sealed_at"] is None
        or len(progress["items"]) != progress["total"]
        or any(item["state"] != "done" for item in progress["items"])
    ):
        raise PurgeRejected("删除清单尚未全部完成。")
    artifacts = connection.execute(run_artifact.delete().where(*_artifacts(run_id)))
    if artifacts.rowcount != progress["total"]:
        raise PurgeRejected("工件登记行数已变化。")
    for table in DETAIL_TABLES:
        result = connection.execute(table.delete().where(table.c.run_id == run_id))
        if result.rowcount != plan["binding"]["counts"][table.name]:
            raise PurgeRejected("数据库附表行数已变化。")
    result = connection.execute(
        research_run.delete().where(*_backtest(run_id), research_run.c.document_sha256 == plan["document_sha256"])
    )
    if result.rowcount != 1:
        raise PurgeRejected("回测原始记录已变化。")
    current["version"] += 1
    connection.execute(
        lifecycle.update().where(lifecycle.c.run_id == run_id).values(state="purged", version=current["version"])
    )
    connection.execute(
        plan_table.update().where(plan_table.c.run_id == run_id).values(purged_at=func.clock_timestamp())
    )
    _audit_progress(connection, current, plan, "purge_complete", "applied", counts=plan["binding"]["counts"])
    tasks.finish(
        task["id"],
        "succeeded",
        connection=connection,
        result={"run_id": run_id, "purge_id": plan["purge_id"], "status": "purged"},
    )


def execute_purge(connection, tasks, task, store):
    run_id = task["execution"]["run_id"]
    with _execution_lock(connection, run_id):
        with connection.begin():
            _, plan = _current_attempt(connection, task, check_ownership=store)
        directory = PurgeDirectory(store.storage_root, plan["binding"]["directory"])
        with directory.open() as folder:
            _process_files(connection, task, plan, folder)
        # Check the current configured path again before removing any SQL ownership records.
        with directory.open() as folder:
            _assert_entries(folder, ())
        with _durable_change(connection):
            _complete(connection, task, tasks, store)
