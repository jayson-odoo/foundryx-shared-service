"""Canonical documents - Sales Order and Purchase Order (plan 22 S5, AC-22-24).

    !!  THESE ARE A STRICT SUBSET OF SORENTO'S OWN SCHEMAS, READ FROM SOURCE.  !!
    !!  `app/schemas/canonical_documents.py` sets ``extra="forbid"``, so a     !!
    !!  field we invent is a hard PER-RECORD REJECTION, not a warning.        !!

Three things differ from a master (``canonical/masters.py``):

**A document owns its lines.** They arrive nested under the header - one push
is one atomic statement about the whole order, so a header can never land
without its lines (AC-13-06's rule, restated for documents).

**Refs are two-tier.** The header mints ``{DatabaseName}:{DocKey}`` (identical
to a master's ``company_qualified_identity`` - ``mapping.flat_source_ref``
with a single key column IS this scheme). A LINE mints
``{DatabaseName}:{DocKey}:{DtlKey}`` - the header's own ref, colon-joined with
the line's own key column value (``mapping.MappingEngine`` composes this via
``EntityProfile.line_ref_prefix``, never here - a canonical model never mints
its own identity, see ``canonical/base.py``).

**Master references are INTEGRATION REFS, not codes** (Appendix A6 item 3):
``customer_ref``/``sales_agent_ref``/``supplier_ref`` (header) and
``product_ref``/``warehouse_ref`` (line) carry the ``source_ref`` the
REFERENCED master was pushed under - ``{DatabaseName}:{code}`` for every
master except the shared ``sales_agent`` (``agent:{CODE}``). Minted by
``mapping.mint_master_ref`` (which calls the SAME ``flat_source_ref`` a
master task uses for its own identity), never invented here - the scheme must
never drift between "the ref a master mints for itself" and "the ref a
document mints to point at one".

**Status is a fixed, five-word vocabulary** (Appendix A6 item 2): Sorento maps
canonical `status` onto two DIFFERENT internal enums (SO vs PO) - what is
fixed on OUR side is the five words and that an unrecognised one is a NAMED
per-field rejection at MAPPING time (``mapped.errors``), never a silent pass
that only fails later as Sorento's per-record ``errors.status``.

Money and quantity are ``Decimal``, never float - the same house rule as every
other canonical shape.
"""
from __future__ import annotations

import logging

from datetime import date, datetime, timedelta, timezone
from typing import Any, ClassVar, Dict, List, Optional, Sequence, Tuple

from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, Field, field_validator, model_validator

from .base import CanonicalLine, CanonicalRecord

logger = logging.getLogger("foundryx.autocount")

ENTITY_SALES_ORDER = "sales_order"
ENTITY_PURCHASE_ORDER = "purchase_order"
# sprint-5/02 S3 (addendum section 3) - a LINE-SET entity on Sorento's side
# (no header table, rows land in `spo_allocations`) but a normal document on
# OUR side: own header+line fetch, own mapping/status/filter formula. The
# ESB's "PO vs SPO" split is the documented `filterFormula` string on each
# sibling task (SPO: `startswith`, PO: `not(startswith(...))`), never a
# runtime branch here.
ENTITY_SHIPPING_ORDER = "shipping_order"

# AC-CANCEL-PULL - four LINKED documents (contract 2.8): each line points
# back at the document it cancels/returns via FromDocType + FromDocNo
# (+ FromDocDtlKey: keyed until Oct 2024, always NULL on XSDTL from Dec 2024 -
# facts in `presets.py`). Same fetch/mapping path as
# SO/PO/SPO; their own canonical shape (`CanonicalLinkedDocument` below).
ENTITY_CANCEL_SALES_ORDER = "cancel_sales_order"
ENTITY_CANCEL_PURCHASE_ORDER = "cancel_purchase_order"
ENTITY_CONSIGNMENT = "consignment"
ENTITY_CONSIGNMENT_RETURN = "consignment_return"

LINKED_DOCUMENT_ENTITY_TYPES: Tuple[str, ...] = (
    ENTITY_CANCEL_SALES_ORDER, ENTITY_CANCEL_PURCHASE_ORDER,
    ENTITY_CONSIGNMENT, ENTITY_CONSIGNMENT_RETURN,
)

# The order family (SO/PO/SPO) - kept named on its own: the PO/SPO
# filter-formula split is the only reason one document can be seen by two
# sibling tasks, so the overlap warning compares within this family only.
ORDER_DOCUMENT_ENTITY_TYPES: Tuple[str, ...] = (
    ENTITY_SALES_ORDER, ENTITY_PURCHASE_ORDER, ENTITY_SHIPPING_ORDER,
)

# Plan 32 (CRM #1770) - the four billing documents (contract 2.6, one CRM door
# `billing_documents`) and the per-debtor AR outstanding snapshot (contract
# 2.10). Each billing entity name IS the CRM's `document_type` value.
ENTITY_INVOICE = "invoice"
ENTITY_CASH_SALE = "cash_sale"
ENTITY_CREDIT_NOTE = "credit_note"
ENTITY_DEBIT_NOTE = "debit_note"
ENTITY_AR_OUTSTANDING = "ar_outstanding"

BILLING_DOCUMENT_ENTITY_TYPES: Tuple[str, ...] = (
    ENTITY_INVOICE, ENTITY_CASH_SALE, ENTITY_CREDIT_NOTE, ENTITY_DEBIT_NOTE,
)

# The billing documents whose lines can come from a delivery order (REF
# transfer matrix: IV and CS from QT/SO/DO), so their DO hop needs the
# company's Delivery Orders feed book.
BILLING_DO_LINKED_ENTITY_TYPES: Tuple[str, ...] = (ENTITY_INVOICE, ENTITY_CASH_SALE)

# The second segment of a billing `source_ref` (`{database}:{IV|CS|CN|DN}:
# {DocKey}`, contract A2): DocKey is unique per document TABLE, not across
# them, so the ref carries the type.
BILLING_DOCUMENT_REF_CODES: Dict[str, str] = {
    ENTITY_INVOICE: "IV",
    ENTITY_CASH_SALE: "CS",
    ENTITY_CREDIT_NOTE: "CN",
    ENTITY_DEBIT_NOTE: "DN",
}

# `{database}:debtor:{Debtor.AutoKey}` (contract 14.2).
AR_OUTSTANDING_REF_MARKER = "debtor"

# SS-AR-KNOCKOFFS (CRM contract 2.17, beside 2.10) - one record per
# knocked-off AR invoice / debit note, keyed by the billing document's own
# 2.6 ref, listing every payment and credit note knocked off onto it. Only an
# invoice or a debit note is a bill (CRM contract section 2: `{db}:{IV|DN}`);
# a cash sale's AR row is never sent.
ENTITY_AR_KNOCKOFFS = "ar_knockoffs"
AR_KNOCKOFF_REF_CODES: Tuple[str, ...] = ("IV", "DN")
AR_KNOCKOFF_KINDS: Tuple[str, ...] = ("payment", "credit_note")

# AR-DOCS-FEED-SS (CRM contract 2.26) - one record per receivable document (all
# six kinds) with its payment lines and every match it makes. The second ref
# segment per kind: a document with a billing document uses that document's 2.6
# code; one without (an opening balance, a hand-keyed note) uses AutoCount's own
# receivable code, so its key can never collide with a billing key.
ENTITY_AR_DOCUMENTS = "ar_documents"
# SS-RECEIVABLE-FEED (CRM contract 2.27) - one record per customer account with
# everything on it: the CRM's Debtor statement. Replaces nothing here; the CRM
# no longer has the `ar_documents` door.
ENTITY_RECEIVABLE_ACCOUNTS = "receivable_accounts"
RECEIVABLE_START_DATE = date(2024, 7, 1)
RECEIVABLE_DEBIT_TYPES: Tuple[str, ...] = ("RI", "RD", "RF")
RECEIVABLE_TYPES: Tuple[str, ...] = (*RECEIVABLE_DEBIT_TYPES, "RC", "RP", "CT")
RECEIVABLE_DESCRIPTION_MAX = 500
# One account's whole history, before the closed part is left out.
RECEIVABLE_MAX_RAW_LINES = 100_000
AR_DOCUMENT_REF_KINDS: Dict[str, str] = {
    "IV": "invoice", "CS": "invoice", "RI": "invoice",
    "DN": "debit_note", "RD": "debit_note",
    "CN": "credit_note", "RC": "credit_note",
    "OR": "receipt", "RF": "refund", "CT": "contra",
}
AR_DOCUMENT_KINDS: Tuple[str, ...] = (
    "invoice", "debit_note", "credit_note", "receipt", "refund", "contra",
)
# The kinds that carry `payments[]`, and are pushed before the others.
AR_MONEY_KINDS: Tuple[str, ...] = ("receipt", "refund")
AR_DOCUMENT_DESCRIPTION_MAX = 2000

# SS-GL-JOURNALS (CRM contract 2.19) - one record per company-month carrying
# every GL line of that month with source type `JE` on the sales / return
# accounts, raw (fetch only: the CRM decides what counts). Keyed
# `{db}:JE:{YYYY-MM}`; a line `{db}:JE:{SourceKey}:{GLDtlKey}`.
ENTITY_GL_JOURNAL_LINES = "gl_journal_lines"
GL_JOURNAL_REF_CODE = "JE"
# Contract 2.19 section 2: more lines than this refuses that record only, never split.
GL_JOURNAL_MAX_LINES = 5000
# Part B: the sales / return account prefixes are the `account_prefixes` mapping
# row (comma-split, applied in Python); the cap above counts the KEPT lines, the
# raw ceiling bounds what a month may read before filtering.
# Crew ruling s1 (8 Dec, owner "just tally with AutoCount"): AutoCount Net Sales
# is the GL sum of 500 + 510 + 520 incl. journals, so a hand journal on 520
# Discount Allowed counts too (SS-GL-FEED-520, module 0.35.0).
GL_JOURNAL_DEFAULT_ACCOUNT_PREFIXES = "500,510,520"
# SS-GL-FEED-520 (plan 82): A/R credit / debit note GL rows (`GLDTL.SourceType`)
# ride the same record; they keep only the `note_account_prefixes` accounts
# (default 520 Discount Allowed), never their 500 / 510 rows (the Sales CN / DN
# returns the CRM already counts from the documents). Any other source type
# (JE, or none on a pre-0.33 row) keeps the `account_prefixes` accounts.
GL_JOURNAL_DEFAULT_NOTE_ACCOUNT_PREFIXES = "520"
GL_JOURNAL_NOTE_SOURCE_TYPES: Tuple[str, ...] = ("RC", "RD")
GL_JOURNAL_MAX_RAW_LINES = 50000

# GL-ACCOUNTS-SS (CRM contract 2.20) - ONE record per book carrying the WHOLE
# chart of accounts (`GLMast`), keyed `{db}:GL`; each account's internal line
# ref `{db}:GL:{AccNo}` is for staging only and never sent.
ENTITY_GL_ACCOUNTS = "gl_accounts"
GL_ACCOUNTS_REF_CODE = "GL"

# The whole-ledger snapshots (the two AR records + the GL journal months +
# the chart of accounts): sweeps on an hourly incremental + the daily
# reconcile, never the seconds-cadence docs queue, no deletions door.
AR_SNAPSHOT_ENTITY_TYPES: Tuple[str, ...] = (
    ENTITY_AR_OUTSTANDING, ENTITY_AR_KNOCKOFFS, ENTITY_AR_DOCUMENTS, ENTITY_RECEIVABLE_ACCOUNTS,
    ENTITY_GL_JOURNAL_LINES, ENTITY_GL_ACCOUNTS,
)

DOCUMENT_ENTITY_TYPES: Tuple[str, ...] = (
    ORDER_DOCUMENT_ENTITY_TYPES + LINKED_DOCUMENT_ENTITY_TYPES
    + BILLING_DOCUMENT_ENTITY_TYPES + AR_SNAPSHOT_ENTITY_TYPES
)


def is_document_entity(entity_type: str) -> bool:
    return entity_type in DOCUMENT_ENTITY_TYPES


# The raw-row key a document's fetched lines are nested under (plan 22 §2.5/S5).
# `SqlDbSource` fetches a header task's rows, then - for a DOCUMENT entity only -
# runs the task's `lineQuery` once per header (`:doc_key` bound) and nests the
# result here, so `MappingEngine`'s EXISTING `detail_key` mechanism (built for
# the API path's nested vendor envelope) reads it with zero engine changes.
SQL_DOC_LINES_KEY = "_lines"

# The line query's bound-parameter name (plan 22 S5 review BLOCKER 1). Every
# document task's ``lineQuery`` MUST filter on exactly this bind - checked
# both at save time (``EtlService.validate_source_config``) and again at
# construction time (``SqlDbSource.__init__``) via ``guard.query_binds_param``.
# SQLAlchemy silently ignores a param passed to ``execute`` that the
# statement never references, so a ``lineQuery`` missing the bind would
# preview clean, save clean, then attach the WHOLE line table to every header
# at run time instead of just that header's own rows.
LINE_QUERY_DOC_KEY_PARAM = "doc_key"

# Appendix A6 item 2 - the FIXED five-word vocabulary. An unrecognised value is
# a per-field ``mapped.errors`` rejection (the `status` field_validator below),
# never a value we forward and let Sorento reject as `errors.status`.
DOCUMENT_STATUS_VALUES: Tuple[str, ...] = (
    "open", "partial", "fulfilled", "closed", "cancelled",
)

# sprint-5/06 (Definitions section of the UAC) - the eight operator-mappable
# line INPUT fields that feed engine minting and are NEVER sent on the wire
# (declared on `CanonicalPurchaseOrderLine`/`CanonicalShippingOrderLine`
# only - `CanonicalSalesOrderLine` gains none of them). Named once here so
# `mapping.py` (minting + save-time transform pairing) and
# `mapping_catalog.py` (the LINE picker) read the SAME set rather than a
# second hand-typed copy that could drift.
LINE_LINKAGE_INPUT_FIELDS: Tuple[str, ...] = (
    "from_so_doc_key", "from_so_line_key",
    "from_so_external_db", "from_so_external_doc_key",
    "from_so_external_doc_no", "from_so_external_line_key",
    "from_po_doc_key", "from_po_line_key",
)
# (sprint-5/06 review nit) - the five WIRE fields and the three ENGINE-MINTED
# ones among them (`from_so_line_ref`/`from_so_external`/`from_po_line_ref`)
# used to live here as two more module-level tuples; dropped as dead code -
# neither was ever imported anywhere (`mapping_catalog.py` builds its own
# `_LINE_LINKAGE_DIRECT_WIRE_FIELDS` + reads `FALLBACK_FIELDS` straight off
# the model instead, and `OMIT_WHEN_EMPTY_FIELDS` below is its own hand-typed
# tuple per subclass). If a THIRD hand-typed copy of either set ever shows up,
# promote one of these back as the single source rather than re-adding an
# unused constant.


