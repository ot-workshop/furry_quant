"""Durable task queue shared by the API and the single Linux worker."""

from __future__ import annotations

import json
import re
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from filelock import FileLock
from sqlalchemy import and_, case, func, or_, select, text, update

from finance_quant.alpha_lab.config import RESELECT, TRAIN
from finance_quant.alpha_lab.task_info import add_plan_summary
from finance_quant.paths import runs_root
from finance_quant.task_contracts import (
    BACKTEST_PURGE_KIND,
    FORMULA_PREVIEW_MODE,
    FORMULA_SEARCH_MODE,
    FORMULA_SEARCH_SECONDS,
    FORMULA_SEARCH_VERSION,
    FORWARD_ATTEMPT_KINDS,
    RESEARCH_ACTIVITY_KINDS,
    TASK_EXECUTION_LOCK,
    TaskConflict,
    submission_fingerprint,
)

from .backtest_lifecycle import require_active_backtests
from .backtest_purge import record_purge_failure
from .database import check_schema, make_engine
from .schema import forward_attempt, research_run
from .schema import research_task as task

WORKER_LOCK = 663420119
SUBMISSION_LOCK = 663420120
TASK_ID_PATTERN = re.compile(r"task-[a-f0-9]{32}")


def now():
    return datetime.now(timezone.utc)


def conflict(message):
    return TaskConflict(message)


def lock_submissions(connection):
    """Serialize queue submissions until the caller's transaction ends."""
    connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SUBMISSION_LOCK})


@contextmanager
def worker_lock(engine=None):
    """Session lock: hold this connection until all children are stopped.

    Recovery is permitted only inside this lock. A second worker fails rather than
    stealing a live task based solely on an expired heartbeat.
    """
    with (engine or make_engine()).connect() as connection:
        acquired = connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK}).scalar_one()
        connection.commit()
        if not acquired:
            raise RuntimeError("Another worker already owns this database queue")
        try:
            yield connection
        finally:
            # A lost connection already released its server-side lock.
            if not connection.invalidated:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK})
                connection.commit()


def _current_workflows():
    """Retired jobs stay on disk and cannot consume queue capacity or dispatch slots."""
    mode = func.coalesce(task.c.execution["mode"].astext, "")
    return and_(
        mode.notin_(
            ("alpha_search", "alpha_model_training", "conditioned_alpha_portfolio", "monthly", "dynamic_weights")
        ),
        or_(
            mode != FORMULA_SEARCH_MODE,
            task.c.execution["budget"]["version"].astext == str(FORMULA_SEARCH_VERSION),
        ),
        task.c.request["weight_mode"].astext.is_(None),
        task.c.execution["plan"]["periods"]["holdout"].astext.is_(None),
        task.c.request["plan"]["periods"]["development"].astext.is_(None),
    )


def formula_task_links(connection, reference, evaluation_ids):
    """Match the submitted version or an exact replay result. Never return private execution data."""
    jobs, runs = task.c, research_run.c
    selected = {"saved_formula": reference}
    requested = or_(
        jobs.request["factors"].contains([selected]),
        jobs.request["plan"]["candidates"].contains([{"factors": [selected]}]),
        jobs.request.contains({"formula_entry": reference["id"], "parameters": {"revision": reference["revision"]}}),
        jobs.result["evaluation_run_id"].astext.in_(evaluation_ids),
    )
    statement = (
        select(
            jobs.id,
            jobs.name,
            jobs.kind,
            jobs.status,
            jobs.created_at,
            jobs.result,
            runs.payload["rows"].label("accounts"),
        )
        .select_from(
            task.outerjoin(
                research_run,
                and_(
                    jobs.kind == "experiment",
                    runs.category == "experiments",
                    jobs.result["experiment_run_id"].astext == runs.id,
                ),
            )
        )
        .where(_current_workflows(), jobs.kind.in_(("research", "experiment")), requested)
        .order_by(jobs.created_at.desc(), jobs.id)
    )
    return connection.execute(statement).mappings().all()


