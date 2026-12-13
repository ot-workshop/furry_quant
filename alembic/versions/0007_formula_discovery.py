"""Keep independent discoveries of an existing immutable revision."""

import sqlalchemy as sa
from alembic import op

revision = "0007_formula_discovery"
down_revision = "0006_alpha_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "formula_discovery",
        sa.Column("idempotency_key", sa.String(80), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("entry_id", sa.String(48), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["entry_id", "revision"], ["formula_revision.entry_id", "formula_revision.revision"]),
    )
    op.create_index("ix_formula_discovery_version", "formula_discovery", ["entry_id", "revision"])


def downgrade() -> None:
    op.drop_table("formula_discovery")