class FromSoExternal(BaseModel):
    """sprint-5/06 (AC-06-02/06) - a same-book ICB (inter-company) reference:
    ``db``/``doc_key``/``doc_no``/``dtl_key`` of a sales order the PO/SPO
    line was raised for, in a DIFFERENT AutoCount book than the one this
    line was fetched from (same-book linkage is ``from_so_line_ref``
    instead). All four fields are optional AT THE MODEL LEVEL - the "``db``
    is set whenever the object exists" invariant is upheld by the engine's
    minting step (``mapping.py``: the object is only ever constructed when
    the mapped ``from_so_external_db`` resolves), never by validation here.
    A key that does not resolve in this book never travels as a same-book
    ref (the Sorento owner's rule, grill D6).

    ``db`` is REQUIRED and non-blank here (codex round finding 2) - the
    engine only ever constructs this object when the mapped
    ``from_so_external_db`` resolved (``mapping.py``'s minting step), so a
    validated instance can never carry ``db=None``/``""``; ``sink_payload``
    can therefore never emit ``{"db": null}``. The other three fields stay
    optional at the model level (a resolved ``db`` does not guarantee the
    doc/dtl keys also resolved)."""

    db: str = Field(min_length=1, max_length=100)
    doc_key: Optional[int] = None
    doc_no: Optional[str] = Field(None, max_length=100)
    dtl_key: Optional[int] = None


def advertises_at_least(advertised: Any, min_contract: Tuple[int, int]) -> bool:
    """True when the advertised contract is known and >= ``min_contract``.
    A ``ContractVersion`` compares as (major, minor); a bare float cannot carry
    a two-digit minor (2.10 reads as 2.1), so it only counts by its major.
    The one comparison every ``advertises_*`` gate below calls."""
    if advertised is None:
        return False
    major, minor = getattr(advertised, "major", None), getattr(advertised, "minor", None)
    if major is None or minor is None:
        major, minor = int(advertised), 0
    return (int(major), int(minor)) >= min_contract


# Plan 57 S5: ``replaces_line_ref`` reaches Sorento only when the consumer's
# ADVERTISED contract is at least this (major, minor); Sorento ingest uses
# ``extra="forbid"``. ``sinks_sorento.REPLACES_LINE_REF_CONTRACT_VERSION`` is the
# same number as a ``ContractVersion``.
REPLACES_LINE_REF_MIN_CONTRACT: Tuple[int, int] = (2, 12)


def advertises_replaces_line_ref(advertised: Any) -> bool:
    """True when the advertised contract is known and >= 2.12."""
    return advertises_at_least(advertised, REPLACES_LINE_REF_MIN_CONTRACT)


# SS-PACKAGE-LINES: billing lines carry `line_type` + `parent_line_ref` only
# to a consumer advertising at least this (the CRM's billing ingest is
# ``extra="forbid"``). ``sinks_sorento.PACKAGE_LINES_CONTRACT_VERSION`` is the
# same number as a ``ContractVersion``.
PACKAGE_LINES_MIN_CONTRACT: Tuple[int, int] = (2, 13)


def advertises_package_lines(advertised: Any) -> bool:
    """True when the advertised contract is known and >= 2.13 (``advertises_at_least``)."""
    return advertises_at_least(advertised, PACKAGE_LINES_MIN_CONTRACT)


# SS-ACCOUNT-NO: billing lines carry ``account_no`` (the LINE's own AutoCount
# posting account, ``IVDTL/CSDTL/CNDTL/DNDTL.AccNo``) only to a consumer
# advertising at least this (the CRM's billing ingest is ``extra="forbid"``).
# Once advertised, every line carries the key on every push (a push is the
# whole document; a missing key would store null).
# ``sinks_sorento.ACCOUNT_NO_CONTRACT_VERSION`` is the same number.
ACCOUNT_NO_MIN_CONTRACT: Tuple[int, int] = (2, 18)


def advertises_account_no(advertised: Any) -> bool:
    """True when the advertised contract is known and >= 2.18 (``advertises_at_least``)."""
    return advertises_at_least(advertised, ACCOUNT_NO_MIN_CONTRACT)


# DELIVERY-BRANCH-S5-SS: the document's own AutoCount ``BranchCode`` as
# ``branch_code`` (SO + IV/CS/CN/DN headers) and, on every billing record, the
# delivery orders its lines came from as ``do_refs`` (the DO feed's own
# ``{book}:DO:{DocKey}``) - sent only to a consumer advertising at least this
# (the CRM's SO and billing ingest are ``extra="forbid"``). Below it the
# payload is byte-identical to before. ``sinks_sorento.
# DELIVERY_BRANCH_CONTRACT_VERSION`` is the same number.
DELIVERY_BRANCH_MIN_CONTRACT: Tuple[int, int] = (2, 20)


def advertises_delivery_branch(advertised: Any) -> bool:
    """True when the advertised contract is known and >= 2.20 (``advertises_at_least``)."""
    return advertises_at_least(advertised, DELIVERY_BRANCH_MIN_CONTRACT)


# EINVOICE-LINK-SS: the AutoCount e-invoice (MyInvois) header fields on every
# IV / CS / CN / DN record (``einvoice_link``, ``einvoice_uuid``,
# ``einvoice_status``, ``einvoice_validated_at``) - sent only to a consumer
# advertising at least this (the CRM's billing ingest is ``extra="forbid"``).
# Below it the payload is byte-identical. ``sinks_sorento.
# EINVOICE_CONTRACT_VERSION`` is the same number.
EINVOICE_MIN_CONTRACT: Tuple[int, int] = (2, 21)


def advertises_einvoice(advertised: Any) -> bool:
    """True when the advertised contract is known and >= 2.21 (``advertises_at_least``)."""
    return advertises_at_least(advertised, EINVOICE_MIN_CONTRACT)


# SALES-CN-AGENT-8DEC: the GL journal line's own debtor and salesperson
# (``debtor_code`` <= 64, ``agent_code`` <= 100) - sent only to a consumer
# advertising at least this (the CRM's GL ingest is ``extra="forbid"``). Below
# it the payload is byte-identical to before and an agent split folds back to
# the one GL line. ``sinks_sorento.GL_JOURNAL_AGENT_CONTRACT_VERSION`` is the
# same number.
GL_JOURNAL_AGENT_MIN_CONTRACT: Tuple[int, int] = (2, 21)


def advertises_gl_journal_agent(advertised: Any) -> bool:
    """True when the advertised contract is known and >= 2.21 (``advertises_at_least``)."""
    return advertises_at_least(advertised, GL_JOURNAL_AGENT_MIN_CONTRACT)


# ASK-CS-AC-SS (CRM lane ASK-CS-AC-CRM): ``created_by`` (AutoCount
# ``SO.CreatedUserID``) on the SO header; sent only when the CRM ADVERTISES at
# least this, so an older CRM never sees the key.
CREATED_BY_MIN_CONTRACT: Tuple[int, int] = (2, 24)


def advertises_created_by(advertised: Any) -> bool:
    """True when the advertised contract is known and >= 2.24 (``advertises_at_least``)."""
    return advertises_at_least(advertised, CREATED_BY_MIN_CONTRACT)


# SS-SO-MODIFIED-BY (partner of the CRM's STOCK-DEBT-CHANGED-BY-CS): the CRM's
# ``CanonicalSalesOrder.modified_by`` is ``Optional[str]`` max 100 (a longer
# value is a 422 there), so the SO's derived value is cut to this.
MODIFIED_BY_MAX_LEN: int = 100


# SS-FURTHER-DESC-SEND: ``further_description_rtf`` (the raw AutoCount line
# ``FurtherDescription``, RTF) on SO and PO lines reaches Sorento only when the
# consumer's ADVERTISED contract is at least this (line ingest is
# ``extra="forbid"``). ``line_remark`` is unchanged by this lane.
# ``sinks_sorento.FURTHER_DESC_RTF_CONTRACT_VERSION`` is the same number.
FURTHER_DESC_RTF_MIN_CONTRACT: Tuple[int, int] = (2, 16)


def advertises_further_desc_rtf(advertised: Any) -> bool:
    """True when the advertised contract is known and >= 2.16 (``advertises_at_least``)."""
    return advertises_at_least(advertised, FURTHER_DESC_RTF_MIN_CONTRACT)


# SS-FURTHER-DESC-SEND: the cap on one line's raw Further Description (RTF with
# embedded images; the largest seen on db3 is about 1.2 MB). Measured in UTF-8
# bytes. A value over the cap is DROPPED, never cut (a cut RTF document is a
# broken one), and the key is then OMITTED from the wire (never an explicit
# null, which would clear the CRM's stored copy). Every drop is logged with its
# line ref. The flag rides `extras` so it survives a staged-JSON round trip.
FURTHER_DESC_RTF_OVER_CAP = "further_description_rtf_over_cap"
FURTHER_DESC_RTF_MAX_BYTES = 2 * 1024 * 1024


def capped_further_desc_rtf(value: Optional[str], source_ref: Any = None) -> Optional[str]:
    """``value`` unchanged when it fits ``FURTHER_DESC_RTF_MAX_BYTES``, else None
    (one WARNING naming the line, never the text)."""
    if not isinstance(value, str):
        return value
    size = len(value.encode("utf-8"))
    if size <= FURTHER_DESC_RTF_MAX_BYTES:
        return value
    logger.warning(
        "autocount: line %s Further Description is %d bytes, over the %d byte cap - not sent",
        source_ref or "<unknown line>", size, FURTHER_DESC_RTF_MAX_BYTES,
    )
    return None


class CanonicalDocumentLine(CanonicalLine):
    """Shared line rules (mirrors Sorento's ``_CanonicalLine``).

    Not a ``CanonicalMaster`` - a line carries no ``source_doc_no`` (Sorento's
    schema agrees: ``_CanonicalLine`` extends bare ``BaseModel``, not
    ``_Canonical``).
    """

    # AutoCount's ``DtlKey`` value, PRE-prefix - `MappingEngine` composes the
    # full `{header_ref}:{DtlKey}` ref post-mapping (`line_ref_prefix`), so by
    # the time a line reaches the sink this already carries the composed ref.
    product_ref: Optional[str] = Field(None, max_length=255)
    warehouse_ref: Optional[str] = Field(None, max_length=255)
    qty_ordered: Optional[Decimal] = Field(None, ge=0)
    discount: Optional[Decimal] = None
    line_total: Optional[Decimal] = None
    uom: Optional[str] = Field(None, max_length=100)
    # sprint-5/02 S3 (addendum section 1) - code/name fallbacks for a
    # customer login that only exposes document tables (a master task never
    # ran, so no ref exists yet); `line_number` (AutoCount `Seq`) so
    # Sorento's cutover adoption can match a ref-less line by position
    # (addendum section 9). ALL of these are contract-version 2 ONLY - see
    # `sink_payload`.
    product_code: Optional[str] = Field(None, max_length=100)
    product_name: Optional[str] = None
    warehouse_code: Optional[str] = Field(None, max_length=100)
    line_number: Optional[int] = None
    extras: Dict[str, Any] = Field(default_factory=dict)

    #     !!  THE ONLY KEYS THAT MAY CROSS THE WIRE TO SORENTO.  !!
    SINK_FIELDS: ClassVar[Tuple[str, ...]] = ()
    # Fields gated behind `contract_version >= 2` (AC-02-14/27) - never sent
    # to a v1 (pre-addendum) Sorento, which has no columns for them.
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "product_code", "product_name", "warehouse_code", "line_number",
    )
    # sprint-5/06 (AC-06-03) - the `container_number` rule, generalised: a
    # fallback field named here is DROPPED from the payload (never sent as
    # an explicit `null`/`[]`) when its value is empty. Absent means "leave
    # Sorento's stored value alone"; `null` means "clear it" - a linkage
    # field the engine could not resolve THIS run must never send the clear
    # signal. Empty on the shared base; PO/SPO lines populate it (Group A).
    # Exception (SS-PO-LINK-NULL): a PO line's `from_so_line_ref` is NOT in
    # its set - AutoCount's FromSODtlKey NULL/0 is a positive "this row has
    # no SO link" fact, so an unminted ref there IS the clear signal.
    OMIT_WHEN_EMPTY_FIELDS: ClassVar[Tuple[str, ...]] = ()

    def sink_payload(
        self, *, contract_version: int = 1, advertised_contract: Any = None
    ) -> Dict[str, Any]:
        """The wire shape for ONE line. ``contract_version`` (default 1,
        AC-02-14) is the connection's own ``sorento_contract_version``
        setting - the AUTHORITATIVE gate. It is never inferred from what
        Sorento's `/contract` endpoint advertises (that is advisory only,
        see `sinks_sorento.py`)."""
        data = self.model_dump(mode="json")
        keys = list(self.SINK_FIELDS)
        if contract_version >= 2:
            keys = keys + list(self.FALLBACK_FIELDS)
        payload = {key: data[key] for key in keys if key in data}
        # CONSTRAINT (review round, sprint-5/07): `not payload.get(name)`
        # treats `0`/`False`/`[]` as empty too, which is exactly right for a
        # string/ref field (never send a blank as the value, only omit it)
        # but WRONG for a numeric/boolean field genuinely valued at zero or
        # false - never name one of those here.
        for name in self.OMIT_WHEN_EMPTY_FIELDS:
            if not payload.get(name):
                payload.pop(name, None)
        if not advertises_replaces_line_ref(advertised_contract):
            payload.pop("replaces_line_ref", None)  # contract gate (plan 57 S5)
        return payload


class CanonicalSalesOrderLine(CanonicalDocumentLine):
    qty_delivered: Optional[Decimal] = Field(None, ge=0)
    unit_price: Optional[Decimal] = None
    # PER LINE, not per header - one order routinely carries several delivery
    # dates (Sorento's own ADR-0011 reasoning, mirrored here).
    required_date: Optional[date] = None
    # FULFIL-SO-REMARK - SO lines only (PO/SPO lines declare neither). The raw
    # AutoCount `FurtherDescription` (RTF stripping is the CRM's job) and the
    # Description of the nearest earlier text-only line of the same document.
    # v2+ only like every fallback field.
    line_remark: Optional[str] = None
    section_heading: Optional[str] = None
    # SS-FURTHER-DESC-SEND - the raw AutoCount `FurtherDescription` (RTF with
    # embedded images, bytes unchanged: the `raw_text` transform never strips).
    # On the wire only to a consumer advertising >= 2.16 (see `sink_payload`).
    further_description_rtf: Optional[str] = None

    @model_validator(mode="after")
    def _cap_further_description_rtf(self) -> "CanonicalSalesOrderLine":
        capped = capped_further_desc_rtf(self.further_description_rtf, self.source_ref)
        if capped is None and self.further_description_rtf is not None:
            self.extras[FURTHER_DESC_RTF_OVER_CAP] = True
        self.further_description_rtf = capped
        return self

    # Plan 57 S5: ``{db}:{DocKey}:{DtlKey}`` of the row this line replaced (delete + add
    # of an operation); input from the write flow, wire field gated by the advertised
    # contract (see ``sink_payload``).
    replaces_line_ref: Optional[str] = Field(None, max_length=255)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "product_ref", "warehouse_ref", "qty_ordered",
        "qty_delivered", "unit_price", "discount", "line_total", "uom",
        "required_date",
    )
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = (
        CanonicalDocumentLine.FALLBACK_FIELDS + (
            "line_remark", "section_heading", "replaces_line_ref", "further_description_rtf",
        )
    )
    OMIT_WHEN_EMPTY_FIELDS: ClassVar[Tuple[str, ...]] = ("replaces_line_ref",)

    def sink_payload(
        self, *, contract_version: int = 1, advertised_contract: Any = None
    ) -> Dict[str, Any]:
        payload = super().sink_payload(
            contract_version=contract_version, advertised_contract=advertised_contract,
        )
        # SS-FURTHER-DESC-SEND contract gate. Past it, an empty note is an
        # explicit null (AutoCount cleared it), like `line_remark`.
        if not advertises_further_desc_rtf(advertised_contract) or self.extras.get(FURTHER_DESC_RTF_OVER_CAP):
            payload.pop("further_description_rtf", None)
        return payload


