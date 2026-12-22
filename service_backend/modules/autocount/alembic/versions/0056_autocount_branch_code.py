"""SO + billing headers carry AutoCount's BranchCode (DELIVERY-BRANCH-S5-SS)

The CRM searches and scopes deliveries by customer branch, so the SO and the
billing (IV / CS / CN / DN) header queries now select the document's own
``BranchCode`` (contract 2.20, ``branch_code``). Existing tasks keep a STORED
header ``query``, so this migration runs ``backfill_header_branch_code``
(``modules/autocount/backfill.py``) for every ``sales_order`` / ``invoice`` /
``cash_sale`` / ``credit_note`` / ``debit_note`` ``ac_entity_config`` row
across every tenant: a stored header ``query`` byte-identical to the frozen
pre-lane preset text also selects ``BranchCode`` and gets its ``branch_code``
header row; a customised query is left untouched with one WARNING naming the
task.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).
The new wire fields (``branch_code``, plus the minted ``do_refs`` on billing)
reach only a CRM advertising contract >= 2.20. A rewritten header query
changes each document's raw-row hash, so every document re-stages once.
Rollout: after the CRM advertises 2.20, Re-push the SO and billing tasks of
each company once (a document re-staged before the upgrade went without the
new keys).

Revision ID: 0056_autocount_branch_code   (26 chars <= 32)
Revises: 0055_autocount_account_no
Create Date: 2026-12-06
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_header_branch_code

revision: str = "0056_autocount_branch_code"
down_revision: Union[str, Sequence[str], None] = "0055_autocount_account_no"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_header_branch_code(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query and an added row are ordinary operator-editable state
    # once written - nothing to reverse (same posture as 0055).
    pass
