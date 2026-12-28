"""omnichannel - the key behind an incoming webhook, and the revoke register (#527).

Adds `incoming_webhooks.created_by` and `.disabled_at`, and the table
`api_key_revocations`. No backfill: the key of an existing address was never
stored, so NULL reads as "unknown key". Idempotent guards (inspector check).

Revision ID: 20261228_0600_omni_key_items
Revises: 20261228_0500_omni_hook_requests
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa

revision = "20261228_0600_omni_key_items"
down_revision = "20261228_0500_omni_hook_requests"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
HOOKS = "incoming_webhooks"
TABLE = "api_key_revocations"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    present = {c["name"] for c in inspector.get_columns(HOOKS, schema=SCHEMA)}
    if "created_by" not in present:
        op.add_column(HOOKS, sa.Column("created_by", sa.String(), nullable=True), schema=SCHEMA)
    if "disabled_at" not in present:
        op.add_column(
            HOOKS, sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True), schema=SCHEMA
        )
    if TABLE in set(inspector.get_table_names(schema=SCHEMA)):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("workspace_id", sa.String(), nullable=False),
        sa.Column("api_key_id", sa.String(), nullable=False),
        sa.Column("actor_kind", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), nullable=True),
        sa.Column("choice", sa.String(), nullable=False),
        sa.Column("unknown_choice", sa.Boolean(), nullable=False),
        sa.Column("switched_off_json", sa.JSON(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "actor_kind IN ('staff', 'partner_key')", name="ck_api_key_revocations_actor"
        ),
        sa.CheckConstraint(
            "choice IN ('switch_off', 'keep', 'pause_webhooks')",
            name="ck_api_key_revocations_choice",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_api_key_revocations_tenant_revoked", TABLE, ["tenant_id", "revoked_at"], schema=SCHEMA
    )
    op.create_index(
        "ix_api_key_revocations_tenant_key", TABLE, ["tenant_id", "api_key_id"], schema=SCHEMA
    )


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
    op.drop_column(HOOKS, "disabled_at", schema=SCHEMA)
    op.drop_column(HOOKS, "created_by", schema=SCHEMA)