class CanonicalPurchaseOrderLine(CanonicalDocumentLine):
    qty_received: Optional[Decimal] = Field(None, ge=0)
    unit_cost: Optional[Decimal] = None
    currency: Optional[str] = Field(None, max_length=3)
    expected_date: Optional[date] = None
    # addendum section 4 - the AutoCount `FromSODocList` comma-separated cell,
    # split/stripped/blank-dropped by the ESB (never sent as a raw string -
    # Sorento's `order_link_service.claim_book_pairing` runs once per value).
    from_so_numbers: Optional[List[str]] = None
    # SS-FURTHER-DESC-SEND - the raw AutoCount `FurtherDescription` (RTF,
    # bytes unchanged), same name and meaning as the SO line's. A v2 fallback
    # field, and on the wire only to a consumer advertising >= 2.16 (see
    # ``sink_payload``). Push only: Link PO (PR #354) reads PODTL itself and
    # never consults this field.
    further_description_rtf: Optional[str] = None

    @model_validator(mode="after")
    def _cap_further_description_rtf(self) -> "CanonicalPurchaseOrderLine":
        capped = capped_further_desc_rtf(self.further_description_rtf, self.source_ref)
        if capped is None and self.further_description_rtf is not None:
            self.extras[FURTHER_DESC_RTF_OVER_CAP] = True
        self.further_description_rtf = capped
        return self

    #     !!  LINE LINKAGE (sprint-5/06, AC-06-02) - INPUT then WIRE.  !!
    # Input fields feed engine minting (`mapping.py`, right beside the
    # line's own `source_ref` composition) and are NEVER sent to Sorento -
    # they never appear in SINK_FIELDS/FALLBACK_FIELDS below. Wire fields
    # join FALLBACK_FIELDS (contract >= 2); the ref pair is minted, the
    # object is minted, `from_so_numbers`/`from_po_number` are mapped
    # directly (see `documents.py`'s own module docstring precedent and
    # plan 06 section 2.1's table).
    from_so_doc_key: Optional[int] = None
    from_so_line_key: Optional[int] = None
    from_so_external_db: Optional[str] = Field(None, max_length=100)
    from_so_external_doc_key: Optional[int] = None
    from_so_external_doc_no: Optional[str] = Field(None, max_length=100)
    from_so_external_line_key: Optional[int] = None
    from_po_doc_key: Optional[int] = None
    from_po_line_key: Optional[int] = None

    from_so_line_ref: Optional[str] = Field(None, max_length=255)
    from_so_external: Optional[FromSoExternal] = None
    from_po_line_ref: Optional[str] = Field(None, max_length=255)
    from_po_number: Optional[str] = Field(None, max_length=100)

    # Plan 57 S5: ``{db}:{DocKey}:{DtlKey}`` of the row this line replaced (delete + add
    # of an operation); input from the write flow, wire field gated by the advertised
    # contract (see ``sink_payload``).
    replaces_line_ref: Optional[str] = Field(None, max_length=255)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "product_ref", "warehouse_ref", "qty_ordered",
        "qty_received", "unit_cost", "discount", "line_total", "uom",
        "currency", "expected_date",
    )
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = (
        CanonicalDocumentLine.FALLBACK_FIELDS + (
            "from_so_numbers", "from_so_line_ref", "from_so_external",
            "from_po_line_ref", "from_po_number", "replaces_line_ref",
            "further_description_rtf",
        )
    )
    # SS-PO-LINK-NULL: `from_so_line_ref` is deliberately NOT omit-when-empty
    # on a PO line. An unlinked row (FromSODtlKey NULL or 0) sends an EXPLICIT
    # null so Sorento clears a link the row lost in AutoCount - Sorento treats
    # an ABSENT key as "keep the stored value", so omitting it kept a stale
    # link forever. Every other wire field keeps omit-when-empty.
    OMIT_WHEN_EMPTY_FIELDS: ClassVar[Tuple[str, ...]] = (
        "from_so_numbers", "from_so_external",
        "from_po_line_ref", "from_po_number", "replaces_line_ref",
    )

    def sink_payload(
        self, *, contract_version: int = 1, advertised_contract: Any = None
    ) -> Dict[str, Any]:
        payload = super().sink_payload(
            contract_version=contract_version, advertised_contract=advertised_contract,
        )
        # SS-FURTHER-DESC-SEND contract gate (same rule as the SO line's).
        if not advertises_further_desc_rtf(advertised_contract) or self.extras.get(FURTHER_DESC_RTF_OVER_CAP):
            payload.pop("further_description_rtf", None)
        return payload


class CanonicalShippingOrderLine(CanonicalDocumentLine):
    """addendum section 3 - a shipping order's lines land in Sorento's
    ``spo_allocations``, identified by ``source_ref`` (DtlKey) via
    ``integration_references`` (entity ``spo_allocations``), NOT the
    upload's ``(spo, item, location, occurrence)`` scheme."""

    qty_received: Optional[Decimal] = Field(None, ge=0)
    unit_cost: Optional[Decimal] = None
    expected_date: Optional[date] = None
    from_so_numbers: Optional[List[str]] = None

    # Line linkage (sprint-5/06, AC-06-02) - identical shape to the PO
    # line's own (see its comment above); a source PO line for an SPO
    # (`from_po_line_ref`/`from_po_number`) is the primary use of THIS
    # entity's linkage, an SO source (`from_so_*`) still possible when an
    # SPO was itself raised for a sales order.
    from_so_doc_key: Optional[int] = None
    from_so_line_key: Optional[int] = None
    from_so_external_db: Optional[str] = Field(None, max_length=100)
    from_so_external_doc_key: Optional[int] = None
    from_so_external_doc_no: Optional[str] = Field(None, max_length=100)
    from_so_external_line_key: Optional[int] = None
    from_po_doc_key: Optional[int] = None
    from_po_line_key: Optional[int] = None

    from_so_line_ref: Optional[str] = Field(None, max_length=255)
    from_so_external: Optional[FromSoExternal] = None
    from_po_line_ref: Optional[str] = Field(None, max_length=255)
    from_po_number: Optional[str] = Field(None, max_length=100)

    # Plan 57 S5: ``{db}:{DocKey}:{DtlKey}`` of the row this line replaced (delete + add
    # of an operation); input from the write flow, wire field gated by the advertised
    # contract (see ``sink_payload``).
    replaces_line_ref: Optional[str] = Field(None, max_length=255)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "product_ref", "warehouse_ref", "qty_ordered",
        "qty_received", "unit_cost", "uom", "expected_date",
    )
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = (
        CanonicalDocumentLine.FALLBACK_FIELDS + (
            "from_so_numbers", "from_so_line_ref", "from_so_external",
            "from_po_line_ref", "from_po_number", "replaces_line_ref",
        )
    )
    OMIT_WHEN_EMPTY_FIELDS: ClassVar[Tuple[str, ...]] = (
        "from_so_numbers", "from_so_line_ref", "from_so_external",
        "from_po_line_ref", "from_po_number", "replaces_line_ref",
    )


class CanonicalDocument(CanonicalRecord):
    """Shared header rules (mirrors Sorento's ``_CanonicalDocument``)."""

    status: Optional[str] = Field(None, max_length=50)
    source_doc_no: Optional[str] = None
    internal_note: Optional[str] = None
    lines: List[CanonicalDocumentLine] = Field(default_factory=list)
    extras: Dict[str, Any] = Field(default_factory=dict)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = ()
    # Contract-version-2-only fields (AC-02-14/27) - empty on the shared base,
    # each subclass declares its OWN (the field names differ: customer_* vs
    # supplier_*).
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = ()
    # sprint-5/07 (AC-07-02) - the HEADER-level twin of
    # `CanonicalDocumentLine.OMIT_WHEN_EMPTY_FIELDS` (sprint-5/06): a fallback
    # field named here is DROPPED from the payload (never sent as an explicit
    # `null`) when its value is empty. Absent means "leave Sorento's stored
    # value alone"; `null` means "clear it" - generalises the `container_number`
    # rule that used to be a one-off `sink_payload` override on
    # `CanonicalShippingOrder`. Empty on the shared base; SO/SPO populate it.
    OMIT_WHEN_EMPTY_FIELDS: ClassVar[Tuple[str, ...]] = ()
    # SS-SO-TRANSFERABLE - the boolean-safe sibling of the list above: a
    # field named here is dropped from the payload ONLY when it is `None`, so
    # a genuine `False` (or `0`) still reaches the wire. Use this, never
    # `OMIT_WHEN_EMPTY_FIELDS`, for a boolean/numeric field.
    OMIT_WHEN_NONE_FIELDS: ClassVar[Tuple[str, ...]] = ()
    # INGEST-LINE-DROP-GUARD - True when this document's lines lose their
    # identity (``product_code`` and the linkage refs) at contract 1. The CRM
    # matches a line's product by CODE only, so such a line is dropped there
    # without a trace; ``SorentoSink`` refuses to push these at contract 1.
    # Billing / AR shapes never depended on the contract major (False).
    CONTRACT_1_STRIPS_LINES: ClassVar[bool] = True

    @field_validator("status")
    @classmethod
    def _status_in_the_fixed_vocabulary(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        normalized = value.strip().lower()
        if normalized not in DOCUMENT_STATUS_VALUES:
            raise ValueError(
                f"'{value}' is not a recognised document status - use one of "
                f"{', '.join(DOCUMENT_STATUS_VALUES)}"
            )
        return normalized

    @model_validator(mode="after")
    def _line_refs_are_unique(self) -> "CanonicalDocument":
        """One DtlKey, one line (mirrors Sorento's own guard). Two lines
        sharing a key cannot both be upserted onto it - last-one-wins would
        silently drop a quantity somebody ordered, so the whole document is
        quarantined instead (D13's all-or-nothing rule)."""
        seen: set = set()
        duplicates: set = set()
        for line in self.lines:
            if line.source_ref in seen:
                duplicates.add(line.source_ref)
            seen.add(line.source_ref)
        if duplicates:
            raise ValueError(
                f"duplicate line source_ref: {', '.join(sorted(duplicates))}"
            )
        return self

    def sink_payload(
        self, *, contract_version: int = 1, advertised_contract: Any = None
    ) -> Dict[str, Any]:
        """The connection's ``sorento_contract_version`` (default 1) is the
        AUTHORITATIVE gate (AC-02-14) - never Sorento's own advertised
        `/contract` version, which is advisory only."""
        data = self.model_dump(mode="json")
        keys = list(self.SINK_FIELDS)
        if contract_version >= 2:
            keys = keys + list(self.FALLBACK_FIELDS)
        payload = {key: data[key] for key in keys if key in data}
        # CONSTRAINT (review round, sprint-5/07): `not payload.get(name)`
        # treats `0`/`False`/`[]` as empty too, which is exactly right for a
        # string/ref field (never send a blank as the value, only omit it)
        # but WRONG for a numeric/boolean field genuinely valued at zero or
        # false - never name one of those here.
        for name in self.OMIT_WHEN_EMPTY_FIELDS:
            if not payload.get(name):
                payload.pop(name, None)
        for name in self.OMIT_WHEN_NONE_FIELDS:
            if payload.get(name) is None:
                payload.pop(name, None)
        payload["lines"] = [
            line.sink_payload(contract_version=contract_version, advertised_contract=advertised_contract)
            for line in self.lines
        ]
        return payload


class CanonicalSalesOrder(CanonicalDocument):
    """AutoCount SO → Sorento ``sales_orders`` (Appendix A6 §3/A8).

    ``source_ref`` is the header's ``DocKey``; ``so_number`` is its ``DocNo`` -
    the field Sorento ADOPTS an existing row by on a first sync, mirroring the
    same DocKey-vs-DocNo distinction every other canonical shape makes.
    """

    entity_type: str = ENTITY_SALES_ORDER

    so_number: Optional[str] = Field(None, max_length=100)
    customer_ref: Optional[str] = Field(None, max_length=255)
    sales_agent_ref: Optional[str] = Field(None, max_length=255)
    doc_date: Optional[date] = None
    requested_delivery_date: Optional[date] = None
    # addendum section 1 - code/name fallbacks (a customer login that only
    # exposes document tables) + back-create hints. v2-only.
    customer_code: Optional[str] = Field(None, max_length=50)
    customer_name: Optional[str] = None
    agent_code: Optional[str] = Field(None, max_length=100)
    # sprint-5/07 (AC-07-02) - AutoCount `SO.Ref`, sent VERBATIM (no cleaning
    # on the ESB side - Sorento's `label_from_ref` owns stripping the sales-
    # staff agent stamps to derive `project_label`). SO only: PO/SPO never
    # carry this field at all (`CanonicalPurchaseOrder`/`CanonicalShippingOrder`
    # declare no such attribute). v2+ only, same fallback gate as every other
    # field below; never sent as an explicit `null` (`OMIT_WHEN_EMPTY_FIELDS`).
    ref: Optional[str] = Field(None, max_length=255)
    # SS-SO-TRANSFERABLE (partner of sorento #1421) - AutoCount
    # `SO.Transferable` ('T'/'F' through the `bool` transform). SO only; v2+
    # only like `ref`; omitted when `None` (never an explicit `null`), but a
    # real `False` IS sent (`OMIT_WHEN_NONE_FIELDS`, not the EMPTY list).
    transferable: Optional[bool] = None
    # FULFIL-SO-REMARK - AutoCount `SO.ShipInfo` (Shipping Info; carries the
    # customer PR number). SO only; v2+ only; max 255 like `po_ref`. NOT in
    # OMIT_WHEN_EMPTY_FIELDS: a blanked value goes out as `null` and clears the CRM value.
    ship_info: Optional[str] = Field(None, max_length=255)
    # SS-PO-REF (partner of sorento #1528) - the customer's own PO number,
    # AutoCount `UDFNote` by default. Its own field: `ref` keeps feeding
    # Sorento's Project label. SO only; v2+ only like `ref`; max 255 matches
    # Sorento's `CanonicalSalesOrder.po_ref`; never sent blank
    # (`OMIT_WHEN_EMPTY_FIELDS`).
    po_ref: Optional[str] = Field(None, max_length=255)
    # DELIVERY-BRANCH-S5-SS (contract 2.20) - AutoCount `SO.BranchCode`, the
    # customer branch the order is for, trimmed by the `string` transform;
    # blank -> null, and a null IS sent (it clears the CRM copy). v2+ only and
    # only to a CRM advertising >= 2.20 (`DELIVERY_BRANCH_FIELDS`).
    branch_code: Optional[str] = Field(None, max_length=50)
    # SS-SO-MODIFIED-BY - AutoCount `SO.LastModifiedUserID` / `SO.CreatedUserID`
    # (`string` transform: trimmed, blank -> null). Never sent as-is: they
    # feed the derived wire keys `modified_by` and (ASK-CS-AC-SS, >= 2.24)
    # `created_by` (the properties of the same names).
    last_modified_user_id: Optional[str] = None
    created_user_id: Optional[str] = None
    lines: List[CanonicalSalesOrderLine] = Field(default_factory=list)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "so_number", "customer_ref", "sales_agent_ref",
        "doc_date", "requested_delivery_date", "status", "internal_note",
    )
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "customer_code", "customer_name", "agent_code", "ref", "transferable",
        "po_ref", "ship_info",
    )
    OMIT_WHEN_EMPTY_FIELDS: ClassVar[Tuple[str, ...]] = ("ref", "po_ref")
    OMIT_WHEN_NONE_FIELDS: ClassVar[Tuple[str, ...]] = ("transferable",)
    # Sent only on a v2+ connection to a CRM advertising >= 2.20.
    DELIVERY_BRANCH_FIELDS: ClassVar[Tuple[str, ...]] = ("branch_code",)
    # SS-SO-MODIFIED-BY - the mapping targets behind `modified_by` (accepted by
    # the Mapping tab, never on the wire themselves).
    MODIFIED_BY_SOURCE_FIELDS: ClassVar[Tuple[str, ...]] = (
        "last_modified_user_id", "created_user_id",
    )

    @property
    def modified_by(self) -> Optional[str]:
        """The AutoCount user who last changed the order: the last-modified
        user, else the creating user, else ``None`` (blank counts as absent)."""
        for value in (self.last_modified_user_id, self.created_user_id):
            if value is not None and value.strip():
                return value.strip()[:MODIFIED_BY_MAX_LEN]
        return None

    @property
    def created_by(self) -> Optional[str]:
        """The AutoCount user who created the order (``SO.CreatedUserID``),
        trimmed with its case kept; blank counts as ``None``. Unlike
        ``modified_by`` it never moves when someone else saves the SO."""
        value = self.created_user_id
        if value is None or not value.strip():
            return None
        return value.strip()[:MODIFIED_BY_MAX_LEN]

    def sink_payload(
        self, *, contract_version: int = 1, advertised_contract: Any = None
    ) -> Dict[str, Any]:
        payload = super().sink_payload(
            contract_version=contract_version, advertised_contract=advertised_contract,
        )
        if contract_version >= 2 and advertises_delivery_branch(advertised_contract):
            for key in self.DELIVERY_BRANCH_FIELDS:
                payload[key] = getattr(self, key)
        # NOT contract-gated: the CRM advertises no version for it and drops
        # unknown keys (its canonical schemas are ``extra="ignore"``), so an
        # older CRM simply ignores it. v2 only, like every other SO fallback
        # key. Omitted when no user is known (absent = "no user" on the CRM,
        # whose label then stays "Sync"), so an SO without user ids keeps
        # today's payload byte-for-byte and never re-sends for this lane.
        if contract_version >= 2 and self.modified_by is not None:
            payload["modified_by"] = self.modified_by
        # ASK-CS-AC-SS - contract-gated (>= 2.24): always present for such a
        # CRM, ``None`` when the creator is unknown. Per book: each company's
        # task maps its own SO header, so logins are never merged across books.
        if contract_version >= 2 and advertises_created_by(advertised_contract):
            payload["created_by"] = self.created_by
        return payload


