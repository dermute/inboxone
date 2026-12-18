"""Persist MCP mail submission idempotency."""

import sqlalchemy as sa

from alembic import op

revision = "0010_mcp_submissions"
down_revision = "0009_received_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mcp_submissions",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("result", sa.String()),
    )


def downgrade() -> None:
    op.drop_table("mcp_submissions")
