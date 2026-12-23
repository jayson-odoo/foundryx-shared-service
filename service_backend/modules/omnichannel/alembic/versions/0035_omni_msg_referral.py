"""omnichannel - nullable `conversation_messages.referral_json`.

Keeps the Meta ad-click referral (ad id, ctwa click id, headline ...) of an
inbound first message, so the ad that started a chat can be read later (Lead
Capture plan 64 D10 / lane L6). Nullable and empty-until-written: Meta sent
nothing on past messages, so there is nothing to backfill. Idempotent guard
(inspector check), same style as `0034_omni_run_retention`. Revision id <= 32
chars.

Revision ID: 0035_omni_msg_referral
Revises: 0034_omni_run_retention
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

revision = "0035_omni_msg_referral"
down_revision = "0034_omni_run_retention"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "conversation_messages"
COLUMN = "referral_json"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if COLUMN in {c["name"] for c in inspector.get_columns(TABLE, schema=SCHEMA)}:
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(none_as_null=True), nullable=True), schema=SCHEMA)


def downgrade() -> None:
    op.drop_column(TABLE, COLUMN, schema=SCHEMA)
