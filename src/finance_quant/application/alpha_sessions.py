"""Durable orchestration for the existing Alpha-GPT search task."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import literal, select, update
from sqlalchemy.dialects.postgresql import JSONB

from finance_quant.application.alpha_retrieval import autonomous_context
from finance_quant.application.alpha_search import _version
from finance_quant.checksums import canonical_json_sha256
from finance_quant.persistence.alpha_sessions import pending_settlements, record_event, round_rows
from finance_quant.persistence.maintenance import MaintenanceBusy, write_gate
from finance_quant.persistence.schema import alpha_round, alpha_session, alpha_session_event, research_task
from finance_quant.persistence.tasks import lock_submissions, now
from finance_quant.task_contracts import TaskConflict, submission_fingerprint

SESSION_VERSION = "alpha-session-v1"
ROUND_VERSION = "alpha-round-v1"
LIMITS = {"max_rounds": 20, "max_proposals": 100_000_000, "max_model_calls": 100_000_000, "max_search_seconds": 36000}
ACTIVE_TASK_STATES = {"queued", "running"}


def _text(value, maximum, *, required=False):
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise ValueError(f"请输入不超过 {maximum} 字的文本")
    return value.strip()


def _configuration(body):
    if not isinstance(body, dict) or set(body) != {"intent", "autonomous", "budget"}:
        raise ValueError("研究会话需要研究意图、自主模式及总预算")
    if type(body["autonomous"]) is not bool:
        raise ValueError("自主模式设置无效")
    budget = body["budget"]
    if not isinstance(budget, dict) or set(budget) != set(LIMITS):
        raise ValueError("请设置轮次、提议、模型调用和搜索时间上限")
    for key, upper in LIMITS.items():
        lower = 0 if key == "max_model_calls" else 1
        if type(budget[key]) is not int or not lower <= budget[key] <= upper:
            raise ValueError(f"{key} 超出可配置范围")
    return {
        "version": SESSION_VERSION,
        "intent": _text(body["intent"], 1000, required=not body["autonomous"]),
        "autonomous": body["autonomous"],
        "budget": budget,
    }


def _session_row(connection, session_id, *, lock=False):
    query = select(alpha_session).where(alpha_session.c.id == session_id)
    if lock:
        query = query.with_for_update()
    row = connection.execute(query).mappings().first()
    if row is None:
        raise FileNotFoundError("研究会话不存在")
    return row


def _check_replay(row, digest):
    if row is not None and row["request_sha256"] != digest:
        raise TaskConflict("同一次提交的参数已改变，请重新提交")
    return row


def _reservation(plan):
    folds = len(plan["horizon_ids"]) * len(plan["folds"])
    training = plan.get("training")
    proposals = folds * (
        training["batch_size"] * training["updates_per_fold"] if training else plan["budget"]["candidates_per_fold"]
    )
    return {
        "max_rounds": 1,
        "max_proposals": proposals,
        "max_model_calls": proposals if plan["mode"] == "transformer" or plan.get("model_version") else 0,
        "max_search_seconds": min(
            plan["budget"]["total_seconds"],
            len(plan["horizon_ids"]) * len(plan["folds"]) * plan["budget"]["seconds_per_fold"],
        ),
    }


def _remaining(configuration, rows):
    return {
        key: budget - sum(row["reservation"][key] for row in rows) for key, budget in configuration["budget"].items()
    }


def _can_reserve(remaining, reservation):
    return all(remaining[key] >= value for key, value in reservation.items())


def _public_session(row, rounds):
    return {
        "session_id": row["id"],
        **row["configuration"],
        "created_at": row["created_at"].isoformat(),
        "cancelled_at": row["cancelled_at"].isoformat() if row["cancelled_at"] else None,
        "remaining": _remaining(row["configuration"], rounds),
        "current_round_id": rounds[-1]["id"] if rounds else None,
    }


def create_session(connection, body, key):
    digest = submission_fingerprint("alpha-session", body, key)
    configuration = _configuration(body)
    with connection.begin():
        lock_submissions(connection)
        existing = (
            connection.execute(select(alpha_session).where(alpha_session.c.idempotency_key == key)).mappings().first()
        )
        if _check_replay(existing, digest) is not None:
            return _public_session(existing, round_rows(connection, existing["id"]))
        identifier = "session-" + uuid.uuid4().hex
        row = (
            connection.execute(
                alpha_session.insert()
                .values(id=identifier, idempotency_key=key, request_sha256=digest, configuration=configuration)
                .returning(alpha_session)
            )
            .mappings()
            .one()
        )
        record_event(connection, identifier, "created", {})
        return _public_session(row, ())


def list_sessions(connection):
    rows = (
        connection.execute(
            select(alpha_session).order_by(alpha_session.c.created_at.desc(), alpha_session.c.id.desc()).limit(100)
        )
        .mappings()
        .all()
    )
    return {"items": [_public_session(row, round_rows(connection, row["id"])) for row in rows]}


def _public_round(connection, store, row, *, cancel_requested=False):
    task = store.get(row["task_id"], connection=connection)
    holdout = store.get(row["holdout_task_id"], connection=connection) if row["holdout_task_id"] else None
    status = (row["holdout_outcome"] or holdout["status"]) if holdout else (row["outcome"] or task["status"])
    if cancel_requested and status == "running":
        status = "cancelling"
    return {
        "round_id": row["id"],
        "parent_round_id": row["parent_id"],
        "ordinal": row["ordinal"],
        "task_id": row["task_id"],
        "task": task,
        "holdout_task": holdout,
        "status": status,
        "plan": row["plan"],
        "reserved": row["reservation"],
        "usage": ((task["result"] or {}).get("alpha_search") or {}).get("usage"),
        "created_at": row["created_at"].isoformat(),
        "settled_at": row["settled_at"].isoformat() if row["settled_at"] else None,
    }


def get_session(connection, store, session_id):
    session = _session_row(connection, session_id)
    rounds = round_rows(connection, session_id)
    events = connection.execute(
        select(alpha_session_event)
        .where(alpha_session_event.c.session_id == session_id)
        .order_by(alpha_session_event.c.id)
    ).mappings()
    return {
        **_public_session(session, rounds),
        "rounds": [
            _public_round(connection, store, row, cancel_requested=session["cancelled_at"] is not None)
            for row in rounds
        ],
        "events": [
            {
                "event": event["event"],
                "round_id": event["round_id"],
                "detail": event["detail"],
                "created_at": event["created_at"].isoformat(),
            }
            for event in events
        ],
    }


def _round_input(body):
    if (
        not isinstance(body, dict)
        or not {"search"}.issubset(body)
        or set(body) - {"parent_round_id", "feedback", "search", "retrieval", "holdout_policy"}
    ):
        raise ValueError("轮次需要搜索配置，并可填写父轮、反馈与已核资料")
    parent_id = body.get("parent_round_id")
    retrieval = body.get("retrieval", [])
    if parent_id is not None and (not isinstance(parent_id, str) or len(parent_id) > 70):
        raise ValueError("父轮编号无效")
    if not isinstance(body["search"], dict) or not isinstance(retrieval, (list, dict)):
        raise ValueError("搜索配置或检索证据格式无效")
    feedback = body.get("feedback")
    if isinstance(feedback, dict) and set(feedback) <= {"text", "candidate_id"}:
        candidate = feedback.get("candidate_id")
        feedback = {
            "text": _text(feedback.get("text", ""), 1000),
            "candidate_id": _text(candidate, 100) if candidate is not None else None,
        }
    else:
        feedback = {"text": _text(feedback if feedback is not None else "", 1000), "candidate_id": None}
    policy = body.get("holdout_policy")
    if policy is not None and policy not in ("seal", "evaluate"):
        raise ValueError("请选封存或评价原留出窗口")
    return parent_id, feedback, retrieval, policy


def _holdout_overlap(connection, rows, plan):
    target = [fold["test"] for fold in plan["folds"]]
    for row in rows:
        identifier = row["holdout_task_id"] if row["plan"]["selection_only"] else row["task_id"]
        if not identifier:
            continue
        completed = connection.execute(
            select(research_task.c.result).where(research_task.c.id == identifier)
        ).scalar_one()
        report = (completed or {}).get("alpha_search") or {}
        if report.get("holdout_state") != "evaluated":
            continue
        for earlier in row["plan"]["search"]["folds"]:
            first, last = earlier["test"]
            if any(left <= last and first <= right for left, right in target):
                return True
    return False


def _winner_ids(report):
    return {
        fold["winner"] for entry in report.get("horizons", []) for fold in entry.get("folds", []) if fold.get("winner")
    }


def _enqueue(
    connection,
    store,
    session,
    rows,
    parent,
    request,
    execution,
    key,
    digest,
    feedback,
    retrieval,
    *,
    automatic,
    holdout_policy=None,
    hypothesis=None,
):
    search = execution["plan"]
    if execution["mode"] != "alpha_search":
        raise ValueError("轮次需要 Alpha-GPT 搜索")
    remaining = _remaining(session["configuration"], rows)
    reservation = _reservation(search)
    if not _can_reserve(remaining, reservation):
        raise TaskConflict("研究会话剩余预算不足，请调整本轮提议或时间")
    remaining_after = {key: value - reservation[key] for key, value in remaining.items()}
    autonomous = session["configuration"]["autonomous"]
    if autonomous and holdout_policy is not None:
        raise ValueError("自主会话按总预算决定何时评价留出")
    selection_only = _can_reserve(remaining_after, reservation) if autonomous else holdout_policy == "seal"
    old_plan = parent["plan"]["search"] if parent else {}
    changes = {
        name: {"before": old_plan.get(name), "after": value}
        for name, value in search.items()
        if old_plan.get(name) != value
    }
    plan = {
        "version": ROUND_VERSION,
        "session_id": session["id"],
        "parent_round_id": parent["id"] if parent else None,
        "feedback": feedback,
        "retrieval": retrieval,
        "changes": changes,
        "search": search,
        "automatic": automatic,
        "selection_only": selection_only,
        "historical_replay": _holdout_overlap(connection, rows, search),
    }
    if hypothesis is not None:
        plan["hypothesis"] = hypothesis
    identifier = "round-" + canonical_json_sha256({"plan": plan, "sequence": len(rows) + 1})
    task_key = "ar-" + canonical_json_sha256({"session": session["id"], "key": key})
    pinned = {**execution, "alpha_round_id": identifier, "selection_only": selection_only}
    queue_task = store.create({**request, "alpha_round_id": identifier}, pinned, task_key, connection=connection)
    row = (
        connection.execute(
            alpha_round.insert()
            .values(
                id=identifier,
                session_id=session["id"],
                parent_id=plan["parent_round_id"],
                ordinal=len(rows) + 1,
                idempotency_key=key,
                request_sha256=digest,
                task_id=queue_task["id"],
                plan=plan,
                reservation=reservation,
            )
            .returning(alpha_round)
        )
        .mappings()
        .one()
    )
    record_event(connection, session["id"], "round_queued", {"task_id": queue_task["id"]}, round_id=identifier)
    return _public_round(connection, store, row)


def _existing_round(connection, session_id, key, digest):
    row = (
        connection.execute(
            select(alpha_round).where(alpha_round.c.session_id == session_id, alpha_round.c.idempotency_key == key)
        )
        .mappings()
        .first()
    )
    return _check_replay(row, digest)


def submit_round(connection, service, session_id, body, key, *, prepare, review_context=None):
    digest = submission_fingerprint("alpha-round", body, key)
    parent_id, feedback, retrieval, policy = _round_input(body)
    with connection.begin():
        session = _session_row(connection, session_id)
        previous = _existing_round(connection, session_id, key, digest)
        if previous is not None:
            return _public_round(connection, service.store, previous)
    hypothesis = None
    if review_context is not None:
        retrieval, hypothesis = review_context(retrieval, session["configuration"], body["search"].get("fields"))
    request, execution = prepare(service, body["search"])
    with connection.begin():
        lock_submissions(connection)
        session = _session_row(connection, session_id, lock=True)
        previous = _existing_round(connection, session_id, key, digest)
        if previous is not None:
            return _public_round(connection, service.store, previous)
        if session["cancelled_at"] is not None:
            raise TaskConflict("研究会话已停止")
        rows = round_rows(connection, session_id)
        if _has_outstanding_work(rows):
            raise TaskConflict("当前轮次仍在运行或等待结算")
        parent = next((row for row in rows if row["id"] == parent_id), None)
        if bool(rows) != bool(parent) or (parent_id is not None and parent is None):
            raise ValueError("请选择当前会话中已完成的父轮")
        if feedback["candidate_id"]:
            original = service.store.get(parent["task_id"], connection=connection) if parent else {}
            result = (original.get("result") or {}).get("alpha_search", {})
            if feedback["candidate_id"] not in _winner_ids(result):
                raise ValueError("反馈候选不在父轮已验证的选择中")
        return _enqueue(
            connection,
            service.store,
            session,
            rows,
            parent,
            request,
            execution,
            key,
            digest,
            feedback,
            retrieval,
            automatic=False,
            holdout_policy=policy,
            hypothesis=hypothesis,
        )


def _has_outstanding_work(rows):
    return any(
        row["settled_at"] is None or (row["holdout_task_id"] and row["holdout_settled_at"] is None) for row in rows
    )


def request_holdout(connection, store, session_id, round_id, body, key):
    if body != {}:
        raise ValueError("留出评价使用原轮的冻结窗口")
    submission_fingerprint("alpha-holdout", {"session_id": session_id, "round_id": round_id}, key)
    with connection.begin():
        lock_submissions(connection)
        session = _session_row(connection, session_id, lock=True)
        rows = round_rows(connection, session_id)
        replay = next((entry for entry in rows if entry["holdout_key"] == key), None)
        if replay is not None:
            if replay["id"] != round_id:
                raise TaskConflict("同一次提交的轮次已改变，请重新提交")
            return _public_round(connection, store, replay)
        row = next((entry for entry in rows if entry["id"] == round_id), None)
        if row is None:
            raise FileNotFoundError("研究轮次不存在")
        if session["cancelled_at"] is not None or session["configuration"]["autonomous"]:
            raise TaskConflict("当前会话无法手动评价留出")
        if row["holdout_task_id"] or row["outcome"] != "awaiting_feedback" or _has_outstanding_work(rows):
            raise TaskConflict("请在各轮训练与验证封存后评价留出")
        search = store.get(row["task_id"], private=True, connection=connection)
        report = (search["result"] or {}).get("alpha_search") or {}
        if search["status"] != "succeeded" or report.get("holdout_state") != "sealed" or not _winner_ids(report):
            raise TaskConflict("该轮没有可用于留出评价的封存选优")
        execution = {
            **search["execution"],
            "attempt_id": search["id"],
            "selection_only": False,
            "holdout_only": True,
            "expected_selection_sha256": report["selection_sha256"],
        }
        holdout_key = "ah-" + canonical_json_sha256({"session_id": session_id, "key": key})
        request = {**search["request"], "name": "Alpha-GPT 留出评价", "selection_task_id": search["id"]}
        queued = store.create(request, execution, holdout_key, connection=connection)
        row = (
            connection.execute(
                update(alpha_round)
                .where(alpha_round.c.id == round_id)
                .values(holdout_task_id=queued["id"], holdout_key=key)
                .returning(alpha_round)
            )
            .mappings()
            .one()
        )
        record_event(connection, session_id, "holdout_queued", {"task_id": queued["id"]}, round_id=round_id)
        return _public_round(connection, store, row)


def cancel_session(connection, store, session_id):
    with connection.begin():
        lock_submissions(connection)
        session = _session_row(connection, session_id, lock=True)
        if session["cancelled_at"] is None:
            instant = now()
            connection.execute(
                update(alpha_session).where(alpha_session.c.id == session_id).values(cancelled_at=instant)
            )
            own_rounds = alpha_round.c.session_id == session_id
            tasks = (
                select(alpha_round.c.task_id)
                .where(own_rounds)
                .union(select(alpha_round.c.holdout_task_id).where(own_rounds))
            )
            connection.execute(
                update(research_task)
                .where(research_task.c.id.in_(tasks), research_task.c.status == "queued")
                .values(status="cancelled", stage="finished", message="已取消排队", finished_at=instant)
            )
            connection.execute(
                update(research_task)
                .where(research_task.c.id.in_(tasks), research_task.c.status == "running")
                .values(execution=research_task.c.execution.op("||")(literal({"stop_requested": True}, type_=JSONB)))
            )
            record_event(connection, session_id, "cancel_requested", {})
        return get_session(connection, store, session_id)


def _child_seeds(report, plan):
    overrides = {}
    excluded = []
    allowed = set(plan["field_names"])
    transformer = plan["mode"] == "transformer"
    slots = plan["budget"]["candidates_per_fold"]
    reserved = 1 if transformer else 2 if plan.get("model_version") else 0
    inherited_slots = max(0, slots - reserved)
    for entry in report.get("horizons", []):
        for fold in entry.get("folds", []):
            winner = fold.get("winner")
            chosen = next((attempt for attempt in fold.get("attempts", []) if attempt["formula_id"] == winner), None)
            if not winner or not chosen:
                continue
            expression = chosen["expression"]
            segment = f"{entry['horizon_id']}:{fold['fold']}"
            previous = plan.get("seed_overrides", {}).get(segment, plan["seeds"])
            # Neither another fold's later observations nor its selected candidates seed this fold.
            try:
                _version(expression, allowed)
            except (ValueError, RecursionError):
                excluded.append(
                    {
                        "horizon_id": entry["horizon_id"],
                        "fold": fold["fold"],
                        "formula_id": winner,
                        "reason": "inherited_expression_outside_scope",
                    }
                )
                continue
            seeds = [expression]
            if isinstance(expression, str):
                derived = f"rolling_mean(({expression}), 2)"
                try:
                    _version(derived, allowed)
                except (ValueError, RecursionError):
                    pass
                else:
                    seeds = [expression, derived] if transformer else [derived, expression]
            seeds.extend(seed for seed in previous if seed not in seeds)
            overrides[segment] = seeds[:inherited_slots]
    return overrides, excluded


def _task_outcome(session, task):
    report = (task.get("result") or {}).get("alpha_search", {})
    selection = report.get("holdout_state")
    statuses = {fold.get("status", entry["status"]) for entry in report.get("horizons", []) for fold in entry["folds"]}
    cancelled_at = session["cancelled_at"]
    finished_at = datetime.fromisoformat(task["finished_at"]) if task["finished_at"] else None
    stopped = cancelled_at is not None and (finished_at is None or finished_at >= cancelled_at)
    if stopped or task["status"] == "cancelled" or selection == "cancelled":
        outcome = "cancelled"
    elif task["status"] != "succeeded":
        outcome = task["status"]
    elif "completed" in statuses:
        outcome = "completed" if statuses == {"completed"} else "partially_completed"
    elif "selected" in statuses and cancelled_at is None:
        outcome = "selected"
    elif "selected" in statuses:
        outcome = "cancelled"
    elif "failed" in statuses:
        outcome = "failed"
    elif statuses == {"not_run"}:
        outcome = "not_run"
    else:
        outcome = "no_qualified_candidate"
    return outcome


def _settle_round(connection, store, session, row, task):
    outcome = _task_outcome(session, task)
    report = (task.get("result") or {}).get("alpha_search", {})
    if outcome == "selected" and not session["configuration"]["autonomous"]:
        outcome = "awaiting_feedback"
    if outcome == "selected":
        execution = task["execution"]
        rows = round_rows(connection, session["id"])
        plan = execution["plan"]
        seeds, excluded = _child_seeds(report, plan)
        if _can_reserve(_remaining(session["configuration"], rows), _reservation(plan)):
            child_plan = {name: value for name, value in plan.items() if name != "seed_overrides"}
            if seeds:
                child_plan["seed_overrides"] = seeds
            feedback = {
                "text": "根据父轮验证通过的候选生成下一轮种子" if seeds else "按本轮允许字段生成种子",
                "candidate_id": None,
                "selection_sha256": report["selection_sha256"],
                "candidate_ids": sorted(_winner_ids(report)),
                "excluded_candidates": excluded,
            }
            parent_request = {key: value for key, value in task["request"].items() if key != "alpha_round_id"}
            retrieval = row["plan"]["retrieval"]
            hypothesis = None
            if row["plan"].get("hypothesis") is not None:
                retrieval, hypothesis = autonomous_context(
                    session["configuration"]["intent"],
                    child_plan["field_names"],
                    retrieval,
                    parent_selection_sha256=report["selection_sha256"],
                )
            _enqueue(
                connection,
                store,
                session,
                rows,
                row,
                parent_request,
                {**execution, "plan": child_plan},
                "auto-" + row["id"],
                canonical_json_sha256(child_plan),
                feedback,
                retrieval,
                automatic=True,
                hypothesis=hypothesis,
            )
        else:
            outcome = "budget_exhausted"
    connection.execute(
        update(alpha_round).where(alpha_round.c.id == row["id"]).values(settled_at=now(), outcome=outcome)
    )
    record_event(
        connection,
        session["id"],
        "round_settled",
        {"outcome": outcome, "usage": report.get("usage"), "selection_sha256": report.get("selection_sha256")},
        round_id=row["id"],
    )


def _settle_holdout(connection, session, row, task):
    outcome = _task_outcome(session, task)
    connection.execute(
        update(alpha_round)
        .where(alpha_round.c.id == row["id"])
        .values(holdout_settled_at=now(), holdout_outcome=outcome)
    )
    record_event(
        connection, session["id"], "holdout_settled", {"outcome": outcome, "task_id": task["id"]}, round_id=row["id"]
    )


def advance_sessions(store):
    """Settle completed tasks and append at most one child per parent transaction."""
    with store.engine.connect() as discovery:
        candidates = pending_settlements(discovery)
    for session_id, round_id, task_id in candidates:
        try:
            with write_gate(store.engine) as connection, connection.begin():
                lock_submissions(connection)
                session = _session_row(connection, session_id, lock=True)
                row = connection.execute(select(alpha_round).where(alpha_round.c.id == round_id)).mappings().first()
                if row is None:
                    continue
                task = store.get(task_id, private=True, connection=connection)
                if task["status"] in ACTIVE_TASK_STATES:
                    continue
                if task_id == row["holdout_task_id"] and row["holdout_settled_at"] is None:
                    _settle_holdout(connection, session, row, task)
                elif task_id == row["task_id"] and row["settled_at"] is None:
                    _settle_round(connection, store, session, row, task)
        except (MaintenanceBusy, TaskConflict):
            # A maintenance lock or full queue postpones settlement until the next Worker poll.
            continue
