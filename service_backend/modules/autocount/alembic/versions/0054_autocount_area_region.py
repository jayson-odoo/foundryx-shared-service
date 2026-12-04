"""Customer `AreaCode` backfill (SS-DEBTOR-AREA-REGION, partner of the CRM
lane DEALER-COST-S1)

Every existing ``customer`` task predates the ``AreaCode -> region`` mapping
row: this migration runs ``backfill_customer_area_region`` (see its own
docstring, ``modules/autocount/backfill.py``) across every tenant. The 0035
DebtorType repair exactly: a row is created only when no ``region`` row exists
in ANY state, ENABLED for a task on the vendor Debtor API or the AutoCount
``/debtorbypage`` preset path or whose ``result_columns`` already list
``AreaCode``, DISABLED with one WARNING otherwise. Existing rows are never
edited.

Pure DATA, no column added. Nothing is sent at deploy: a customer re-sends
only when a run reads it again. An incremental run reads only the debtors
changed since its watermark; the next RECONCILE run re-reads every debtor and
re-sends, once, each one with a non-blank AreaCode (the new key enters the
payload hash). A blank area is omitted, so those rows keep their hash.

Deploy order: the CRM's customer ingest must accept ``region`` first (it
does on CRM main, ``master_ingest_service.py``; there is no contract gate on
this key). Crew deploys after Sat 5 Dec 18:00 MYT so the reconcile re-send
falls outside office hours.

Frozen ``sa.table`` backfill, never the live ORM model; does not commit -
Alembic's own transaction owns that (0035 precedent).

Revision ID: 0054_autocount_area_region   (26 chars <= 32)
Revises: 0053_autocount_item_reorder
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_customer_area_region

revision: str = "0054_autocount_area_region"
down_revision: Union[str, Sequence[str], None] = "0053_autocount_item_reorder"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_customer_area_region(bind, schema="app_autocount")


def downgrade() -> None:
    # The mapping row is ordinary operator-editable state once written -
    # nothing to reverse (0035 precedent).
    pass