class CanonicalPurchaseOrder(CanonicalDocument):
    """AutoCount PO → Sorento ``purchase_orders`` (Appendix A6 §3/A8)."""

    entity_type: str = ENTITY_PURCHASE_ORDER

    po_number: Optional[str] = Field(None, max_length=100)
    supplier_ref: Optional[str] = Field(None, max_length=255)
    issue_date: Optional[date] = None
    expected_date: Optional[date] = None
    currency: Optional[str] = Field(None, max_length=3)
    supplier_code: Optional[str] = Field(None, max_length=50)
    supplier_name: Optional[str] = None
    agent_code: Optional[str] = Field(None, max_length=100)
    lines: List[CanonicalPurchaseOrderLine] = Field(default_factory=list)

    #     !!  NO `internal_note` HERE - LIVE-VERIFY CAUGHT THIS (plan 22 S5).  !!
    # Sorento's `_CanonicalDocument` base carries no `internal_note` field at
    # all; only `CanonicalSalesOrder` declares its own. Sending it for a PO
    # trips their `extra="forbid"` guard - "Extra inputs are not permitted" -
    # and quarantines every purchase order. `internal_note` stays on OUR
    # shared `CanonicalDocument` (an operator may still map it locally) but is
    # excluded from the wire payload here.
    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "po_number", "supplier_ref", "issue_date",
        "expected_date", "currency", "status",
    )
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "supplier_code", "supplier_name", "agent_code",
    )


class CanonicalShippingOrder(CanonicalDocument):
    """AutoCount SPO → Sorento ``shipping_orders`` (addendum section 3).

    A LINE-SET entity on Sorento's side (rows land in ``spo_allocations``,
    keyed ``(company_id, spo_number, spo_line_number)`` - no header table),
    reflected in the response contract only: push/read always returns header
    ``entity_id: null`` as a SUCCESS, never a failure (this ESB never branches
    on it). ``spo_number`` is the field Sorento adopts an xlsx-loaded row by,
    same DocKey-vs-DocNo split as SO/PO.
    """

    entity_type: str = ENTITY_SHIPPING_ORDER

    spo_number: Optional[str] = Field(None, max_length=50)
    supplier_ref: Optional[str] = Field(None, max_length=255)
    issue_date: Optional[date] = None
    expected_date: Optional[date] = None
    currency: Optional[str] = Field(None, max_length=3)
    supplier_code: Optional[str] = Field(None, max_length=50)
    supplier_name: Optional[str] = None
    agent_code: Optional[str] = Field(None, max_length=100)
    # feat/spo-container-number - AutoCount `PO.Ref`, sourced by the SPO
    # preset only (`presets.SPO_PRESET`). v2.1+ only, same fallback gate as
    # every other field below; a PO never carries this field at all
    # (`CanonicalPurchaseOrder` declares no such attribute).
    container_number: Optional[str] = Field(None, max_length=100)
    lines: List[CanonicalShippingOrderLine] = Field(default_factory=list)

    # No `internal_note` - same PO-shape rule above; Sorento's shipping-order
    # read/ingest schema carries no such field either.
    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "spo_number", "supplier_ref", "issue_date",
        "expected_date", "currency", "status",
    )
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "supplier_code", "supplier_name", "agent_code", "container_number",
    )
    # sprint-5/07 - generalised onto the base class's own
    # `OMIT_WHEN_EMPTY_FIELDS` mechanism (previously a one-off `sink_payload`
    # override here): addendum section 11, absent means "leave Sorento's
    # stored value alone", `null` means "clear it" - a document whose `Ref`
    # is unmapped or blank must never send the clear signal.
    OMIT_WHEN_EMPTY_FIELDS: ClassVar[Tuple[str, ...]] = ("container_number",)


# ── AC-CANCEL-PULL - linked documents (contract 2.8) ──────────────────────────
#
#     !!  THE WIRE IS THE DO/GRN DOC-FEED SHAPE, NOT A CANONICAL ONE.  !!
# CRM #1623 ingests these four through the SAME door shape as the
# delivery-order / goods-receive-note feeds (`autocount-doc-feeds.md`
# section 1/3, contract 13): body `{companyCode, book, records}`, each record
# the AutoCount HEADER row with its own PascalCase column names and its lines
# under `Details`, deletions by `doc_keys`. The CRM derives `source_ref` as
# `{book}:{CODE}:{DocKey}` and answers verdicts under it, so that is this
# record's `source_ref` too (`linked_document_ref`).
#
# The typed fields below (`doc_no`, `status`, `customer_code`, lines'
# `product_code`/`qty`, ...) are the MAPPING layer only: the Mapping tab, the
# required-field gate and the mapping errors run on them exactly as for
# SO/PO. They never reach the wire. The wire is `source_record` - the row
# `SqlDbSource` fetched (header columns + the `_lines` it nested), filled by
# the mapping engine (`EntityProfile.raw_record_field`), never a mapping
# target - minus the ESB-internal join/fingerprint columns below.

# The CRM's doc-type code per entity: the second segment of the derived
# `source_ref`, verbatim from CRM #1623 (`autocount_cancel_ingest_service.py`
# `_PREFIX`, confirmed by the crew at CRM head 431a030d): `XS`/`XP` are
# AutoCount's own codes, consignments are `CSGN` and consignment returns
# `CSGR` - NOT the `CG`/`CR` AutoCount itself uses in `FromDocType`/
# `ToDocType`. A wrong code here makes every verdict miss its staged row and
# quarantines every delete as wrong-book; `test_the_ref_codes_match_the_crm`
# pins all four.
LINKED_DOCUMENT_REF_CODES: Dict[str, str] = {
    ENTITY_CANCEL_SALES_ORDER: "XS",
    ENTITY_CANCEL_PURCHASE_ORDER: "XP",
    ENTITY_CONSIGNMENT: "CSGN",
    ENTITY_CONSIGNMENT_RETURN: "CSGR",
}

# Columns the presets select for the ESB's own use (master-ref joins and the
# change-detection fingerprint), never AutoCount table columns - stripped from
# the wire so the CRM only ever sees the vendor's own fields.
LINKED_HEADER_INTERNAL_COLUMNS = frozenset({
    "DebtorAutoKey", "CreditorAutoKey", "LineCount", "QtySum", "SubTotalSum",
    "MaxDtlKey", "LinkedLineCount", "FromDocKeySum", "TransferedSum",
})

# AC-CONSIGN-PULL (sorento-crm#1654) - ADDITIVE line columns, each with the
# CRM contract version that first accepts it on THIS entity's door. A column
# in this set is stripped from every linked document's `Details` unless the
# record's own class lists it in `CONTRACT_GATED_LINE_COLUMNS` AND the
# consumer's LIVE advertised contract (`SorentoSink.advertised_contract_
# version`, probed by `sink_for_company`) reaches that version. Unknown
# contract = stripped (fail closed to the older shape).
LINKED_CONTRACT_GATED_LINE_COLUMNS = frozenset({"TransferedQty"})
CONSIGNMENT_TRANSFERRED_QTY_CONTRACT_VERSION = 2.9
LINKED_LINE_INTERNAL_COLUMNS = frozenset({"ItemAutoKey", "LocationAutoKey"})

# The cap on any one free-text cell of a linked document on the wire.
NOTE_MAX_CHARS = 4000

# The vendor feed's own datetime format (naive MYT, millisecond precision -
# e.g. `2026-09-28T10:00:00.000`); AutoCount stores local time, so a SQL
# `datetime` is already MYT and is only formatted, never shifted.
_VENDOR_DATETIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%f"


def linked_document_ref(entity_type: str, book: str, doc_key: Any) -> str:
    """``{book}:{CODE}:{DocKey}`` - the CRM's own derivation, verbatim."""
    return f"{book}:{LINKED_DOCUMENT_REF_CODES[entity_type]}:{doc_key}"


