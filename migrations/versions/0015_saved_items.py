"""add saved_items table and search_history.pinned/pinned_at

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-02

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0015"
down_revision: Union[str, None] = "0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "saved_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("sync_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("normalized_url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
        sa.Column("domain", sa.String(), nullable=False, server_default=""),
        sa.Column("source_type", sa.String(), nullable=False, server_default="unknown"),
        sa.Column("saved_from_query", sa.Text(), nullable=True),
        sa.Column("snippet", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("user_id", "normalized_url", name="uq_saved_user_url"),
    )
    # Serves both the newest-first list (scanned backwards) and the
    # per-account count.
    op.create_index(
        "ix_saved_items_user_created", "saved_items", ["user_id", "created_at"]
    )

    op.add_column(
        "search_history",
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "search_history",
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("search_history", "pinned_at")
    op.drop_column("search_history", "pinned")
    op.drop_index("ix_saved_items_user_created", table_name="saved_items")
    op.drop_table("saved_items")
