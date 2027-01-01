"""Canonical master shapes - Supplier (Creditor) and Customer (Debtor).

    !!  THESE ARE A STRICT SUBSET OF SORENTO'S OWN SCHEMAS, READ FROM SOURCE.  !!
    !!  `app/schemas/canonical_masters.py` sets ``extra="forbid"``, so a field  !!
    !!  we invent is a hard PER-RECORD REJECTION - not a warning, not a drop.   !!

Two rules decided which fields exist here, and both are the opposite of the
obvious "map everything" instinct:

1. **Payment terms are absent on purpose** (AC-14-12). AutoCount supplies
   ``DisplayTerm`` as a CODE (``"C.O.D."``), not a number of days, and Sorento's
   ``_supplier_columns`` raises ``MissingReference`` on ``payment_terms_code``
   **unconditionally** - it performs no lookup at all until their Phase D. Any
   value we sent would make the record permanently ``retryable`` and build an
   undrainable queue. So no field, and no code→days mapping invented anywhere.

2. **Supplier address fields are absent on purpose** (AC-14-13). Sorento's
   ``CanonicalSupplier`` *accepts* ``contact_name``/``address_line1``/``city``/…
   but ``_supplier_columns`` writes none of them. Sending them would have us
   report an operator that seven address fields synced when Sorento silently
   discarded all seven. That is the exact failure Sorento's canonical layer says
   it exists to prevent ("a field the ESB believed it sent and Sorento silently
   dropped is the worst kind of mapping bug") - we must not re-create it from
   the other side by reporting success.

``source_ref`` is **company-qualified** (AC-14-10): ``"{DatabaseName}:{AutoKey}"``.
``AutoKey`` is a per-company primary key, so ``AutoKey=1`` exists in EVERY
AutoCount company, while Sorento's uniqueness is
``(source_system, entity_type, source_ref)`` with **no company dimension**. An
unqualified ref therefore collides the moment a tenant connects a second company.
It is minted in the canonical shape (``mapping.company_qualified_identity``), not
at push time, so staging, the diff and the eventual push all key on one string.

Not ``Guid`` (Debtor rows carry one, Creditor rows do not) and not ``AccNo``
(a business code an operator can renumber - correlating on it would orphan the
Sorento row and duplicate the record on the next sync).
"""
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar, Dict, List, Optional, Tuple

from pydantic import Field, field_serializer, field_validator

from .base import SOURCE_SYSTEM, CanonicalRecord

ENTITY_SUPPLIER = "supplier"
ENTITY_CUSTOMER = "customer"

# Plan 22 S4 (AC-22-23) - masters fan-out. Every one of these is DB-source
# ONLY (no confirmed AutoCount API payload backs them, unlike GRN/supplier/
# customer - see ``services/company_service.py``'s ``SEEDED_ENTITIES`` guard),
# and all five live in THIS leaf module for the same reason ``ENTITY_SALES_AGENT``
# already did: it is the one place BOTH ``mapping.py`` (``ENTITY_PROFILES``,
# ``UNQUALIFIED_REF_ENTITIES``) and ``services/etl_service.py`` (the entity
# catalogue) import from without a cycle - ``mapping.py`` ->
# ``services/etl_service.py`` would cycle back through
# ``services/company_service.py`` -> ``mapping.py``.
ENTITY_PRODUCT_CATEGORY = "product_category"
ENTITY_UNIT_OF_MEASURE = "unit_of_measure"
ENTITY_WAREHOUSE = "warehouse"
ENTITY_PRODUCT = "product"
# sprint-5/08 (AC-08-31) - the open REST API's ItemBrand lookup. Lives here
# for the same no-import-cycle reason as its five siblings above.
ENTITY_BRAND = "brand"
# Plan 37 (ITEM-CLASS-SS, CRM contract 2.11) - the open REST API's ItemClass
# list. Lives here for the same no-import-cycle reason as its siblings above.
ENTITY_ITEM_CLASS = "item_class"
# Plan 60 (SS-PAYMENT-TERMS, CRM contract 2.14) - AutoCount's Terms master
# read from the open REST API. Lives here for the same no-import-cycle reason
# as its siblings above.
ENTITY_PAYMENT_TERM = "payment_term"
# sprint-5/14 section 11 (D23) - the open REST API's `branchbypage` address
# records, a regular HTTP master entity (formerly a doc feed). Lives here for
# the same no-import-cycle reason as its siblings above.
ENTITY_BRANCH = "branch"
# Sales agent DID start as a plain flat DB-extract entity with no canonical
# dataclass (S2/S3); S4 gives it one (``CanonicalSalesAgent`` below) now that
# it actually pushes to Sorento (Appendix A6 §6/A8).
ENTITY_SALES_AGENT = "sales_agent"
# AUTOCOUNT-USERS-SS - AutoCount's `Users` table (the people who sign in to a
# book). `sql_db` only. Lives here for the same no-import-cycle reason.
ENTITY_USER = "external_user"
# sprint-5/10 S5b (AC-10-39) - the human-invoked PULL-ONLY entity (D4/D5): a
# reduced (item, location) balance row, never a Sorento PUSH target today
# (no ``sinks_sorento._ENTITY_PATH`` entry - see ``CanonicalStockBalance``'s
# own docstring for why it lives outside the ``CanonicalMaster`` hierarchy).
# Lives here for the same no-import-cycle reason as its siblings above.
ENTITY_STOCK_BALANCE = "stock_balance"

