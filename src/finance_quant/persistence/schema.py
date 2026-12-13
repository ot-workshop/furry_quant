"""Explicit SQLAlchemy Core schema. Dates describe business time; fetched_at does not certify PIT."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()


def timestamp(name, **kwargs):
    return Column(name, DateTime(timezone=True), **kwargs)


strategy_revision = Table(
    "strategy_revision",
    metadata,
    Column("strategy_id", String(48), primary_key=True),
    Column("revision", Integer, primary_key=True),
    Column("name", String(80), nullable=False),
    Column("idempotency_key", String(80), unique=True, nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("document", Text, nullable=False),
    timestamp("created_at", nullable=False, server_default=func.now()),
    CheckConstraint("revision >= 1", name="ck_strategy_revision_positive"),
)


formula_revision = Table(
    "formula_revision",
    metadata,
    Column("entry_id", String(48), primary_key=True),
    Column("revision", Integer, primary_key=True),
    Column("idempotency_key", String(80), unique=True, nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("document", Text, nullable=False),
    timestamp("created_at", nullable=False, server_default=func.now()),
    CheckConstraint("revision >= 1", name="ck_formula_revision_positive"),
)


# A rediscovery has its own request receipt but never rewrites a formula revision.
formula_discovery = Table(
    "formula_discovery",
    metadata,
    Column("idempotency_key", String(80), primary_key=True),
    Column("fingerprint", String(64), nullable=False),
    Column("entry_id", String(48), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("origin", Text, nullable=False),
    timestamp("created_at", nullable=False, server_default=func.now()),
    ForeignKeyConstraint(["entry_id", "revision"], ["formula_revision.entry_id", "formula_revision.revision"]),
)
Index("ix_formula_discovery_version", formula_discovery.c.entry_id, formula_discovery.c.revision)


data_release = Table(
    "data_release",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("source", String(40), nullable=False),
    Column("batch_id", String(100), nullable=False, unique=True),
    timestamp("created_at", nullable=False, server_default=func.now()),
    Column("changed_rows", Integer, nullable=False),
    Column("details", JSONB, nullable=False, server_default="{}"),
)


def provenance():
    return [
        Column("source", String(40), nullable=False),
        Column("provider_id", String(100)),
        Column("quality", String(30), nullable=False, server_default="single_source"),
        timestamp("fetched_at", nullable=False),
        timestamp("published_at"),
        Column("release_id", BigInteger, ForeignKey("data_release.id"), nullable=False),
    ]


security = Table(
    "security",
    metadata,
    Column("ts_code", String(16), primary_key=True),
    Column("name", Text, nullable=False),
    Column("exchange", String(16)),
    Column("board", String(24)),
    Column("list_date", Date),
    Column("delist_date", Date),
    *provenance(),
)
security_alias = Table(
    "security_alias",
    metadata,
    Column("ts_code", String(16), primary_key=True),
    Column("alias", Text, primary_key=True),
    Column("valid_from", Date, primary_key=True),
    Column("valid_to", Date),
    *provenance(),
)
trade_calendar = Table(
    "trade_calendar",
    metadata,
    Column("exchange", String(16), primary_key=True),
    Column("trade_date", Date, primary_key=True),
    Column("is_open", Boolean, nullable=False),
    Column("previous_open", Date),
    *provenance(),
)


def daily_table(name, columns):
    table = Table(
        name,
        metadata,
        Column("ts_code", String(16), primary_key=True),
        Column("trade_date", Date, primary_key=True),
        *columns,
        *provenance(),
    )
    Index(f"ix_{name}_date", table.c.trade_date)
    return table


daily_bar = daily_table(
    "daily_bar",
    [Column(field, Float) for field in ("open", "high", "low", "close", "pre_close", "volume", "amount", "change")]
    + [
        Column("name", Text),
        Column("industry", Text),
        Column("price_source", String(40)),
        Column("validation_level", String(40)),
        Column("reviewed_unbounded_session", Boolean),
    ],
)
adjustment = daily_table(
    "adjustment",
    [
        Column("adj_factor", Float, nullable=False),
        Column("adjustment_source", String(40)),
        CheckConstraint("adj_factor > 0", name="ck_adjustment_positive"),
    ],
)
valuation = daily_table(
    "valuation",
    [
        Column(field, Float)
        for field in ("pe", "pe_ttm", "pb", "ps", "ps_ttm", "total_mv", "circ_mv", "turnover_rate", "dv_ttm")
    ]
    + [Column("valuation_source", String(40)), Column("valuation_carried", Boolean)]
    + [Column(f"{field}_asof", Date) for field in ("valuation", "pe_ttm", "pb", "total_mv")]
    + [timestamp(f"{field}_available_at") for field in ("valuation", "pe_ttm", "pb", "total_mv")],
)
trading_status = daily_table(
    "trading_status",
    [
        Column("suspended", Boolean),
        Column("is_st", Boolean),
        Column("up_limit", Float),
        Column("down_limit", Float),
        Column("status_reason", Text),
        Column("limit_source", String(40)),
        Column("limit_available", Boolean),
    ],
)
index_member = Table(
    "index_member",
    metadata,
    Column("index_code", String(16), primary_key=True),
    Column("ts_code", String(16), primary_key=True),
    Column("effective_from", Date, primary_key=True),
    Column("effective_to", Date),
    Column("snapshot_date", Date),
    Column("weight", Float),
    Column("timing_basis", String(60), nullable=False),
    *provenance(),
    CheckConstraint("effective_to IS NULL OR effective_to >= effective_from", name="ck_member_interval"),
)
industry_member = Table(
    "industry_member",
    metadata,
    Column("classification", String(30), primary_key=True),
    Column("ts_code", String(16), primary_key=True),
    Column("effective_from", Date, primary_key=True),
    Column("effective_to", Date),
    Column("industry_code", String(30), nullable=False),
    Column("industry_name", Text),
    Column("timing_basis", String(60), nullable=False),
    *provenance(),
    CheckConstraint("effective_to IS NULL OR effective_to >= effective_from", name="ck_industry_interval"),
)
benchmark = daily_table(
    "benchmark",
    [
        Column("close", Float, nullable=False),
        Column("pre_close", Float),
        Column("return_type", String(30), nullable=False),
    ],
)

data_revision = Table(
    "data_revision",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("release_id", BigInteger, ForeignKey("data_release.id"), nullable=False),
    Column("table_name", String(40), nullable=False),
    Column("row_key", JSONB, nullable=False),
    Column("old_values", JSONB),
    Column("new_values", JSONB, nullable=False),
    Column("changed_fields", JSONB, nullable=False),
    Column("source", String(40), nullable=False),
    timestamp("fetched_at", nullable=False),
)
Index("ix_revision_release", data_revision.c.release_id)

source_check = Table(
    "source_check",
    metadata,
    Column("source", String(40), primary_key=True),
    Column("component", String(40), primary_key=True),
    Column("partition_key", String(160), primary_key=True),
    timestamp("checked_at", nullable=False),
    Column("status", String(30), nullable=False),
    Column("row_count", Integer, nullable=False),
    Column("details", JSONB, nullable=False, server_default="{}"),
)

research_task = Table(
    "research_task",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("idempotency_key", String(80), nullable=False, unique=True),
    Column("fingerprint", String(64), nullable=False),
    Column("kind", String(30), nullable=False, server_default="research"),
    Column("request", JSONB, nullable=False),
    Column("execution", JSONB, nullable=False),
    Column("name", Text, nullable=False),
    Column("status", String(20), nullable=False),
    Column("stage", String(30), nullable=False),
    Column("message", Text, nullable=False),
    Column("completed", Integer, nullable=False),
    Column("total", Integer, nullable=False),
    timestamp("created_at", nullable=False, server_default=func.now()),
    timestamp("started_at"),
    timestamp("finished_at"),
    Column("worker_id", String(100)),
    timestamp("heartbeat_at"),
    Column("result", JSONB),
    Column("error", Text),
    Column("error_details", JSONB),
    CheckConstraint(
        "status IN ('queued','running','succeeded','failed','interrupted','cancelled','paused')", name="ck_task_status"
    ),
)
Index("ix_task_queue", research_task.c.status, research_task.c.created_at)


alpha_session = Table(
    "alpha_session",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("idempotency_key", String(80), nullable=False, unique=True),
    Column("request_sha256", String(64), nullable=False),
    Column("configuration", JSONB, nullable=False),
    timestamp("created_at", nullable=False, server_default=func.now()),
    timestamp("cancelled_at"),
)

alpha_round = Table(
    "alpha_round",
    metadata,
    Column("id", String(70), primary_key=True),
    Column("session_id", String(40), ForeignKey("alpha_session.id"), nullable=False),
    Column("parent_id", String(70)),
    Column("ordinal", Integer, nullable=False),
    Column("idempotency_key", String(80), nullable=False),
    Column("request_sha256", String(64), nullable=False),
    Column("task_id", String(40), ForeignKey("research_task.id"), nullable=False, unique=True),
    Column("plan", JSONB, nullable=False),
    Column("reservation", JSONB, nullable=False),
    timestamp("created_at", nullable=False, server_default=func.now()),
    timestamp("settled_at"),
    Column("outcome", String(36)),
    Column("holdout_task_id", String(40), ForeignKey("research_task.id"), unique=True),
    Column("holdout_key", String(80)),
    timestamp("holdout_settled_at"),
    Column("holdout_outcome", String(36)),
    UniqueConstraint("session_id", "holdout_key", name="uq_alpha_round_holdout_key"),
    UniqueConstraint("session_id", "id", name="uq_alpha_round_session_id"),
    UniqueConstraint("session_id", "ordinal", name="uq_alpha_round_ordinal"),
    UniqueConstraint("session_id", "idempotency_key", name="uq_alpha_round_key"),
    ForeignKeyConstraint(
        ("session_id", "parent_id"), ("alpha_round.session_id", "alpha_round.id"), name="fk_alpha_round_parent"
    ),
    CheckConstraint("ordinal > 0", name="ck_alpha_round_ordinal"),
)
Index("ix_alpha_round_unsettled", alpha_round.c.session_id, postgresql_where=alpha_round.c.settled_at.is_(None))

alpha_session_event = Table(
    "alpha_session_event",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("session_id", String(40), ForeignKey("alpha_session.id"), nullable=False, index=True),
    Column("round_id", String(70), ForeignKey("alpha_round.id")),
    Column("event", String(24), nullable=False),
    Column("detail", JSONB, nullable=False),
    timestamp("created_at", nullable=False, server_default=func.now()),
)

update_partition = Table(
    "update_partition",
    metadata,
    Column("task_id", String(40), ForeignKey("research_task.id"), primary_key=True),
    Column("component", String(40), primary_key=True),
    Column("partition_key", String(160), primary_key=True),
    Column("status", String(30), nullable=False),
    Column("release_id", BigInteger, ForeignKey("data_release.id")),
    Column("row_count", Integer, nullable=False, server_default="0"),
    Column("reason", Text),
    timestamp("updated_at", nullable=False, server_default=func.now()),
)
provider_budget = Table(
    "provider_budget",
    metadata,
    Column("provider", String(40), primary_key=True),
    Column("budget_date", Date, primary_key=True),
    Column("requests", Integer, nullable=False),
    timestamp("last_request_at"),
)

dataset = Table(
    "dataset",
    metadata,
    Column("id", String(100), primary_key=True),
    Column("request", JSONB, nullable=False),
    Column("manifest", JSONB, nullable=False),
    Column("relative_path", Text, nullable=False),
    Column("status", String(20), nullable=False),
    timestamp("created_at", nullable=False, server_default=func.now()),
)
research_run = Table(
    "research_run",
    metadata,
    Column("id", String(100), primary_key=True),
    Column("category", String(30), primary_key=True),
    Column("dataset_id", String(100), ForeignKey("dataset.id")),
    Column("name", Text, nullable=False),
    Column("status", String(20), nullable=False),
    Column("summary", JSONB, nullable=False),
    Column("configuration", JSONB, nullable=False),
    Column("metadata", JSONB, nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("document_sha256", String(64), nullable=False),
    timestamp("created_at", nullable=False, server_default=func.now()),
)
Index(
    "ix_research_run_experiment_backtests",
    text("(payload -> 'rows') jsonb_path_ops"),
    _table=research_run,
    postgresql_using="gin",
    postgresql_where=text("category = 'experiments'"),
)
backtest_lifecycle = Table(
    "backtest_lifecycle",
    metadata,
    Column("run_id", String(100), primary_key=True),
    Column("state", String(12), nullable=False),
    Column("version", Integer, nullable=False),
    timestamp("hidden_at"),
    timestamp("retain_until"),
    CheckConstraint("version > 0", name="ck_backtest_lifecycle_version"),
    CheckConstraint(
        "(state = 'active' AND hidden_at IS NULL AND retain_until IS NULL) OR "
        "(state IN ('soft_deleted', 'purging', 'purge_failed') AND hidden_at IS NOT NULL AND retain_until >= hidden_at AND retain_until IS NOT NULL) OR "
        "state = 'purged'",
        name="ck_backtest_lifecycle_state",
    ),
)
backtest_lifecycle_audit = Table(
    "backtest_lifecycle_audit",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("run_id", String(100), nullable=False),
    Column("action", String(16), nullable=False),
    Column("outcome", String(24), nullable=False),
    Column("details", JSONB),
    Column("requested_version", Integer, nullable=False),
    Column("version", Integer),
    Column("request_id", String(32), nullable=False, unique=True),
    Column("actor", Text, nullable=False),
    timestamp("occurred_at", nullable=False),
)
Index("ix_backtest_lifecycle_audit_run", backtest_lifecycle_audit.c.run_id, backtest_lifecycle_audit.c.id)


backtest_purge = Table(
    "backtest_purge",
    metadata,
    Column("run_id", String(100), ForeignKey("backtest_lifecycle.run_id"), primary_key=True),
    Column("purge_id", String(32), nullable=False, unique=True),
    Column("document_sha256", String(64), nullable=False),
    Column("binding", JSONB, nullable=False),
    Column("task_id", String(40), ForeignKey("research_task.id"), nullable=False, unique=True),
    Column("attempt", Integer, nullable=False),
    Column("requested_version", Integer, nullable=False),
    Column("error", Text),
    timestamp("sealed_at"),
    timestamp("purged_at"),
    CheckConstraint("attempt > 0", name="ck_backtest_purge_attempt"),
)
backtest_purge_item = Table(
    "backtest_purge_item",
    metadata,
    Column("purge_id", String(32), ForeignKey("backtest_purge.purge_id"), primary_key=True),
    Column("name", String(80), primary_key=True),
    Column("relative_path", Text, nullable=False),
    Column("size", BigInteger, nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("state", String(12), nullable=False),
    Column("outcome", String(20)),
    timestamp("updated_at", nullable=False),
    CheckConstraint("state IN ('pending', 'removing', 'done')", name="ck_backtest_purge_item_state"),
)

run_metrics = Table(
    "run_metrics",
    metadata,
    Column("run_id", String(100), primary_key=True),
    Column("name", String(80), primary_key=True),
    Column("value", Float),
    Column("definition", Text),
)
run_equity = Table(
    "run_equity",
    metadata,
    Column("run_id", String(100), primary_key=True),
    Column("trade_date", Date, primary_key=True),
    Column("equity", Float, nullable=False),
    Column("benchmark", Float),
    Column("cash", Float),
    Column("total_value", Float),
    Column("daily_return", Float),
    Column("turnover", Float),
    Column("cost", Float),
    Column("details", JSONB, nullable=False),
)
run_trade = Table(
    "run_trade",
    metadata,
    Column("run_id", String(100), primary_key=True),
    Column("sequence", Integer, primary_key=True),
    Column("trade_date", Date, nullable=False),
    Column("signal_date", Date),
    Column("ts_code", String(16), nullable=False),
    Column("side", String(10), nullable=False),
    Column("quantity", Float, nullable=False),
    Column("price", Float, nullable=False),
    Column("commission", Float),
    Column("stamp_tax", Float),
    Column("impact_cost", Float),
    Column("total_cost", Float),
    Column("details", JSONB, nullable=False),
)
Index("ix_run_trade_date", run_trade.c.run_id, run_trade.c.trade_date)
run_artifact = Table(
    "run_artifact",
    metadata,
    Column("run_id", String(100), primary_key=True),
    Column("category", String(30), primary_key=True),
    Column("name", String(80), primary_key=True),
    Column("relative_path", Text, nullable=False),
    Column("row_count", BigInteger),
    Column("sha256", String(64), nullable=False),
    Column("format", String(20), nullable=False),
)

Index("ix_run_artifact_relative_path", run_artifact.c.relative_path)


# ---------------------------------------------------------------- forward registration
# Two tables only. Evidence lives inside the registration row (registration proof and the
# score snapshot) and inside each attempt row (the attempt's own evidence), so there is no
# separate evidence table. See docs/forward-registration.md for the time model.

forward_registration = Table(
    "forward_registration",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("idempotency_key", String(80), nullable=False, unique=True),
    Column("fingerprint", String(64), nullable=False),
    Column("request", JSONB, nullable=False),
    Column("name", Text, nullable=False),
    Column("status", String(24), nullable=False),
    Column("signal_date", Date, nullable=False),
    Column("entry_date", Date, nullable=False),
    Column("exit_date", Date, nullable=False),
    Column("calendar_version", String(40), nullable=False),
    Column("calendar_fingerprint", String(64), nullable=False),
    Column("pool_codes", JSONB, nullable=False),
    Column("pool_size", Integer, nullable=False),
    Column("top_k", Integer, nullable=False),
    Column("factor", String(32), nullable=False),
    Column("factor_window", Integer, nullable=False),
    Column("factor_direction", String(8), nullable=False),
    Column("data_rules", JSONB, nullable=False),
    Column("strategy_rules", JSONB, nullable=False),
    Column("dataset_id", String(100)),
    Column("code_sha256", String(64), nullable=False),
    # registration proof (two-phase, see docs): lock-seen sample, staging sample, sealed sample
    timestamp("written_at"),
    timestamp("staging_at"),
    timestamp("confirmed_at"),
    Column("confirmed_evidence_sha256", String(64)),
    # snapshots bound later: score data captured after the signal close, labels after maturity
    Column("score_snapshot", JSONB),
    Column("label_snapshot", JSONB),
    Column("result", JSONB),
    timestamp("result_recorded_at"),
    Column("invalid_reason", Text),
    timestamp("created_at", nullable=False, server_default=func.now()),
    CheckConstraint(
        "status IN ('registered','awaiting_score','scoring','scored','awaiting_exit',"
        "'awaiting_quote','verifying','verified','missed','expired','failed')",
        name="ck_forward_registration_status",
    ),
    CheckConstraint("pool_size > 0 AND top_k > 0 AND top_k < pool_size", name="ck_forward_registration_k"),
    CheckConstraint("factor_direction IN ('high','low')", name="ck_forward_registration_direction"),
    CheckConstraint("signal_date < entry_date AND entry_date <= exit_date", name="ck_forward_registration_dates"),
)
Index("ix_forward_registration_status", forward_registration.c.status, forward_registration.c.created_at)
Index("ix_forward_registration_signal", forward_registration.c.signal_date)

forward_attempt = Table(
    "forward_attempt",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("registration_id", String(40), ForeignKey("forward_registration.id"), nullable=False),
    Column("kind", String(10), nullable=False),
    Column("attempt_no", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("idempotency_key", String(80), nullable=False, unique=True),
    Column("task_id", String(40), ForeignKey("research_task.id")),
    timestamp("deadline_at", nullable=False),
    timestamp("lock_seen_at"),
    timestamp("staging_at"),
    timestamp("sealed_at"),
    Column("evidence_sha256", String(64)),
    Column("evidence_row_id", String(64)),
    Column("evidence", JSONB),
    Column("error", Text),
    timestamp("created_at", nullable=False, server_default=func.now()),
    CheckConstraint("kind IN ('score','verify')", name="ck_forward_attempt_kind"),
    CheckConstraint(
        "status IN ('queued','running','succeeded','failed','missed','cancelled','interrupted')",
        name="ck_forward_attempt_status",
    ),
    CheckConstraint("attempt_no > 0", name="ck_forward_attempt_no"),
)
Index(
    "uq_forward_attempt_active",
    forward_attempt.c.registration_id,
    forward_attempt.c.kind,
    unique=True,
    postgresql_where=forward_attempt.c.status.in_(("queued", "running")),
)
Index(
    "uq_forward_attempt_succeeded",
    forward_attempt.c.registration_id,
    forward_attempt.c.kind,
    unique=True,
    postgresql_where=forward_attempt.c.status == "succeeded",
)
Index(
    "uq_forward_attempt_no",
    forward_attempt.c.registration_id,
    forward_attempt.c.kind,
    forward_attempt.c.attempt_no,
    unique=True,
)
Index("uq_forward_attempt_queue", forward_attempt.c.status, forward_attempt.c.created_at)

MARKET_TABLES = {
    t.name: t
    for t in (
        security,
        security_alias,
        trade_calendar,
        daily_bar,
        adjustment,
        valuation,
        trading_status,
        index_member,
        industry_member,
        benchmark,
    )
}
