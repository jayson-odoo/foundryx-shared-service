"""SO header carries AutoCount's last-modified / created user (SS-SO-MODIFIED-BY)

The CRM Stock Debt "Changed by" should name the AutoCount user who last
changed the sales order, so the SO header query now also selects
``LastModifiedUserID`` and ``CreatedUserID``; the record derives
``modified_by`` (last-modified user, else creating user, else null). Existing
tasks keep a STORED header ``query``, so this migration runs
``backfill_so_modified_by`` (``modules/autocount/backfill.py``) for every
``sales_order`` ``ac_entity_config`` row across every tenant: a stored header
``query`` byte-identical to the frozen pre-lane preset text also selects both
columns and gets their header rows; a customised query is left untouched with
one WARNING naming the task.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).
``modified_by`` is not contract-gated (the CRM ignores unknown keys). A
rewritten header query changes each SO's raw-row hash, so every SO re-stages
once. Rollout: after the CRM release with sorento #3314, Re-push the SO task of
each company once.

Revision ID: 0057_autocount_so_modified_by   (29 chars <= 32)
Revises: 0056_autocount_branch_code
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_so_modified_by

revision: str = "0057_autocount_so_modified_by"
down_revision: Union[str, Sequence[str], None] = "0056_autocount_branch_code"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_so_modified_by(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query and added rows are ordinary operator-editable state
    # once written - nothing to reverse (same posture as 0056).
    pass