# The vendor entity names in the URL grammar: POST /api/{Entity}/Get{Entity}.
VENDOR_ENTITY_SUPPLIER = "Creditor"
VENDOR_ENTITY_CUSTOMER = "Debtor"

# Where the real DB row hides. A master response nests it one level down, so a
# mapping row's path is ``Data.0.AutoKey`` - NOT ``AutoKey``.
#
# Deliberately NOT flattened into the parent: BOTH levels carry unique fields
# (top: ``EmailAddress``/``RegisterNo``/``TaxRegistrationNo``/``UDF``;
# ``Data[0]``: ``AutoKey``/``LastModified``/``Guid``) AND overlapping ones
# (``AccNo``/``CompanyName``/``IsActive``/``CreditLimit``). Flattening would need
# an invisible precedence rule for the overlaps; explicit paths keep the source
# visible to the operator, which is the entire point of data-driven mapping.
VENDOR_DATA_KEY = "Data"
VENDOR_AUTOKEY_PATH = "Data.0.AutoKey"
VENDOR_LAST_MODIFIED_PATH = "Data.0.LastModified"


# Plan 60 - the customer ``payment_terms_code`` field gate (CRM #2305).
CUSTOMER_PAYMENT_TERMS_MIN_CONTRACT = (2, 14)
# AR-CREDIT-LIMIT-SS - the customer ``credit_limit`` / ``overdue_limit`` gate.
CUSTOMER_LIMITS_MIN_CONTRACT = (2, 25)
_NOT_A_PUSH: Any = object()


def _advertises(advertised: Any, minimum: Tuple[int, int]) -> bool:
    """True when the consumer's advertised contract is KNOWN and >= ``minimum``.
    (major, minor) integers, never a float compare (2.9 would beat 2.14);
    the same duck-typed read as ``documents.advertises_package_lines``, so
    this leaf module never imports the sink."""
    if advertised is None:
        return False
    major, minor = getattr(advertised, "major", None), getattr(advertised, "minor", None)
    if major is None or minor is None:
        return False
    return (int(major), int(minor)) >= minimum


def advertises_customer_payment_terms(advertised: Any) -> bool:
    return _advertises(advertised, CUSTOMER_PAYMENT_TERMS_MIN_CONTRACT)


def advertises_customer_limits(advertised: Any) -> bool:
    return _advertises(advertised, CUSTOMER_LIMITS_MIN_CONTRACT)