class PgTaskStore:
    def __init__(self, root=None, *, engine=None):
        self.root = root
        self.engine = engine or make_engine()

    def initialize(self):
        check_schema(self.engine)

    @staticmethod
    def _public(row):
        result = {
            key: row[key]
            for key in (
                "id",
                "kind",
                "name",
                "status",
                "stage",
                "message",
                "error",
                "request",
                "result",
                "error_details",
            )
        }
        result.update(
            {key: row[key].isoformat() if row[key] else None for key in ("created_at", "started_at", "finished_at")}
        )
        result["progress"] = {"completed": row["completed"], "total": row["total"]}
        mode = row["execution"].get("mode") if isinstance(row["execution"], dict) else None
        if mode:
            add_plan_summary(result, row["execution"])
        if isinstance(row["execution"], dict) and (source := row["execution"].get("strategy_source")):
            result["strategy_source"] = {key: source[key] for key in ("id", "revision")}
        if mode == FORMULA_SEARCH_MODE:
            result["formula_search"] = {key: row["execution"][key] for key in ("sample", "budget")}
        if isinstance(mode, str) and mode in FORWARD_ATTEMPT_KINDS:
            result["forward_stage"] = FORWARD_ATTEMPT_KINDS[mode]
        return result

    @classmethod
    def _public_with_attempts(cls, connection, rows):
        items = [cls._public(row) for row in rows]
        forward = [item for item in items if "forward_stage" in item]
        if forward:
            attempt = forward_attempt.c
            bindings = {
                (row.task_id, row.registration_id, row.kind): row.id
                for row in connection.execute(
                    select(attempt.task_id, attempt.registration_id, attempt.kind, attempt.id)
                    .where(attempt.task_id.in_([item["id"] for item in forward]))
                    .order_by(attempt.attempt_no)
                )
            }
            for item in forward:
                request = item["request"]
                registration_id = request.get("registration_id") if isinstance(request, dict) else None
                item["forward_attempt_id"] = (
                    bindings.get((item["id"], registration_id, item["forward_stage"]))
                    if isinstance(registration_id, str)
                    else None
                )
        return items

    def account_origins(self, run_id: str):
        """Return only completed tasks with a proven direct or experiment-row link to this account."""
        columns = (task.c.id, task.c.request, task.c.execution)
        done = (_current_workflows(), task.c.status == "succeeded")
        single = select(*columns).where(
            *done, task.c.kind == "research", task.c.result["backtest_run_id"].astext == run_id
        )
        runs = research_run.c
        paired = (
            select(*columns, runs.payload["rows"].label("accounts"))
            .select_from(task.join(research_run, task.c.result["experiment_run_id"].astext == runs.id))
            .where(
                *done,
                task.c.kind == "experiment",
                runs.category == "experiments",
                runs.payload["rows"].contains([{"backtest_run_id": run_id}]),
            )
        )
        with self.engine.connect() as connection:
            direct = list(connection.execute(single.order_by(task.c.id)).mappings())
            comparisons = list(connection.execute(paired.order_by(task.c.id)).mappings())
        return direct, comparisons

    def get(self, identifier, *, private=False, connection=None):
        if not isinstance(identifier, str) or not TASK_ID_PATTERN.fullmatch(identifier):
            raise FileNotFoundError("任务不存在")
        if connection is None:
            with self.engine.connect() as own:
                return self.get(identifier, private=private, connection=own)
        row = connection.execute(select(task).where(task.c.id == identifier)).mappings().first()
        if row is None:
            raise FileNotFoundError("任务不存在")
        result = self._public_with_attempts(connection, (row,))[0]
        if private:
            result["execution"] = row["execution"]
        return result

    def list(self, *, research_activity=False, offset=0, limit=100, view=None):
        filters = (
            (
                task.c.kind.in_(RESEARCH_ACTIVITY_KINDS),
                task.c.request["formula_action"].astext.is_distinct_from(FORMULA_PREVIEW_MODE),
            )
            if research_activity
            else ()
        )
        filters = (*filters, _current_workflows())
        selected = filters
        counts = {}
        with self.engine.connect() as connection:
            if view is not None:
                bucket = case(
                    (task.c.status.in_(("queued", "running")), "active"),
                    (task.c.status == "succeeded", "succeeded"),
                    (
                        and_(
                            task.c.status == "interrupted",
                            task.c.request["formula_action"].astext == TRAIN,
                            task.c.result["alpha_lab_model"].astext == task.c.id,
                        ),
                        "paused",
                    ),
                    else_="failed",
                ).label("bucket")
                counts = dict.fromkeys(("active", "succeeded", "paused", "failed"), 0)
                counts.update(connection.execute(select(bucket, func.count()).where(*filters).group_by("bucket")).all())
                counts["all"] = sum(counts.values())
                count = counts[view]
                if view != "all":
                    selected = (*filters, bucket == view)
            else:
                count = connection.execute(select(func.count()).select_from(task).where(*filters)).scalar_one()
            statement = (
                select(task)
                .where(*selected)
                .order_by(task.c.created_at.desc(), task.c.id.desc())
                .offset(offset)
                .limit(limit)
            )
            rows = connection.execute(statement).mappings().all()
            result = {"items": self._public_with_attempts(connection, rows), "total": count}
            if counts:
                result["counts"] = counts
            return result

    def create(self, request, execution, key, *, connection=None, submission=None):
        return self._create("research", request, execution, key, 4, connection=connection, submission=submission)

    def conditioned_alpha_jobs(self):

        statement = (
            select(task)
            .where(_current_workflows(), task.c.execution["mode"].astext.in_((TRAIN, RESELECT)))
            .order_by(task.c.created_at.desc(), task.c.id.desc())
            .limit(100)
        )
        with self.engine.connect() as connection:
            return self._public_with_attempts(connection, connection.execute(statement).mappings().all())

    def candidate_validation_jobs(self, model_id):
        from finance_quant.alpha_lab.config import VALIDATION  # noqa: PLC0415

        statement = (
            select(task)
            .where(
                _current_workflows(),
                task.c.execution["mode"].astext == VALIDATION,
                task.c.request["model_id"].astext == model_id,
            )
            .order_by(task.c.created_at.desc(), task.c.id.desc())
            .limit(20)
        )
        with self.engine.connect() as connection:
            return self._public_with_attempts(connection, connection.execute(statement).mappings().all())

    def find_research_replay(self, request, key, *, connection=None):
        """Resolve a research key before reading its mutable input catalog."""
        fingerprint = submission_fingerprint("research", request, key)
        if connection is None:
            with self.engine.connect() as read:
                return self._find_replay(read, key, fingerprint)
        return self._find_replay(connection, key, fingerprint)

    def formula_search_in_flight(self, connection) -> bool:
        """Call under the submission lock so concurrent requests cannot reserve two searches."""
        return (
            connection.execute(
                select(task.c.id)
                .where(
                    task.c.kind == "research",
                    _current_workflows(),
                    task.c.execution["mode"].astext == FORMULA_SEARCH_MODE,
                    task.c.status.in_(("queued", "running")),
                )
                .limit(1)
            ).first()
            is not None
        )

    def find_experiment_replay(self, request, key, *, connection=None):
        fingerprint = submission_fingerprint("experiment", request, key)
        if connection is not None:
            return self._find_replay(connection, key, fingerprint)
        with self.engine.connect() as connection:
            return self._find_replay(connection, key, fingerprint)

    def create_experiment(self, request, execution, key, *, total, connection=None, submission=None):
        return self._create("experiment", request, execution, key, total, connection=connection, submission=submission)

    def create_download(self, kind, request, execution, key, *, total=1, connection=None):
        if kind not in {"market_download", "financial_download", "industry_download", "data_update", "maintenance"}:
            raise ValueError("Unsupported download task kind")
        return self._create(kind, request, execution, key, total, connection=connection)

    def create_backtest_purge(self, request, execution, key, *, connection):
        return self._create(BACKTEST_PURGE_KIND, request, execution, key, 1, connection=connection)

    def _create(self, kind, request, execution, key, total, *, connection=None, submission=None):
        fingerprint = submission_fingerprint(kind, request if submission is None else submission, key)
        json.dumps(execution, allow_nan=False)
        if connection is not None:
            return self._create_in(connection, kind, request, fingerprint, execution, key, total)
        with self.engine.begin() as own:
            return self._create_in(own, kind, request, fingerprint, execution, key, total)

    def _find_replay(self, connection, key, fingerprint):
        row = connection.execute(select(task).where(task.c.idempotency_key == key)).mappings().first()
        if row is None:
            return None
        if row["fingerprint"] != fingerprint:
            raise conflict("同一次提交的参数已改变，请重新提交")
        return self._public(row)

    def _create_in(self, connection, kind, request, fingerprint, execution, key, total):
        """Enqueue inside the caller's transaction.

        The caller owns the transaction boundary: this never commits or rolls back, and on
        any exception the whole transaction (including the attempt row an outer caller may
        have written) disappears. `pg_advisory_xact_lock` is held until the caller commits,
        so the caller must not do slow I/O before committing. The queue-limit count sees
        uncommitted rows of the same transaction on purpose; do not add caching here.
        """
        lock_submissions(connection)
        existing = self._find_replay(connection, key, fingerprint)
        if existing is not None:
            return existing
        count = connection.execute(
            select(func.count()).select_from(task).where(_current_workflows(), task.c.status.in_(["queued", "running"]))
        ).scalar_one()
        if count >= 20:
            raise conflict("排队任务已达20个，请等待或取消排队任务")
        identifier = "task-" + uuid.uuid4().hex
        connection.execute(
            task.insert().values(
                id=identifier,
                idempotency_key=key,
                fingerprint=fingerprint,
                kind=kind,
                request=request,
                execution=execution,
                name=request.get("name", "数据更新"),
                status="queued",
                stage="queued",
                message="等待运行",
                completed=0,
                total=total,
            )
        )
        # Same connection: the caller's transaction has not committed yet, so a fresh
        # connection would not see this row.
        row = connection.execute(select(task).where(task.c.id == identifier)).mappings().first()
        return self._public(row)

    @staticmethod
    def _require_single_row(result):
        """A terminal update that touched no row is a conflict, never a silent success."""
        if result.rowcount != 1:
            raise conflict("任务状态已变化，无法写入终态")

    def claim(self, worker_id=None):
        with self.engine.begin() as connection:
            identifier = connection.execute(
                select(task.c.id)
                .where(_current_workflows(), task.c.status == "queued")
                .order_by(task.c.created_at, task.c.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            ).scalar_one_or_none()
            if identifier:
                connection.execute(
                    update(task)
                    .where(task.c.id == identifier)
                    .values(
                        status="running",
                        stage="prepare",
                        message="准备运行",
                        started_at=now(),
                        heartbeat_at=now(),
                        worker_id=worker_id,
                    )
                )
        return identifier

    def heartbeat(self, identifier):
        with self.engine.begin() as connection:
            connection.execute(
                update(task).where(task.c.id == identifier, task.c.status == "running").values(heartbeat_at=now())
            )

    def cancel(self, identifier):
        current = self.get(identifier, private=True)
        with self.engine.begin() as connection:
            kind = FORWARD_ATTEMPT_KINDS.get(current["execution"].get("mode"))
            if kind is not None:
                self._close_forward_attempt(connection, identifier, kind, "cancelled", "task-cancelled")
            if current["kind"] == BACKTEST_PURGE_KIND:
                record_purge_failure(connection, identifier, "cancelled", "删除任务在执行前已取消。")
            changed = connection.execute(
                update(task)
                .where(task.c.id == identifier, task.c.status == "queued")
                .values(status="cancelled", stage="finished", message="已取消排队", finished_at=now())
            ).rowcount
            if changed != 1:
                raise conflict("只能取消仍在排队的任务")
        return self.get(identifier)

    def stop_alpha_search(self, identifier, connection, *, mode=TRAIN):
        with connection.begin():
            row = (
                connection.execute(
                    select(task)
                    .where(task.c.id == identifier, task.c.execution["mode"].astext == mode)
                    .with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise FileNotFoundError("搜索任务不存在")

            if row["status"] == "queued":
                values = dict(status="cancelled", stage="finished", message="已取消排队", finished_at=now())
            elif row["status"] == "running":
                values = dict(execution={**row["execution"], "stop_requested": True})
            else:
                return self._public(row)
            updated = connection.execute(update(task).where(task.c.id == identifier).values(**values).returning(task))
            return self._public(updated.mappings().one())

    def alpha_search_stop_requested(self, identifier):
        with self.engine.connect() as connection:
            return bool(
                connection.execute(
                    select(task.c.execution["stop_requested"].astext).where(task.c.id == identifier)
                ).scalar_one_or_none()
                == "true"
            )

    def stage(self, identifier, stage, message, completed):
        with self.engine.begin() as connection:
            changed = connection.execute(
                update(task)
                .where(task.c.id == identifier, task.c.status == "running")
                .values(stage=stage, message=message, completed=completed, heartbeat_at=now())
            ).rowcount
            if changed != 1:
                raise conflict("任务已中断")

    def save_prepared(self, identifier, execution, *, connection=None):
        """Persist the worker-verified request/execution exactly once.

        One UPDATE matches the identifier, `status='running'` **and** the still-pending
        marker in the stored execution; a second call, a finished task or an old payload
        that never queued as pending therefore touches 0 rows and is a conflict.
        """

        statement = (
            update(task)
            .where(
                task.c.id == identifier,
                task.c.status == "running",
                task.c.kind == "experiment",
                task.c.execution["prepare_state"].astext == "pending",
            )
            .values(execution=execution)
        )
        if connection is not None:
            self._require_single_row(connection.execute(statement))
            return
        with self.engine.begin() as own:
            self._require_single_row(own.execute(statement))

    @staticmethod
    def _close_forward_attempt(connection, identifier, kind, status, error):
        # Attempt before task, matching the seal transaction's lock order.
        connection.execute(
            update(forward_attempt)
            .where(
                forward_attempt.c.task_id == identifier,
                forward_attempt.c.kind == kind,
                forward_attempt.c.status.in_(("queued", "running")),
            )
            .values(status=status, error=error)
        )

    def finish(self, identifier, status, *, result=None, error=None, error_details=None, connection=None):
        if status not in {"succeeded", "failed", "interrupted", "paused", "cancelled"}:
            raise ValueError("Unsupported terminal task status")
        values = dict(
            status=status,
            stage="finished",
            finished_at=now(),
            result=result,
            error=error,
            error_details=error_details,
            message={
                "succeeded": "计算完成",
                "failed": "运行失败",
                "interrupted": "运行中断",
                "paused": "下载已暂停",
                "cancelled": "已停止搜索",
            }[status],
        )
        if status == "succeeded":
            values["completed"] = task.c.total
            if result and result.get("purge_id"):
                values["message"] = "已彻底删除"

        def finish_in(connection):
            terminal = values

            if status == "succeeded":
                if result and (run_id := result.get("backtest_run_id")):
                    require_active_backtests(connection, [run_id])
            else:
                queue_kind, mode = connection.execute(
                    select(task.c.kind, task.c.execution["mode"].astext).where(task.c.id == identifier)
                ).one_or_none() or (None, None)
                if queue_kind == BACKTEST_PURGE_KIND:
                    record_purge_failure(connection, identifier, status, error)
                kind = FORWARD_ATTEMPT_KINDS.get(mode) if isinstance(mode, str) else None
                if kind is not None:
                    attempt_status = "failed" if status == "failed" else "interrupted"
                    self._close_forward_attempt(connection, identifier, kind, attempt_status, error or f"task-{status}")
            statement = update(task).where(task.c.id == identifier, task.c.status == "running").values(**terminal)
            if status == "cancelled":
                raise ValueError("运行中的任务不可直接取消")
            self._require_single_row(connection.execute(statement))

        if connection is not None:
            finish_in(connection)
            return
        with self.engine.begin() as own:
            finish_in(own)

    def recover(self):
        """Caller must hold worker_lock; no recovery based solely on heartbeat age."""
        searches = select(task.c.id, task.c.stage, task.c.execution).where(
            _current_workflows(),
            task.c.status == "running",
            task.c.kind == "research",
            task.c.execution["mode"].astext == FORMULA_SEARCH_MODE,
        )
        # The database worker lock serializes supervisors. The file lock also
        # excludes a child that survived its old supervisor. Commit before releasing it.
        with ExitStack() as locks, self.engine.begin() as connection:
            if connection.execute(searches.with_only_columns(task.c.id).limit(1)).first() is not None:
                # Search submission uses this queue, so load the ledger reader here.
                from finance_quant.application.formula_search import search_failure_result  # noqa: PLC0415

                root = Path(self.root) if self.root is not None else runs_root()
                lock_path = root / TASK_EXECUTION_LOCK
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                locks.enter_context(FileLock(lock_path, timeout=FORMULA_SEARCH_SECONDS))
                for search in connection.execute(searches).mappings():
                    summary = "自动生成候选的工作进程已重启，可使用原配置重新运行"
                    self.finish(
                        search["id"],
                        "interrupted",
                        result=search_failure_result(root, search, elapsed=None),
                        error=summary,
                        error_details={
                            "kind": "runtime",
                            "code": "formula_search_worker_restarted",
                            "job_id": search["id"],
                            "issues": [],
                            "stage": search["stage"],
                            "summary": summary,
                        },
                        connection=connection,
                    )
            recoverable = connection.execute(
                select(task.c.id, task.c.kind)
                .where(
                    task.c.status == "running",
                    (task.c.kind == BACKTEST_PURGE_KIND) | task.c.execution["mode"].astext.in_(FORWARD_ATTEMPT_KINDS),
                )
                .order_by(task.c.id)
            ).all()
            for identifier, kind in recoverable:
                error = "删除进程已中断，可确认后继续。" if kind == BACKTEST_PURGE_KIND else "worker-restarted"
                self.finish(identifier, "interrupted", error=error, connection=connection)
            connection.execute(
                update(task)
                .where(task.c.status == "running")
                .values(
                    status="interrupted",
                    stage="finished",
                    message="上次计算进程已中断",
                    finished_at=now(),
                    error="工作进程已重启，可使用原配置重新运行",
                )
            )

    def annotate_failure(self, identifier, details):
        self.get(identifier)
        with self.engine.begin() as connection:
            changed = connection.execute(
                update(task)
                .where(task.c.id == identifier, task.c.status == "failed")
                .values(error=details["summary"], error_details=details)
            ).rowcount
            if changed != 1:
                raise conflict("只能补充失败任务的诊断")
        return self.get(identifier)
