"""Customer credit limit and overdue limit rows (AR-CREDIT-LIMIT-SS)

Contract 2.25: a customer may carry ``credit_limit`` and ``overdue_limit``.
This migration runs ``backfill_customer_limits`` (see its own docstring,
``modules/autocount/backfill.py``) across every tenant: every open-API customer
task gets both rows, and a ``CreditLimit`` row revision 0013 switched off is
turned on again.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).
Nothing is sent at deploy, and the push strips both keys below 2.25.

Revision ID: 0067_autocount_customer_limits   (30 chars <= 32)
Revises: 0066_autocount_gl_agents
Create Date: 2026-12-24
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_customer_limits

revision: str = "0067_autocount_customer_limits"
down_revision: Union[str, Sequence[str], None] = "0066_autocount_gl_agents"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_customer_limits(bind, schema="app_autocount")


def downgrade() -> None:
    # The mapping rows are ordinary operator-editable state once written.
    pass