class CanonicalMaster(CanonicalRecord):
    """Shared master provenance.

    ``last_modified`` is carried for staging, diffing and the watermark - it is
    NOT a Sorento field and is excluded from ``sink_payload`` below.

    ``code``/``name`` carry the SAME length bounds as Sorento's own
    ``CanonicalProductCategory``/``CanonicalUnitOfMeasure``/…
    (``sorento_crm/.../app/schemas/canonical_masters.py`` - copied verbatim,
    plan 22 S4 review S3): a value that would 422 there must fail HERE, at
    mapping/preview time (``mapping.map_document`` already turns a pydantic
    ``ValidationError`` into a per-field ``mapped.errors`` entry - see the
    ``record_model(**header)`` guard), not arrive as a surprise push-time
    quarantine an operator has no field-level explanation for.
    """

    source_doc_no: Optional[str] = None
    code: Optional[str] = Field(None, max_length=100)
    name: Optional[str] = Field(None, max_length=255)
    email: Optional[str] = None
    is_active: Optional[bool] = None

    last_modified: Optional[datetime] = None
    extras: Dict[str, Any] = Field(default_factory=dict)

    #     !!  THE ONLY KEYS THAT MAY CROSS THE WIRE TO SORENTO.  !!
    # Their models forbid extras, so an unknown key is a per-record rejection
    # costing a round-trip to discover (AC-14-14). Keeping the allow-list beside
    # the model - rather than in the sink - means a field added here without a
    # deliberate decision about the consumer cannot silently reach it.
    SINK_FIELDS: ClassVar[Tuple[str, ...]] = ()

    def sink_payload(self) -> Dict[str, Any]:
        """Exactly the keys Sorento defines - provenance and locally-useful
        fields (``source_system``, ``entity_type``, ``last_modified``,
        ``extras``) stripped.

        A ``None``-valued key is OMITTED, never sent as ``null`` (Sorento
        contract 2.1, ``PLAN-autocount-cross-repo-contract.md`` section 10):
        under 2.1's ``model_fields_set`` writer a MASTER's ``null`` means
        "clear this field" and an absent key means "leave it alone", so
        every product shipping ``"list_price": null`` and every customer
        ``"credit_limit": null`` on every push WOULD clear whatever Sorento
        holds the moment 2.1 answers the contract endpoint. On Sorento main
        (1.x/2.0) omitting the key changes nothing: an absent key still reads
        as None and the writer blind-SETs NULL either way, so this is
        behaviour-neutral there and bites only under 2.1. A falsy but
        NOT-None value (``0``, ``""``, ``False``) is a real value and stays.
        Documents are OUT OF SCOPE for this rule - a document's own
        ``sink_payload`` (``documents.py``) is untouched and keeps sending
        ``status`` and friends as-is.
        """
        data = self.model_dump(mode="json")
        return {
            key: data[key]
            for key in self.SINK_FIELDS
            if key in data and data[key] is not None
        }


class CanonicalSupplier(CanonicalMaster):
    """AutoCount ``Creditor`` → Sorento ``suppliers``.

    A synced supplier carries **code, name, email and the active flag only** -
    that is the honest list, and it is what an operator must be shown (AC-14-13).
    Creditor has no phone field at all, so ``phone_number`` (which Sorento *does*
    persist) has no source and is omitted rather than faked.
    """

    entity_type: str = ENTITY_SUPPLIER

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "source_doc_no",
        "code",
        "name",
        "email",
        "is_active",
    )


