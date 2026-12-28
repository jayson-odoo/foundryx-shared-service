"""omnichannel - the signed requests an incoming webhook has accepted (#526).

Adds `incoming_webhook_requests`, one short-lived row per accepted request. The
table is new, so there is nothing to backfill. Idempotent guard (inspector
check).

Revision ID: 20261228_0500_omni_hook_requests
Revises: 20261228_0400_omni_merge
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa

revision = "20261228_0500_omni_hook_requests"
down_revision = "20261228_0400_omni_merge"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "incoming_webhook_requests"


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
            "webhook_id",
            sa.String(),
            sa.ForeignKey(
                f"{SCHEMA}.incoming_webhooks.id", name="fk_incoming_webhook_requests_webhook_id"
            ),
            nullable=False,
        ),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("request_key", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("webhook_id", "request_hash", name="uq_incoming_webhook_requests_hash"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_app_omnichannel_incoming_webhook_requests_expires_at", TABLE, ["expires_at"], schema=SCHEMA
    )


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
