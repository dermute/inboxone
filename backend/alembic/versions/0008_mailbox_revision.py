"""Track replacement and preserve obsolete folder IDs.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "accounts", sa.Column("mailbox_revision", sa.Integer(), nullable=False, server_default="0")
    )
    with op.batch_alter_table(
        "folders", recreate="always", table_kwargs={"sqlite_autoincrement": True}
    ):
        pass


def downgrade() -> None:
    with op.batch_alter_table(
        "folders", recreate="always", table_kwargs={"sqlite_autoincrement": False}
    ):
        pass
    op.drop_column("accounts", "mailbox_revision")
