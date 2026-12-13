"""Append-only saved formula revisions and transactional mutation receipts."""

from __future__ import annotations

import json
import re
from datetime import UTC
from uuid import uuid4

from sqlalchemy import select

from finance_quant.persistence.schema import formula_discovery as discoveries
from finance_quant.persistence.schema import formula_revision as revisions
from finance_quant.persistence.tasks import lock_submissions
from finance_quant.task_contracts import TaskConflict, submission_fingerprint

ENTRY_ID = re.compile(r"saved-formula-[0-9a-f]{32}")


def _public(row):
    return {
        **json.loads(row["document"]),
        "id": row["entry_id"],
        "revision": row["revision"],
        "created_at": row["created_at"].astimezone(UTC).isoformat(),
    }


def active_formulas(connection) -> list[dict]:
    latest = (
        select(revisions)
        .distinct(revisions.c.entry_id)
        .order_by(revisions.c.entry_id, revisions.c.revision.desc())
        .subquery()
    )
    rows = connection.execute(select(latest).order_by(latest.c.created_at.desc(), latest.c.entry_id)).mappings()
    return [entry for row in rows if not (entry := _public(row))["removed"]]


def _entry_rows(entry_id):
    if not isinstance(entry_id, str) or not ENTRY_ID.fullmatch(entry_id):
        raise FileNotFoundError("公式不存在")
    return select(revisions).where(revisions.c.entry_id == entry_id).order_by(revisions.c.revision.desc())


def _origin(document):
    return {
        k: document[k]
        for k in ("source", "expression", "formula_id", "training_source", "template_source")
        if k in document
    }


def formula_history(connection, entry_id) -> list[dict]:
    rows = connection.execute(_entry_rows(entry_id)).mappings()
    result = [_public(row) for row in rows]
    if not result:
        raise FileNotFoundError("公式不存在")
    rows = connection.execute(
        select(discoveries)
        .where(discoveries.c.entry_id == entry_id)
        .order_by(discoveries.c.created_at, discoveries.c.idempotency_key)
    ).mappings()
    origins: dict[tuple[int, str], list[dict]] = {}
    for record in rows:
        origin = json.loads(record["origin"])
        group = origins.setdefault((record["revision"], origin["formula_id"]), [])
        if origin not in group:
            group.append(origin)
    for item in result:
        key = (item["revision"], item["formula_id"])
        extra = [o for o in origins.get(key, []) if o != _origin(item)]
        if extra:
            item["discoveries"] = extra
    return result


def active_revision(connection, entry_id, expected) -> dict:
    row = connection.execute(_entry_rows(entry_id).limit(1)).mappings().first()
    if row is None:
        raise FileNotFoundError("公式不存在")
    entry = _public(row)
    if entry["revision"] != expected or entry["removed"]:
        raise TaskConflict("公式已更新或已删除，请重新打开最新版本")
    return entry


def publish_revision(connection, *, entry_id, expected, document, key, prepare=None, submission=None) -> dict:
    """Check an idempotency key before an optimistic-revision conflict."""
    fingerprint = submission_fingerprint(
        "formula_library",
        {"id": entry_id, "revision": expected, "data": submission if submission is not None else document},
        key,
    )
    lock_submissions(connection)
    retry = connection.execute(select(revisions).where(revisions.c.idempotency_key == key)).mappings().first()
    if retry is not None:
        if retry["fingerprint"] != fingerprint:
            raise TaskConflict("同一次保存或删除的参数已改变，请重新提交")
        return _public(retry)
    seen = connection.execute(select(discoveries).where(discoveries.c.idempotency_key == key)).mappings().first()
    if seen is not None:
        if seen["fingerprint"] != fingerprint:
            raise TaskConflict("同一次保存的参数已改变，请重新提交")
        original = _entry_rows(seen["entry_id"]).where(revisions.c.revision == seen["revision"])
        return _public(connection.execute(original).mappings().one())
    if prepare is not None:
        document = prepare()
    if document is not None:
        match = next(
            (
                item
                for item in active_formulas(connection)
                if item["formula_id"] == document["formula_id"] and item["id"] != entry_id
            ),
            None,
        )
        if match:
            if entry_id is not None:
                raise TaskConflict("公式库已存在相同表达式，请直接使用已有版本")
            connection.execute(
                discoveries.insert().values(
                    idempotency_key=key,
                    fingerprint=fingerprint,
                    entry_id=match["id"],
                    revision=match["revision"],
                    origin=json.dumps(_origin(document), ensure_ascii=False, allow_nan=False),
                )
            )
            return match
    if entry_id is None:
        entry_id = "saved-formula-" + uuid4().hex
        revision = 1
    else:
        current = active_revision(connection, entry_id, expected)
        revision = current["revision"] + 1
        if document is None:
            document = {**current, "removed": True}
            for field in ("id", "revision", "created_at"):
                del document[field]
        elif current.get("training_source") and current["formula_id"] == document["formula_id"]:
            document = {**document, "source": current["source"], "training_source": current["training_source"]}
        elif current.get("template_source"):
            if current["formula_id"] == document["formula_id"]:
                document = {**document, "source": "template", "template_source": current["template_source"]}
            else:
                document = {**document, "source": "manual"}
        elif current.get("alpha_source") and current["formula_id"] == document["formula_id"]:
            document = {**document, "source": current["source"], "alpha_source": current["alpha_source"]}
    row = (
        connection.execute(
            revisions.insert()
            .values(
                entry_id=entry_id,
                revision=revision,
                idempotency_key=key,
                fingerprint=fingerprint,
                document=json.dumps(document, ensure_ascii=False, allow_nan=False),
            )
            .returning(revisions)
        )
        .mappings()
        .one()
    )
    return _public(row)