def vendor_json_value(value: Any) -> Any:
    """One SQL value as the vendor feed would send it: a ``Decimal`` as a JSON
    number (``int`` when integral, else ``float``), a ``datetime`` as the
    naive vendor string, a ``date`` as its midnight, bytes/GUIDs as text.
    Recursive over lists/dicts. Applied BEFORE the record is stored, so the
    staged ``canonical_json`` already holds the wire values."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).strftime(_VENDOR_DATETIME_FORMAT)[:-3]
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day).strftime(
            _VENDOR_DATETIME_FORMAT
        )[:-3]
    if isinstance(value, str):
        # Security review: one bound for EVERY free-text cell (Note,
        # Description, FurtherDescription, ...), never a size an ingest batch
        # cannot carry. Cut, never rejected.
        return value[:NOTE_MAX_CHARS] if len(value) > NOTE_MAX_CHARS else value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return [vendor_json_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): vendor_json_value(v) for k, v in value.items()}
    # Bytes / GUIDs / times: the SAME rendering the SQL preview uses.
    from ..sql_source.preview import json_safe

    return json_safe(value)


class CanonicalLinkedDocumentLine(CanonicalDocumentLine):
    """The MAPPING-layer line of a cancel / consignment document (validation
    only - see the section comment). ``product_code`` + ``qty`` are required
    by the catalogue (a line with neither is not a real document line). The
    link triple rides the wire verbatim; ``FromDocDtlKey`` is always NULL on
    XSDTL since Dec 2024 (facts in ``presets.py``), and linking is the CRM's
    rule (owner: exact links only)."""

    qty: Optional[Decimal] = Field(None, ge=0)
    unit_price: Optional[Decimal] = None
    from_doc_type: Optional[str] = Field(None, max_length=20)
    # `FromDocNo` is nvarchar(max) on XSDTL/XPDTL/ConsignmentReturnDTL.
    from_doc_no: Optional[str] = Field(None, max_length=255)
    from_doc_line_key: Optional[int] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "line_number", "product_ref", "product_code", "product_name",
        "warehouse_ref", "warehouse_code", "qty", "uom", "unit_price", "line_total",
        "from_doc_type", "from_doc_no", "from_doc_line_key",
    )
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = ()


class CanonicalLinkedDocument(CanonicalDocument):
    """Shared header of the four linked documents. ``sink_payload`` is the
    raw vendor-shaped record (see the section comment)."""

    # The vendor-shaped record carries `product_code` in its line SINK_FIELDS
    # at every contract major - contract 1 strips nothing here.
    CONTRACT_1_STRIPS_LINES: ClassVar[bool] = False

    doc_no: Optional[str] = Field(None, max_length=100)
    doc_date: Optional[date] = None
    agent_code: Optional[str] = Field(None, max_length=100)
    ref: Optional[str] = Field(None, max_length=255)
    note: Optional[str] = None
    lines: List[CanonicalLinkedDocumentLine] = Field(default_factory=list)
    source_record: Dict[str, Any] = Field(default_factory=dict)

    _COMMON_HEAD: ClassVar[Tuple[str, ...]] = ("source_ref", "doc_no", "doc_date", "status")
    _COMMON_TAIL: ClassVar[Tuple[str, ...]] = ("agent_code", "ref", "note")

    @field_validator("source_record", mode="before")
    @classmethod
    def _vendor_values(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        record = vendor_json_value(value)
        # Security review: AutoCount `Note` is nvarchar(max), often RTF with
        # embedded images - CUT (never rejected) so one huge note can never
        # bloat a staged row or sink a whole ingest batch.
        note = record.get("Note")
        if isinstance(note, str) and len(note) > NOTE_MAX_CHARS:
            record["Note"] = note[:NOTE_MAX_CHARS]
        return record

    # Per-entity: contract-gated line column -> the first CRM contract version
    # that accepts it on this door (see `LINKED_CONTRACT_GATED_LINE_COLUMNS`).
    CONTRACT_GATED_LINE_COLUMNS: ClassVar[Dict[str, float]] = {}

    def sink_payload(
        self, *, contract_version: int = 1, advertised_contract: Optional[float] = None,
    ) -> Dict[str, Any]:
        """The vendor record: header columns verbatim (minus the ESB-internal
        ones) and its lines under ``Details``. ``Details`` is always present
        (``[]`` for a header with no lines) - it is structure, not data.

        ``advertised_contract`` is the consumer's LIVE ``/contract`` version
        (``None`` = unknown). It only decides the contract-gated line columns
        (AC-CONSIGN-PULL); ``contract_version`` (the connection's own integer
        setting) does not apply to these doc-feed-shaped records at all."""
        raw = dict(self.source_record or {})
        lines = raw.pop(SQL_DOC_LINES_KEY, None) or []
        payload = {
            key: value for key, value in raw.items()
            if key not in LINKED_HEADER_INTERNAL_COLUMNS and not key.startswith("_")
        }
        dropped = set(LINKED_LINE_INTERNAL_COLUMNS) | {
            column for column in LINKED_CONTRACT_GATED_LINE_COLUMNS
            if advertised_contract is None
            or column not in self.CONTRACT_GATED_LINE_COLUMNS
            or advertised_contract < self.CONTRACT_GATED_LINE_COLUMNS[column]
        }
        payload["Details"] = [
            {key: value for key, value in line.items() if key not in dropped}
            for line in lines if isinstance(line, dict)
        ]
        return payload


_CUSTOMER_FIELDS: Tuple[str, ...] = ("customer_ref", "customer_code", "customer_name")
_SUPPLIER_FIELDS: Tuple[str, ...] = ("supplier_ref", "supplier_code", "supplier_name")


class _CustomerSideDocument(CanonicalLinkedDocument):
    customer_ref: Optional[str] = Field(None, max_length=255)
    customer_code: Optional[str] = Field(None, max_length=50)
    customer_name: Optional[str] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        CanonicalLinkedDocument._COMMON_HEAD + _CUSTOMER_FIELDS
        + CanonicalLinkedDocument._COMMON_TAIL
    )


class CanonicalCancelSalesOrder(_CustomerSideDocument):
    """AutoCount ``XS``/``XSDTL`` -> CRM ``cancel_sales_orders``."""

    entity_type: str = ENTITY_CANCEL_SALES_ORDER


class CanonicalConsignmentLine(CanonicalLinkedDocumentLine):
    """AC-CONSIGN-PULL - a consignment line's mapping layer also carries the
    quantity already transferred out of the consignment (``TransferedQty``,
    ConsignmentDTL ``decimal(25,8) NOT NULL``). Optional: a mapping-layer
    field like every other one; the WIRE value is the raw column, gated on
    contract 2.9 (``CanonicalConsignment.CONTRACT_GATED_LINE_COLUMNS``)."""

    qty_transferred: Optional[Decimal] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        CanonicalLinkedDocumentLine.SINK_FIELDS + ("qty_transferred",)
    )


class CanonicalConsignment(_CustomerSideDocument):
    """AutoCount ``Consignment``/``ConsignmentDTL`` (CG- numbers, entered by
    hand - no source document) -> CRM ``consignments``. Lines carry
    ``TransferedQty`` from CRM contract 2.9 (sorento-crm#1654)."""

    entity_type: str = ENTITY_CONSIGNMENT
    lines: List[CanonicalConsignmentLine] = Field(default_factory=list)

    CONTRACT_GATED_LINE_COLUMNS: ClassVar[Dict[str, float]] = {
        "TransferedQty": CONSIGNMENT_TRANSFERRED_QTY_CONTRACT_VERSION,
    }


class CanonicalConsignmentReturn(_CustomerSideDocument):
    """AutoCount ``ConsignmentReturn``/``ConsignmentReturnDTL`` (lines carry
    ``FromDocType 'CG'``) -> CRM ``consignment_returns``."""

    entity_type: str = ENTITY_CONSIGNMENT_RETURN


class CanonicalCancelPurchaseOrder(CanonicalLinkedDocument):
    """AutoCount ``XP``/``XPDTL`` -> CRM ``cancel_purchase_orders``."""

    entity_type: str = ENTITY_CANCEL_PURCHASE_ORDER

    supplier_ref: Optional[str] = Field(None, max_length=255)
    supplier_code: Optional[str] = Field(None, max_length=50)
    supplier_name: Optional[str] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        CanonicalLinkedDocument._COMMON_HEAD + _SUPPLIER_FIELDS
        + CanonicalLinkedDocument._COMMON_TAIL
    )


# The mapping-layer LINE model per linked entity (consignment adds
# `qty_transferred`; the other three share the base line).
LINKED_DOCUMENT_LINE_MODELS: Dict[str, type] = {
    ENTITY_CANCEL_SALES_ORDER: CanonicalLinkedDocumentLine,
    ENTITY_CANCEL_PURCHASE_ORDER: CanonicalLinkedDocumentLine,
    ENTITY_CONSIGNMENT: CanonicalConsignmentLine,
    ENTITY_CONSIGNMENT_RETURN: CanonicalLinkedDocumentLine,
}

LINKED_DOCUMENT_MODELS: Dict[str, type] = {
    ENTITY_CANCEL_SALES_ORDER: CanonicalCancelSalesOrder,
    ENTITY_CANCEL_PURCHASE_ORDER: CanonicalCancelPurchaseOrder,
    ENTITY_CONSIGNMENT: CanonicalConsignment,
    ENTITY_CONSIGNMENT_RETURN: CanonicalConsignmentReturn,
}


# ── Plan 32 - billing documents (contract 2.6) + AR outstanding (2.10) ────────
#
#     !!  A CANONICAL SNAKE_CASE RECORD, NOT THE DOC-FEED SHAPE.  !!
# Contract 2.6 section 12 (`CanonicalBillingDocument` on the CRM, unknown keys
# refused). Three rules shape `sink_payload` below:
#   * a push names the WHOLE document: an omitted optional field is stored as
#     null on the CRM, so every listed key is always sent (null when empty) -
#     never the omit-when-empty rule the order family uses;
#   * money and quantities are JSON numbers, never the strings
#     `model_dump(mode="json")` makes of a Decimal;
#   * AutoCount stores MYT wall time (see `_VENDOR_DATETIME_FORMAT`). The
#     mapping engine's `datetime` transform keeps that wall time and labels it
#     UTC (`mapping.t_datetime`); the CRM reads a naive value as UTC, so the
#     wire re-labels it with the fixed `+08:00` offset (MYT has no DST) and
#     the CRM converts it to the true instant.

MYT = timezone(timedelta(hours=8))

BILLING_DOCUMENT_STATUS_VALUES: Tuple[str, ...] = ("posted", "cancelled")

# The link types a billing line can name a source LINE of (contract 14.3).
# Any other `FromDocType` (QT) is sent as type + number with no ref.
BILLING_LINK_SO = "SO"
BILLING_LINK_DO = "DO"
BILLING_LINK_IV = "IV"


def billing_document_ref(entity_type: str, database_name: str, doc_key: Any) -> str:
    """``{database}:{IV|CS|CN|DN}:{DocKey}`` - contract A2, verbatim."""
    return f"{database_name}:{BILLING_DOCUMENT_REF_CODES[entity_type]}:{doc_key}"


def _wire_number(value: Any) -> Any:
    """A Decimal as a JSON number (``int`` when integral, else ``float``)."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _myt_wall_time(value: Optional[datetime]) -> Optional[str]:
    """AutoCount's MYT wall time (held labelled UTC) -> ISO with ``+08:00``."""
    if value is None:
        return None
    return value.replace(tzinfo=None).replace(tzinfo=MYT).isoformat()


def status_values_for(entity_type: str) -> Tuple[str, ...]:
    """The fixed status vocabulary a document's ``status`` (and its status
    formula's literals) must use: ``posted|cancelled`` for a billing
    document, the five order words for every other document."""
    if entity_type in BILLING_DOCUMENT_ENTITY_TYPES:
        return BILLING_DOCUMENT_STATUS_VALUES
    return DOCUMENT_STATUS_VALUES


class CanonicalBillingDocumentLine(CanonicalDocumentLine):
    """One billing line (contract 2.6 line). The four ``link_*`` /
    ``from_doc_line_key`` fields are mapping INPUTS the engine mints
    ``from_line_ref`` from (``mapping.MappingEngine``, D6); they never reach
    the wire."""

    description: Optional[str] = None
    quantity: Optional[Decimal] = None
    unit_price: Optional[Decimal] = None
    discount_amount: Optional[Decimal] = None
    net_amount: Optional[Decimal] = None
    tax_code: Optional[str] = Field(None, max_length=100)
    tax_rate: Optional[Decimal] = None
    tax_amount: Optional[Decimal] = None
    from_doc_type: Optional[str] = Field(None, max_length=20)
    from_doc_no: Optional[str] = Field(None, max_length=255)
    from_line_ref: Optional[str] = Field(None, max_length=255)
    # INPUTS (never on the wire): the source line's own DtlKey and the DocKey
    # of the header that owns it, per link type, resolved by the preset's SQL.
    from_doc_line_key: Optional[int] = None
    link_so_doc_key: Optional[int] = None
    link_do_doc_key: Optional[int] = None
    link_iv_doc_key: Optional[int] = None
    # SS-PACKAGE-LINES (contract 2.13) - package parent/child lines. AutoCount
    # emits a package sale as a PARENT line (blank item, `ParentDtlKey` 0)
    # plus CHILD lines pointing at it, and the first child repeats the
    # parent's amount: a plain line sum double counts. Both lines are sent
    # unchanged; the CRM decides which counts.
    # * `line_type` - AutoCount's raw `DtlType`, passed through as-is (no
    #   vocabulary is invented here). Null until a table's `DtlType` is
    #   confirmed and mapped (`presets.BILLING_PACKAGE_COLUMNS`).
    # * `parent_line_ref` - a CHILD line's parent, as the parent line's own
    #   `source_ref` (`{header ref}:{ParentDtlKey}`); null on a top-level or
    #   parent line (`ParentDtlKey` NULL or 0). Minted by the engine from the
    #   `parent_dtl_key` INPUT, which never reaches the wire.
    line_type: Optional[str] = Field(None, max_length=20)
    parent_line_ref: Optional[str] = Field(None, max_length=255)
    parent_dtl_key: Optional[int] = None
    # SS-ACCOUNT-NO (contract 2.18) - the line's own AutoCount posting account
    # (`AccNo`, e.g. "500-0000"), as AutoCount holds it, trimmed by the
    # `string` transform; blank -> null. The CRM counts a line as sales by it.
    account_no: Optional[str] = Field(None, max_length=20)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "line_number", "product_ref", "product_code", "description", "uom",
        "quantity", "unit_price", "discount_amount", "net_amount", "tax_code", "tax_rate",
        "tax_amount", "line_total", "from_doc_type", "from_doc_no", "from_line_ref",
    )
    # Sent only to a CRM that advertises contract >= 2.13: its ingest is
    # `extra="forbid"`, so an older CRM would reject the whole document.
    PACKAGE_FIELDS: ClassVar[Tuple[str, ...]] = ("line_type", "parent_line_ref")
    # Sent only to a CRM that advertises contract >= 2.18 (same reason).
    ACCOUNT_FIELDS: ClassVar[Tuple[str, ...]] = ("account_no",)
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = ()
    LINK_INPUT_FIELDS: ClassVar[Tuple[str, ...]] = (
        "from_doc_line_key", "link_so_doc_key", "link_do_doc_key", "link_iv_doc_key",
        "parent_dtl_key",
    )

    def sink_payload(
        self, *, contract_version: int = 1, advertised_contract: Any = None,
    ) -> Dict[str, Any]:
        data = self.model_dump(mode="python")
        keys = self.SINK_FIELDS
        if advertises_package_lines(advertised_contract):
            keys = keys + self.PACKAGE_FIELDS
        if advertises_account_no(advertised_contract):
            keys = keys + self.ACCOUNT_FIELDS
        return {key: _wire_number(data.get(key)) for key in keys}


