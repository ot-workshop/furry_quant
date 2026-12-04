"""Persist Alpha-GPT sessions, immutable round plans and state transitions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006_alpha_sessions"
down_revision = "0005_backtest_purge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "alpha_session",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("idempotency_key", sa.String(80), nullable=False, unique=True),
        sa.Column("request_sha256", sa.String(64), nullable=False),
        sa.Column("configuration", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "alpha_round",
        sa.Column("id", sa.String(70), primary_key=True),
        sa.Column("session_id", sa.String(40), sa.ForeignKey("alpha_session.id"), nullable=False),
        sa.Column("parent_id", sa.String(70)),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(80), nullable=False),
        sa.Column("request_sha256", sa.String(64), nullable=False),
        sa.Column("task_id", sa.String(40), sa.ForeignKey("research_task.id"), nullable=False, unique=True),
        sa.Column("plan", JSONB, nullable=False),
        sa.Column("reservation", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
        sa.Column("outcome", sa.String(36)),
        sa.Column("holdout_task_id", sa.String(40), sa.ForeignKey("research_task.id"), unique=True),
        sa.Column("holdout_key", sa.String(80)),
        sa.Column("holdout_settled_at", sa.DateTime(timezone=True)),
        sa.Column("holdout_outcome", sa.String(36)),
        sa.UniqueConstraint("session_id", "holdout_key", name="uq_alpha_round_holdout_key"),
        sa.UniqueConstraint("session_id", "id", name="uq_alpha_round_session_id"),
        sa.UniqueConstraint("session_id", "ordinal", name="uq_alpha_round_ordinal"),
        sa.UniqueConstraint("session_id", "idempotency_key", name="uq_alpha_round_key"),
        sa.ForeignKeyConstraint(
            ("session_id", "parent_id"), ("alpha_round.session_id", "alpha_round.id"), name="fk_alpha_round_parent"
        ),
        sa.CheckConstraint("ordinal > 0", name="ck_alpha_round_ordinal"),
    )
    op.create_index(
        "ix_alpha_round_unsettled", "alpha_round", ["session_id"], postgresql_where=sa.text("settled_at IS NULL")
    )
    op.create_table(
        "alpha_session_event",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("session_id", sa.String(40), sa.ForeignKey("alpha_session.id"), nullable=False),
        sa.Column("round_id", sa.String(70), sa.ForeignKey("alpha_round.id")),
        sa.Column("event", sa.String(24), nullable=False),
        sa.Column("detail", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_alpha_session_event_session_id", "alpha_session_event", ["session_id"])


def downgrade() -> None:
    existing = op.get_bind().execute(sa.text("SELECT EXISTS(SELECT 1 FROM alpha_session)")).scalar_one()
    if existing:
        raise RuntimeError("Cannot downgrade while durable Alpha-GPT research sessions exist")
    op.drop_table("alpha_session_event")
    op.drop_table("alpha_round")
    op.drop_table("alpha_session")
