"""Visibility and publication ordering for immutable PostgreSQL backtest results."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, literal_column, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert

from finance_quant.alpha_lab.resources import legacy_references

from .schema import backtest_lifecycle as lifecycle
from .schema import backtest_lifecycle_audit as audit
from .schema import backtest_purge, backtest_purge_item, research_run

# The two-int namespaces are independent of existing bigint locks.
PUBLICATION_NAMESPACE = 663420123
PURGE_STATES = ("purging", "purge_failed", "purged")


def lock_publication(connection, run_id: str, *, wait: bool = True) -> bool:
    function = "pg_advisory_xact_lock" if wait else "pg_try_advisory_xact_lock"
    result = connection.scalar(
        text(f"SELECT {function}(:namespace, hashtext(:run_id))"),
        {"namespace": PUBLICATION_NAMESPACE, "run_id": run_id},
    )
    return wait or bool(result)


def require_publishable(connection, run_id: str) -> None:
    blocking = connection.scalar(
        select(lifecycle.c.state).where(lifecycle.c.run_id == run_id, lifecycle.c.state.in_(PURGE_STATES))
    )
    if blocking is not None:
        raise ValueError("此回测编号已进入彻底删除流程，无法再发布同编号研究工件。")


def backtest_is_hidden():
    return (
        select(lifecycle.c.run_id)
        .where(lifecycle.c.run_id == research_run.c.id, lifecycle.c.state != "active")
        .correlate(research_run)
        .exists()
    )


def lock_backtests(connection, run_ids):
    return {
        row.id: row.document_sha256
        for row in connection.execute(
            select(research_run.c.id, research_run.c.document_sha256)
            .where(research_run.c.category == "backtests", research_run.c.id.in_(run_ids))
            .order_by(research_run.c.id)
            .with_for_update()
        )
    }


def require_active_backtests(connection, run_ids):
    """Read visibility after acquiring the same row locks used by hide/restore."""
    found = lock_backtests(connection, run_ids)
    missing = set(run_ids) - found.keys()
    if missing:
        raise ValueError(f"回测结果不存在：{min(missing)}")
    hidden = connection.scalar(
        select(lifecycle.c.run_id)
        .where(lifecycle.c.run_id.in_(run_ids), lifecycle.c.state != "active")
        .order_by(lifecycle.c.run_id)
        .limit(1)
    )
    if hidden is not None:
        raise ValueError(f"回测 {hidden} 已移出列表，请恢复回测后重试。")
    return found


def check_experiment_backtests(connection, document):
    references = [
        (row["backtest_run_id"], (row.get("artifact_sha256") or {}).get("backtests"))
        for row in document.get("rows", [])
        if row.get("backtest_run_id") is not None
    ]
    if references:
        actual = require_active_backtests(connection, sorted({run_id for run_id, _ in references}))
        for run_id, expected in references:
            if actual[run_id] != expected:
                raise ValueError(f"回测 {run_id} 的存档摘要已变化，无法发布方案比较。")


def lifecycle_state(connection, run_id: str) -> dict[str, Any]:
    row = connection.execute(select(lifecycle).where(lifecycle.c.run_id == run_id)).mappings().one_or_none()
    if row is not None:
        return dict(row)
    return {"run_id": run_id, "state": "active", "version": 0, "hidden_at": None, "retain_until": None}


def read_lifecycle(
    connection, run_id: str, *, audit_before: int | None = None, audit_actions_only: bool = False
) -> dict[str, Any] | None:
    state = lifecycle_state(connection, run_id)
    name = connection.scalar(
        select(research_run.c.name).where(research_run.c.id == run_id, research_run.c.category == "backtests")
    )
    if name is None and state["state"] != "purged":
        return None
    history = select(audit).where(audit.c.run_id == run_id).order_by(audit.c.id.desc()).limit(51)
    if audit_before is not None:
        history = history.where(audit.c.id < audit_before)
    if audit_actions_only:
        history = history.where(audit.c.outcome == "applied")
    audit_rows = connection.execute(history).mappings().all()

    purge = purge_progress(connection, run_id)
    deadline = state["retain_until"]
    return {
        **state,
        "name": name,
        "purge": purge,
        "retention_elapsed": deadline is not None and deadline <= connection.scalar(select(func.clock_timestamp())),
        "audit": [dict(row) for row in audit_rows[:50]],
        "next_audit_before": audit_rows[49]["id"] if len(audit_rows) > 50 else None,
    }


def experiment_references(connection, run_id: str) -> list[dict[str, Any]]:
    rows = research_run.c.payload.op("->", return_type=JSONB)(literal_column("'rows'"))
    matches = connection.execute(
        select(research_run.c.id, research_run.c.name, research_run.c.metadata["validation_kind"].astext)
        .where(
            research_run.c.category == literal_column("'experiments'"),
            rows.contains([{"backtest_run_id": run_id}]),
        )
        .order_by(research_run.c.id)
    )
    return [
        {"id": identifier, "validation_kind": kind, "name": name, "href": f"/experiments/{identifier}"}
        for identifier, name, kind in matches
    ]


def backtest_references(connection, run_id: str, root=None) -> list[dict[str, Any]]:
    result = experiment_references(connection, run_id)
    rows = research_run.c.payload.op("->", return_type=JSONB)(literal_column("'rows'"))
    matches = connection.execute(
        select(research_run.c.id, research_run.c.name, research_run.c.metadata)
        .where(research_run.c.category == "alpha_archives", rows.contains([{"backtest_run_id": run_id}]))
        .order_by(research_run.c.id)
    )
    seen = set()
    for identifier, name, meta in matches:
        seen.add((meta["kind"], meta["owner"]))
        result.append(
            {
                "id": identifier,
                "name": name,
                "validation_kind": meta["kind"],
                "model_id": meta["model_id"],
                "owner": meta["owner"],
                "formula_id": meta.get("formula_id"),
            }
        )
    if root is not None:
        related = {
            run_id,
            *connection.scalars(
                select(research_run.c.id).where(
                    research_run.c.category == "backtests", research_run.c.metadata["execution_run_id"].astext == run_id
                )
            ),
        }
        result.extend(legacy_references(root, related, seen))
    return result


def purge_plan(connection, run_id: str):
    return connection.execute(select(backtest_purge).where(backtest_purge.c.run_id == run_id)).mappings().one_or_none()


def purge_progress(connection, run_id: str, *, plan=None):
    if plan is None:
        plan = purge_plan(connection, run_id)
    if plan is None:
        return None
    items = (
        connection.execute(
            select(backtest_purge_item)
            .where(backtest_purge_item.c.purge_id == plan["purge_id"])
            .order_by(backtest_purge_item.c.name)
        )
        .mappings()
        .all()
    )
    return {
        **{
            key: plan[key]
            for key in ("purge_id", "task_id", "attempt", "error", "sealed_at", "purged_at", "document_sha256")
        },
        "total": int(plan["binding"]["positions"] is not None),
        "items": [dict(item) for item in items],
    }


def record_lifecycle_action(
    connection, run_id, action, outcome, requested_version, version, *, details=None, actor="unauthenticated"
):
    connection.execute(
        audit.insert().values(
            run_id=run_id,
            action=action,
            outcome=outcome,
            requested_version=requested_version,
            version=version,
            request_id=uuid4().hex,
            actor=actor,
            occurred_at=func.clock_timestamp(),
            details=details,
        )
    )


def change_lifecycle(
    connection, run_id: str, action: str, version: int, retention_days: int, *, root=None
) -> tuple[int, dict[str, Any]]:
    found = lock_backtests(connection, [run_id])
    current = lifecycle_state(connection, run_id)
    now = connection.scalar(select(func.clock_timestamp()))
    target = "soft_deleted" if action == "hide" else "active"
    state = current["state"]
    current_version = current["version"]
    body: dict[str, Any]
    if not found and state != "purged":
        outcome, status, body = "not_found", 404, {"detail": "回测结果不存在"}
    elif state == "purged" and action == "restore":
        outcome, status, body = (
            "already_purged",
            409,
            {"code": "already_purged", "detail": "此回测已彻底删除，无法恢复。"},
        )
    elif state == "purged" or (state == target and version in (current_version, current_version - 1)):
        outcome, status, body = "idempotent", 200, {**current, "idempotent": True}
    elif version != current_version:
        outcome, status, body = (
            "stale_state",
            409,
            {
                "code": "stale_state",
                "detail": "回测状态已变化，请刷新后重试。",
            },
        )

    elif state in {"purging", "purge_failed"}:
        outcome, status, body = (
            "purge_in_progress",
            409,
            {"code": "purge_in_progress", "detail": "此回测已进入彻底删除流程，无法恢复。"},
        )
    elif action == "hide" and (references := backtest_references(connection, run_id, root)):
        outcome, status, body = (
            "referenced",
            409,
            {
                "code": "referenced",
                "detail": "此回测被因子研究档案引用，无法移出。"
                if any("model_id" in item for item in references)
                else "此回测已被存档的方案比较引用，无法移出。",
                "references": references,
            },
        )
    else:
        current_version += 1
        current = {
            "run_id": run_id,
            "state": target,
            "version": current_version,
            "hidden_at": now if action == "hide" else None,
            "retain_until": now + timedelta(days=retention_days) if action == "hide" else None,
        }
        statement = insert(lifecycle).values(**current)
        connection.execute(
            statement.on_conflict_do_update(
                index_elements=[lifecycle.c.run_id],
                set_={name: value for name, value in current.items() if name != "run_id"},
            )
        )
        outcome, status, body = "applied", 200, {**current, "idempotent": False}

    record_lifecycle_action(
        connection,
        run_id,
        action,
        outcome,
        version,
        current_version if status != 404 else None,
        details={"references": body["references"]} if outcome == "referenced" else None,
    )
    return status, body