class CanonicalBillingDocument(CanonicalDocument):
    """AutoCount IV / CS / CN / DN -> CRM ``billing_documents`` (contract 2.6).
    Subclassed per entity only to fix ``entity_type`` (= ``document_type``)."""

    CONTRACT_1_STRIPS_LINES: ClassVar[bool] = False

    entity_type: str = ENTITY_INVOICE

    doc_no: Optional[str] = Field(None, max_length=100)
    doc_date: Optional[date] = None
    source_modified_at: Optional[datetime] = None
    customer_ref: Optional[str] = Field(None, max_length=255)
    customer_code: Optional[str] = Field(None, max_length=50)
    customer_name: Optional[str] = None
    agent_code: Optional[str] = Field(None, max_length=100)
    currency_code: Optional[str] = Field(None, max_length=10)
    currency_rate: Optional[Decimal] = None
    net_total: Optional[Decimal] = None
    tax_total: Optional[Decimal] = None
    total: Optional[Decimal] = None
    local_net_total: Optional[Decimal] = None
    against_doc_no: Optional[str] = Field(None, max_length=255)
    # The CRM resolves a note's invoice by number (exactly one match); a ref
    # is never guessed from a DocNo here, so this stays null (contract 12).
    against_source_ref: Optional[str] = Field(None, max_length=255)
    ref: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None
    # DELIVERY-BRANCH-S5-SS (contract 2.20) - the document's own AutoCount
    # `BranchCode` (IV/CS/CN/DN header), trimmed; blank -> null (sent, so the
    # CRM clears its copy).
    branch_code: Optional[str] = Field(None, max_length=50)
    # DELIVERY-BRANCH-S5-SS (contract 2.20) - MINTED by the engine, never
    # mapped: the distinct `{book}:DO:{DocKey}` (the DO feed's own
    # `source_ref`) of every delivery order a line of this document came from,
    # in first-seen line order, read off the exact `DODTL` key link the lines
    # already resolve (`link_do_doc_key`). Never matched by DO number. `[]`
    # when no line came from a DO (always for CN / DN).
    do_refs: List[str] = Field(default_factory=list)
    # EINVOICE-LINK-SS (contract 2.21) - the document's AutoCount e-invoice
    # (MyInvois) header columns (`presets.EINVOICE_HEADER_COLUMNS`), trimmed;
    # blank -> null. `einvoice_link` is a bearer link: never logged.
    einvoice_link: Optional[str] = Field(None, max_length=500)
    einvoice_uuid: Optional[str] = Field(None, max_length=64)
    einvoice_status: Optional[str] = Field(None, max_length=20)
    einvoice_validated_at: Optional[datetime] = None
    # EINVOICE-LINK-SS - MINTED by the engine, never mapped or sent: which of
    # `EINVOICE_FIELDS` the source really holds (an enabled mapping row on a
    # column the book's header table has). Only these keys go on the wire: an
    # absent key keeps the CRM's copy, a null clears it, so a book without
    # the columns must send nothing rather than nulls.
    einvoice_keys: List[str] = Field(default_factory=list)
    lines: List[CanonicalBillingDocumentLine] = Field(default_factory=list)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "document_type", "doc_no", "doc_date", "status", "source_modified_at",
        "customer_ref", "customer_code", "customer_name", "agent_code", "currency_code",
        "currency_rate", "net_total", "tax_total", "total", "local_net_total",
        "against_doc_no", "against_source_ref", "ref", "description",
    )
    # Never mapping targets: minted (`source_ref`), fixed per entity
    # (`document_type`), or always null (`against_source_ref`).
    UNMAPPED_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "document_type", "against_source_ref", "do_refs", "einvoice_keys",
    )
    # Sent only to a CRM advertising >= 2.20 (its ingest is `extra="forbid"`).
    DELIVERY_BRANCH_FIELDS: ClassVar[Tuple[str, ...]] = ("branch_code", "do_refs")
    # Sent only to a CRM advertising >= 2.21 (same reason).
    EINVOICE_FIELDS: ClassVar[Tuple[str, ...]] = (
        "einvoice_link", "einvoice_uuid", "einvoice_status", "einvoice_validated_at",
    )

    def comparable(self) -> Dict[str, Any]:
        """The change-detection snapshot. An EMPTY ``do_refs`` is left out, so
        a document pushed before contract 2.20 (whose stored canonical has no
        ``do_refs`` key) does not read as changed just because the field now
        exists; a document that really names a DO still diffs and re-stages.
        A staged canonical without the key re-validates to ``[]``."""
        data = super().comparable()
        if not data.get("do_refs"):
            data.pop("do_refs", None)
        # EINVOICE-LINK-SS: `einvoice_keys` stays in (the push rebuilds the
        # record from this snapshot); `sync.DIFF_IGNORED_FIELDS` keeps it from
        # reading as a change.
        return data

    @property
    def document_type(self) -> str:
        return self.entity_type

    @field_validator("status")
    @classmethod
    def _status_in_the_fixed_vocabulary(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        normalized = value.strip().lower()
        if normalized not in BILLING_DOCUMENT_STATUS_VALUES:
            raise ValueError(
                f"'{value}' is not a recognised billing status - use one of "
                f"{', '.join(BILLING_DOCUMENT_STATUS_VALUES)}"
            )
        return normalized

    @field_validator("einvoice_link", "einvoice_uuid", "einvoice_status", mode="before")
    @classmethod
    def _einvoice_over_long_is_null(cls, value: Any, info: Any) -> Any:
        """EINVOICE-LINK-SS - an over-long e-invoice value is not a usable
        link / id / status: null (the CRM clears a stale copy), never a
        rejected document (it synced before the e-invoice keys existed), and
        never an error message echoing the bearer link."""
        limit = {"einvoice_link": 500, "einvoice_uuid": 64, "einvoice_status": 20}[info.field_name]
        if isinstance(value, str) and len(value) > limit:
            return None
        return value

    @field_validator("against_doc_no", mode="before")
    @classmethod
    def _first_invoice_number(cls, value: Any) -> Any:
        """``OurInvoiceNo`` may be blank, hand-typed or a comma list (REF
        section 1): the first non-blank entry, trimmed; ``None`` when none."""
        if value is None:
            return None
        for part in str(value).split(","):
            if part.strip():
                return part.strip()
        return None

    def sink_payload(
        self, *, contract_version: int = 1, advertised_contract: Any = None,
    ) -> Dict[str, Any]:
        data = self.model_dump(mode="python")
        data["document_type"] = self.document_type
        payload: Dict[str, Any] = {}
        keys = self.SINK_FIELDS
        if advertises_delivery_branch(advertised_contract):
            keys = keys + self.DELIVERY_BRANCH_FIELDS
        if advertises_einvoice(advertised_contract):
            # Only the keys the source holds (absent = the CRM keeps its copy).
            keys = keys + tuple(key for key in self.EINVOICE_FIELDS if key in self.einvoice_keys)
        for key in keys:
            value = data.get(key)
            if key in ("source_modified_at", "einvoice_validated_at"):
                # AutoCount wall time (MYT, held labelled UTC) -> aware ISO.
                value = _myt_wall_time(value)
            elif isinstance(value, date):
                value = value.isoformat()
            payload[key] = _wire_number(value)
        payload["lines"] = [
            line.sink_payload(
                contract_version=contract_version, advertised_contract=advertised_contract,
            )
            for line in self.lines
        ]
        return payload


class CanonicalInvoice(CanonicalBillingDocument):
    entity_type: str = ENTITY_INVOICE


class CanonicalCashSale(CanonicalBillingDocument):
    entity_type: str = ENTITY_CASH_SALE


class CanonicalCreditNote(CanonicalBillingDocument):
    entity_type: str = ENTITY_CREDIT_NOTE


class CanonicalDebitNote(CanonicalBillingDocument):
    entity_type: str = ENTITY_DEBIT_NOTE


BILLING_DOCUMENT_MODELS: Dict[str, type] = {
    ENTITY_INVOICE: CanonicalInvoice,
    ENTITY_CASH_SALE: CanonicalCashSale,
    ENTITY_CREDIT_NOTE: CanonicalCreditNote,
    ENTITY_DEBIT_NOTE: CanonicalDebitNote,
}


class CanonicalArOutstandingDocument(CanonicalDocumentLine):
    """One open AR item of a debtor (contract 14.2 ``documents[]``). Its
    ``source_ref`` is the billing document's 2.6 ref, minted by the engine
    from the two inputs ``ar_doc_type`` (``IV|CS|CN|DN``) + ``ar_doc_key``;
    never prefixed with the debtor ref. ``outstanding`` is in the document's
    own currency (CRM-confirmed 20 Oct); a CN's is negative."""

    outstanding: Optional[Decimal] = None
    due_date: Optional[date] = None
    ar_doc_type: Optional[str] = Field(None, max_length=10)
    ar_doc_key: Optional[int] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = ("source_ref", "outstanding", "due_date")
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = ()

    def sink_payload(self, *, contract_version: int = 1) -> Dict[str, Any]:
        return {
            "source_ref": self.source_ref,
            "outstanding": _wire_number(self.outstanding),
            "due_date": self.due_date.isoformat() if self.due_date else None,
        }


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


class CanonicalArOutstanding(CanonicalDocument):
    """One debtor's AR outstanding snapshot -> CRM ``ar_outstanding``
    (contract 2.10, the whole truth for that debtor). ``as_of`` is stamped
    when the record is mapped (the extract's read time) - never a SQL column,
    which would move the row hash on every run and re-push every debtor -
    and kept through the staged round trip."""

    entity_type: str = ENTITY_AR_OUTSTANDING

    customer_ref: Optional[str] = Field(None, max_length=255)
    customer_code: Optional[str] = Field(None, max_length=50)
    as_of: datetime = Field(default_factory=_now_utc)
    total_outstanding: Optional[Decimal] = None
    lines: List[CanonicalArOutstandingDocument] = Field(default_factory=list)

    CONTRACT_1_STRIPS_LINES: ClassVar[bool] = False

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "customer_ref", "customer_code", "as_of", "total_outstanding",
    )
    UNMAPPED_FIELDS: ClassVar[Tuple[str, ...]] = ("source_ref", "as_of")

    def sink_payload(self, *, contract_version: int = 1) -> Dict[str, Any]:
        return {
            "source_ref": self.source_ref,
            "customer_ref": self.customer_ref,
            "customer_code": self.customer_code,
            "as_of": self.as_of.astimezone(MYT).isoformat(),
            "total_outstanding": _wire_number(self.total_outstanding),
            "documents": [line.sink_payload() for line in self.lines],
        }


class CanonicalArKnockoffLine(CanonicalDocumentLine):
    """One paying document knocked off onto the record's document (CRM
    contract 2.17 ``knockoffs[]``): ``kind`` ``payment`` (``ARPaymentKnockOff``
    + ``ARPayment``) or ``credit_note`` (``ARCNKnockOff`` + ``ARCN``), its own
    ``doc_no`` and ``date`` (the PAYING document's ``DocDate``, owner 5 Dec
    19:08) and the amount it settled, in the document's currency. The line's
    ``source_ref`` (``{record ref}:{PAY|CN}:{DocKey}``) is identity only and
    never reaches the wire."""

    kind: Optional[str] = Field(None, max_length=20)
    doc_no: Optional[str] = Field(None, max_length=100)
    # The wire's `date` (named `doc_date` here: a field called `date` would
    # shadow the type in the annotations).
    doc_date: Optional[date] = None
    amount: Optional[Decimal] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = ("kind", "doc_no", "doc_date", "amount")
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = ()

    @field_validator("kind")
    @classmethod
    def _kind_in_the_fixed_vocabulary(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        normalized = value.strip().lower()
        if normalized not in AR_KNOCKOFF_KINDS:
            raise ValueError(
                f"'{value}' is not a knock-off kind - use one of {', '.join(AR_KNOCKOFF_KINDS)}"
            )
        return normalized

    def sink_payload(self, *, contract_version: int = 1) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "doc_no": self.doc_no,
            "date": self.doc_date.isoformat() if self.doc_date else None,
            "amount": _wire_number(self.amount),
        }


class CanonicalArKnockoffs(CanonicalDocument):
    """One knocked-off AR invoice / debit note -> CRM ``ar_knockoffs``
    (contract 2.17): the WHOLE knock-off list for that document, so a resend
    without a reversed payment clears the CRM's ``paid_on``. ``gross_total``
    is the AR row's ``NetTotal`` (tax included), the amount AutoCount knocks
    off against. ``as_of`` is stamped at mapping time, exactly like 2.10.
    Crew ruling s4: fully paid = AutoCount's own ``outstanding`` 0 (some
    documents settle outside the knock-off tables), so the record carries it
    and ``cancelled`` (a cancelled document is sent, flagged)."""

    entity_type: str = ENTITY_AR_KNOCKOFFS

    doc_no: Optional[str] = Field(None, max_length=100)
    as_of: datetime = Field(default_factory=_now_utc)
    gross_total: Optional[Decimal] = None
    outstanding: Optional[Decimal] = None
    cancelled: bool = False
    lines: List[CanonicalArKnockoffLine] = Field(default_factory=list)

    CONTRACT_1_STRIPS_LINES: ClassVar[bool] = False

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "as_of", "gross_total", "outstanding", "cancelled",
    )
    UNMAPPED_FIELDS: ClassVar[Tuple[str, ...]] = ("source_ref", "as_of")

    def sink_payload(self, *, contract_version: int = 1) -> Dict[str, Any]:
        return {
            "source_ref": self.source_ref,
            "as_of": self.as_of.astimezone(MYT).isoformat(),
            "gross_total": _wire_number(self.gross_total),
            "outstanding": _wire_number(self.outstanding),
            "cancelled": self.cancelled,
            "knockoffs": [line.sink_payload() for line in self.lines],
        }


_AR_CENT = Decimal("0.01")


def _wire_cents(value: Optional[Decimal]) -> Any:
    return None if value is None else _wire_number(value.quantize(_AR_CENT, ROUND_HALF_UP))


def _wire_day(value: Optional[date]) -> Optional[str]:
    return value.isoformat() if value else None


def ar_document_key(value: Any) -> Tuple[str, int]:
    """``"OR:5001"`` -> ``("OR", 5001)``. ASCII digits only, normalised, so
    ``IV:007`` and ``IV:7`` are one document. ``ValueError`` names a bad key."""
    code, _, key = str(value or "").partition(":")
    code, key = code.strip().upper(), key.strip()
    if code not in AR_DOCUMENT_REF_KINDS or not (key.isascii() and key.isdigit()):
        raise ValueError(
            f"'{value}' is not a receivable document key "
            f"({', '.join(AR_DOCUMENT_REF_KINDS)} followed by ':' and the DocKey)"
        )
    return code, int(key)


class CanonicalArDocumentLine(CanonicalDocumentLine):
    """One row of a receivable document's line query: a payment line
    (``line_type`` ``payment`` -> ``payments[]``) or a match it makes
    (``match`` -> ``matches[]``). ``source_ref`` is identity only;
    ``line_ref`` is the wire's. ``target_agent_code`` is the salesperson ON the
    paid document, never the customer's (owner R25)."""

    line_type: Optional[str] = None
    line_ref: Optional[str] = Field(None, max_length=100)
    amount: Optional[Decimal] = None
    cheque_no: Optional[str] = Field(None, max_length=100)
    post_dated_on: Optional[date] = None
    returned_on: Optional[date] = None
    returned: bool = False
    # `{code}:{DocKey}`; the record adds its own book in front.
    target_key: Optional[str] = None
    target_kind: Optional[str] = None
    target_doc_no: Optional[str] = Field(None, max_length=100)
    target_date: Optional[date] = None
    target_agent_code: Optional[str] = Field(None, max_length=100)
    matched_on: Optional[date] = None
    cash: Optional[Decimal] = None
    discount: Optional[Decimal] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = ()
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = ()

    @field_validator("returned", mode="before")
    @classmethod
    def _no_mark_is_not_returned(cls, value: Any) -> Any:
        return False if value is None else value

    @model_validator(mode="after")
    def _a_known_row(self) -> "CanonicalArDocumentLine":
        if self.line_type not in ("payment", "match"):
            raise ValueError(f"'{self.line_type}' is neither a payment line nor a match")
        if self.line_type == "payment":
            if self.amount is None:
                raise ValueError(f"payment line {self.line_ref} has no amount")
            return self
        if self.cash is None:
            raise ValueError(
                f"match {self.line_ref} has no ringgit amount: this document or the paid one "
                f"is in another currency"
            )
        if not self.target_key:
            raise ValueError(f"match {self.line_ref} names no paid document AutoCount holds")
        code, _key = ar_document_key(self.target_key)
        if AR_DOCUMENT_REF_KINDS[code] != self.target_kind:
            raise ValueError(
                f"match {self.line_ref}: '{self.target_kind}' does not fit {self.target_key}"
            )
        if self.discount:
            raise ValueError(
                f"match {self.line_ref} carries a discount of {self.discount}; the CRM counts "
                f"cash only, so this document is refused"
            )
        return self

    def payment_payload(self) -> Dict[str, Any]:
        return {
            "line_ref": self.line_ref,
            "amount": _wire_cents(self.amount),
            "cheque_no": self.cheque_no,
            "post_dated_on": _wire_day(self.post_dated_on),
            "returned_on": _wire_day(self.returned_on),
            "returned": self.returned,
        }

    def match_payload(self, book: str) -> Dict[str, Any]:
        code, key = ar_document_key(self.target_key)
        return {
            "line_ref": self.line_ref,
            "target_ref": f"{book}:{code}:{key}",
            "target_kind": self.target_kind,
            "target_doc_no": self.target_doc_no,
            "target_date": _wire_day(self.target_date),
            "target_agent_code": self.target_agent_code,
            "matched_on": _wire_day(self.matched_on),
            "cash": _wire_cents(self.cash),
            "discount": _wire_cents(self.discount or Decimal(0)),
        }