class CanonicalCustomer(CanonicalMaster):
    """AutoCount ``Debtor`` → Sorento ``customers``.

    No ``country`` source exists on Debtor, and ``registration_number`` exists on
    Creditor but not Debtor - both omitted rather than invented.

    ``credit_limit`` left this model with Sorento contract 2.1 and is back,
    with ``overdue_limit``, from contract 2.25 (AR-CREDIT-LIMIT-SS). A CRM
    below 2.25 rejects the whole customer over an unknown key
    (``extra="forbid"``), so ``sink_payload`` strips both from its push.
    """

    entity_type: str = ENTITY_CUSTOMER

    phone_number: Optional[str] = None
    tax_id: Optional[str] = None
    # SS-DEBTOR-AGENT (partner of sorento CUSTOMER-SALES-AGENT) - AutoCount
    # Debtor ``SalesAgent`` (Text, 12), sent VERBATIM as a CODE: a
    # level-suffixed code (``"MR TEO III"``) stays as-is - grouping codes by
    # person is the CRM's job. Blank -> omitted, never ``null``, so a blank
    # never clears the CRM's per-ledger agent.
    sales_agent_code: Optional[str] = None
    # SS-DEBTOR-TYPE (partner of sorento-crm SALES-ACCOUNT-TYPE) - AutoCount
    # Debtor ``DebtorType`` (Text, 5), sent VERBATIM under the CRM's EXISTING
    # contract key ``market_segment_code`` (the CRM stores it as the
    # customer's AutoCount account type). Blank -> omitted, never ``null``, so
    # a blank never clears the CRM's value.
    market_segment_code: Optional[str] = None
    # Plan 60 (SS-PAYMENT-TERMS, CRM #2305 contract 2.14 addendum) - AutoCount
    # Debtor ``DisplayTerm``, the debtor's Terms code, sent VERBATIM (trimmed)
    # as ``payment_terms_code`` so a new quotation can default its term from
    # the customer. Blank -> omitted, never ``null``. Capped at 100, the same
    # cap as ``CanonicalPaymentTerm.code`` it must equal (CRM #2305, crew
    # decision 10 Nov). FIELD-GATED on the push:
    # see ``sink_payload`` below.
    payment_terms_code: Optional[str] = Field(None, max_length=100)
    # SS-DEBTOR-AREA-REGION (partner of the CRM lane DEALER-COST-S1) -
    # AutoCount Debtor ``AreaCode`` (Text, 12), sent VERBATIM (trimmed only)
    # under the CRM's existing customer key ``region``. No translation and no
    # area list here: the CRM maps an area to local / outstation. Blank ->
    # omitted, never ``null``, so a blank never clears the CRM's value.
    region: Optional[str] = None
    # AR-CREDIT-LIMIT-SS (CRM contract 2.25) - AutoCount Debtor ``CreditLimit``
    # and ``OverdueLimit``. ``None`` = the source row had no such key, so
    # nothing is sent and the CRM keeps what it has; ``0`` = no limit. The
    # mapping engine tells the two apart (``mapping.limit_amount``).
    credit_limit: Optional[Decimal] = Field(None, ge=0)
    overdue_limit: Optional[Decimal] = Field(None, ge=0)

    LIMIT_FIELDS: ClassVar[Tuple[str, ...]] = ("credit_limit", "overdue_limit")

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "source_doc_no",
        "code",
        "name",
        "email",
        "phone_number",
        "tax_id",
        "sales_agent_code",
        "market_segment_code",
        "payment_terms_code",
        "region",
        "credit_limit",
        "overdue_limit",
        "is_active",
    )

    def sink_payload(self, *, advertised_contract: Any = _NOT_A_PUSH) -> Dict[str, Any]:
        """The master payload, with ``payment_terms_code`` (>= 2.14) and the
        two limits (>= 2.25) gated on the consumer's contract when this is a
        PUSH.

        Before 2.14 the CRM lists ``payment_terms_code`` in
        ``fields_removed.customers`` and treated it as an unconditional
        ``retryable`` (AC-14-12, the reason it was absent until now). So the
        push (``SorentoSink._to_records``, which passes the probed
        ``advertised_contract``) strips it unless the consumer is PROVABLY
        >= 2.14; ``None`` strips too, but the push never gets that far with a
        version it could not read: it holds the batch (F172). Every
        non-push caller (preview, row projection) keeps the key, so an
        operator sees what a 2.14 CRM will receive."""
        payload = super().sink_payload()
        if advertised_contract is _NOT_A_PUSH:
            return payload
        if not advertises_customer_payment_terms(advertised_contract):
            payload.pop("payment_terms_code", None)
        if not advertises_customer_limits(advertised_contract):
            for field in self.LIMIT_FIELDS:
                payload.pop(field, None)
        return payload


class CanonicalProductCategory(CanonicalMaster):
    """AutoCount stock category → Sorento ``product_categories`` (Appendix A6).

    Products cannot be created without a category (``products.category_id`` is
    NOT NULL on the consumer), so this must land before products or every
    product reports ``retryable`` forever (AC-22-23's dependency order).
    """

    entity_type: str = ENTITY_PRODUCT_CATEGORY

    description: Optional[str] = Field(None, max_length=255)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "source_doc_no",
        "code",
        "name",
        "description",
        "is_active",
    )


class CanonicalBrand(CanonicalMaster):
    """AutoCount ``ItemBrand`` -> Sorento ``brands`` (sprint-5/08, AC-08-31).

    Sorento's DB widths are TIGHTER than the ``CanonicalMaster`` defaults
    (100/255) - copied verbatim here rather than inherited, so a value that
    would 422 on their side fails at mapping/preview time instead of arriving
    as a push-time quarantine (the same rule ``CanonicalMaster``'s own
    docstring states for every sibling in this file).
    """

    entity_type: str = ENTITY_BRAND

    code: Optional[str] = Field(None, max_length=50)
    name: Optional[str] = Field(None, max_length=150)
    description: Optional[str] = Field(None, max_length=255)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "source_doc_no",
        "code",
        "name",
        "description",
        "is_active",
    )


