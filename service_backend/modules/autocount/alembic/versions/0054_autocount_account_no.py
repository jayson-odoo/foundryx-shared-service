"""Billing lines carry AutoCount's posting account (SS-ACCOUNT-NO)

The CRM counts a billing line as sales by its posting account (500*, 510*),
so every billing line now selects the LINE's own ``AccNo`` (contract 2.17,
``account_no``). Existing tasks keep a STORED ``lineQuery``, so this migration
runs ``backfill_billing_account_no`` (``modules/autocount/backfill.py``) for
every ``invoice`` / ``cash_sale`` / ``credit_note`` / ``debit_note``
``ac_entity_config`` row across every tenant: a stored ``lineQuery``
byte-identical to the frozen pre-lane preset text also selects ``AccNo`` and
gets its ``account_no`` line row; a customised query is left untouched with
one WARNING naming the task.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).
The new wire field reaches only a CRM advertising contract >= 2.17.

Revision ID: 0054_autocount_account_no   (25 chars <= 32)
Revises: 0053_autocount_item_reorder
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_billing_account_no

revision: str = "0054_autocount_account_no"
down_revision: Union[str, Sequence[str], None] = "0053_autocount_item_reorder"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_billing_account_no(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query and an added row are ordinary operator-editable state
    # once written - nothing to reverse (same posture as 0041).
    pass
