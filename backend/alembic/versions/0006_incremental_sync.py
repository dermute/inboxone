"""Persist incremental IMAP state separately from cached history.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa

from alembic import op
from app.db.types import UTCDateTime

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name, kind in (
        ("last_uidnext", sa.BigInteger()),
        ("highest_modseq", sa.String(20)),
        ("notification_uid", sa.BigInteger()),
        ("total_messages", sa.Integer()),
        ("last_sync_count", sa.Integer()),
        ("unread_messages", sa.Integer()),
        ("last_reconciled_at", UTCDateTime()),
    ):
        op.add_column("folders", sa.Column(name, kind, nullable=True))
    op.add_column(
        "folders",
        sa.Column("reconcile_after_uid", sa.BigInteger(), nullable=False, server_default="0"),
    )
    # Preserve the live baseline of previously fully imported folders.
    op.execute("UPDATE folders SET notification_uid = last_seen_uid WHERE history_complete = 1")
    # Message detail caches use local IDs. Reusing an ID after a UIDVALIDITY
    # reset could otherwise display a previous mailbox generation's body.
    with op.batch_alter_table(
        "messages", recreate="always", table_kwargs={"sqlite_autoincrement": True}
    ):
        pass
    op.create_index("idx_messages_folder_uid", "messages", ["folder_id", "uid"])
    op.create_index("idx_messages_folder_date_id", "messages", ["folder_id", "date_sent", "id"])


def downgrade() -> None:
    op.drop_index("idx_messages_folder_date_id", table_name="messages")
    op.drop_index("idx_messages_folder_uid", table_name="messages")
    for name in (
        "reconcile_after_uid",
        "last_reconciled_at",
        "unread_messages",
        "last_sync_count",
        "total_messages",
        "notification_uid",
        "highest_modseq",
        "last_uidnext",
    ):
        op.drop_column("folders", name)