class CanonicalArDocument(CanonicalDocument):
    """One receivable document -> CRM ``ar_documents`` (contract 2.26): its own
    figures as AutoCount converted them, never recomputed, its payment lines and
    its WHOLE match list, so a resend without a match removes it. The named
    failures below refuse this record only; the rest of the run goes on."""

    entity_type: str = ENTITY_AR_DOCUMENTS

    kind: Optional[str] = None
    doc_no: Optional[str] = Field(None, max_length=100)
    doc_date: Optional[date] = None
    debtor_code: Optional[str] = Field(None, max_length=64)
    description: Optional[str] = Field(None, max_length=AR_DOCUMENT_DESCRIPTION_MAX)
    cancelled: bool = False
    debit: Optional[Decimal] = None
    credit: Optional[Decimal] = None
    unapplied: Optional[Decimal] = None
    source_modified_at: Optional[datetime] = None
    as_of: datetime = Field(default_factory=_now_utc)
    lines: List[CanonicalArDocumentLine] = Field(default_factory=list)

    CONTRACT_1_STRIPS_LINES: ClassVar[bool] = False

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "kind", "doc_no", "doc_date", "debtor_code", "description",
        "cancelled", "debit", "credit", "unapplied", "source_modified_at", "as_of",
    )
    UNMAPPED_FIELDS: ClassVar[Tuple[str, ...]] = ("source_ref", "as_of")

    def _rows(self, line_type: str) -> List[CanonicalArDocumentLine]:
        return [line for line in self.lines if line.line_type == line_type]

    @model_validator(mode="after")
    def _the_kind_fits_the_ref(self) -> "CanonicalArDocument":
        if self.kind not in AR_DOCUMENT_KINDS:
            raise ValueError(
                f"'{self.kind}' is not a receivable document kind - use one of "
                f"{', '.join(AR_DOCUMENT_KINDS)}"
            )
        code = self.source_ref.rsplit(":", 2)[-2]
        if AR_DOCUMENT_REF_KINDS.get(code) != self.kind:
            raise ValueError(f"the kind '{self.kind}' does not fit the reference {self.source_ref}")
        if self.kind not in AR_MONEY_KINDS and self._rows("payment"):
            raise ValueError(f"a {self.kind} cannot carry payment lines")
        return self

    @model_validator(mode="after")
    def _returned_lines_add_up(self) -> "CanonicalArDocument":
        """Contract section 5: some lines returned and the amount is not the
        sum of the others. All returned is AutoCount's own amount 0."""
        payments = self._rows("payment")
        kept = [line for line in payments if not line.returned]
        if not kept or len(kept) == len(payments):
            return self
        money = self._money()
        total = sum((line.amount or Decimal(0) for line in kept), Decimal(0))
        if money.quantize(_AR_CENT, ROUND_HALF_UP) != total.quantize(_AR_CENT, ROUND_HALF_UP):
            raise ValueError(
                f"{len(payments) - len(kept)} of {len(payments)} payment lines are returned, but "
                f"the {self.kind}'s amount {money} is not the sum of the other lines, {total}"
            )
        return self

    @model_validator(mode="after")
    def _a_receipt_matches_no_more_than_it_holds(self) -> "CanonicalArDocument":
        if self.kind != "receipt":
            return self
        matches = self._rows("match")
        for line in matches:
            if line.cash is not None and line.cash < 0:
                raise ValueError(f"match {line.line_ref} has cash below 0 ({line.cash})")
        matched = sum((line.cash or Decimal(0) for line in matches), Decimal(0))
        if matched - self._money() > _AR_CENT:
            raise ValueError(
                f"the matches take {matched}, more than the receipt's money {self._money()}"
            )
        return self

    def _money(self) -> Decimal:
        value = self.debit if self.kind == "refund" else self.credit
        return value or Decimal(0)

    def sink_payload(self, *, contract_version: int = 1, **_: Any) -> Dict[str, Any]:
        book = self.source_ref.rsplit(":", 2)[0]
        return {
            "source_ref": self.source_ref,
            "kind": self.kind,
            "doc_no": self.doc_no,
            "doc_date": _wire_day(self.doc_date),
            "debtor_code": self.debtor_code,
            "description": self.description,
            "cancelled": self.cancelled,
            "debit": _wire_cents(self.debit),
            "credit": _wire_cents(self.credit),
            "unapplied": _wire_cents(self.unapplied),
            "source_modified_at": _myt_wall_time(self.source_modified_at),
            "as_of": self.as_of.astimezone(MYT).isoformat(),
            "payments": [line.payment_payload() for line in self._rows("payment")],
            "matches": [line.match_payload(book) for line in self._rows("match")],
        }


def _money_text(value: Optional[Decimal]) -> str:
    """Two decimals as text, never "-0.00"."""
    return f"{(value or Decimal(0)).quantize(_AR_CENT, ROUND_HALF_UP) + 0:.2f}"


class CanonicalReceivableLine(CanonicalDocumentLine):
    """One row of an account's line query: a document, a match or a cheque
    (``line_type``). ``doc_type`` + ``doc_key`` name the document itself, the
    paying one of a match, or the receipt of a cheque. The refusals name a
    document by type and key only: no amount or customer reaches a message."""

    line_type: Optional[str] = None
    doc_type: Optional[str] = None
    doc_key: Optional[str] = Field(None, max_length=64)
    doc_no: Optional[str] = Field(None, max_length=100)
    doc_date: Optional[date] = None
    description: Optional[str] = None
    amount: Optional[Decimal] = None
    currency_code: Optional[str] = Field(None, max_length=10)
    outstanding: Optional[Decimal] = None
    refund_amount: Optional[Decimal] = None
    target_type: Optional[str] = None
    target_key: Optional[str] = Field(None, max_length=64)
    target_date: Optional[date] = None
    target_number: Optional[str] = Field(None, max_length=100)
    target_salesperson_code: Optional[str] = Field(None, max_length=100)
    cheque_no: Optional[str] = Field(None, max_length=100)
    returned: Optional[bool] = None
    returned_on: Optional[date] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = ()
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = ()

    @field_validator("description")
    @classmethod
    def _at_most_what_the_crm_holds(cls, value: Optional[str]) -> Optional[str]:
        return value[:RECEIVABLE_DESCRIPTION_MAX] if value else value

    @model_validator(mode="after")
    def _a_whole_row(self) -> "CanonicalReceivableLine":
        name = f"{self.doc_type} {self.doc_key}"
        if self.line_type not in ("document", "match", "cheque"):
            raise ValueError(f"'{self.line_type}' is not a document, a match or a cheque")
        if self.doc_type not in RECEIVABLE_TYPES or not self.doc_key:
            raise ValueError(f"{name} is not a receivable document")
        if self.amount is None:
            raise ValueError(f"{name} has a {self.line_type} without an amount")
        if self.line_type == "document":
            missing = [
                label for label, absent in (
                    ("number", not self.doc_no),
                    ("date", self.doc_date is None),
                    ("outstanding", self.doc_type in ("RI", "RD") and self.outstanding is None),
                ) if absent
            ]
            if missing:
                raise ValueError(f"{name} has no {', '.join(missing)}")
        elif self.line_type == "match" and (
            self.target_type not in RECEIVABLE_TYPES or not self.target_key
        ):
            raise ValueError(f"{name} has a match that names no receivable document")
        return self

    @property
    def document(self) -> Tuple[str, str]:
        return self.doc_type or "", self.doc_key or ""

    @property
    def target(self) -> Tuple[str, str]:
        return self.target_type or "", self.target_key or ""


def receivable_address_lines(lines: Sequence[Optional[str]], post_code: Optional[str]) -> List[str]:
    """The CRM has no field for the post code: it is the last address line,
    unless a line already has it."""
    kept = [line.strip() for line in lines if line and line.strip()]
    code = (post_code or "").strip()
    if code and not any(code in line.replace(",", " ").split() for line in kept):
        kept.append(code)
    return kept


def receivable_documents_payload(lines: Sequence[CanonicalReceivableLine]) -> List[Dict[str, Any]]:
    """The documents of one account, each with its cheques in the order read."""
    cheques: Dict[Tuple[str, str], List[CanonicalReceivableLine]] = {}
    for line in lines:
        if line.line_type == "cheque":
            cheques.setdefault(line.document, []).append(line)
    out: List[Dict[str, Any]] = []
    for line in lines:
        if line.line_type != "document":
            continue
        own = cheques.get(line.document, [])
        payload: Dict[str, Any] = {
            "type": line.doc_type,
            "key": line.doc_key,
            "number": line.doc_no,
            "date": _wire_day(line.doc_date),
            "description": line.description,
            "amount": _money_text(line.amount),
            "currency_code": line.currency_code or "",
            "cheque_numbers": [cheque.cheque_no for cheque in own if cheque.cheque_no],
            "returned_cheques": [
                {"returned_on": _wire_day(cheque.returned_on), "original_amount": _money_text(cheque.amount)}
                for cheque in own if cheque.returned
            ],
        }
        if line.doc_type in ("RI", "RD"):
            payload["outstanding"] = _money_text(line.outstanding)
        if line.doc_type in ("RP", "RC"):
            payload["refund_amount"] = _money_text(line.refund_amount)
        out.append(payload)
    return out


def receivable_matches_payload(lines: Sequence[CanonicalReceivableLine]) -> List[Dict[str, Any]]:
    return [
        {
            "paying_type": line.doc_type,
            "paying_key": line.doc_key,
            "target_type": line.target_type,
            "target_key": line.target_key,
            "amount": _money_text(line.amount),
            "discount": _money_text(line.discount),
            "paying_date": _wire_day(line.doc_date),
            "target_date": _wire_day(line.target_date),
            "target_number": line.target_number,
            "target_salesperson_code": line.target_salesperson_code,
        }
        for line in lines if line.line_type == "match"
    ]


class CanonicalReceivableAccount(CanonicalDocument):
    """One customer account -> CRM ``receivable_accounts`` (contract 2.27)."""

    entity_type: str = ENTITY_RECEIVABLE_ACCOUNTS

    customer_code: Optional[str] = Field(None, max_length=64)
    name: Optional[str] = Field(None, max_length=255)
    address1: Optional[str] = None
    address2: Optional[str] = None
    address3: Optional[str] = None
    address4: Optional[str] = None
    post_code: Optional[str] = None
    terms: Optional[str] = Field(None, max_length=100)
    statement_type: Optional[str] = Field(None, max_length=20)
    aging_on: Optional[str] = Field(None, max_length=20)
    currency_code: Optional[str] = Field(None, max_length=10)
    opening_balance: Optional[Decimal] = None
    as_of: datetime = Field(default_factory=_now_utc)
    lines: List[CanonicalReceivableLine] = Field(default_factory=list)

    CONTRACT_1_STRIPS_LINES: ClassVar[bool] = False
    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "customer_code", "name", "address1", "address2", "address3", "address4", "post_code", "terms",
        "statement_type", "aging_on", "currency_code", "opening_balance",
    )

    @model_validator(mode="after")
    def _only_what_the_statement_needs(self) -> "CanonicalReceivableAccount":
        """Contract section 2: a document from before the start carries what was
        open on it the day before (its amount less the matches between two older
        documents), and goes only when that is not zero or a match reaches it
        from the other side of the start. The opening balance is NOT made here:
        AutoCount sums it, so the CRM's add-up check compares two ways.
        Building the record again from its stored copy changes nothing."""
        if len(self.lines) > RECEIVABLE_MAX_RAW_LINES:
            raise ValueError(f"account {self.customer_code} has more than {RECEIVABLE_MAX_RAW_LINES:,} rows")
        settled: Dict[Tuple[str, str], Decimal] = {}
        reached: set = set()
        kept: List[CanonicalReceivableLine] = []
        for line in self.lines:
            if line.line_type != "match":
                continue
            if all(day is not None and day < RECEIVABLE_START_DATE for day in (line.doc_date, line.target_date)):
                amount, discount = line.amount or Decimal(0), line.discount or Decimal(0)
                settled[line.document] = settled.get(line.document, Decimal(0)) + amount
                settled[line.target] = settled.get(line.target, Decimal(0)) + amount + discount
            else:
                reached.update((line.document, line.target))
                kept.append(line)
        documents: List[CanonicalReceivableLine] = []
        for line in self.lines:
            if line.line_type != "document":
                continue
            if line.doc_date is not None and line.doc_date < RECEIVABLE_START_DATE:
                left = (line.amount or Decimal(0)) - settled.get(line.document, Decimal(0))
                if not left and line.document not in reached:
                    continue
                line = line.model_copy(update={"amount": left})
            documents.append(line)
        listed = {line.document for line in documents}
        cheques = [line for line in self.lines if line.line_type == "cheque" and line.document in listed]
        self.lines = [*documents, *kept, *cheques]
        return self

    def comparable(self) -> Dict[str, Any]:
        """Lines without their empty fields: an account can hold thousands."""
        data = super().comparable()
        data["lines"] = [line.model_dump(mode="json", exclude_none=True, exclude_defaults=True) for line in self.lines]
        return data

    def emptied(self) -> "CanonicalReceivableAccount":
        """The last record of an account AutoCount no longer holds."""
        return self.model_copy(update={"lines": [], "opening_balance": Decimal(0), "as_of": _now_utc()})

    def sink_payload(self, *, contract_version: int = 1, **_: Any) -> Dict[str, Any]:
        address = (self.address1, self.address2, self.address3, self.address4)
        return {
            "source_ref": self.source_ref,
            "customer_code": self.customer_code,
            "as_of": self.as_of.astimezone(timezone.utc).isoformat(),
            "start_date": RECEIVABLE_START_DATE.isoformat(),
            "opening_balance": _money_text(self.opening_balance),
            "header": {
                "name": self.name or "",
                "address_lines": receivable_address_lines(address, self.post_code),
                "terms": self.terms,
                "statement_type": self.statement_type or "",
                "aging_on": self.aging_on or "",
                "currency_code": self.currency_code or "",
            },
            "documents": receivable_documents_payload(self.lines),
            "matches": receivable_matches_payload(self.lines),
        }


