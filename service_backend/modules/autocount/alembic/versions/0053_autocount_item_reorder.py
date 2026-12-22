"""Product reorder level / qty backfill (partner of sorento-crm #3183)

Every existing ``/itembypage`` product task predates the reorder fields: this
migration runs ``backfill_product_reorder`` (see its own docstring,
``modules/autocount/backfill.py``) across every tenant. The task's unit lookup
on ``/itemuombypage`` (joined ``ItemCode`` + ``BaseUOM = UOM``) gains
``ReOLevel`` / ``ReOQty`` unless it already reads them under another name, a
non-empty ``comparedFields`` gains the aliases, and a ``decimal`` header row
maps each alias to ``reorder_level`` / ``reorder_qty`` unless a row for that
field exists in any state.

Pure DATA, no column added. The new lookup aliases enter the row hash, so the
next RECONCILE run re-sends every item once (with the two new keys); an
incremental run only re-sends the items it fetches.

Frozen ``sa.table`` backfill, never the live ORM model; does not commit -
Alembic's own transaction owns that (0028 precedent).

Revision ID: 0053_autocount_item_reorder   (27 chars <= 32)
Revises: 0052_autocount_write_mode
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_product_reorder

revision: str = "0053_autocount_item_reorder"
down_revision: Union[str, Sequence[str], None] = "0052_autocount_write_mode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_product_reorder(bind, schema="app_autocount")


def downgrade() -> None:
    # The lookup fields and mapping rows are ordinary operator-editable state
    # once written - nothing to reverse (0028 precedent).
    pass
