"""Persist immutable, versioned research configurations independently of tasks."""

import sqlalchemy as sa
from alembic import op

revision = "0008_strategy_revision"
down_revision = "0007_formula_discovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "strategy_revision",
        sa.Column("strategy_id", sa.String(48), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("idempotency_key", sa.String(80), unique=True, nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("document", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("revision >= 1", name="ck_strategy_revision_positive"),
    )


def downgrade() -> None:
    op.drop_table("strategy_revision")
