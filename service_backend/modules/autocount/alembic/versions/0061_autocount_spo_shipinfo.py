"""SPO container falls back to AutoCount ``PO.ShipInfo`` (SS-SPO-CONTAINER-SHIPINFO)

Some SPOs carry no ``PO.Ref`` but hold the container number in ``PO.ShipInfo``.
The SPO preset's header ``Ref`` column is now ``h.Ref`` when not blank, else the
ISO 6346-shaped token found in ``h.ShipInfo``, else ``h.Ref``. This migration
runs ``backfill_shipping_order_container_shipinfo``
(``modules/autocount/backfill.py``) for every ``shipping_order`` task across
every tenant: a header query byte-identical to the frozen pre-lane SPO text is
rewritten; a hand-edited query is left untouched with one WARNING. No mapping
row and no ``result_columns`` change, so only SPOs whose container changes get
a new row hash and re-stage on the next run.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).

Revision ID: 0061_autocount_spo_shipinfo   (27 chars <= 32)
Revises: 0060_autocount_gl_case_key
Create Date: 2026-12-08
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_shipping_order_container_shipinfo

revision: str = "0061_autocount_spo_shipinfo"
down_revision: Union[str, Sequence[str], None] = "0060_autocount_gl_case_key"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_shipping_order_container_shipinfo(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query is ordinary operator-editable state once written.
    pass
