"""Append-only strategy configurations. Tasks and accounts keep their own lifecycle."""

import json
import re
from uuid import uuid4

from sqlalchemy import func, select

from finance_quant.persistence.formula_library import active_revision
from finance_quant.persistence.results import visible_account_summaries
from finance_quant.persistence.schema import research_task as tasks
from finance_quant.persistence.schema import strategy_revision as versions
from finance_quant.persistence.tasks import lock_submissions
from finance_quant.task_contracts import TaskConflict


def strategy_ref(identifier, revision):
    if (
        not isinstance(identifier, str)
        or not re.fullmatch(r"strategy-[a-f0-9]{32}", identifier)
        or type(revision) is not int
        or not 1 <= revision <= 2147483647
    ):
        raise ValueError("策略编号或版本无效")
    return {"id": identifier, "revision": revision}


def _identity(row):
    return {
        "id": row["strategy_id"],
        "revision": row["revision"],
        "name": row["name"],
        "created_at": row["created_at"].isoformat(),
    }


def _summary(row):
    request = json.loads(row["document"])["request"]
    return {
        **_identity(row),
        "factor_count": len(request["factors"]),
        "dynamic": "allocation" in request,
        "frequency": request["backtest"]["rebalance_frequency"],
        "start": request["backtest"]["start"],
        "end": request["backtest"]["end"],
        "topk": request["backtest"]["topk"],
        "pool": request["data"]["mode"],
    }


def latest_strategies(connection):
    latest = (
        select(versions)
        .distinct(versions.c.strategy_id)
        .order_by(versions.c.strategy_id, versions.c.revision.desc())
        .subquery()
    )
    rows = connection.execute(select(latest).order_by(latest.c.created_at.desc(), latest.c.strategy_id)).mappings()
    return [_summary(row) for row in rows]


def strategy_record(connection, ref):
    row = (
        connection.execute(
            select(versions).where(versions.c.strategy_id == ref["id"], versions.c.revision == ref["revision"])
        )
        .mappings()
        .first()
    )
    if not row:
        raise FileNotFoundError("找不到指定策略版本")
    return {**_identity(row), **json.loads(row["document"])}


def strategy_details(connection, ref):
    record = strategy_record(connection, ref)
    history = connection.execute(
        select(versions.c.strategy_id, versions.c.revision, versions.c.name, versions.c.created_at)
        .where(versions.c.strategy_id == ref["id"])
        .order_by(versions.c.revision.desc())
    ).mappings()
    source = tasks.c.execution["strategy_source"]
    runs = connection.execute(
        select(tasks.c.id, tasks.c.kind, tasks.c.status, tasks.c.created_at, tasks.c.request, tasks.c.result)
        .where(source["id"].astext == ref["id"], source["revision"].astext == str(ref["revision"]))
        .order_by(tasks.c.created_at.desc(), tasks.c.id)
    ).mappings()
    rows = list(runs)
    accounts = visible_account_summaries(
        connection, {identifier for row in rows if (identifier := (row["result"] or {}).get("backtest_run_id"))}
    )
    links = []
    for row in rows:
        request = row["request"]
        comparison = row["kind"] == "experiment"
        period = request["plan"]["periods"]["analysis"] if comparison else request["backtest"]
        result = row["result"] or {}
        account = accounts.get(result.get("backtest_run_id"))
        links.append(
            {
                "task_id": row["id"],
                "status": row["status"],
                "created_at": row["created_at"].isoformat(),
                "start": period["start"],
                "end": period["end"],
                "comparison": comparison,
                "experiment_run_id": result.get("experiment_run_id"),
                "backtest_run_id": account["id"] if account else None,
                "metrics": account["metrics"] if account else None,
            }
        )
    return {
        **{k: record[k] for k in ("id", "revision", "name", "created_at", "request", "origin")},
        "history": [_identity(row) for row in history],
        "runs": links,
    }


def saved_strategy_receipt(connection, key, fingerprint):
    row = connection.execute(select(versions).where(versions.c.idempotency_key == key)).mappings().first()
    if row is None:
        return None
    if row["fingerprint"] != fingerprint:
        raise TaskConflict("同一次策略保存的参数已改变，请重新提交")
    return _identity(row)


def append_strategy(connection, document, key, fingerprint, *, base=None, active_references=None):
    lock_submissions(connection)
    if replay := saved_strategy_receipt(connection, key, fingerprint):
        return replay
    for entry_id, number in (active_references or {}).items():
        active_revision(connection, entry_id, number)
    identifier, revision = "strategy-" + uuid4().hex, 1
    if base is not None:
        identifier = base["id"]
        latest = connection.scalar(select(func.max(versions.c.revision)).where(versions.c.strategy_id == identifier))
        if latest is None:
            raise FileNotFoundError("找不到指定策略")
        if latest != base["revision"]:
            raise TaskConflict("策略已经更新，请打开最新版本后编辑，或复制当前版本")
        revision = latest + 1
    row = (
        connection.execute(
            versions.insert()
            .values(
                strategy_id=identifier,
                revision=revision,
                name=document["request"]["name"],
                idempotency_key=key,
                fingerprint=fingerprint,
                document=json.dumps(document, ensure_ascii=False, allow_nan=False),
            )
            .returning(versions)
        )
        .mappings()
        .one()
    )
    return _identity(row)
