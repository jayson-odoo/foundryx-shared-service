"""omnichannel - changes the host app reported (ecohub-nextjs #1480).

Adds `host_events`: one row per accepted event id, so a repeat does nothing.
The table is new, so there is nothing to backfill. Idempotent guard (inspector
check).

Revision ID: 20261228_0100_omni_host_events
Revises: 20261227_1400_omni_host_keys
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa

revision = "20261228_0100_omni_host_events"
down_revision = "20261227_1400_omni_host_keys"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "host_events"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE in set(inspector.get_table_names(schema=SCHEMA)):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column(
            "workspace_id",
            sa.String(),
            sa.ForeignKey(f"{SCHEMA}.workspaces.id", name="fk_host_events_workspace_id"),
            nullable=False,
        ),
        sa.Column("event_id", sa.String(64), nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("payload_json", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_id", "workspace_id", "event_id", name="uq_host_events_event"),
        schema=SCHEMA,
    )
    op.create_index("ix_host_events_contact_id", TABLE, ["contact_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