class CanonicalItemClass(CanonicalMaster):
    """AutoCount ``ItemClass`` -> Sorento ``item_classes`` (plan 37, CRM
    contract 2.11). The brand shape exactly, with the CRM's own column widths
    (``item_classes`` code 50 / name 150), so a value that would 422 there
    fails at mapping time instead.
    """

    entity_type: str = ENTITY_ITEM_CLASS

    code: Optional[str] = Field(None, max_length=50)
    name: Optional[str] = Field(None, max_length=150)
    description: Optional[str] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "source_doc_no",
        "code",
        "name",
        "description",
        "is_active",
    )

    def sink_payload(self) -> Dict[str, Any]:
        """AutoCount is master for the description (CRM #1988 D3): a blank
        one is sent as ``""``, which clears the "Auto-created by product
        import" placeholder a product push left. The mapping engine reads a
        blank value as absent (``t_string``), so the blank is written here;
        every other None stays omitted."""
        payload = super().sink_payload()
        payload.setdefault("description", "")
        return payload


class CanonicalPaymentTerm(CanonicalMaster):
    """AutoCount ``Terms`` -> Sorento ``payment_terms`` (plan 60, CRM #2305
    contract 2.14).

    The AutoCount ``/terms`` row is ``{DisplayTerm, Terms}`` only (crew GET,
    10 Nov). ``code`` = ``DisplayTerm`` (1..100, the CRM's cap): the label
    AutoCount prints, sent as AutoCount spells it (case matters on the CRM
    side; only edge padding is ignored). ``rule`` = ``Terms`` (<= 200), the
    calculation rule (e.g. "Net 0th Next 1 Month"), shown on the CRM's
    Payment Terms list and never printed. The contract (2.14, revised) has no
    description / day count: AutoCount holds neither. ``name`` / ``email``
    are inherited but never sent (absent from ``SINK_FIELDS``).
    """

    entity_type: str = ENTITY_PAYMENT_TERM

    code: Optional[str] = Field(None, max_length=100)
    rule: Optional[str] = Field(None, max_length=200)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "code",
        "rule",
        "is_active",
    )

    def sink_payload(self) -> Dict[str, Any]:
        """AutoCount is master for the rule: a blank one is sent as ``""``,
        the CRM's explicit clear (#2305), so a rule emptied in AutoCount empties
        on the list page too. The mapping engine reads a blank as absent
        (``t_string``), so the blank is written here (the item class
        ``description`` precedent); every other None stays omitted."""
        payload = super().sink_payload()
        payload.setdefault("rule", "")
        return payload


class CanonicalBranch(CanonicalMaster):
    """AutoCount ``branchbypage`` row -> Sorento ``branches`` (sprint-5/14
    section 11, D24; CRM contract 2.7 section 13.11).

    The CRM door takes **each record as the raw ``branchbypage`` row** and
    reads only ``AccNo``, ``BranchCode`` and ``BranchName`` from it (it stores
    the whole row as its own ``source_record``). So this model carries the raw
    row (``source_record``, set by the mapping engine, never a mapping target)
    and ``sink_payload`` writes the three mapped values over a copy of it: no
    canonical keys (``source_ref``, ``code``, ...) ever reach the wire, and a
    tenant's mapping edits still apply.

    ``acc_no`` and ``code`` are required (the pair is the row's identity; a
    blank on either is a field error at mapping time, never a CRM 422).
    """

    entity_type: str = ENTITY_BRANCH

    acc_no: str = Field(..., min_length=1, max_length=100)
    code: str = Field(..., min_length=1, max_length=100)
    source_record: Dict[str, Any] = Field(default_factory=dict)

    # The MAPPABLE fields (the catalog's accepted set derives from this).
    # ``source_ref`` is minted and ``source_record`` is filled by the engine,
    # so neither is a mapping target.
    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "acc_no",
        "code",
        "name",
    )

    def sink_payload(self) -> Dict[str, Any]:
        payload = dict(self.source_record or {})
        payload["AccNo"] = self.acc_no
        payload["BranchCode"] = self.code
        if self.name is not None:
            payload["BranchName"] = self.name
        return payload


class CanonicalUnitOfMeasure(CanonicalMaster):
    """AutoCount UOM → Sorento ``units_of_measure``. Likewise a product
    dependency (``products.base_uom_id`` is NOT NULL)."""

    entity_type: str = ENTITY_UNIT_OF_MEASURE

    description: Optional[str] = Field(None, max_length=255)
    # Canonical divisibility, 0..4 (Sorento's own default is 0 - an upstream
    # master that never expressed precision counts in whole units).
    decimal_places: int = Field(0, ge=0, le=4)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "source_doc_no",
        "code",
        "name",
        "decimal_places",
        "description",
        "is_active",
    )


