"""Field-mapping CATALOGS for the mapping editor (plan 15 §2, AC-15-40..43).

Two per-entity, code-side tables that the mapping editor reads:

* ``SORENTO_FIELDS`` - the Sorento fields an operator may target. This is the
  entity's canonical **sink** field set (``CanonicalSupplier/Customer.SINK_FIELDS``)
  MINUS ``source_ref``: ``source_ref`` is *identity*, minted by the profile's
  ``company_qualified_identity`` and never a mapping row (masters.py), so offering
  it as a mappable target would violate foolproof-UI (an option that cannot act).
  Each field carries a ``required`` flag - this is the set the guard admits
  (AC-15-42) and the picker offers, and nothing else.

* ``AC_SOURCE_FIELDS`` - the known AutoCount source paths for the entity, seeded
  from the entity's ``DEFAULT_MAPPINGS`` source paths plus the observed live
  top-level ``Creditor``/``Debtor`` keys and the ``Data.0.*`` nested keys
  (masters.py). Discoverability only: a free dotted path is still allowed on
  write (AC-15-43), so this is a starter list, not a whitelist.

    !!  REQUIRED SET - cited from SOURCE, not invented.  !!
Sorento's ``app/schemas/canonical_masters.py`` marks ``code`` and ``name`` as
required (``Field(...)`` with no default) on BOTH ``CanonicalSupplier`` and
``CanonicalCustomer``; ``is_active`` defaults to ``True`` there. We ADD
``is_active`` to the required set deliberately (masters.py): an unmapped active
flag falls through to the consumer's ``is_active: bool = True`` default and can
silently activate a blacklisted supplier or deactivate a live one - the exact
failure the module's default mapping makes ``is_required=True`` to prevent. So
"required" here = ``{code, name, is_active}`` ("code, name at least", plan §2).
``source_ref`` is required in Sorento too, but it is minted (see above) and is
therefore excluded from the mappable set entirely rather than shown as a
required-but-unmappable target.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .canonical.grn import ENTITY_GOODS_RECEIVED_NOTE
from .canonical.masters import (
    ENTITY_BRAND,
    ENTITY_BRANCH,
    ENTITY_CUSTOMER,
    ENTITY_ITEM_CLASS,
    ENTITY_PAYMENT_TERM,
    ENTITY_PRODUCT,
    ENTITY_PRODUCT_CATEGORY,
    ENTITY_SALES_AGENT,
    ENTITY_USER,
    ENTITY_STOCK_BALANCE,
    ENTITY_SUPPLIER,
    ENTITY_UNIT_OF_MEASURE,
    ENTITY_WAREHOUSE,
    CanonicalBrand,
    CanonicalBranch,
    CanonicalItemClass,
    CanonicalPaymentTerm,
    CanonicalCustomer,
    CanonicalProduct,
    CanonicalProductCategory,
    CanonicalSalesAgent,
    CanonicalUser,
    CanonicalStockBalance,
    CanonicalSupplier,
    CanonicalUnitOfMeasure,
    CanonicalWarehouse,
)
from .canonical.documents import (
    ENTITY_PURCHASE_ORDER,
    ENTITY_SALES_ORDER,
    ENTITY_SHIPPING_ORDER,
    LINE_LINKAGE_INPUT_FIELDS,
    CanonicalPurchaseOrder,
    CanonicalPurchaseOrderLine,
    CanonicalSalesOrder,
    CanonicalSalesOrderLine,
    CanonicalShippingOrder,
    CanonicalShippingOrderLine,
    LINKED_DOCUMENT_LINE_MODELS,
    LINKED_DOCUMENT_MODELS,
    BILLING_DOCUMENT_MODELS,
    ENTITY_AR_OUTSTANDING,
    CanonicalArOutstanding,
    ENTITY_AR_DOCUMENTS,
    ENTITY_RECEIVABLE_ACCOUNTS,
    CanonicalReceivableAccount,
    ENTITY_AR_KNOCKOFFS,
    ENTITY_GL_ACCOUNTS,
    ENTITY_GL_JOURNAL_LINES,
    CanonicalBillingDocument,
    CanonicalArDocument,
    CanonicalBillingDocumentLine,
)

# Identity is minted, never mapped (masters.py) - so it is not a mappable target.
_MINTED_FIELDS = ("source_ref",)

# From Sorento's canonical_masters.py (code, name) + masters.py (is_active).
_REQUIRED_MASTER_FIELDS = frozenset({"code", "name", "is_active"})

# sprint-5/10 S5b - `stock_balance` is not a `CanonicalMaster` (its own
# docstring explains why), so it gets its own required set rather than the
# code/name/is_active one above, which it does not declare at all.
_REQUIRED_STOCK_FIELDS = frozenset({"item_code", "location_code", "qty"})

# sprint-5/14 section 11 - `branch` is a `CanonicalMaster` but its identity pair
# (AccNo, BranchCode) is what is required, not code/name/is_active.
_REQUIRED_BRANCH_FIELDS = frozenset({"acc_no", "code"})

# AUTOCOUNT-USERS-SS - only the login (identity) and the active flag; a user
# with a blank name must still arrive.
_REQUIRED_USER_FIELDS = frozenset({"login", "is_active"})

# Sorento's canonical_documents.py marks `so_number`/`po_number` and `status`
# required (plan 22 S5, Appendix A6 item 2/3) - the mapping editor's Sorento
# picker must say so for a document exactly like it already does for a master.
_REQUIRED_DOCUMENT_FIELDS: Dict[str, frozenset] = {
    ENTITY_SALES_ORDER: frozenset({"so_number", "status"}),
    ENTITY_PURCHASE_ORDER: frozenset({"po_number", "status"}),
    ENTITY_SHIPPING_ORDER: frozenset({"spo_number", "status"}),
}

# sprint-5/02 (addendum §1, AC-02-14) - the customer/supplier's CODE+NAME
# fallback fields, offered as mappable header targets alongside the ref
# fields so an operator can fill Sorento's back-create ladder even when the
# SQL login exposes only the document tables (no master task at all).
#
#     !!  DERIVED FROM THE CANONICAL CLASS - NEVER HAND-TYPED AGAIN.  !!
# fix/spo-container-catalog (prod finding, PR #59 deployed): a hand-typed
# copy of `CanonicalShippingOrder.FALLBACK_FIELDS` drifted the moment
# `container_number` was added to the model but not here - the Mapping tab
# projected the backfilled `Ref -> container_number` row as "Not delivered
# to Sorento" and the next save DELETED it (`delete_unknown`), with the PUT
# guard then refusing to let the operator re-add it. Reading straight off
# each canonical class's own `FALLBACK_FIELDS` makes that class of drift
# STRUCTURALLY IMPOSSIBLE from here on - there is no second copy left to
# fall out of sync, so a future field added there reaches the catalog
# automatically, with nothing here to go stale.
# `test_header_catalog_equals_the_canonical_wire_set_minus_minted_identity`
# cannot catch a header drift any more (there is none left to catch); its
# remaining job is guarding `_MINTED_FIELDS` (`source_ref` must stay
# excluded from the mappable set). The drift-catching job moved to the LINE
# pin below - `_LINE_FALLBACK_FIELDS` stays hand-typed on purpose, so
# `test_line_catalog_equals_the_canonical_line_wire_set_minus_engine_derived`
# is the one that still goes red if a line model and this catalog disagree.
_SO_FALLBACK_FIELDS: Tuple[str, ...] = CanonicalSalesOrder.FALLBACK_FIELDS
_PO_FALLBACK_FIELDS: Tuple[str, ...] = CanonicalPurchaseOrder.FALLBACK_FIELDS
_SPO_FALLBACK_FIELDS: Tuple[str, ...] = CanonicalShippingOrder.FALLBACK_FIELDS

# The line-scope equivalent (addendum §1): a line's own product/warehouse
# code+name fallbacks + `line_number` (AutoCount `Seq`, addendum §9) - real
# `CanonicalDocumentLine` fields since S3, contract-version-2-gated at push.
#
# NOT derived from `CanonicalPurchaseOrderLine`/`CanonicalShippingOrderLine`.
# `FALLBACK_FIELDS` the way the header tuples above are - `FALLBACK_FIELDS`
# also carries the three ENGINE-MINTED linkage fields (`from_so_line_ref`,
# `from_so_external`, `from_po_line_ref`), which the ESB composes itself
# post-mapping (`mapping.py`) and can never be an operator-mapped target (nor can
# plan 57's `replaces_line_ref`, minted by the write flow from an operation's replaced map) -
# the legitimate, permanent gap between a line model's wire set and this
# picker, pinned explicitly by
# `test_line_catalog_equals_the_canonical_line_wire_set_minus_engine_derived`
# (sprint-5/06, AC-06-10).
_LINE_FALLBACK_FIELDS: Tuple[str, ...] = (
    "product_code", "product_name", "warehouse_code", "line_number",
)

# FULFIL-SO-REMARK - line wire fields offered only when the entity's own line
# model declares them (read off the model). SS-FURTHER-DESC-SEND adds
# `further_description_rtf`, which SO and PO declare and SPO does not.
_LINE_REMARK_FIELDS: Tuple[str, ...] = ("line_remark", "section_heading", "further_description_rtf")

# sprint-5/06 (AC-06-10) - the two DIRECTLY-mapped linkage wire fields
# (`from_so_numbers`, `from_po_number`; never minted). Offered ONLY when the
# entity's own line model declares them (PO/SPO; SO declares neither) - the
# SAME "read straight off the model" rule `_line_fields` below applies to
# the eight input fields, so this can never drift from the model either.
_LINE_LINKAGE_DIRECT_WIRE_FIELDS: Tuple[str, ...] = ("from_so_numbers", "from_po_number")


# sprint-5/02 (AC-02-02/03) - a document's LINE fields are now first-class,
# operator-editable mapping rows (the fixed column-name convention is gone).
# `source_ref` is a mappable LINE target (unlike a header's, which is
# MINTED) - a line's bare key column IS what the operator maps.
_REQUIRED_LINE_FIELDS: Dict[str, frozenset] = {
    ENTITY_SALES_ORDER: frozenset({"source_ref", "product_ref", "qty_ordered"}),
    ENTITY_PURCHASE_ORDER: frozenset({"source_ref", "product_ref", "qty_ordered"}),
    ENTITY_SHIPPING_ORDER: frozenset({"source_ref", "product_ref", "qty_ordered"}),
}


@dataclass(frozen=True)
class SorentoFieldDef:
    """One accepted Sorento target: its canonical/Sorento name + required-ness.

    For masters/documents the canonical field name IS the Sorento-facing name,
    so this single value serves both the wire label and the storage key.
    """

    field: str
    required: bool


def _accepted(
    sink_fields: Tuple[str, ...], required: frozenset = _REQUIRED_MASTER_FIELDS
) -> Tuple[SorentoFieldDef, ...]:
    return tuple(
        SorentoFieldDef(field=name, required=name in required)
        for name in sink_fields
        if name not in _MINTED_FIELDS
    )


def _accepted_line(
    sink_fields: Tuple[str, ...], required: frozenset
) -> Tuple[SorentoFieldDef, ...]:
    """Like ``_accepted``, but WITHOUT the ``_MINTED_FIELDS`` filter - a
    line's ``source_ref`` (the bare DtlKey-equivalent) is a real, operator-
    mapped target (sprint-5/02, AC-02-02), unlike a header's, which is minted
    from identity and therefore excluded."""
    return tuple(
        SorentoFieldDef(field=name, required=name in required) for name in sink_fields
    )


def _line_fields(line_model, required: frozenset) -> Tuple[SorentoFieldDef, ...]:
    """sprint-5/06 (AC-06-10) - a line's accepted set PLUS whichever of the
    eight line-linkage INPUT fields the entity's OWN line model declares
    (all eight for PO/SPO; none for SO, which declares none of them) - read
    straight off the model, never a second hand-typed per-entity copy that
    could drift."""
    declared_input = tuple(
        name for name in LINE_LINKAGE_INPUT_FIELDS if name in line_model.model_fields
    )
    declared_direct_wire = tuple(
        name for name in _LINE_LINKAGE_DIRECT_WIRE_FIELDS if name in line_model.model_fields
    )
    declared_remark = tuple(
        name for name in _LINE_REMARK_FIELDS if name in line_model.model_fields
    )
    return _accepted_line(
        line_model.SINK_FIELDS + _LINE_FALLBACK_FIELDS + declared_remark
        + declared_direct_wire + declared_input,
        required,
    )


# ── Sorento accepted-field catalogs (AC-15-42) ────────────────────────────────
SORENTO_FIELDS: Dict[str, Tuple[SorentoFieldDef, ...]] = {
    ENTITY_SUPPLIER: _accepted(CanonicalSupplier.SINK_FIELDS),
    ENTITY_CUSTOMER: _accepted(CanonicalCustomer.SINK_FIELDS),
    # GRN is a document (lines nested), not a master sink - it has no accepted
    # master-field set, so the mapping editor's Sorento picker is empty for it.
    ENTITY_GOODS_RECEIVED_NOTE: (),
    # Plan 22 S4 masters fan-out (AC-22-23) - without an entry here the PUT
    # mapping guard's `accepted_field_names` is empty and EVERY row a database
    # task's Mapping tab tries to save 422s "not a Sorento field accepted for
    # <entity>" (the accepted set is entity-agnostic code, DB-source or not).
    ENTITY_PRODUCT_CATEGORY: _accepted(CanonicalProductCategory.SINK_FIELDS),
    ENTITY_UNIT_OF_MEASURE: _accepted(CanonicalUnitOfMeasure.SINK_FIELDS),
    ENTITY_WAREHOUSE: _accepted(CanonicalWarehouse.SINK_FIELDS),
    ENTITY_PRODUCT: _accepted(CanonicalProduct.SINK_FIELDS),
    ENTITY_SALES_AGENT: _accepted(CanonicalSalesAgent.SINK_FIELDS),
    # AUTOCOUNT-USERS-SS - `system` is a constant, never a mapping target.
    ENTITY_USER: _accepted(
        tuple(name for name in CanonicalUser.SINK_FIELDS if name != "system"),
        _REQUIRED_USER_FIELDS,
    ),
    # sprint-5/10 S5b (AC-10-39) - pull-only, own required set (no
    # code/name/is_active - see `CanonicalStockBalance`'s own docstring).
    ENTITY_STOCK_BALANCE: _accepted(CanonicalStockBalance.SINK_FIELDS, _REQUIRED_STOCK_FIELDS),
    # sprint-5/08 (AC-08-31) round-9 fix (user-found defect) - without this
    # entry `accepted_fields("brand")` is empty exactly like the masters
    # fan-out gap above once was: every brand mapping row projects as "Not
    # delivered to Sorento" and the PUT guard's `accepted_field_names`
    # admits nothing, so the Mapping tab shows "No deliverable fields mapped
    # yet." even with real rows saved.
    ENTITY_BRAND: _accepted(CanonicalBrand.SINK_FIELDS),
    # Plan 37 - the brand shape.
    ENTITY_ITEM_CLASS: _accepted(CanonicalItemClass.SINK_FIELDS),
    # Plan 60 - the item class shape; `code` (DisplayTerm) is required.
    ENTITY_PAYMENT_TERM: _accepted(CanonicalPaymentTerm.SINK_FIELDS, ("code",)),
    # sprint-5/14 section 11 (D24) - `acc_no` + `code` (the row's identity pair)
    # are required; `name` is optional; `source_ref`/`source_record` are never
    # mapping targets.
    ENTITY_BRANCH: _accepted(CanonicalBranch.SINK_FIELDS, _REQUIRED_BRANCH_FIELDS),
    # Plan 22 S5 (AC-22-24) - HEADER fields. sprint-5/02 (AC-02-02) adds the
    # LINE catalog below (``SORENTO_LINE_FIELDS``) - a document's lines are
    # now first-class operator-editable rows, not a fixed column-name
    # convention. The fallback code/name fields (addendum §1, AC-02-14) are
    # appended here too.
    ENTITY_SALES_ORDER: _accepted(
        CanonicalSalesOrder.SINK_FIELDS + _SO_FALLBACK_FIELDS
        + CanonicalSalesOrder.DELIVERY_BRANCH_FIELDS
        + CanonicalSalesOrder.MODIFIED_BY_SOURCE_FIELDS,
        _REQUIRED_DOCUMENT_FIELDS[ENTITY_SALES_ORDER],
    ),
    ENTITY_PURCHASE_ORDER: _accepted(
        CanonicalPurchaseOrder.SINK_FIELDS + _PO_FALLBACK_FIELDS,
        _REQUIRED_DOCUMENT_FIELDS[ENTITY_PURCHASE_ORDER],
    ),
    ENTITY_SHIPPING_ORDER: _accepted(
        CanonicalShippingOrder.SINK_FIELDS + _SPO_FALLBACK_FIELDS,
        _REQUIRED_DOCUMENT_FIELDS[ENTITY_SHIPPING_ORDER],
    ),
}

# ── LINE catalog (sprint-5/02, AC-02-02/03) ───────────────────────────────────
# A document's line fields, mirroring ``SORENTO_FIELDS`` above but for
# ``scope='line'`` rows. ``source_ref``/``product_ref``/``qty_ordered`` are
# required the moment ANY line row is saved (addendum §3's fixed line shape).
SORENTO_LINE_FIELDS: Dict[str, Tuple[SorentoFieldDef, ...]] = {
    ENTITY_SALES_ORDER: _line_fields(
        CanonicalSalesOrderLine, _REQUIRED_LINE_FIELDS[ENTITY_SALES_ORDER],
    ),
    ENTITY_PURCHASE_ORDER: _line_fields(
        CanonicalPurchaseOrderLine, _REQUIRED_LINE_FIELDS[ENTITY_PURCHASE_ORDER],
    ),
    ENTITY_SHIPPING_ORDER: _line_fields(
        CanonicalShippingOrderLine, _REQUIRED_LINE_FIELDS[ENTITY_SHIPPING_ORDER],
    ),
}


# ── AC-CANCEL-PULL - linked documents (contract 2.8) ──────────────────────────
# Read straight off each canonical class's own SINK_FIELDS (the drift lesson
# above): these four have no v1/v2 fallback split - every wire field is a
# mappable target. Header `doc_no` is required; a line needs its key, the
# item code and the quantity (a line with neither is not a real document line;
# see `presets.py` for the `FromDocDtlKey` facts - the CRM owns linking, owner
# rule: exact links only). `product_ref` is NOT required: an unresolved item
# master must not quarantine a line whose item code is still on the wire.
_REQUIRED_LINKED_HEADER_FIELDS = frozenset({"doc_no"})
_REQUIRED_LINKED_LINE_FIELDS = frozenset({"source_ref", "product_code", "qty"})

for _entity_type, _model in LINKED_DOCUMENT_MODELS.items():
    SORENTO_FIELDS[_entity_type] = _accepted(_model.SINK_FIELDS, _REQUIRED_LINKED_HEADER_FIELDS)
    SORENTO_LINE_FIELDS[_entity_type] = _accepted_line(
        LINKED_DOCUMENT_LINE_MODELS[_entity_type].SINK_FIELDS, _REQUIRED_LINKED_LINE_FIELDS,
    )
del _entity_type, _model


# ── Plan 32 - billing documents (2.6) + AR outstanding (2.10) ─────────────────
# Header required = the contract's own required set (minus the minted /
# fixed `source_ref` and `document_type`). A billing line needs only its key:
# `quantity` is required by the CRM, but a charge line may carry a NULL `Qty`
# (REF gotcha 1) - the CRM names it, the ESB does not invent a value. The link
# INPUTS are mappable; the minted `from_line_ref` is not. SS-PACKAGE-LINES:
# `line_type` is mappable, `parent_line_ref` is minted from the
# `parent_dtl_key` input (a LINK_INPUT_FIELDS entry). SS-ACCOUNT-NO:
# `account_no` (the line's `AccNo`) is mappable, never required.
_REQUIRED_BILLING_HEADER_FIELDS = frozenset({
    "doc_no", "doc_date", "status", "net_total", "tax_total", "total", "local_net_total",
})
_REQUIRED_BILLING_LINE_FIELDS = frozenset({"source_ref"})
_BILLING_HEADER_TARGETS = tuple(
    name for name in (
        CanonicalBillingDocument.SINK_FIELDS + CanonicalBillingDocument.DELIVERY_BRANCH_FIELDS
        + CanonicalBillingDocument.EINVOICE_FIELDS
    )
    if name not in CanonicalBillingDocument.UNMAPPED_FIELDS
)
_BILLING_LINE_TARGETS = tuple(
    name for name in (
        CanonicalBillingDocumentLine.SINK_FIELDS
        + CanonicalBillingDocumentLine.PACKAGE_FIELDS
        + CanonicalBillingDocumentLine.ACCOUNT_FIELDS
    )
    if name not in ("from_line_ref", "parent_line_ref")
) + CanonicalBillingDocumentLine.LINK_INPUT_FIELDS

for _entity_type in BILLING_DOCUMENT_MODELS:
    SORENTO_FIELDS[_entity_type] = _accepted(_BILLING_HEADER_TARGETS, _REQUIRED_BILLING_HEADER_FIELDS)
    SORENTO_LINE_FIELDS[_entity_type] = _accepted_line(
        _BILLING_LINE_TARGETS, _REQUIRED_BILLING_LINE_FIELDS,
    )
del _entity_type

# An AR item's `source_ref` is minted from `ar_doc_type` + `ar_doc_key`;
# `as_of` is stamped at mapping time.
SORENTO_FIELDS[ENTITY_AR_OUTSTANDING] = _accepted(
    tuple(
        name for name in CanonicalArOutstanding.SINK_FIELDS
        if name not in CanonicalArOutstanding.UNMAPPED_FIELDS
    ),
    frozenset({"customer_ref", "total_outstanding"}),
)
SORENTO_LINE_FIELDS[ENTITY_AR_OUTSTANDING] = _accepted_line(
    ("ar_doc_type", "ar_doc_key", "outstanding", "due_date"),
    frozenset({"ar_doc_type", "ar_doc_key", "outstanding"}),
)

# SS-AR-KNOCKOFFS - the record's `source_ref` is minted from the `DocRef` key
# and `as_of` is stamped at mapping time; `doc_no` is display only (never on
# the wire). A line's `source_ref` is its paying document (`PAY|CN:{DocKey}`),
# identity only.
SORENTO_FIELDS[ENTITY_AR_KNOCKOFFS] = _accepted(
    ("doc_no", "gross_total", "outstanding", "cancelled"),
    frozenset({"gross_total", "outstanding", "cancelled"}),
)
SORENTO_LINE_FIELDS[ENTITY_AR_KNOCKOFFS] = _accepted_line(
    ("source_ref", "kind", "doc_no", "doc_date", "amount"),
    frozenset({"kind", "doc_no", "doc_date", "amount"}),
)

# SS-RECEIVABLE-FEED - `source_ref` is minted from the debtor's key. A line is a
# document, a match or a cheque (`line_type`).
SORENTO_FIELDS[ENTITY_RECEIVABLE_ACCOUNTS] = _accepted(
    CanonicalReceivableAccount.SINK_FIELDS, frozenset({"customer_code", "opening_balance"}),
)
SORENTO_LINE_FIELDS[ENTITY_RECEIVABLE_ACCOUNTS] = _accepted_line(
    ("source_ref", "line_type", "doc_type", "doc_key", "doc_no", "doc_date", "description", "amount",
     "currency_code", "outstanding", "refund_amount", "target_type", "target_key", "target_date",
     "target_number", "target_salesperson_code", "discount", "cheque_no", "returned", "returned_on"),
    frozenset({"source_ref", "line_type", "doc_type", "doc_key", "amount"}),
)

# AR-DOCS-FEED-SS - `source_ref` is minted from the `DocRef` key and `as_of` is
# stamped at mapping time. A line is a payment line or a match (`line_type`);
# the record refuses a row missing what its type needs, by name.
SORENTO_FIELDS[ENTITY_AR_DOCUMENTS] = _accepted(
    tuple(
        name for name in CanonicalArDocument.SINK_FIELDS
        if name not in CanonicalArDocument.UNMAPPED_FIELDS
    ),
    frozenset({
        "kind", "doc_no", "doc_date", "debtor_code", "cancelled", "debit", "credit", "unapplied",
    }),
)
SORENTO_LINE_FIELDS[ENTITY_AR_DOCUMENTS] = _accepted_line(
    ("source_ref", "line_type", "line_ref", "amount", "cheque_no", "post_dated_on",
     "returned_on", "returned", "target_key", "target_kind", "target_doc_no", "target_date",
     "target_agent_code", "matched_on", "cash", "discount"),
    frozenset({"source_ref", "line_type", "line_ref"}),
)

# SS-GL-JOURNALS - the record's `source_ref` is minted from the `Period` key
# (`{db}:JE:{YYYY-MM}`); a line's `source_ref` is `{SourceKey}:{GLDtlKey}`,
# scoped to `{db}:JE:` by the engine (contract 2.19).
SORENTO_FIELDS[ENTITY_GL_JOURNAL_LINES] = _accepted(
    ("period", "source_modified_at", "account_prefixes", "note_account_prefixes"),
    frozenset({"period", "account_prefixes"}),
)
SORENTO_LINE_FIELDS[ENTITY_GL_JOURNAL_LINES] = _accepted_line(
    ("source_ref", "journal_no", "trans_date", "account_no", "description", "amount", "source_type",
     "debtor_code", "agent_code", "ko_amount", "ko_total"),
    frozenset({"source_ref", "journal_no", "trans_date", "account_no", "amount"}),
)

# GL-ACCOUNTS-SS - the record's `source_ref` is minted from the `Book` key
# (`{db}:GL`) and its change time is the read time: no header field to map.
# A line's `source_ref` is the account number, scoped to `{db}:GL:` by the
# engine; identity only, never on the wire (contract 2.20).
SORENTO_FIELDS[ENTITY_GL_ACCOUNTS] = _accepted((), frozenset())
SORENTO_LINE_FIELDS[ENTITY_GL_ACCOUNTS] = _accepted_line(
    ("source_ref", "account_no", "name", "account_type", "parent_account_no"),
    frozenset({"source_ref", "account_no", "name", "account_type"}),
)


# ── AutoCount source-field catalogs (AC-15-43) ────────────────────────────────
# Masters are flat but nest the real DB row under ``Data[0]`` (masters.py), so
# both levels are addressable. This is a discoverability starter list - a free
# dotted path is still accepted on write.
_MASTER_COMMON_SOURCES: Tuple[str, ...] = (
    "AccNo",
    "CompanyName",
    "EmailAddress",
    "IsActive",
    "RegisterNo",
    "TaxRegistrationNo",
    "Data.0.AutoKey",
    "Data.0.LastModified",
    "Data.0.Guid",
)

AC_SOURCE_FIELDS: Dict[str, Tuple[str, ...]] = {
    ENTITY_SUPPLIER: _MASTER_COMMON_SOURCES,
    ENTITY_CUSTOMER: _MASTER_COMMON_SOURCES + (
        "Mobile", "TIN", "SalesAgent", "DebtorType", "DisplayTerm", "AreaCode", "CreditLimit", "OverdueLimit",
    ),
}


def accepted_fields(entity_type: str) -> Tuple[SorentoFieldDef, ...]:
    """The Sorento fields an operator may target for ``entity_type`` (may be
    empty for a non-master entity)."""
    return SORENTO_FIELDS.get(entity_type, ())


def accepted_field_names(entity_type: str) -> frozenset:
    """The accepted-field NAME set - what the PUT guard admits (AC-15-42)."""
    return frozenset(defn.field for defn in accepted_fields(entity_type))


def required_field_names(entity_type: str) -> frozenset:
    return frozenset(
        defn.field for defn in accepted_fields(entity_type) if defn.required
    )


def line_accepted_fields(entity_type: str) -> Tuple[SorentoFieldDef, ...]:
    """The Sorento LINE fields an operator may target (sprint-5/02, AC-02-02) -
    empty for a non-document entity (master/GRN have no line scope at all)."""
    return SORENTO_LINE_FIELDS.get(entity_type, ())


def line_accepted_field_names(entity_type: str) -> frozenset:
    return frozenset(defn.field for defn in line_accepted_fields(entity_type))


def line_required_field_names(entity_type: str) -> frozenset:
    return frozenset(
        defn.field for defn in line_accepted_fields(entity_type) if defn.required
    )


def ac_source_fields(entity_type: str) -> Tuple[str, ...]:
    """Known AutoCount source paths for ``entity_type`` - a discovery aid; a free
    dotted path is still allowed on write (AC-15-43)."""
    # Fall back to the entity's default-mapping source paths so a GRN (or any
    # entity absent from the master catalog) still offers its real source fields.
    if entity_type in AC_SOURCE_FIELDS:
        return AC_SOURCE_FIELDS[entity_type]
    from .mapping import DEFAULT_MAPPINGS

    seen: List[str] = []
    for row in DEFAULT_MAPPINGS.get(entity_type, ()):  # type: ignore[union-attr]
        if row.source_path not in seen:
            seen.append(row.source_path)
    return tuple(seen)


def sorento_field_for(
    entity_type: str, canonical_field: str, scope: str = "header"
) -> Optional[str]:
    """The Sorento-facing name for a stored ``canonical_field``, or ``None`` when
    the field is not delivered to Sorento (identity/provenance like
    ``last_modified``, or an ``extras`` key) - projected as non-delivered
    (plan §2).

    ``scope`` (sprint-5/02 S2 bugfix, caught in S3 live-verify) - a LINE row's
    canonical field (``source_ref``/``product_ref``/...) never appears in the
    HEADER accepted-field set, so a scope-blind lookup always returned
    ``None`` for every line mapping and the Mapping tab's "Line fields" table
    showed "No deliverable fields mapped yet" even when properly configured.
    Checks the matching scope's accepted-field set instead."""
    names = line_accepted_field_names(entity_type) if scope == "line" else accepted_field_names(
        entity_type
    )
    return canonical_field if canonical_field in names else None
