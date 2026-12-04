"""Queries shared by the Alpha-GPT queue and its session API."""

from sqlalchemy import select

from finance_quant.persistence.schema import alpha_round, alpha_session, alpha_session_event, research_task


def record_event(connection, session_id, event, detail, *, round_id=None):
    connection.execute(
        alpha_session_event.insert().values(session_id=session_id, round_id=round_id, event=event, detail=detail)
    )


def round_rows(connection, session_id):
    return (
        connection.execute(
            select(alpha_round).where(alpha_round.c.session_id == session_id).order_by(alpha_round.c.ordinal)
        )
        .mappings()
        .all()
    )


def cancelled_task(connection, task_id, *, lock=False):
    query = (
        select(alpha_session.c.cancelled_at)
        .join(alpha_round, alpha_round.c.session_id == alpha_session.c.id)
        .where((alpha_round.c.task_id == task_id) | (alpha_round.c.holdout_task_id == task_id))
    )
    if lock:
        query = query.with_for_update(of=alpha_session)
    return connection.execute(query).scalar_one_or_none() is not None


def pending_settlements(connection, *, limit=20):
    search = (research_task.c.id == alpha_round.c.task_id) & alpha_round.c.settled_at.is_(None)
    holdout = (research_task.c.id == alpha_round.c.holdout_task_id) & alpha_round.c.holdout_settled_at.is_(None)
    return connection.execute(
        select(alpha_round.c.session_id, alpha_round.c.id, research_task.c.id)
        .join(research_task, search | holdout)
        .where(research_task.c.status.not_in(("queued", "running")))
        .order_by(alpha_round.c.created_at, alpha_round.c.id)
        .limit(limit)
    ).all()