class CanonicalWarehouse(CanonicalMaster):
    """AutoCount location/warehouse → Sorento ``warehouses``."""

    entity_type: str = ENTITY_WAREHOUSE

    location: Optional[str] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "source_doc_no",
        "code",
        "name",
        "location",
        "is_active",
    )


# The CRM's upper bound for ``reorder_level`` / ``reorder_qty`` (a Postgres
# ``integer``), sorento-crm #3183.
REORDER_MAX = 2147483647


class CanonicalProduct(CanonicalMaster):
    """AutoCount stock item → Sorento ``products`` (Appendix A6).

    ``category_code``/``uom_code`` are Sorento's OWN ``product_categories.
    category_code``/``units_of_measure.uom_code`` - resolved by CODE, never by
    ESB integration ref (unlike a document line's ``product_ref``/
    ``warehouse_ref``, which resolve by the pushed ``source_ref``). An
    unresolvable code is a per-record ``retryable`` on Sorento's side, not a
    422 here - the category/UOM may simply not have synced yet (AC-22-23), and
    it drains automatically once it does.
    """

    entity_type: str = ENTITY_PRODUCT

    description: Optional[str] = Field(None, max_length=255)
    category_code: Optional[str] = None
    uom_code: Optional[str] = None
    brand_code: Optional[str] = None
    # ITEM-TYPE-SS (partner of sorento #1450) - AutoCount ``ItemType``
    # (``MISC``/``PROJECT``/``WASTE``/...), sent as a plain CODE beside
    # ``brand_code`` (closes BL-SS-201). Blank -> omitted, never ``null``.
    item_type_code: Optional[str] = None
    # ITEM-CLASS (partner of sorento-crm ITEM-CLASS) - AutoCount ``ItemClass``
    # (``SERENE``/``DIY``; blank on most items), sent as a plain CODE right
    # after ``item_type_code``. Blank is sent as ``""`` (never ``null``) when a
    # mapping row sets the field, see ``sink_payload``.
    item_class_code: Optional[str] = None
    list_price: Optional[Decimal] = Field(None, ge=0)
    cost_price: Optional[Decimal] = Field(None, ge=0)
    # Item reorder level / reorder quantity (partner of sorento-crm #3183).
    # The CRM contract: a number, 0 to REORDER_MAX, optional; a left-out key
    # changes nothing, so a blank AutoCount cell stays None and is OMITTED by
    # the master rule (never sent as 0); 0 is a value and is sent. Sent as a
    # JSON NUMBER exactly as AutoCount holds it (the CRM rounds), see
    # ``_reorder_as_json_number``. A negative or over-cap value fails that one
    # item at mapping time, the same per-record outcome the CRM gives.
    reorder_level: Optional[Decimal] = Field(None, ge=0, le=REORDER_MAX)
    reorder_qty: Optional[Decimal] = Field(None, ge=0, le=REORDER_MAX)
    # sprint-5/08 (AC-08-16) - the open REST API's ``Discontinued`` flag.
    # Captured for staging/visibility like ``last_modified``; NOT a Sorento
    # field (absent from ``SINK_FIELDS`` - their ``products`` schema has no
    # column for it) and not sent.
    is_discontinued: Optional[bool] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "source_doc_no",
        "code",
        "name",
        "description",
        "category_code",
        "uom_code",
        "brand_code",
        "item_type_code",
        "item_class_code",
        "list_price",
        "cost_price",
        "reorder_level",
        "reorder_qty",
        "is_active",
    )

    @field_serializer("reorder_level", "reorder_qty", when_used="json")
    def _reorder_as_json_number(self, value: Optional[Decimal]) -> Any:
        """A JSON number (``int`` when whole, else ``float``), never pydantic's
        default Decimal string: the CRM contract types both keys as numbers.
        ``comparable()`` goes through this too, so the staged canonical holds
        the wire value."""
        if value is None:
            return None
        return int(value) if value == value.to_integral_value() else float(value)

    def sink_payload(self) -> Dict[str, Any]:
        """The master rule (a ``None`` key is omitted), with ONE exception:
        ``item_class_code`` set by a mapping row to blank is sent as ``""``.
        Item class narrows a Sorento contact's access, so a class AutoCount
        cleared must clear on the CRM too (crew ruling 29 Oct, security M1);
        the CRM reads ``""`` as "no class". A task with no ``ItemClass`` row
        never sets the field and still sends nothing, nor does a source row that
        lacks the column (the mapping engine skips a missing path)."""
        payload = super().sink_payload()
        if "item_class_code" in self.model_fields_set and self.item_class_code is None:
            payload["item_class_code"] = ""
        return payload