class CanonicalGlJournalLine(CanonicalDocumentLine):
    """One AutoCount GL line (``GLDTL``) of a journal (``SourceType`` ``JE``)
    -> CRM contract 2.19 ``lines[]``, raw. ``source_ref`` is composed by the
    mapping engine as ``{db}:JE:{SourceKey}:{GLDtlKey}`` and IS on the wire;
    ``amount`` is ``HomeCR - HomeDR`` (credit plus), sent to the cent."""

    journal_no: Optional[str] = Field(None, max_length=100)
    trans_date: Optional[date] = None
    account_no: Optional[str] = Field(None, min_length=1, max_length=20)
    description: Optional[str] = None
    amount: Optional[Decimal] = None
    # SS-GL-FEED-520: `GLDTL.SourceType` (JE / RC / RD); picks the prefix row,
    # never on the wire. None reads as JE.
    source_type: Optional[str] = None
    # SALES-CN-AGENT-8DEC (contract 2.21): the line's debtor and salesperson.
    # `ko_amount` / `ko_total` are this salesperson's knock-off sum and the
    # note's knock-off total, internal: the record folds the rows of one GL
    # line (one per salesperson) into `agent_parts`, never on the wire.
    debtor_code: Optional[str] = None
    agent_code: Optional[str] = None
    ko_amount: Optional[Decimal] = None
    ko_total: Optional[Decimal] = None
    agent_parts: List[Tuple[Optional[str], Decimal]] = Field(default_factory=list)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "journal_no", "trans_date", "account_no", "description", "amount",
    )
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = ()

    @field_validator("debtor_code", "agent_code", mode="before")
    @classmethod
    def _code_trimmed_blank_or_over_long_is_null(cls, value: Any, info: Any) -> Any:
        """Blank is null; a code over the contract's cap (64 / 100) is null,
        never a rejected month (the CRM would 422 the whole record)."""
        if isinstance(value, str):
            value = value.strip()
            cap = 64 if info.field_name == "debtor_code" else 100
            return value if value and len(value) <= cap else None
        return value

    @field_validator("source_type", mode="before")
    @classmethod
    def _source_type_upper(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper() or None
        return value

    @field_validator("account_no", "journal_no", mode="before")
    @classmethod
    def _trimmed_blank_is_null(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("description", mode="before")
    @classmethod
    def _description_cut_to_255(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            return value[:255] or None
        return value

    def sink_payload(self, *, contract_version: int = 1, **_: Any) -> Dict[str, Any]:
        amount = self.amount
        if amount is not None:
            amount = amount.quantize(Decimal("0.01"))
        return {
            "source_ref": self.source_ref,
            "journal_no": self.journal_no,
            "trans_date": self.trans_date.isoformat() if self.trans_date else None,
            "account_no": self.account_no,
            "description": self.description,
            "amount": _wire_number(amount),
        }

    def wire_lines(self, *, advertised_contract: Any = None) -> List[Dict[str, Any]]:
        """The wire line(s) of this GL line. Below 2.21 the one line, as it
        always was (an agent split folds back to the full GL amount). From
        2.21 it carries ``debtor_code`` / ``agent_code`` when held, and a line
        knocked off against several salespeople goes out as one line per
        salesperson, ref ``{ref}:{n}`` in agent order, amounts summing to the
        GL line exactly."""
        base = self.sink_payload()
        if not advertises_gl_journal_agent(advertised_contract):
            return [base]
        if not self.agent_parts:
            extra = {"debtor_code": self.debtor_code, "agent_code": self.agent_code}
            return [{**base, **{k: v for k, v in extra.items() if v is not None}}]
        out: List[Dict[str, Any]] = []
        for n, (agent, part) in enumerate(self.agent_parts, start=1):
            extra = {"debtor_code": self.debtor_code, "agent_code": agent}
            out.append({
                **base, "source_ref": f"{base['source_ref']}:{n}", "amount": _wire_number(part),
                **{k: v for k, v in extra.items() if v is not None},
            })
        return out


def _fold_agent_rows(rows: List["CanonicalGlJournalLine"]) -> "CanonicalGlJournalLine":
    """The line query answers one row per (GL line, salesperson). One
    salesperson keeps the line as is; several split the GL amount in
    proportion to each one's knock-off sum, each part rounded to the cent and
    the remainder put on the largest share so the parts sum to the GL line
    exactly (SALES-CN-AGENT-8DEC, AC-14). Agents run in code order."""
    first = rows[0]
    shares: Dict[Optional[str], Decimal] = {}
    for row in rows:
        shares[row.agent_code] = shares.get(row.agent_code, Decimal(0)) + (row.ko_amount or Decimal(0))
    if len(shares) == 1:
        return first
    amount = (first.amount or Decimal(0)).quantize(Decimal("0.01"))
    total = first.ko_total if first.ko_total is not None else sum(shares.values(), Decimal(0))
    if total <= 0:
        raise ValueError(
            f"line {first.source_ref} is split across {len(shares)} salespeople but the "
            f"credit note's knock-off total is {total}; this month is refused"
        )
    agents = sorted(shares, key=lambda a: (a is None, a or ""))
    parts = {a: (amount * shares[a] / total).quantize(Decimal("0.01"), ROUND_HALF_UP) for a in agents}
    largest = max(agents, key=lambda a: (shares[a], -agents.index(a)))
    parts[largest] += amount - sum(parts.values(), Decimal(0))
    return first.model_copy(update={
        "agent_code": None, "ko_amount": None, "ko_total": None,
        "agent_parts": [(a, parts[a]) for a in agents],
    })


class CanonicalGlJournalLines(CanonicalDocument):
    """One company-month of AutoCount GL journal lines -> CRM
    ``gl_journal_lines`` (contract 2.19): the WHOLE month, so a deleted
    journal is a resend without it and ``lines: []`` empties the month.
    ``source_modified_at`` is the month's latest journal change; a month with
    none sends the read time (contract section 2)."""

    entity_type: str = ENTITY_GL_JOURNAL_LINES

    period: Optional[str] = Field(None, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    source_modified_at: Optional[datetime] = None
    read_at: datetime = Field(default_factory=_now_utc)
    account_prefixes: Optional[str] = None
    note_account_prefixes: Optional[str] = None
    lines: List[CanonicalGlJournalLine] = Field(default_factory=list)

    CONTRACT_1_STRIPS_LINES: ClassVar[bool] = False

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = ("source_ref", "period", "source_modified_at")
    UNMAPPED_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref", "read_at", "account_prefixes", "note_account_prefixes",
    )

    @model_validator(mode="before")
    @classmethod
    def _one_line_per_gl_line(cls, data: Any) -> Any:
        """SALES-CN-AGENT-8DEC: rows sharing a ref are one GL line seen once per
        salesperson; fold them (``_fold_agent_rows``) before the unique-ref
        check. A record with no repeated ref passes through untouched."""
        if not isinstance(data, dict) or not data.get("lines"):
            return data
        if len(data["lines"]) > GL_JOURNAL_MAX_RAW_LINES:
            # Counted on the raw rows, before the fold shrinks them.
            raise ValueError(
                f"the month {data.get('period')} has {len(data['lines'])} journal lines, over the "
                f"{GL_JOURNAL_MAX_RAW_LINES} that can be read before the account "
                f"prefixes filter them; this month is refused"
            )
        models = [
            ln if isinstance(ln, CanonicalGlJournalLine) else CanonicalGlJournalLine.model_validate(ln)
            for ln in data["lines"]
        ]
        groups: Dict[str, List[CanonicalGlJournalLine]] = {}
        for ln in models:
            groups.setdefault(ln.source_ref, []).append(ln)
        if len(groups) == len(models):
            return data
        out: List[CanonicalGlJournalLine] = []
        for rows in groups.values():
            # Fold only a true agent split: the rows differ in the salesperson
            # alone. Anything else stays, so the unique-ref check names it.
            same = len({
                (r.amount, r.account_no, r.trans_date, r.journal_no, r.source_type) for r in rows
            }) == 1
            out.extend([_fold_agent_rows(rows)] if same else rows)
        return {**data, "lines": out}

    @model_validator(mode="after")
    def _keep_the_prefixed_accounts(self) -> "CanonicalGlJournalLines":
        """Part B: keep only the lines on the `account_prefixes` accounts. A
        blank / missing row is a named error (never send everything); the raw
        ceiling is checked first. Runs before the period and cap checks."""
        prefixes = [p.strip() for p in (self.account_prefixes or "").split(",") if p.strip()]
        if not prefixes:
            raise ValueError(
                "the account_prefixes mapping row is blank or missing; set the "
                "account prefixes to keep (for example 500,510)"
            )
        if len(self.lines) > GL_JOURNAL_MAX_RAW_LINES:
            raise ValueError(
                f"the month {self.period} has {len(self.lines)} journal lines, over the "
                f"{GL_JOURNAL_MAX_RAW_LINES} that can be read before the account "
                f"prefixes filter them; this month is refused"
            )
        pre = tuple(prefixes)
        if self.note_account_prefixes is not None:
            # Review R1: once the record reads A/R notes, a line with no source
            # type could be a note's 500 / 510 row (a double count): refuse it.
            untyped = next((ln for ln in self.lines if not ln.source_type), None)
            if untyped is not None:
                raise ValueError(
                    f"line {untyped.source_ref} has no source_type; enable the source_type "
                    f"line row and select g.SourceType AS SourceType in the line query"
                )
        notes = [ln for ln in self.lines if ln.source_type in GL_JOURNAL_NOTE_SOURCE_TYPES]
        note_pre: Tuple[str, ...] = ()
        if notes:
            note_pre = tuple(
                p.strip() for p in (self.note_account_prefixes or "").split(",") if p.strip()
            )
            if not note_pre:
                raise ValueError(
                    "the note_account_prefixes mapping row is blank or missing; set the "
                    "accounts to keep from A/R credit / debit notes (for example 520)"
                )
        self.lines = [
            ln for ln in self.lines
            if (ln.account_no or "").startswith(
                note_pre if ln.source_type in GL_JOURNAL_NOTE_SOURCE_TYPES else pre
            )
        ]
        return self

    @model_validator(mode="after")
    def _every_line_inside_the_period(self) -> "CanonicalGlJournalLines":
        """Contract 2.19: a line's ``trans_date`` must be inside ``period`` or
        the CRM fails the record; named here (the query is editable)."""
        if self.period:
            for line in self.lines:
                if line.trans_date and line.trans_date.strftime("%Y-%m") != self.period:
                    raise ValueError(
                        f"line {line.source_ref} is dated {line.trans_date.isoformat()}, "
                        f"outside the period {self.period}"
                    )
        return self

    @model_validator(mode="after")
    def _within_the_line_cap(self) -> "CanonicalGlJournalLines":
        """Contract 2.19 section 2: over the cap refuses this month only."""
        # Worst case at 2.21: a split line goes out as one wire line per agent.
        n = sum(max(1, len(ln.agent_parts)) for ln in self.lines)
        if n > GL_JOURNAL_MAX_LINES:
            raise ValueError(
                f"the month {self.period} has {n} journal lines, over the "
                f"{GL_JOURNAL_MAX_LINES} per record the CRM accepts; this month is "
                f"refused (a month is never split)"
            )
        return self

    def sink_payload(
        self, *, contract_version: int = 1, advertised_contract: Any = None, **_: Any,
    ) -> Dict[str, Any]:
        modified = _myt_wall_time(self.source_modified_at)
        if modified is None:
            modified = self.read_at.astimezone(MYT).isoformat()
        return {
            "source_ref": self.source_ref,
            "period": self.period,
            "source_modified_at": modified,
            "lines": [
                wire for line in self.lines
                for wire in line.wire_lines(advertised_contract=advertised_contract)
            ],
        }


class CanonicalGlAccount(CanonicalDocumentLine):
    """One AutoCount `GLMast` account -> CRM contract 2.20 ``accounts[]``.
    ``source_ref`` (``{db}:GL:{AccNo}``) is internal only: the wire carries
    exactly ``account_no``, ``name``, ``account_type``, ``parent_account_no``.
    GLMast has no active flag (being listed = present in AutoCount) and the
    ``AccType`` table is not readable, so the type travels as its code."""

    account_no: Optional[str] = Field(None, min_length=1, max_length=20)
    name: Optional[str] = Field(None, min_length=1)
    account_type: Optional[str] = Field(None, min_length=1, max_length=20)
    parent_account_no: Optional[str] = Field(None, max_length=20)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "account_no", "name", "account_type", "parent_account_no",
    )
    FALLBACK_FIELDS: ClassVar[Tuple[str, ...]] = ()

    @field_validator("account_no", "account_type", "parent_account_no", mode="before")
    @classmethod
    def _trimmed_blank_is_null(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("name", mode="before")
    @classmethod
    def _name_cut_to_255(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            return value[:255] or None
        return value

    def sink_payload(self, *, contract_version: int = 1, **_: Any) -> Dict[str, Any]:
        return {
            "account_no": self.account_no,
            "name": self.name,
            "account_type": self.account_type,
            "parent_account_no": self.parent_account_no,
        }


class CanonicalGlAccounts(CanonicalDocument):
    """One book's whole AutoCount chart of accounts -> CRM ``gl_accounts``
    (contract 2.20). The CRM upserts by (company, account_no) and flags an
    account missing from a later record, so a deleted account is a resend
    without it. GLMast has no change time: ``source_modified_at`` is the read
    time. The CRM's own marking (which accounts count as sales) is never sent."""

    entity_type: str = ENTITY_GL_ACCOUNTS

    read_at: datetime = Field(default_factory=_now_utc)
    lines: List[CanonicalGlAccount] = Field(default_factory=list)

    CONTRACT_1_STRIPS_LINES: ClassVar[bool] = False

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = ("source_ref",)
    UNMAPPED_FIELDS: ClassVar[Tuple[str, ...]] = ("source_ref", "read_at")

    @model_validator(mode="after")
    def _every_account_once(self) -> "CanonicalGlAccounts":
        """Contract 2.20: ``account_no`` is unique within the record (after the
        trim); named here, the query is operator-editable."""
        seen = set()
        for line in self.lines:
            if line.account_no in seen:
                raise ValueError(f"account {line.account_no} is listed more than once")
            seen.add(line.account_no)
        return self

    def sink_payload(self, *, contract_version: int = 1, **_: Any) -> Dict[str, Any]:
        return {
            "source_ref": self.source_ref,
            "source_modified_at": self.read_at.astimezone(MYT).isoformat(),
            "accounts": [line.sink_payload() for line in self.lines],
        }
