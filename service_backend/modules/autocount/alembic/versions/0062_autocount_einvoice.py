"""Billing headers carry AutoCount's e-invoice fields (EINVOICE-LINK-SS)

The CRM shows the MyInvois e-invoice link on a billing document, so the IV /
CS / CN / DN header queries now read the AutoCount e-invoice columns
(``EInvoiceValidationLink``, ``EInvoiceUuid``, ``EInvoiceStatus``,
``EInvoiceValidatedDateTime``) through a null-safe apply, plus the list of the
columns the table really has (``EInvoiceColumns``): a book on an AutoCount
version without them keeps syncing and sends no e-invoice key. Existing tasks keep a STORED
header ``query``, so this migration runs ``backfill_billing_einvoice``
(``modules/autocount/backfill.py``) for every billing ``ac_entity_config`` row
across every tenant: a stored header ``query`` byte-identical to the frozen
pre-lane preset is rewritten and gets one header row per column; a customised
query is left untouched with one WARNING naming the task.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).
The new wire keys reach only a CRM advertising the e-invoice contract. A
rewritten header query changes each document's raw-row hash, so every
document is re-read once; a canonical diff appears only where the document
holds e-invoice values (``einvoice_keys`` is diff-ignored).
Rollout: after the CRM advertises the contract, Re-push each company's billing
tasks once.

Revision ID: 0062_autocount_einvoice   (23 chars <= 32)
Revises: 0061_autocount_spo_shipinfo
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_billing_einvoice

revision: str = "0062_autocount_einvoice"
down_revision: Union[str, Sequence[str], None] = "0061_autocount_spo_shipinfo"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_billing_einvoice(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query and an added row are ordinary operator-editable state
    # once written - nothing to reverse (same posture as 0056).
    pass