class CanonicalStockBalance(CanonicalRecord):
    """AutoCount stock balance -> Sorento ``stock_balances`` (sprint-5/10
    S5b, AC-10-39). One row per (item, location), base UOM, whole units,
    positive only - the reducer (``http_source/combine.py``'s
    ``STOCK_BALANCE_HTTP_PRESET`` combine block) guarantees that shape
    before mapping ever sees a row (AC-10-42).

    **Deliberately NOT a ``CanonicalMaster`` subclass.** This entity is
    PULL-ONLY (AC-10-15) - Sorento has no ingest path for it today
    (``sinks_sorento._ENTITY_PATH`` carries no entry, and constructing a
    ``SorentoSink`` for it raises) - and it carries none of
    ``CanonicalMaster``'s push-oriented shape (``code``/``name``/
    ``is_active``/``last_modified``/``extras``). Subclassing it would also
    silently enrol this entity in the contract-2.1 master parity suite
    (``test_autocount_contract_2_1_masters.py``, keyed off
    ``CANONICAL_MODELS`` filtered to ``CanonicalMaster`` subclasses), whose
    generic fixtures assume every master constructs from
    ``{source_ref, code, name}`` alone - an assumption this entity's
    required ``item_code``/``location_code``/``qty`` fields do not meet.
    Deliberately excluded from ``MASTER_ENTITIES`` for the same reason.
    """

    entity_type: str = ENTITY_STOCK_BALANCE

    item_code: str
    item_description: Optional[str] = None
    location_code: str
    uom_code: Optional[str] = None
    qty: int = Field(..., ge=0)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "item_code",
        "item_description",
        "location_code",
        "uom_code",
        "qty",
    )

    def sink_payload(self) -> Dict[str, Any]:
        """Mirrors ``CanonicalMaster.sink_payload`` exactly (omit ``None``,
        keep falsy non-``None`` values) - duplicated in full rather than
        inherited, so this entity never gains ``CanonicalMaster``'s
        push-shaped fields by accident (see the class docstring)."""
        data = self.model_dump(mode="json")
        return {
            key: data[key]
            for key in self.SINK_FIELDS
            if key in data and data[key] is not None
        }


class CanonicalSalesAgent(CanonicalMaster):
    """AutoCount sales agent → Sorento ``sales_agents`` (Appendix A6 §6/A8).

    The only SHARED master (Sorento's row carries no ``company_id``): every
    company's task resolves to the ONE row, via the unqualified
    ``agent:{CODE}`` ref (``mapping.UNQUALIFIED_REF_ENTITIES``,
    ``flat_source_ref``) - minted upper-cased and trimmed there, matching how
    ``sales_agent_service`` stores and matches the code on Sorento's side.

    No ``email``/``credit_limit``/``phone_number`` - Sorento's own
    ``CanonicalSalesAgent`` carries none of those; only ``code``/
    ``description``/``is_active``/``person_label``. ``name`` is inherited from
    ``CanonicalMaster`` but is never sent (absent from ``SINK_FIELDS``) - the
    agent has no name field on Sorento's side, only ``person_label``.

    **A shared row is never deleted by one company's reconcile (plan 22 S4
    review B2, Appendix A6 item 6).** Because the ref carries no company
    qualifier, a company's extract missing a ref is not proof the agent is
    gone globally - a sibling company may still use it. ``sync._stage_deletes``
    therefore stages NO delete intent at all for this entity: it only drops
    the reporting company's own ``ac_row_hash`` row for the missing ref (so a
    later re-appearance stages as a fresh add, never a phantom update). An
    agent that is genuinely retired must be removed in Sorento directly, out
    of band - there is deliberately no path from a company's reconcile to a
    shared agent's deletion.
    """

    entity_type: str = ENTITY_SALES_AGENT

    description: Optional[str] = Field(None, max_length=255)
    person_label: Optional[str] = None

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "source_doc_no",
        "code",
        "description",
        "is_active",
        "person_label",
    )

    @field_validator("code")
    @classmethod
    def _upper_trim_code(cls, value: Optional[str]) -> Optional[str]:
        """Normalized HERE, not left to the operator's mapping transform
        (S4 review NIT): the shared ref (``mapping.flat_source_ref``,
        ``UNQUALIFIED_REF_ENTITIES``) upper-cases and trims the SAME source
        column that maps to this field, matching how Sorento's
        ``sales_agent_service`` stores and matches the code. A plain "string"
        mapping row (no operator-chosen "upper" transform) would otherwise
        leave the PAYLOAD's ``code`` disagreeing with the REF it is filed
        under - normalizing on construction makes that disagreement
        impossible regardless of which transform a mapping row uses.
        """
        if value is None:
            return value
        return value.strip().upper()


