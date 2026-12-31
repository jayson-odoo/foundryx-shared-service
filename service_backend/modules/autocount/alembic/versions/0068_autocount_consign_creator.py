"""Consignment header carries AutoCount's creating user (R594)

Runs ``backfill_consignment_created_by`` (``modules/autocount/backfill.py``) for
every ``consignment`` task across every tenant: a stored header query still on
the preset text also selects ``CreatedUserID`` and compares it, so the next full
read sends every consignment once more. A
customised query is left alone with one WARNING naming the task.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).
Rollout: the CRM release that takes the field goes FIRST. During the deploy the
old workers read the new query without the contract gate, and an older CRM that
gets the record without the field needs one Re-push after its own release.

Revision ID: 0068_autocount_consign_creator   (30 chars <= 32)
Revises: 0067_autocount_customer_limits
Create Date: 2026-12-24
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_consignment_created_by

revision: str = "0068_autocount_consign_creator"
down_revision: Union[str, Sequence[str], None] = "0067_autocount_customer_limits"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_consignment_created_by(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query is ordinary operator-editable state once written.
    pass
