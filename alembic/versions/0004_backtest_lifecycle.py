"""Store recoverable backtest visibility and its audit history."""

import sqlalchemy as sa
from alembic import op

revision = "0004_backtest_lifecycle"
down_revision = "0003_formula_library"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "backtest_lifecycle",
        sa.Column("run_id", sa.String(100), primary_key=True),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("hidden_at", sa.DateTime(timezone=True)),
        sa.Column("retain_until", sa.DateTime(timezone=True)),
        sa.CheckConstraint("version > 0", name="ck_backtest_lifecycle_version"),
        sa.CheckConstraint(
            "(state = 'active' AND hidden_at IS NULL AND retain_until IS NULL) OR "
            "(state = 'soft_deleted' AND hidden_at IS NOT NULL AND retain_until >= hidden_at AND retain_until IS NOT NULL) OR "
            "state = 'purged'",
            name="ck_backtest_lifecycle_state",
        ),
    )
    op.create_table(
        "backtest_lifecycle_audit",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("run_id", sa.String(100), nullable=False),
        sa.Column("action", sa.String(8), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("requested_version", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer()),
        sa.Column("request_id", sa.String(32), nullable=False, unique=True),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_backtest_lifecycle_audit_run", "backtest_lifecycle_audit", ["run_id", "id"])
    op.create_index(
        "ix_research_run_experiment_backtests",
        "research_run",
        [sa.text("(payload -> 'rows') jsonb_path_ops")],
        postgresql_using="gin",
        postgresql_where=sa.text("category = 'experiments'"),
    )


def downgrade() -> None:
    op.drop_index("ix_research_run_experiment_backtests", table_name="research_run")
    op.drop_table("backtest_lifecycle_audit")
    op.drop_table("backtest_lifecycle")