class CanonicalUser(CanonicalMaster):
    """AutoCount ``Users`` -> CRM ``external_user`` (AUTOCOUNT-USERS-SS).

    ``login`` (UserID, trimmed, case kept) is what the CRM maps a person on;
    the display name can change, the login does not. ``system`` names the
    source system, so another system's users can use this same shape. An
    inactive user is SENT with ``is_active: false``, never filtered out.
    """

    entity_type: str = ENTITY_USER

    system: str = SOURCE_SYSTEM
    login: Optional[str] = Field(None, max_length=100)
    display_name: Optional[str] = Field(None, max_length=255)
    department: Optional[str] = Field(None, max_length=255)
    email: Optional[str] = Field(None, max_length=255)
    external_guid: Optional[str] = Field(None, max_length=100)

    SINK_FIELDS: ClassVar[Tuple[str, ...]] = (
        "source_ref",
        "system",
        "login",
        "display_name",
        "department",
        "email",
        "is_active",
        "external_guid",
    )


# The only columns a users query may return: AutoCount's `Users` table also
# holds passwords and signatures, so the task save refuses any other column.
USER_SOURCE_COLUMNS: Tuple[str, ...] = (
    "UserID", "UserName", "Department", "EmailAddress", "IsActive", "Guid",
)

MASTER_ENTITIES: List[str] = [
    ENTITY_SUPPLIER,
    ENTITY_CUSTOMER,
    ENTITY_PRODUCT_CATEGORY,
    ENTITY_UNIT_OF_MEASURE,
    ENTITY_WAREHOUSE,
    ENTITY_PRODUCT,
    ENTITY_SALES_AGENT,
    ENTITY_BRAND,
    ENTITY_BRANCH,
    ENTITY_ITEM_CLASS,
    ENTITY_PAYMENT_TERM,
    ENTITY_USER,
]

# sprint-5/14 section 11 (D27) - masters whose full-extract reconcile never
# stages or pushes a delete (the CRM has no deletions door for them, and other
# documents reference their rows): a vanished row is only COUNTED.
# Plan 32 - `ar_outstanding` has no deletions door either (contract 14.1): a
# debtor with nothing open is pushed with `total_outstanding: 0`, and one that
# drops out of the extract entirely is counted `vanished`, never deleted.
# (The literal, not the documents.py constant: this module must not import it.)
# SS-AR-KNOCKOFFS - `ar_knockoffs` neither (contract 2.17 has no deletions
# door): a document whose knock-offs are reversed is re-sent with a shorter list.
# SS-GL-JOURNALS - `gl_journal_lines` neither (contract 2.19): a deleted
# journal is a resend of its month without it.
# AR-DOCS-FEED-SS - `ar_documents` neither (contract 2.26): a cancelled
# document is resent, flagged.
# GL-ACCOUNTS-SS - `gl_accounts` neither (contract 2.20): the CRM flags an
# account missing from a later chart record.
# AUTOCOUNT-USERS-SS - `external_user` neither: a person may be mapped to it.
NO_DELETION_ENTITY_TYPES = frozenset({
    ENTITY_BRANCH, "ar_outstanding", "ar_knockoffs", "ar_documents", "receivable_accounts", "gl_journal_lines", "gl_accounts",
    ENTITY_USER,
})

# sprint-5/14 section 11 (round 3, S1) - the branch identity pair is LOCKED to
# its vendor columns: the CRM derives its verdict `source_ref` from the BODY's
# `AccNo` / `BranchCode` (the MAPPED values), while the ETL mints the ref it
# matches verdicts by from the RAW row. A tenant repointing or formula-ing
# either row would break every verdict match forever, so the mapping save
# refuses it. {canonical field: the only source column it may read}.
LOCKED_MAPPING_SOURCES = {ENTITY_BRANCH: {"acc_no": "AccNo", "code": "BranchCode"}}
