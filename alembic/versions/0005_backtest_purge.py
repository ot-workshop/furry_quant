"""Persist explicit backtest purge plans, per-file progress and tombstones."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_backtest_purge"
down_revision = "0004_backtest_lifecycle"
branch_labels = None
depends_on = None

LIFECYCLE = "backtest_lifecycle"
AUDIT = "backtest_lifecycle_audit"
CONSTRAINT = "ck_backtest_lifecycle_state"
ACTIVE = "(state = 'active' AND hidden_at IS NULL AND retain_until IS NULL)"
HAS_DATES = "hidden_at IS NOT NULL AND retain_until >= hidden_at AND retain_until IS NOT NULL"
REMOVED = "state IN ('soft_deleted', 'purging', 'purge_failed')"
PURGE = "backtest_purge"
ITEM = "backtest_purge_item"


def upgrade() -> None:
    op.create_index("ix_run_artifact_relative_path", "run_artifact", ["relative_path"])
    op.drop_constraint(CONSTRAINT, LIFECYCLE, type_="check")
    op.create_check_constraint(CONSTRAINT, LIFECYCLE, f"{ACTIVE} OR ({REMOVED} AND {HAS_DATES}) OR state = 'purged'")
    op.alter_column(AUDIT, "action", type_=sa.String(16))
    op.alter_column(AUDIT, "outcome", type_=sa.String(24))
    op.add_column(AUDIT, sa.Column("details", JSONB))
    op.create_table(
        PURGE,
        sa.Column("run_id", sa.String(100), sa.ForeignKey("backtest_lifecycle.run_id"), primary_key=True),
        sa.Column("purge_id", sa.String(32), nullable=False, unique=True),
        sa.Column("document_sha256", sa.String(64), nullable=False),
        sa.Column("binding", JSONB, nullable=False),
        sa.Column("task_id", sa.String(40), sa.ForeignKey("research_task.id"), nullable=False, unique=True),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("requested_version", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("sealed_at", sa.DateTime(timezone=True)),
        sa.Column("purged_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("attempt > 0", name="ck_backtest_purge_attempt"),
    )
    op.create_table(
        ITEM,
        sa.Column("purge_id", sa.String(32), sa.ForeignKey("backtest_purge.purge_id"), primary_key=True),
        sa.Column("name", sa.String(80), primary_key=True),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("outcome", sa.String(20)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state IN ('pending', 'removing', 'done')", name="ck_backtest_purge_item_state"),
    )


def downgrade() -> None:
    # Pending file operations can outlive a process. Downgrading cannot make the
    # original result restorable or erase the publication guard for a tombstone.
    connection = op.get_bind()
    if connection.execute(sa.text("SELECT EXISTS(SELECT 1 FROM backtest_purge)")).scalar_one():
        raise RuntimeError("Cannot downgrade while durable purge plans or tombstones exist")
    op.drop_index("ix_run_artifact_relative_path", table_name="run_artifact")
    op.drop_table(ITEM)
    op.drop_table(PURGE)
    # Rejected requests may have been recorded without ever creating a purge plan.
    op.execute("UPDATE backtest_lifecycle_audit SET outcome = 'rejected' WHERE length(outcome) > 16")
    op.drop_column(AUDIT, "details")
    op.alter_column(AUDIT, "outcome", type_=sa.String(16))
    op.alter_column(AUDIT, "action", type_=sa.String(8))
    op.drop_constraint(CONSTRAINT, LIFECYCLE, type_="check")
    op.create_check_constraint(
        CONSTRAINT,
        LIFECYCLE,
        f"{ACTIVE} OR (state = 'soft_deleted' AND {HAS_DATES}) OR state = 'purged'",
    )
