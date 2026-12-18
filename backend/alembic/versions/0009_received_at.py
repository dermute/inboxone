"""Store the IMAP receipt timestamp separately from the message Date header."""

import sqlalchemy as sa

from alembic import op

revision = "0009_received_at"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("received_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "received_at")
