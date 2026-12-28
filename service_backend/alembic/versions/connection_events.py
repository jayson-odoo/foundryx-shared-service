"""Who changed an integration connection: ``connection_events``

New, empty table (additive); nothing is backfilled, since no past change was
recorded with its author.

Revision ID: connection_events
Revises: foss27_outbox_link_mask
Create Date: 2026-12-22
"""
import sqlalchemy as sa
from alembic import op

# <= 32 chars (alembic_version.version_num is VARCHAR(32)).
revision = "connection_events"
down_revision = "foss27_outbox_link_mask"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "connection_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("connection_id", sa.String(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("fields_json", sa.JSON(), nullable=True),
        sa.Column("actor_user_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        if_not_exists=True,
    )
    op.create_index(
        "ix_connection_events_connection", "connection_events", ["tenant_id", "connection_id", "created_at"],
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("connection_events", if_exists=True)
