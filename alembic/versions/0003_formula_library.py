"""Store immutable revisions of saved formulas."""

import sqlalchemy as sa
from alembic import op

revision = "0003_formula_library"
down_revision = "0002_forward_registration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "formula_revision",
        sa.Column("entry_id", sa.String(48), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("idempotency_key", sa.String(80), unique=True, nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("document", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("revision >= 1", name="ck_formula_revision_positive"),
    )


def downgrade() -> None:
    op.drop_table("formula_revision")
