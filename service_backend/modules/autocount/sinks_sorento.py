"""``SorentoSink`` - hop 2's real consumer (AC-14-15..18, 14-20..24, 14-40).

Slice 1 shipped ``LoggingSink``, a tagged no-op. This is the real thing: it
delivers canonical suppliers and customers to Sorento's master ingest API over
the network, so ``PUSHED`` finally means *a consumer accepted it* (BL-133).

Everything the vendor contract forced is documented at the point it bites:

* **Auth is ``X-API-Key``, never ``Authorization: Bearer``** (AC-14-15). Bearer
  is Sorento's own human-JWT channel and does not authenticate an integration.
  The legacy ``EXTERNAL_API_KEY`` is refused by construction - its hash is
  seeded onto the *n8n* integration, so presenting it would misattribute every
  write. The key is a write-only credential; it never appears in a log line or
  a stored payload (the activity log masks it).

* **HTTP 200 is not success** (AC-14-16). A batch is not a transaction: Sorento
  returns 200 and a per-record verdict even when every record failed. The sink
  reports each record's own ``created``/``updated``/``failed``/``retryable``
  outcome. ``retryable`` means *nothing was written* - no row, no reference -
  and for suppliers/customers it must never occur (AC-14-24), so it is surfaced
  as a defect signal rather than quietly re-queued.

* **429 is honoured** (AC-14-17). Sorento rate-limits per integration and sends
  ``Retry-After``; there are no ``X-RateLimit-*`` headers to pre-empt with, so
  the only correct response is to wait the stated seconds. Their limiter fails
  OPEN when Redis is absent, so a clean local run proves nothing about
  production throttling.

* **Guard-rail errors may arrive as 500** until the companion Sorento fix lands
  (malformed envelope / oversized batch). An unexpected 500 is therefore logged
  with the full (masked) request so it is diagnosable, not mysterious.

The sink knows nothing about staging, approval or watermarks - it takes
canonical records and returns per-record results. The service owns the
transaction and the exactly-once guarantee.
"""
from __future__ import annotations

import json
import re
import logging
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import httpx

from app.database import release_read_transactions
from app.db_errors import db_error_in, stored_error_text

from .canonical.base import CanonicalRecord
from .canonical.documents import (
    PACKAGE_LINES_MIN_CONTRACT,
    FURTHER_DESC_RTF_MIN_CONTRACT,
    ACCOUNT_NO_MIN_CONTRACT,
    DELIVERY_BRANCH_MIN_CONTRACT,
    EINVOICE_MIN_CONTRACT,
    GL_JOURNAL_AGENT_MIN_CONTRACT,
    CREATED_BY_MIN_CONTRACT,
    REPLACES_LINE_REF_MIN_CONTRACT,
    CanonicalBillingDocument,
    CanonicalDocument,
    CanonicalGlJournalLines,
    CanonicalPurchaseOrder,
    CanonicalSalesOrder,
    CanonicalShippingOrder,
    CanonicalLinkedDocument,
    ENTITY_PURCHASE_ORDER,
    ENTITY_SALES_ORDER,
    ENTITY_SHIPPING_ORDER,
    LINKED_DOCUMENT_ENTITY_TYPES,
    BILLING_DOCUMENT_ENTITY_TYPES,
    ENTITY_AR_OUTSTANDING,
    ENTITY_AR_DOCUMENTS,
    ENTITY_RECEIVABLE_ACCOUNTS,
    ENTITY_AR_KNOCKOFFS,
    ENTITY_GL_ACCOUNTS,
    ENTITY_GL_JOURNAL_LINES,
)
from .canonical.masters import (
    CUSTOMER_LIMITS_MIN_CONTRACT,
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
    CanonicalCustomer,
)
from .models import (
    DOC_FEED_DELIVERY_ORDERS,
    DOC_FEED_GOODS_RECEIVE_NOTES,
    DOC_FEED_PROJECT_REGISTRATIONS,
)
from .sinks import WriteResult

logger = logging.getLogger("foundryx.autocount")

SINK_SORENTO = "sorento"

# Sorento's ingest batch ceiling (`MAX_BATCH`) - their PER-REQUEST limit and
# the HARD ceiling here: the batch size a sink actually posts is
# `settings.autocount_sink_batch_size` (default 200 since the 2026-09-06 prod
# 504 - a 1,000-record purchase_order batch with per-record supplier
# back-create outran Sorento nginx's 60s proxy timeout), clamped to this
# constant. Going over it is a 413 (or, until their fix lands, a 500), never a
# silent truncation. Defined in `app.config` (its validator needs it, core
# must not import from modules) and re-exported here under its historic name.
from app.config import SORENTO_MAX_BATCH  # noqa: E402 - re-export, see above

# The CONNECT phase stays short regardless of `settings.
# autocount_sink_timeout_seconds` (round 5) - a dead/unreachable endpoint
# should fail fast, never wait for the same generous budget a slow-but-alive
# Sorento needs to finish INGESTING a large document batch (read/write/pool).
SINK_CONNECT_TIMEOUT_SECONDS = 10.0

# The canonical entity_type → Sorento's ingest path segment (Appendix A6/A8 -
# ``product_categories | units_of_measure | warehouses | suppliers | customers
# | products | sales_agents``). A canonical entity with no mapping here CANNOT
# be delivered to Sorento - raised loudly rather than guessed, because a wrong
# path is a 404 that looks like an outage.
_ENTITY_PATH: Dict[str, str] = {
    ENTITY_SUPPLIER: "suppliers",
    ENTITY_CUSTOMER: "customers",
    ENTITY_PRODUCT_CATEGORY: "product_categories",
    ENTITY_UNIT_OF_MEASURE: "units_of_measure",
    ENTITY_WAREHOUSE: "warehouses",
    ENTITY_PRODUCT: "products",
    ENTITY_SALES_AGENT: "sales_agents",
    # AUTOCOUNT-USERS-SS - gated below; no deletions door.
    ENTITY_USER: "external_user",
    # Plan 22 S5 (AC-22-24, Appendix A6/A8) - documents land end to end.
    ENTITY_SALES_ORDER: "sales_orders",
    ENTITY_PURCHASE_ORDER: "purchase_orders",
    # sprint-5/02 S3 (addendum section 3) - a LINE-SET entity on Sorento's
    # side (`spo_allocations`, no header table) but a normal ingest path.
    ENTITY_SHIPPING_ORDER: "shipping_orders",
    # sprint-5/08 (AC-08-32) - contract 2.3 (Appendix A). Present in
    # ``_ENTITY_PATH`` unconditionally; ``sorento_supports_entity`` is what
    # actually gates it behind the consumer's advertised contract, since a
    # 2.2 consumer has no ``/ingest/brands`` route yet.
    ENTITY_BRAND: "brands",
    # Plan 37 (CRM contract 2.11) - gated exactly like ``brand`` above.
    ENTITY_ITEM_CLASS: "item_classes",
    # Plan 60 (CRM #2305, contract 2.14) - gated exactly like item classes.
    ENTITY_PAYMENT_TERM: "payment_terms",
    # plan 13 (BL-SS-207) - contract 2.5 (Appendix A2). Present here
    # unconditionally, exactly like ``brand`` above; ``sorento_supports_
    # entity`` is what actually gates it behind the consumer's advertised
    # contract, since a pre-2.5 consumer has no ``/ingest/stock_balances``
    # route yet.
    ENTITY_STOCK_BALANCE: "stock_balances",
    # sprint-5/14 (D3, D20, AC-14-80) - the two doc-feed door keys ARE the
    # canonical entity types AND the ingest path segments; they cannot
    # collide with the legacy ``goods_received_note`` canonical (a DIFFERENT
    # key, no path at all - it keeps routing to the logging sink).
    DOC_FEED_DELIVERY_ORDERS: DOC_FEED_DELIVERY_ORDERS,
    DOC_FEED_GOODS_RECEIVE_NOTES: DOC_FEED_GOODS_RECEIVE_NOTES,
    # Plan 72 (contract 2.15) - `POST /external/ingest/project_registrations`;
    # gated below like the other doc feeds.
    DOC_FEED_PROJECT_REGISTRATIONS: DOC_FEED_PROJECT_REGISTRATIONS,
    # sprint-5/14 section 11 (D26) - branches are the regular `branch` master
    # entity now (NOT a doc-feed key): same door (`/ingest/branches`), same
    # 2.7 gate, keyed by the singular entity type like every other master.
    ENTITY_BRANCH: "branches",
    # AC-CANCEL-PULL (contract 2.8) - Cancel SO / Cancel PO / Consignment /
    # Consignment Return. Present unconditionally, gated below exactly like
    # brand/stock/branch.
    **{entity_type: f"{entity_type}s" for entity_type in LINKED_DOCUMENT_ENTITY_TYPES},
    # Plan 32 (CRM #1770) - the four billing documents share ONE door
    # (contract 2.6; the record's `document_type` tells them apart, and so do
    # their refs: `{database}:{IV|CS|CN|DN}:{DocKey}`), and the AR snapshot has
    # its own (contract 2.10, no deletions door). Gated below.
    **{entity_type: "billing_documents" for entity_type in BILLING_DOCUMENT_ENTITY_TYPES},
    ENTITY_AR_OUTSTANDING: "ar_outstanding",
    # SS-AR-KNOCKOFFS (contract 2.17) - its own door, no deletions door.
    ENTITY_AR_KNOCKOFFS: "ar_knockoffs",
    ENTITY_AR_DOCUMENTS: "ar_documents",
    ENTITY_RECEIVABLE_ACCOUNTS: "receivable_accounts",
    # SS-GL-JOURNALS (contract 2.19) - its own door, no deletions door.
    ENTITY_GL_JOURNAL_LINES: "gl_journal_lines",
    # GL-ACCOUNTS-SS (contract 2.20) - one record per book, no deletions door.
    ENTITY_GL_ACCOUNTS: "gl_accounts",
}

# Outcomes Sorento may report per record. `created`/`updated` = delivered;
# `failed` = bad data (quarantine, do not retry); `retryable` = a referenced
# master isn't synced yet and NOTHING was written.
#
# sprint-5/14 (D3) - `unchanged` joins the delivered set: contract 2.6/2.7's
# doc-feed verdict reports a record the CRM already holds identically as
# `unchanged`, and today's fall-through ("unrecognised outcome" -> retryable)
# would be wrong for EVERY entity, not only the doc feeds - so this is a
# global sink change, pinned by a master-entity control test too.
_OUTCOME_DELIVERED = {"created", "updated", "unchanged"}

# TRANSIENT gateway faults only (fix/push-marks-per-chunk, prod finding
# 2026-09-07: Sorento's own nginx answers a bare 502 on roughly 1 in 25
# ingest POSTs - upstream momentarily unreachable, never reaches their app).
# A plain 500 stays a GUARD-RAIL error until the companion Sorento fix lands
# (see the class docstring) and a 4xx is a genuine rejection - neither is
# retried; retrying them would just hammer an app that already answered.
# A 504 is safe to retry for the SAME reason a 502/503 is even though it can
# mean the FIRST attempt's request reached the app and simply timed out
# waiting for the answer: ingest is UPSERT, keyed on ``source_ref`` per
# record (Appendix A6/A8) - a retried POST that lands on already-processed
# records resolves to the identical ``updated`` outcome, never a duplicate.
_TRANSIENT_HTTP_STATUS = frozenset({502, 503, 504})

# Per-connection push concurrency override (feat/sink-concurrency-ui). Unset
# means the platform default (`settings.autocount_sink_concurrency`); the
# operator flips this on the Sorento connection's own edit form during a
# backlog drain, no deploy. See ``SorentoSink._resolve_concurrency``.
SINK_CONCURRENCY_KEY = "sinkConcurrency"
# PO-FURTHER-DESC - the connection's own switch for the raw line notes on bulk
# sales / purchase order pushes. Only a stored "on" sends them.
SEND_LINE_NOTES_KEY = "sendLineNotes"


def sends_line_notes(config: Optional[Dict[str, Any]]) -> bool:
    return (config or {}).get(SEND_LINE_NOTES_KEY) == "on"

# Entities whose ``retryable`` is EXPECTED, not a defect (AC-22-23, extended
# S5/AC-22-24): a product's ``category_code``/``uom_code`` may legitimately
# not have synced yet, and a document ALWAYS carries at least one master
# reference (``customer_ref``/``product_ref``/…) that may not have synced yet
# either (Appendix A6 item 3 - "unknown ref = whole record retryable"), so
# both resolve automatically once the dependency lands. Every OTHER master
# here carries no such reference, so for them ``retryable`` stays the
# AC-14-24 "must be unreachable" defect signal.
_DEPENDENT_ENTITIES = {
    ENTITY_PRODUCT, ENTITY_SALES_ORDER, ENTITY_PURCHASE_ORDER, ENTITY_SHIPPING_ORDER,
    # plan 13 (AC-13-04) - a stock pair whose item Sorento has not synced
    # yet (as a product) is the SAME expected, self-resolving retryable
    # every document's master reference already gets.
    ENTITY_STOCK_BALANCE,
    # sprint-5/14 - an unresolved ItemCode / Location on a DO or GRN line is
    # expected and self-resolving, exactly like a document's other master
    # references.
    DOC_FEED_DELIVERY_ORDERS, DOC_FEED_GOODS_RECEIVE_NOTES,
    # AC-CANCEL-PULL - a cancel/consignment line's unresolved item or
    # location master is the same expected, self-resolving retryable.
    *LINKED_DOCUMENT_ENTITY_TYPES,
}


# ASCII digits only (``str.isdigit`` also takes "²" and "١٢"), each part
# capped, an optional patch part ignored.
_VERSION_PART_DIGITS = 6
_CONTRACT_VERSION_RE = re.compile(
    r"([0-9]{1,%d})(?:\.([0-9]{1,%d}))?(?:\.[0-9]{1,%d})?"
    % (_VERSION_PART_DIGITS, _VERSION_PART_DIGITS, _VERSION_PART_DIGITS)
)


class ContractVersion(float):
    """A CRM contract version compared as ``(major, minor)`` INTEGERS
    (BL-SS-289). A plain float reads ``"2.10"`` as 2.1, below every 2.x gate;
    CRM #1770 advertises exactly ``"2.10"``.

    It subclasses ``float`` so every existing ``Dict[str, float]`` gate table,
    pydantic ``float`` wire field and ``>=`` call site keeps working; only the
    comparisons and the text change. A plain float or int on the other side of
    a comparison is read through its shortest repr (``2.7`` is ``(2, 7)``,
    ``2`` is ``(2, 0)``), so the existing float thresholds stay correct. A
    threshold whose minor has two digits MUST be built as
    ``ContractVersion(2, 10)``: the float literal ``2.10`` is 2.1.

    On a float JSON wire field (``requiredVersion``, the gate banners) 2.10
    still serialises as ``2.1``; that is display only, never a gate decision.
    """

    major: int
    minor: int

    def __new__(cls, major: int, minor: int = 0) -> "ContractVersion":
        obj = super().__new__(cls, f"{int(major)}.{int(minor)}")
        obj.major = int(major)
        obj.minor = int(minor)
        return obj

    @classmethod
    def parse(cls, value: Any) -> Optional["ContractVersion"]:
        """``"2.10"`` / ``"2.10.3"`` / ``"3"`` / ``2.7`` / ``2`` -> a version;
        anything else (blank, bool, ``None``, negative, non-ASCII digits,
        absurdly long numbers) -> ``None``. Never raises: the text is
        untrusted (`GET /contract`)."""
        if isinstance(value, ContractVersion):
            return value
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, int):
            return cls(value, 0) if 0 <= value < 10 ** _VERSION_PART_DIGITS else None
        text = repr(value) if isinstance(value, float) else str(value).strip()
        match = _CONTRACT_VERSION_RE.fullmatch(text)
        if match is None:
            return None
        return cls(int(match.group(1)), int(match.group(2) or 0))

    def _key(self) -> Tuple[int, int]:
        return (self.major, self.minor)

    @staticmethod
    def _other_key(other: Any) -> Optional[Tuple[int, int]]:
        parsed = ContractVersion.parse(other) if isinstance(other, (int, float)) else None
        return parsed._key() if parsed is not None else None

    def __eq__(self, other: object) -> bool:
        key = self._other_key(other)
        return NotImplemented if key is None else self._key() == key  # type: ignore[return-value]

    def __ne__(self, other: object) -> bool:
        key = self._other_key(other)
        return NotImplemented if key is None else self._key() != key  # type: ignore[return-value]

    def __lt__(self, other: Any) -> bool:
        key = self._other_key(other)
        return NotImplemented if key is None else self._key() < key

    def __le__(self, other: Any) -> bool:
        key = self._other_key(other)
        return NotImplemented if key is None else self._key() <= key

    def __gt__(self, other: Any) -> bool:
        key = self._other_key(other)
        return NotImplemented if key is None else self._key() > key

    def __ge__(self, other: Any) -> bool:
        key = self._other_key(other)
        return NotImplemented if key is None else self._key() >= key

    def __hash__(self) -> int:
        # Equal values hash equally: when this version is the float it
        # looks like (2.7 is (2, 7)), hash as that float so a dict keyed by
        # the plain float finds it; 2.10 has no equal float (2.1 is (2, 1)).
        if ContractVersion._other_key(float(self)) == self._key():
            return float.__hash__(self)
        return hash(self._key())

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}"

    def __repr__(self) -> str:
        return f"ContractVersion({self.major}, {self.minor})"

    def __format__(self, spec: str) -> str:
        return format(str(self), spec) if not spec or spec[-1] == "s" else super().__format__(spec)

    def __reduce__(self) -> Any:
        return (ContractVersion, (self.major, self.minor))


# The consumer contract `brand` needs (sprint-5/08, AC-08-33/AC-08-20's S5
# banner field) - named so the ONE literal is shared between the gate check
# below and whatever reports it to the operator, rather than the same magic
# number typed twice and drifting the day 2.3 actually ships.
BRAND_REQUIRED_CONTRACT_VERSION = 2.3

# sprint-5/10 (R8, AC-10-69) - the consumer contract that carries "code
# wins" product identity (``MasterIngestService`` UPDATEs a code-matched
# product instead of raising ``ReferenceConflict`` on a ref miss) plus
# optional ``codes`` on product deletions (AC-10-72). Unlike ``brand``,
# products already have an ingest path at EVERY contract version - this is
# a PUSH-mode activation refusal (``EtlService.activate_task``), never a
# membership check inside ``sorento_supports_entity``.
PRODUCT_CODE_WINS_CONTRACT_VERSION = 2.4

# sprint-5/10 S5b (AC-10-15) - the consumer contract stock's PUSH switch
# needs (`CompanyService.stock_push_gate_error`, `services/etl_service.py`'s
# `set_delivery_mode`). Named here so the literal is shared between the
# gate, the membership table below and whatever reports it to the operator.
STOCK_BALANCES_CONTRACT_VERSION = 2.5

# sprint-5/14 (D4) - the doc-feed contract every DO/GRN feed's mode
# gate and every run's ``CONTRACT_GATE`` refusal need: >= 2.7 AND the door's
# own name advertised in ``GET /external/contract``'s ``entities``.
DOC_FEED_CONTRACT_VERSION = 2.7

# AC-CANCEL-PULL - the consumer contract the four linked documents (Cancel
# SO/PO, Consignment, Consignment Return) need: >= 2.8 AND the entity's own
# plural ingest name advertised in ``GET /external/contract``'s ``entities``.
LINKED_DOCUMENTS_CONTRACT_VERSION = 2.8

# Plan 32 (CRM #1770) - the billing documents door (contract 2.6, section 12)
# and the AR outstanding door (contract 2.10, section 14). 2.10 MUST be a
# ``ContractVersion``: the float literal ``2.10`` is 2.1 (BL-SS-289).
BILLING_DOCUMENTS_CONTRACT_VERSION = ContractVersion(2, 6)
AR_OUTSTANDING_CONTRACT_VERSION = ContractVersion(2, 10)
# SS-AR-KNOCKOFFS - the knock-off door (sorento-crm
# `CONTRACT-ar-knockoffs-feed.md`, contract 2.17, beside 2.10).
AR_KNOCKOFFS_CONTRACT_VERSION = ContractVersion(2, 17)
# AR-DOCS-FEED-SS - the receivable documents door (sorento-crm
# `CONTRACT-ar-documents-feed.md`, contract 2.26).
AR_DOCUMENTS_CONTRACT_VERSION = ContractVersion(2, 26)
# SS-RECEIVABLE-FEED - the CRM's `CONTRACT-receivable-accounts-feed.md`. 2.27, not
# 2.26: every match carries the paid document's number and salesperson from the
# first load, so nothing has to be sent again for them later.
RECEIVABLE_ACCOUNTS_CONTRACT_VERSION = ContractVersion(2, 27)
# SS-GL-JOURNALS - the GL journal lines door (sorento-crm
# `CONTRACT-gl-journal-lines-feed.md`, contract 2.19).
GL_JOURNAL_LINES_CONTRACT_VERSION = ContractVersion(2, 19)
# SALES-CN-AGENT-8DEC - `debtor_code` / `agent_code` on a GL line (contract
# 2.21); pinned equal to `documents.GL_JOURNAL_AGENT_MIN_CONTRACT`.
GL_JOURNAL_AGENT_CONTRACT_VERSION = ContractVersion(*GL_JOURNAL_AGENT_MIN_CONTRACT)
# GL-ACCOUNTS-SS - the chart of accounts door (sorento-crm
# `CONTRACT-gl-accounts-feed.md`, contract 2.20; the entity-name gate keeps it
# shut on a 2.20 CRM that does not advertise `gl_accounts`).
GL_ACCOUNTS_CONTRACT_VERSION = ContractVersion(2, 20)

# Plan 37 (CRM #1988) - the item classes door (contract 2.11). A
# ``ContractVersion`` for the same two-digit-minor reason as 2.10 above.
ITEM_CLASSES_CONTRACT_VERSION = ContractVersion(2, 11)
# Plan 60 (CRM #2305) - the payment terms door (contract 2.14); also the
# version from which a customer record may carry `payment_terms_code`
# (`masters.CUSTOMER_PAYMENT_TERMS_MIN_CONTRACT`, pinned equal by a test).
PAYMENT_TERMS_CONTRACT_VERSION = ContractVersion(2, 14)
# AR-CREDIT-LIMIT-SS - `credit_limit` / `overdue_limit` on a customer (contract
# 2.25). A FIELD gate: below it the customer feed goes on without the two keys.
CUSTOMER_LIMITS_CONTRACT_VERSION = ContractVersion(*CUSTOMER_LIMITS_MIN_CONTRACT)

# AUTOCOUNT-USERS-SS (CRM lane AUTOCOUNT-USERS-SYNC) - the users door. The
# floor is the number that plan fixes; the advertised name must be there too,
# so it stays shut on a CRM that uses 2.25 for something else.
EXTERNAL_USERS_CONTRACT_VERSION = ContractVersion(2, 25)

# Plan 57 S5 - ``replaces_line_ref`` on PO / SPO / SO lines (contract 2.12); sent only
# when the consumer ADVERTISES at least this (Sorento ingest uses ``extra="forbid"``).
REPLACES_LINE_REF_CONTRACT_VERSION = ContractVersion(*REPLACES_LINE_REF_MIN_CONTRACT)

# SS-PACKAGE-LINES - `line_type` / `parent_line_ref` on billing lines (contract
# 2.13); sent only when the CRM ADVERTISES at least this (``extra="forbid"``).
PACKAGE_LINES_CONTRACT_VERSION = ContractVersion(*PACKAGE_LINES_MIN_CONTRACT)

# SS-FURTHER-DESC-SEND (sorento-crm #2766) - `further_description_rtf` (raw
# line Further Description) on SO and PO lines; sent only when the CRM
# ADVERTISES at least this (line ingest is ``extra="forbid"``).
FURTHER_DESC_RTF_CONTRACT_VERSION = ContractVersion(*FURTHER_DESC_RTF_MIN_CONTRACT)

# SS-ACCOUNT-NO (CRM lane SALES-FIGURE-PARITY B) - `account_no` (the line's own
# AutoCount posting account) on billing lines; sent only when the CRM
# ADVERTISES at least this (billing ingest is ``extra="forbid"``).
ACCOUNT_NO_CONTRACT_VERSION = ContractVersion(*ACCOUNT_NO_MIN_CONTRACT)

# DELIVERY-BRANCH-S5-SS (CRM lane DELIVERY-BRANCH-S5-CRM) - `branch_code` on
# SO + billing headers and `do_refs` on billing headers; sent only when the CRM
# ADVERTISES at least this (SO and billing ingest are ``extra="forbid"``).
DELIVERY_BRANCH_CONTRACT_VERSION = ContractVersion(*DELIVERY_BRANCH_MIN_CONTRACT)

# EINVOICE-LINK-SS (CRM lane EINVOICE-LINK) - the e-invoice header fields on
# billing records; sent only when the CRM ADVERTISES at least this (billing
# ingest is ``extra="forbid"``).
EINVOICE_CONTRACT_VERSION = ContractVersion(*EINVOICE_MIN_CONTRACT)

# ASK-CS-AC-SS (CRM lane ASK-CS-AC-CRM) - `created_by` (AutoCount
# `SO.CreatedUserID`) on SO headers; sent only when the CRM ADVERTISES at
# least this.
CREATED_BY_CONTRACT_VERSION = ContractVersion(*CREATED_BY_MIN_CONTRACT)

# Plan 72 (sorento-crm #2676, contract 2.15) - the project registrations doc
# feed: >= 2.15 AND `project_registrations` advertised.
PROJECT_REGISTRATIONS_CONTRACT_VERSION = ContractVersion(2, 15)

# SS-FURTHER-DESC-SEND - the raw line RTF (up to 2 MiB per line) makes a
# record-count chunk unbounded in bytes. An ingest chunk closes early once its
# documents' `further_description_rtf` reach this many UTF-8 bytes (a single
# document over it goes alone). Records with no RTF chunk exactly as before.
FURTHER_DESC_RTF_CHUNK_BYTES = 8 * 1024 * 1024

# PO-FURTHER-DESC - one document cannot be split over two requests, and the
# notes of a live PO reach 153 MB. Its largest notes are left out until the rest
# total at most this many bytes AS SENT (JSON), under the CRM's 50 MB request limit.
FURTHER_DESC_DOC_MAX_BYTES = 20 * 1024 * 1024


def _drop_notes_over_document_cap(body: Dict[str, Any]) -> None:
    """Leave out ``body``'s largest line notes over ``FURTHER_DESC_DOC_MAX_BYTES``.

    The key is dropped, never nulled: absent keeps the CRM's stored note."""
    sized = [
        (len(json.dumps(line["further_description_rtf"], ensure_ascii=False).encode("utf-8")), line)
        for line in body.get("lines") or ()
        if isinstance(line.get("further_description_rtf"), str)
    ]
    total = sum(size for size, _ in sized)
    dropped = 0
    for size, line in sorted(sized, key=lambda item: item[0], reverse=True):
        if total <= FURTHER_DESC_DOC_MAX_BYTES:
            break
        del line["further_description_rtf"]
        total -= size
        dropped += 1
    if dropped:
        logger.warning(
            "autocount: document %s has more than %d bytes of line notes - its %d largest were not sent",
            body.get("source_ref") or "<unknown document>", FURTHER_DESC_DOC_MAX_BYTES, dropped,
        )


def _rtf_bytes(record: Any) -> int:
    total = 0
    for line in getattr(record, "lines", None) or ():
        text = getattr(line, "further_description_rtf", None)
        if isinstance(text, str):
            total += len(text.encode("utf-8"))
    return total


def chunk_by_rtf_bytes(
    records: List[Any], batch_size: int, max_lines: Optional[int] = None,
) -> List[List[Any]]:
    """``records`` in order, in chunks of at most ``batch_size`` records whose
    line RTF totals at most ``FURTHER_DESC_RTF_CHUNK_BYTES`` and, when
    ``max_lines`` is set, whose ``lines`` total at most ``max_lines`` (a single
    heavier record is a chunk of its own). Without any RTF or line cap this is
    the plain ``batch_size`` slicing."""
    chunks: List[List[Any]] = []
    current: List[Any] = []
    weight = 0
    line_count = 0
    for record in records:
        size = _rtf_bytes(record)
        lines = len(getattr(record, "lines", None) or ()) if max_lines is not None else 0
        if current and (
            len(current) >= batch_size
            or weight + size > FURTHER_DESC_RTF_CHUNK_BYTES
            or (max_lines is not None and line_count + lines > max_lines)
        ):
            chunks.append(current)
            current, weight, line_count = [], 0, 0
        current.append(record)
        weight += size
        line_count += lines
    if current:
        chunks.append(current)
    return chunks


# SS-KNOCKOFFS-NULL-KEY item 2a (first prod ar_outstanding push came back
# HTTP 504): an ar_outstanding record is one DEBTOR carrying every open
# document as `documents[]` (its lines), so `batch_size` debtors per POST can
# be thousands of documents. A chunk also closes once its open documents
# reach this many; a single debtor over it goes alone.
AR_OUTSTANDING_CHUNK_DOCUMENTS = 1500

# SS-RECEIVABLE-FEED - the CRM refuses a push over 50 accounts whole, and its web
# server a body over 50 MB; 5,000 documents and matches are about 2 MB.
RECEIVABLE_ACCOUNTS_MAX_BATCH = 50
RECEIVABLE_ACCOUNTS_CHUNK_LINES = 5000

_CHUNK_MAX_LINES: Dict[str, int] = {
    ENTITY_AR_OUTSTANDING: AR_OUTSTANDING_CHUNK_DOCUMENTS,
    ENTITY_RECEIVABLE_ACCOUNTS: RECEIVABLE_ACCOUNTS_CHUNK_LINES,
}


def chunk_for_entity(entity_type: str, records: List[Any], batch_size: int) -> List[List[Any]]:
    """The ingest chunks for ``entity_type``: ``chunk_by_rtf_bytes`` plus the
    entity's per-POST line cap where it has one (`_CHUNK_MAX_LINES`)."""
    if entity_type == ENTITY_RECEIVABLE_ACCOUNTS:
        batch_size = min(batch_size, RECEIVABLE_ACCOUNTS_MAX_BATCH)
    return chunk_by_rtf_bytes(records, batch_size, _CHUNK_MAX_LINES.get(entity_type))


# The contract each doc feed's mode gate and run-time CONTRACT_GATE need.
DOC_FEED_CONTRACT_VERSIONS: Dict[str, float] = {
    DOC_FEED_DELIVERY_ORDERS: DOC_FEED_CONTRACT_VERSION,
    DOC_FEED_GOODS_RECEIVE_NOTES: DOC_FEED_CONTRACT_VERSION,
    DOC_FEED_PROJECT_REGISTRATIONS: PROJECT_REGISTRATIONS_CONTRACT_VERSION,
}


def doc_feed_contract_version(feed: str) -> float:
    return DOC_FEED_CONTRACT_VERSIONS.get(feed, DOC_FEED_CONTRACT_VERSION)


# plan 13 (AC-13-02) - every entity whose ``_ENTITY_PATH`` membership alone
# is NOT proof Sorento accepts it yet: it also needs the consumer's LIVE
# advertised contract to be at least this version AND to list this entity
# name in ``GET /external/contract``'s ``entities``. ``brand`` (sprint-5/08,
# AC-08-33) was the first; stock (plan 13, BL-SS-207) generalises the SAME
# mechanism rather than cloning it - a future gated entity is one more row
# here, never a second gate function.
CONTRACT_GATED_ENTITIES: Dict[str, Tuple[float, str]] = {
    ENTITY_BRAND: (BRAND_REQUIRED_CONTRACT_VERSION, "brands"),
    ENTITY_STOCK_BALANCE: (STOCK_BALANCES_CONTRACT_VERSION, "stock_balances"),
    # sprint-5/14 (contract 2.7) - the three doc-feed door keys ARE the
    # canonical entity types (D3): no mapping layer, the feed key posts
    # straight through as both the ingest path segment and the gated entity
    # name.
    DOC_FEED_DELIVERY_ORDERS: (DOC_FEED_CONTRACT_VERSION, DOC_FEED_DELIVERY_ORDERS),
    DOC_FEED_GOODS_RECEIVE_NOTES: (DOC_FEED_CONTRACT_VERSION, DOC_FEED_GOODS_RECEIVE_NOTES),
    DOC_FEED_PROJECT_REGISTRATIONS: (
        PROJECT_REGISTRATIONS_CONTRACT_VERSION, DOC_FEED_PROJECT_REGISTRATIONS,
    ),
    # sprint-5/14 section 11 (D26) - `branch` rides the same 2.7 door as the
    # doc feed; the consumer must advertise `branches`.
    ENTITY_BRANCH: (DOC_FEED_CONTRACT_VERSION, "branches"),
    # AC-CANCEL-PULL - contract 2.8, each door advertised by its own name.
    **{
        entity_type: (LINKED_DOCUMENTS_CONTRACT_VERSION, _ENTITY_PATH[entity_type])
        for entity_type in LINKED_DOCUMENT_ENTITY_TYPES
    },
    # Plan 32 - the four billing documents need `billing_documents` advertised;
    # the AR snapshot needs `ar_outstanding`.
    **{
        entity_type: (BILLING_DOCUMENTS_CONTRACT_VERSION, "billing_documents")
        for entity_type in BILLING_DOCUMENT_ENTITY_TYPES
    },
    ENTITY_AR_OUTSTANDING: (AR_OUTSTANDING_CONTRACT_VERSION, "ar_outstanding"),
    # SS-AR-KNOCKOFFS - the consumer must advertise `ar_knockoffs`.
    ENTITY_AR_KNOCKOFFS: (AR_KNOCKOFFS_CONTRACT_VERSION, "ar_knockoffs"),
    # AR-DOCS-FEED-SS - the consumer must advertise `ar_documents`.
    ENTITY_AR_DOCUMENTS: (AR_DOCUMENTS_CONTRACT_VERSION, "ar_documents"),
    # SS-RECEIVABLE-FEED - the consumer must advertise `receivable_accounts`.
    ENTITY_RECEIVABLE_ACCOUNTS: (RECEIVABLE_ACCOUNTS_CONTRACT_VERSION, "receivable_accounts"),
    # SS-GL-JOURNALS - the consumer must advertise `gl_journal_lines`.
    ENTITY_GL_JOURNAL_LINES: (GL_JOURNAL_LINES_CONTRACT_VERSION, "gl_journal_lines"),
    # GL-ACCOUNTS-SS - the consumer must advertise `gl_accounts`.
    ENTITY_GL_ACCOUNTS: (GL_ACCOUNTS_CONTRACT_VERSION, "gl_accounts"),
    # Plan 37 - the consumer must advertise `item_classes`.
    ENTITY_ITEM_CLASS: (ITEM_CLASSES_CONTRACT_VERSION, "item_classes"),
    # Plan 60 - the consumer must advertise `payment_terms`.
    ENTITY_PAYMENT_TERM: (PAYMENT_TERMS_CONTRACT_VERSION, "payment_terms"),
    # AUTOCOUNT-USERS-SS - the consumer must advertise `external_user`.
    ENTITY_USER: (EXTERNAL_USERS_CONTRACT_VERSION, "external_user"),
}

# SS-SO-CREATED-BY - entities whose DOOR is open to every CRM but whose payload
# carries version-gated FIELDS (`created_by`, `branch_code`, the raw line notes,
# `replaces_line_ref`). ``CompanyService.sink_for_company`` reads the version for
# these and refuses to deliver when it cannot: an order marked PUSHED without
# the field is never offered again. A new gated field on another entity adds it
# here (pinned by ``test_every_entity_with_a_version_gated_field_reads_the_version``).
CONTRACT_FIELD_ENTITIES: Tuple[str, ...] = (
    ENTITY_SALES_ORDER, ENTITY_PURCHASE_ORDER, ENTITY_SHIPPING_ORDER,
)

# ``SorentoSink.read_contract_detail`` stops retrying past this.
CONTRACT_READ_RETRY_SECONDS = 30.0


def sorento_supports_entity(
    entity_type: str,
    *,
    contract_version: Optional[float] = None,
    contract_entities: Optional[Sequence[str]] = None,
) -> bool:
    """Whether Sorento's ingest API accepts this canonical entity yet.

    Sorento ingests masters (suppliers, customers, product categories, units
    of measure, warehouses, products, sales agents - plan 22 S4) and the two
    documents sales/purchase orders (plan 22 S5, Appendix A6/A8). GRN has no
    ingest endpoint on the consumer yet, so it stays absent from
    ``_ENTITY_PATH`` - a company set to push to Sorento falls back to the
    logging sink for it (stages + logs, delivering nothing) rather than
    erroring on a missing path - *deliverability*, an expected not-yet-built
    state, not a misconfiguration.

    Every entity in ``CONTRACT_GATED_ENTITIES`` (``brand`` sprint-5/08
    AC-08-33, ``stock_balance`` plan 13 AC-13-02) is CONTRACT-GATED on top
    of the plain membership check every other entity gets: it needs the
    consumer's LIVE contract version >= its own required version AND its
    own entity name advertised in ``GET /external/contract``'s ``entities``
    list. ``contract_version``/``contract_entities`` unknown (the plain
    1-arg call every OTHER caller still makes) reads as "not yet provable".
    Every other entity's signature/behaviour is BYTE-IDENTICAL to before
    this kwarg pair existed.
    """
    if entity_type not in _ENTITY_PATH:
        return False
    gate = CONTRACT_GATED_ENTITIES.get(entity_type)
    if gate is None:
        return True
    if contract_version is None or contract_entities is None:
        return False
    required_version, required_entity_name = gate
    return contract_version >= required_version and required_entity_name in contract_entities


def sorento_supported_entities_label() -> str:
    """A human, comma-joined phrase naming every entity ``_ENTITY_PATH``
    currently maps (S6 merge-gate review NIT 7).

    Generated FROM the map itself - never a hand-maintained sentence - so a
    future entity join (another document, another master) can never leave
    the operator-facing "not previewable" reason stale again the way "it
    currently accepts suppliers and customers only" did the moment documents
    joined the map (plan 22 S5).

    S3 (sprint-5/08 review round 1) - CONTRACT-GATED entities (``brand``,
    AC-08-33; ``stock_balance``, plan 13 AC-13-02) are EXCLUDED: unqualified
    membership in ``_ENTITY_PATH`` is not the same claim as "Sorento accepts
    this today" for an entity whose real answer depends on the consumer's
    advertised contract version, and this sentence was previously saying
    "...and brand" on every 2.2 consumer while
    ``sorento_supports_entity("brand")`` (no contract kwargs) answered
    ``False`` for the exact same request - a direct contradiction an
    operator would read as a bug report against us."""
    names = [
        entity_type.replace("_", " ")
        for entity_type in _ENTITY_PATH
        if entity_type not in CONTRACT_GATED_ENTITIES
    ]
    if len(names) <= 1:
        return names[0] if names else ""
    return ", ".join(names[:-1]) + f" and {names[-1]}"


# ── product code recovery (sprint-5/10, R8, AC-10-72) ────────────────────────


def codes_from_refs(
    refs: Sequence[str], *, key_fields: Sequence[str]
) -> Dict[str, str]:
    """``{ref: ItemCode}`` recovered by splitting each ref once on ``":"`` -
    pure, never raises. Guarded exactly as AC-10-72 states: only when the
    task's ``key_fields`` is EXACTLY ``("ItemCode",)`` (a multi-key task has
    no single code to recover) and only for a ref whose SUFFIX (everything
    after the first ``:``) carries no ``"|"`` (a multi-key ref, however
    produced). Either guard failing for the whole call returns ``{}`` -
    never a guess for SOME refs and a miss for others.

    No column, no migration: under R8 the ref already IS
    ``{refPrefix}:{ItemCode}``, so the code is exactly the ref's own suffix.
    """
    if tuple(key_fields) != ("ItemCode",):
        return {}
    codes: Dict[str, str] = {}
    for ref in refs:
        prefix_and_suffix = str(ref or "").split(":", 1)
        if len(prefix_and_suffix) != 2:
            continue
        suffix = prefix_and_suffix[1]
        if "|" in suffix or not suffix:
            continue
        codes[ref] = suffix
    return codes


def pairs_from_refs(
    refs: Sequence[str], *, key_fields: Sequence[str]
) -> Dict[str, Dict[str, str]]:
    """``{ref: {"item_code", "location_code"}}`` recovered by splitting each
    ref once on ``":"`` then its suffix once on ``"|"`` - pure, never
    raises. Mirrors ``codes_from_refs`` exactly (plan 13, AC-13-05): only
    when the task's ``key_fields`` is EXACTLY ``("item_code",
    "location_code")`` (the stock preset's own ``groupBy``); a ref whose
    suffix does not split into exactly two non-empty parts is simply
    omitted, never guessed. Either guard failing for the whole call returns
    ``{}``.

    No column, no migration: Sorento keeps no stock refs at all, so the
    pair is the only way to find the row to delete - deriving it from the
    ref needs no new storage (plan 10 D21's same argument).
    """
    if tuple(key_fields) != ("item_code", "location_code"):
        return {}
    pairs: Dict[str, Dict[str, str]] = {}
    for ref in refs:
        prefix_and_suffix = str(ref or "").split(":", 1)
        if len(prefix_and_suffix) != 2:
            continue
        suffix = prefix_and_suffix[1]
        # review round 2 NIT fix - split on the LAST ``|`` (``rsplit``,
        # maxsplit 1), not the first: an item code that itself contains a
        # ``|`` would otherwise split into more than two parts and this
        # ref would be silently omitted, even though the location code
        # (always the final segment) is perfectly recoverable.
        parts = suffix.rsplit("|", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            continue
        pairs[ref] = {"item_code": parts[0], "location_code": parts[1]}
    return pairs


# ── company anchor (plan 22 Appendix A6/A7) ───────────────────────────────────
#
#     !!  AN ANCHOR FAILURE IS A TASK-LEVEL FAULT, NEVER A PER-RECORD ONE.  !!
#
# Sorento resolves the target company from the top-level ``companyCode`` on
# EVERY ingest/read/deletion call. When that resolution fails it answers 422
# with a FLAT body - ``{"message": ..., "detail": null, "code": ...}`` - before
# it looks at a single record. The records are fine; the company wiring is not.
# Reporting it against the first record would send an operator to fix data that
# is not broken, so it is surfaced on the TASK (``last_run_error_code``).
COMPANY_ANCHOR_REQUIRED = "COMPANY_ANCHOR_REQUIRED"
UNKNOWN_COMPANY = "UNKNOWN_COMPANY"
COMPANY_BINDING_INVALID = "COMPANY_BINDING_INVALID"
COMPANY_ANCHOR_AMBIGUOUS = "COMPANY_ANCHOR_AMBIGUOUS"
ANCHOR_ERROR_CODES = frozenset(
    {
        COMPANY_ANCHOR_REQUIRED,
        UNKNOWN_COMPANY,
        COMPANY_BINDING_INVALID,
        COMPANY_ANCHOR_AMBIGUOUS,
    }
)


def contract_major(version: Any, *, default: Optional[int] = None) -> Optional[int]:
    """The MAJOR of a Sorento contract version as the ``/contract`` endpoint
    or the connection config states it: ``2`` / ``2.0`` / ``"2"`` / ``"2.1"``
    all mean major 2. ``None`` / blank / anything that is not a version
    yields ``default`` (``None`` unless the caller says what an absent
    version means - ``fetch_contract`` says 1, the provider's ``test()``
    resolves an absent config key to 1 before calling). Shared by the sink
    (advisory mismatch warning) and the provider (Test verdict) so the two
    can never parse the same answer differently.
    """
    if isinstance(version, bool) or version is None:
        return default
    if isinstance(version, (int, float)):
        return int(version)
    head = str(version).strip().split(".", 1)[0]
    return int(head) if head.isdigit() else default


# INGEST-LINE-DROP-GUARD - what a Sorento connection with NO stored (or an
# unparseable) ``sorentoContractVersion`` speaks. Contract 2 is the floor every
# live CRM advertises; contract 1 strips ``product_code`` from every document
# line and the CRM then drops those lines silently, so an unset value must
# never mean 1. An operator can still pick 1 explicitly; the sink then refuses
# documents with lines (``SorentoSink._refuse_contract_1_line_drop``).
DEFAULT_CONTRACT_VERSION = 2


def resolve_contract_version(stored: Any) -> int:
    """The connection's contract MAJOR: the stored select value ("1"/"2", or a
    hand-set "2.0"/"2.1") when it is a version >= 1, else
    ``DEFAULT_CONTRACT_VERSION``. Shared by the sink factory and the
    provider's Test so the two never resolve the same config differently."""
    major = contract_major(stored)
    return major if major is not None and major >= 1 else DEFAULT_CONTRACT_VERSION


def _doc_label(record: Any) -> str:
    """A document's operator-facing number (its DocNo), else its source_ref."""
    for attr in ("source_doc_no", "so_number", "po_number", "spo_number", "doc_no"):
        value = getattr(record, attr, None)
        if value:
            return str(value)
    return str(getattr(record, "source_ref", "") or "?")


@dataclass(frozen=True)
class SorentoContractInfo:
    """``GET /external/contract``'s full answer (S2, sprint-5/08 review
    round 1) - the RAW version (a float; ``fetch_contract``'s major-only int
    cannot satisfy a ``>= 2.3`` gate) and the advertised ``entities`` list,
    so ``sorento_supports_entity``'s contract-gate kwargs (AC-08-33) have a
    real caller."""

    version: "ContractVersion"
    entities: List[str]
    # False = the answer named no version and ``version`` is the 1.0 fallback.
    version_stated: bool = True


class SorentoSinkError(Exception):
    """A transport- or contract-level failure that is not per-record. The whole
    batch is unresolved; the caller returns it to review rather than marking any
    record pushed.

    ``status_code`` / ``body`` (both optional, ``None`` when the failure was
    not an HTTP answer) carry what the consumer actually said, so a caller
    that must SHOW the failure (``EtlService.preview_task`` -> 502) can quote
    it instead of a fixed sentence - prod 2026-09-06: an operator saw "the
    dry run failed" twice (a 504 and an unknown SO failure) with no way to
    tell what Sorento had answered. ``str(exc)`` is unchanged for every
    existing caller; ``body`` is the SAME bounded, key-free snippet the
    message already embeds (``_safe_body``), never the request, never the
    URL beyond its path.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        body: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


CONTRACT_VERSION_UNREADABLE_MESSAGE = (
    "Sorento did not answer its contract version, so nothing was pushed. "
    "Every record is still waiting. Try again once Sorento answers."
)


class SinkContractUnreadable(SorentoSinkError):
    """The consumer did not answer its contract version, so nothing was sent
    (F172). Not a refusal: its own sentence is what the operator reads."""

    def __init__(self) -> None:
        super().__init__(CONTRACT_VERSION_UNREADABLE_MESSAGE)


class SinkAnchorError(SorentoSinkError):
    """Sorento could not resolve the company anchor (Appendix A6/A7).

    A subclass of ``SorentoSinkError`` on purpose: every existing caller already
    treats it as "the whole batch is unresolved, nothing was written", which is
    exactly right. What the subclass ADDS is the ``code``, so the task can show
    WHICH wiring is wrong instead of a generic delivery failure.
    """

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.sorento_message = message
        super().__init__(f"{code}: {message}")


class SinkUnknownEntity(SorentoSinkError):
    """A 404 ``UNKNOWN_ENTITY`` (addendum section 5) - Sorento has not yet
    shipped an endpoint for this entity/path (e.g. ``shipping_orders``'
    ``/deletions`` before their build lands). Distinct from every other
    non-200 (a genuine outage/misconfiguration): the caller retries later
    rather than treating it as a defect."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=404)


class SorentoRateLimited(SorentoSinkError):
    """HTTP 429. Carries the vendor's ``Retry-After`` so the caller can wait the
    exact interval - there is no header telling us remaining quota."""

    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after
        super().__init__(
            f"Sorento rate-limited the push; retry after {retry_after}s.",
            status_code=429,
        )


@dataclass
class Prediction:
    """One record's dry-run verdict (AC-14-20/21). ``diff`` is present only when
    a value would change - for a create it is empty, for an adopt/update it maps
    ``column → {current, incoming}``. This is authoritative because it is
    Sorento's own resolution rolled back, not a reconstruction."""

    source_ref: str
    outcome: str
    entity_id: Optional[str] = None
    diff: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    errors: Dict[str, Any] = field(default_factory=dict)

    @property
    def changes_live_data(self) -> bool:
        """True when approving this record would overwrite an existing value -
        the rows an operator most needs to see before committing."""
        return bool(self.diff)


@dataclass
class DryRunResult:
    """The whole batch's prediction. ``summary`` mirrors Sorento's counts;
    ``predictions`` are in request order."""

    summary: Dict[str, int]
    predictions: List[Prediction]

    @property
    def would_change(self) -> List[Prediction]:
        return [p for p in self.predictions if p.changes_live_data]


class SorentoSink:
    """One entity, one company. Batch-delivers canonical records to Sorento.

    Constructed with an explicit base URL and API key so it is trivially
    testable and never reaches for ambient config. A connection-backed factory
    (``sorento_sink_from_connection``) supplies both in production.
    """

    name = SINK_SORENTO

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        entity_type: str,
        company_code: Optional[str] = None,
        timeout: float = 30.0,
        transport: Optional[httpx.BaseTransport] = None,
        max_rate_limit_waits: int = 2,
        # AC-02-14 - the connection's OWN `sorentoContractVersion` setting.
        # This is the AUTHORITATIVE gate on every
        # push (`sink_payload(contract_version=)`) - Sorento's own advertised
        # `/contract` version (`fetch_contract`) is ADVISORY ONLY and never
        # auto-flips it. Default `DEFAULT_CONTRACT_VERSION` (2) - the same
        # value an unset connection resolves to (INGEST-LINE-DROP-GUARD).
        contract_version: int = DEFAULT_CONTRACT_VERSION,
        # Records per ingest POST. Clamped to `SORENTO_MAX_BATCH` (their
        # per-request limit); the factory passes
        # `settings.autocount_sink_batch_size` (default 200). Every chunk
        # loop below (`dry_run`, `read`, `delete_batch`, `write_batch`) uses
        # it, so one setting governs every request shape.
        batch_size: int = SORENTO_MAX_BATCH,
        # feat/sink-concurrency-ui - the connection's OWN stored
        # `sinkConcurrency` ("1".."4", a STRING like the contract-version
        # select), or `None`/blank when unset. Resolved lazily, at CALL
        # time, in `_resolve_concurrency` - never here - so a test (or an
        # operator) that flips `settings.autocount_sink_concurrency` after
        # construction is honoured on an unset connection.
        concurrency_config: Optional[str] = None,
        # sprint-5/14 (D3) - the doc-feed's own ``book`` (the vendor path
        # segment, e.g. ``db1``), sent right after ``companyCode`` on every
        # ingest/deletions call the feed sink makes. ``None`` (every
        # pre-plan-14 caller) keeps posting the exact same two-key body it
        # always has - `_body` below omits the key entirely when unset.
        book: Optional[str] = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.contract_version = contract_version
        self.book = (book or "").strip() or None
        # AC-CONSIGN-PULL - the consumer's LIVE advertised ``/contract``
        # version, set by ``CompanyService.sink_for_company`` from the SAME
        # probe its contract gate already makes. Decides the contract-gated
        # line columns of the linked documents (``TransferedQty`` from 2.9);
        # ``None`` (never probed) sends the older shape - fail closed.
        self.advertised_contract_version: Optional[ContractVersion] = None
        # SS-SO-CREATED-BY - True keeps the raw line notes
        # (`further_description_rtf`) off the wire whatever the CRM accepts.
        # Set by ``sink_for_company`` from the connection's ``sendLineNotes``.
        self.omit_line_notes = False
        # F172 - set once `_customer_contract` could not read the version, so
        # this sink does not ask again.
        self._customer_contract_unreadable = False
        self.batch_size = max(1, min(int(batch_size), SORENTO_MAX_BATCH))
        # The Sorento company this sink delivers INTO (Appendix A6). Sent as the
        # top-level ``companyCode`` on every call; a blank one is deliberately
        # still SENT (as absent) so Sorento answers the authoritative
        # ``COMPANY_ANCHOR_REQUIRED`` rather than us guessing its rules locally.
        self.company_code = (company_code or "").strip() or None
        self.entity_type = entity_type
        path = _ENTITY_PATH.get(entity_type)
        if path is None:
            raise SorentoSinkError(
                f"No Sorento ingest path for canonical entity '{entity_type}'."
            )
        self._path_segment = path
        #     !!  CONNECT STAYS SHORT; READ/WRITE/POOL FOLLOW THE CALLER'S
        #         `timeout` (round 5).  !!
        # A dead/unreachable endpoint should fail fast (``SINK_CONNECT_
        # TIMEOUT_SECONDS``, never the same generous budget); a slow-but-
        # ALIVE Sorento genuinely ingesting a large document batch (lines
        # included) needs the full `timeout` on the phases that actually
        # wait for it. ``sorento_sink_from_connection`` passes ``settings.
        # autocount_sink_timeout_seconds`` here - never the OLD hard-coded
        # 30.0, which recorded a push FAILURE while Sorento was still
        # processing a genuinely large batch.
        self._timeout = httpx.Timeout(float(timeout), connect=SINK_CONNECT_TIMEOUT_SECONDS)
        self._transport = transport
        self._max_rate_limit_waits = max_rate_limit_waits
        self._concurrency_config = concurrency_config
        # ONE warning per sink instance (feat/sink-concurrency-ui) - an
        # invalid stored value does not re-log on every chunked call a
        # single sync makes.
        self._concurrency_warned = False

    def _client(self) -> httpx.Client:
        """The client for every call to the tenant-typed base URL. Raises
        ``OpenProbeError`` before the API key leaves the process when the URL
        fails the egress guard (BL-SS-376)."""
        from .http_client import guarded_client_for

        return guarded_client_for(self._base_url, self._timeout, self._transport)

    # ── operator-facing text ────────────────────────────────────────────────

    _REDACT_MIN_KEY_LEN = 8

    def redact(self, text: str) -> str:
        """``text`` with this sink's API key replaced by ``[redacted]``.

        For anything that is about to be SHOWN or LOGGED (the preview's 502
        detail, the approve gate's message): the sink's own error strings
        never embed the key, but a consumer body could echo it back, so it is
        scrubbed defensively. Keys shorter than 8 characters are not replaced
        (a 1-3 character "key" would blank out ordinary words); such a key
        is a misconfiguration the connection Test already refuses.
        """
        key = self._api_key or ""
        if len(key) < self._REDACT_MIN_KEY_LEN:
            return text
        return text.replace(key, "[redacted]")

    # ── projection ──────────────────────────────────────────────────────────

    def _refuse_contract_1_line_drop(self, records: Sequence[CanonicalRecord]) -> None:
        """INGEST-LINE-DROP-GUARD - never strip a line's identity silently.

        At contract 1 a document line loses ``product_code`` and its linkage
        refs (``CanonicalDocumentLine.FALLBACK_FIELDS``). The CRM matches a
        line's product by code only, so it drops every such line and says
        nothing. Refuse the whole batch loudly instead (the caller returns it
        to review), naming the documents and the fix.
        """
        if self.contract_version >= 2:
            return
        affected = [
            _doc_label(r)
            for r in records
            if isinstance(r, CanonicalDocument)
            and r.CONTRACT_1_STRIPS_LINES
            and r.lines
        ]
        if not affected:
            return
        shown = ", ".join(affected[:5]) + (f" and {len(affected) - 5} more" if len(affected) > 5 else "")
        raise SorentoSinkError(
            f"Refusing to push {len(affected)} {self.entity_type} document(s) ({shown}): "
            "this Sorento connection is set to contract version 1, which strips "
            "product_code from every document line, and Sorento drops a line it "
            "cannot match by product_code. Set the connection's Contract version "
            "to 2 (Settings > Integrations > Sorento > Edit), run Test, then retry."
        )

    def _customer_contract(self, records: Sequence[CanonicalRecord]) -> Optional["ContractVersion"]:
        """The consumer contract that decides the customer field gates:
        ``payment_terms_code`` (>= 2.14, plan 60) and the two limits (>= 2.25).

        Read LAZILY, only when this batch holds a customer that actually
        carries a gated field (a limit of 0 counts), and at most once per
        sink: a customer feed without any, a delete, or any other entity makes no extra
        ``/contract`` call. An already-known advertised version (set by the
        factory or the write-back stager) is reused.

        F172 - a version that cannot be read (after the retries of
        ``read_contract_detail``) holds the batch, the sales order rule: a
        customer sent without its terms is marked as sent and never offered
        again, so the CRM keeps the old terms."""
        if self.advertised_contract_version is not None:
            return self.advertised_contract_version
        if not any(
            isinstance(r, CanonicalCustomer)
            and (r.payment_terms_code or any(getattr(r, f) is not None for f in r.LIMIT_FIELDS))
            for r in records
        ):
            return None
        info = None if self._customer_contract_unreadable else self.read_contract_detail()
        if info is None:
            self._customer_contract_unreadable = True
            raise SinkContractUnreadable()
        self.advertised_contract_version = info.version
        return self.advertised_contract_version

    def _to_records(self, records: Sequence[CanonicalRecord]) -> List[Dict[str, Any]]:
        """Project each canonical record to EXACTLY Sorento's field set.

        Uses the model's own ``sink_payload`` (the allow-list lives beside the
        model, AC-14-14) so provenance and locally-useful fields never cross the
        wire and trip ``extra="forbid"``.
        """
        self._refuse_contract_1_line_drop(records)
        customer_contract = self._customer_contract(records)
        out: List[Dict[str, Any]] = []
        for record in records:
            payload = getattr(record, "sink_payload", None)
            if payload is None:
                raise SorentoSinkError(
                    f"{type(record).__name__} has no sink_payload projection; "
                    "it cannot be delivered to Sorento safely."
                )
            # Documents accept `contract_version` (AC-02-14); a master's
            # `sink_payload()` takes no arguments at all - dispatch on the
            # record's OWN TYPE (S6, code review) rather than a bare
            # `except TypeError` around the documents call: a real bug
            # inside a document's `sink_payload()` implementation also
            # raises `TypeError` and would silently be swallowed into the
            # WRONG fallback branch (a bare call a document's signature does
            # not even accept), masking the actual error as a v1 downgrade.
            if isinstance(record, CanonicalLinkedDocument):
                out.append(payload(
                    contract_version=self.contract_version,
                    advertised_contract=self.advertised_contract_version,
                ))
            elif isinstance(record, (CanonicalPurchaseOrder, CanonicalShippingOrder, CanonicalSalesOrder)):
                out.append(payload(
                    contract_version=self.contract_version,
                    advertised_contract=self.advertised_contract_version,
                ))
            elif isinstance(record, CanonicalBillingDocument):
                # SS-PACKAGE-LINES - package line fields ride the advertised
                # contract (>= 2.13); an older CRM gets the 2.6 line unchanged.
                out.append(payload(
                    contract_version=self.contract_version,
                    advertised_contract=self.advertised_contract_version,
                ))
            elif isinstance(record, CanonicalGlJournalLines):
                # SALES-CN-AGENT-8DEC - `debtor_code` / `agent_code` and the
                # per-salesperson split ride the advertised contract (>= 2.21).
                out.append(payload(
                    contract_version=self.contract_version,
                    advertised_contract=self.advertised_contract_version,
                ))
            elif isinstance(record, CanonicalDocument):
                out.append(payload(contract_version=self.contract_version))
            elif isinstance(record, CanonicalCustomer):
                # `payment_terms_code` (>= 2.14) and the two limits (>= 2.25)
                # ride the advertised contract; an older or unprovable CRM never sees it.
                out.append(payload(advertised_contract=customer_contract))
            else:
                out.append(payload())
        if self.omit_line_notes:
            # The key is dropped, never nulled: absent keeps the CRM's stored note.
            for body in out:
                for line in body.get("lines") or ():
                    line.pop("further_description_rtf", None)
        else:
            for body in out:
                _drop_notes_over_document_cap(body)
        return out

    # ── HTTP ────────────────────────────────────────────────────────────────

    def _body(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Every call body carries the company anchor FIRST (Appendix A6).

        One helper for ingest, read-back and deletions alike - three call sites
        that must never drift on the one field Sorento resolves before it looks
        at anything else.
        """
        body: Dict[str, Any] = {}
        if self.company_code:
            body["companyCode"] = self.company_code
        if self.book:
            body["book"] = self.book
        body.update(payload)
        return body

    def _call(
        self, path: str, payload: Dict[str, Any], *, dry_run: bool
    ) -> Dict[str, Any]:
        """One POST to ``/api/v1/external/{path}``, with bounded waits on 429.

        Raises ``SinkAnchorError`` on an anchor 422 (a TASK-level fault, see the
        codes above) and ``SorentoSinkError`` on any other non-200 that is not a
        handled 429 - the whole batch is then unresolved and the caller must not
        mark anything delivered.
        """
        from app.services.url_guard import UrlGuardError

        from .http_client import OpenProbeError

        url = f"{self._base_url}/api/v1/external/{path}"
        params = {"dry_run": "true"} if dry_run else None
        body = self._body(payload)
        headers = {
            # X-API-Key, never Bearer (AC-14-15). Never logged.
            "X-API-Key": self._api_key,
            "Content-Type": "application/json",
        }

        waits = 0
        while True:
            # Plan 34 - never hold the caller's app-DB read transaction
            # across a Sorento POST (300 s timeout, 429 waits).
            release_read_transactions()
            try:
                with self._client() as client:
                    response = client.post(url, params=params, json=body, headers=headers)
            except (OpenProbeError, UrlGuardError) as exc:
                raise SorentoSinkError(f"The Sorento base URL is not allowed: {exc}") from exc

            if response.status_code == 200:
                return response.json()

            if response.status_code == 429:
                retry_after = _retry_after_seconds(response)
                if waits >= self._max_rate_limit_waits:
                    raise SorentoRateLimited(retry_after)
                waits += 1
                logger.info(
                    "Sorento rate-limited the %s push; waiting %ss (wait %d/%d).",
                    self._path_segment, retry_after, waits, self._max_rate_limit_waits,
                )
                time.sleep(retry_after)
                continue

            if response.status_code == 422:
                anchor = _anchor_error(response)
                if anchor is not None:
                    raise anchor

            if response.status_code == 404:
                unknown = _unknown_entity_error(response)
                if unknown is not None:
                    raise unknown

            # Anything else is a batch-level failure. 500 may be a guard-rail
            # error until the companion Sorento fix lands; log the body (the
            # request is masked by the activity layer, not here) so it is
            # diagnosable rather than a bare status code.
            detail = _safe_body(response)
            raise SorentoSinkError(
                f"Sorento returned HTTP {response.status_code} for "
                f"{path}: {detail}",
                status_code=response.status_code,
                body=detail,
            )

    def _post(self, records: List[Dict[str, Any]], *, dry_run: bool) -> Dict[str, Any]:
        """One ingest call. Kept as the ingest-shaped wrapper over ``_call`` so
        every existing caller (and its tests) is unchanged."""
        return self._call(
            f"ingest/{self._path_segment}", {"records": records}, dry_run=dry_run
        )

    # ── dry run (AC-14-20/21) ────────────────────────────────────────────────

    def dry_run(
        self,
        records: Sequence[CanonicalRecord],
        *,
        on_chunk: Optional[Callable[[], None]] = None,
    ) -> DryRunResult:
        """Ask Sorento what a push WOULD do, writing nothing.

        The prediction is authoritative because Sorento runs its real resolution
        - adoption matching included - and rolls back. We never reconstruct the
        adoption rule locally (AC-14-21); two copies would drift and the wrong
        one would be holding the safety gate.
        """
        records = list(records)
        projected = self._to_records(records)
        summary: Dict[str, int] = {
            "total": 0, "created": 0, "updated": 0, "failed": 0, "retryable": 0
        }
        predictions: List[Prediction] = []
        # CHUNKED at the vendor ceiling exactly like ``write_batch``. A dry run
        # of an INITIAL LOAD (the activation gate, AC-22-18) is routinely larger
        # than one batch, and an over-size body is a 413 - which would make the
        # gate un-passable on precisely the companies that most need it.
        # Sliced by the SAME chunks as ``write_batch`` (``_to_records`` is
        # one-to-one, order kept): the open-document cap of ar_outstanding
        # (SS-KNOCKOFFS-NULL-KEY 2a) and the line-note bytes (PO-FURTHER-DESC).
        sizes = [len(chunk) for chunk in chunk_for_entity(self.entity_type, records, self.batch_size)]
        start = 0
        for size in sizes:
            body = self._post(projected[start : start + size], dry_run=True)
            start += size
            if on_chunk is not None:
                on_chunk()
            for key, value in (body.get("summary") or {}).items():
                if isinstance(value, int):
                    summary[key] = summary.get(key, 0) + value
            predictions.extend(
                Prediction(
                    source_ref=str(r.get("source_ref") or ""),
                    outcome=str(r.get("outcome") or ""),
                    entity_id=r.get("entity_id"),
                    diff=r.get("diff") or {},
                    errors=r.get("errors") or {},
                )
                for r in body.get("records", [])
            )
        return DryRunResult(summary=summary, predictions=predictions)

    # ── read-back (Appendix A7 §3/§4, A8) ────────────────────────────────────

    def read_back(self, source_refs: Sequence[str]) -> Dict[str, Any]:
        """``POST /api/v1/external/read/{entity}`` → ``{records, not_found}``.

        Two contract details are handled HERE so no caller re-learns them:

        * **Numbers arrive as JSON numbers** (Sorento runs Decimals through
          FastAPI's encoder). They are parsed via ``str()`` into ``Decimal`` -
          never through a float, which silently rounds a 4-dp quantity.
        * The envelope is ``{"records": [...], "not_found": [...]}`` and a ref
          under the wrong company lists as ``not_found``, not as an error.
        """
        refs = [str(r) for r in source_refs if str(r or "").strip()]
        records: List[Dict[str, Any]] = []
        not_found: List[str] = []
        for start in range(0, len(refs), self.batch_size):
            body = self._call(
                f"read/{self._path_segment}",
                {"source_refs": refs[start : start + self.batch_size]},
                dry_run=False,
            )
            records.extend(_decimalize(r) for r in (body.get("records") or []))
            not_found.extend(str(r) for r in (body.get("not_found") or []))
        return {"records": records, "not_found": not_found}

    # ── deletions (Appendix A4/A6, consumed by S3's delete intents) ──────────

    def delete_batch(
        self,
        source_refs: Sequence[str],
        *,
        dry_run: bool = False,
        on_chunk: Optional[
            Callable[[List[str], Optional[List[Dict[str, Any]]], Optional[BaseException]], None]
        ] = None,
        # sprint-5/10 (R8, AC-10-72) - ``{ref: ItemCode}`` for `products`
        # ONLY (``codes_from_refs``'s own guard decides which refs, if any,
        # are eligible); each chunk's POST body carries ``codes`` restricted
        # to THAT chunk's own refs, never the whole map. Omitted entirely
        # when ``None`` or empty - contract 2.4 optional field.
        codes: Optional[Dict[str, str]] = None,
        # plan 13 (AC-13-05) - ``{ref: {"item_code", "location_code"}}`` for
        # `stock_balance` ONLY (``pairs_from_refs``'s own guard decides
        # which refs, if any, are eligible), mirroring ``codes`` exactly:
        # each chunk's POST body carries ``pairs`` restricted to THAT
        # chunk's own refs. Omitted entirely when ``None`` or empty -
        # contract 2.5 optional field, so a caller that never passes it
        # sends today's exact body shape.
        pairs: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        """``POST /api/v1/external/ingest/{entity}/deletions``.

        Per-ref verdict ``deleted | deactivated | not_found | failed`` - Sorento
        tries a hard DELETE and falls back to deactivating when dependents exist
        (it probes the FK graph first, so a customer with orders is never
        orphaned). Returns the merged ``{summary, records}``.

        A 404 ``UNKNOWN_ENTITY`` (addendum section 5 - e.g. ``shipping_orders``
        before Sorento's own build for it lands) is caught PER CHUNK and every
        ref in that chunk reported ``retryable`` instead of raising - the
        caller's staged delete intent stays STAGED and re-offers on the next
        run, exactly like a dependency-order carry-over, rather than the whole
        run failing on an endpoint that genuinely does not exist yet.

        ``on_chunk`` mirrors ``write_batch``'s (fix/push-marks-per-chunk): a
        chunk that resolves (delivered OR retried-as-unknown-entity) calls
        ``on_chunk(chunk_refs, chunk_records, None)``; a TRANSIENT 5xx that
        exhausts every retry attempt (``_post_with_retry``) fails ONLY that
        chunk - ``on_chunk(chunk_refs, None, exc)``, then the loop continues
        to the next chunk. Anything else stops the whole call, unchanged.

        Concurrency (feat/sink-concurrency-ui) mirrors ``write_batch``: up to
        ``_resolve_concurrency``'s N chunk POSTs run WITH REAL OVERLAP; a
        chunk that fails outright (not the transient-exhausted case, which
        never raises) cancels every NOT-YET-STARTED future and propagates,
        same as before this connection setting existed.
        """
        refs = [str(r) for r in source_refs if str(r or "").strip()]
        summary: Dict[str, int] = {
            "total": 0, "deleted": 0, "deactivated": 0, "not_found": 0,
            "failed": 0, "retryable": 0,
        }
        results: List[Dict[str, Any]] = []
        chunks = [
            refs[start : start + self.batch_size]
            for start in range(0, len(refs), self.batch_size)
        ]
        if not chunks:
            return {"dry_run": dry_run, "summary": summary, "records": results}

        def merge(partial: Optional[Dict[str, int]]) -> None:
            for key, value in (partial or {}).items():
                summary[key] = summary.get(key, 0) + value

        concurrency = self._resolve_concurrency(len(chunks))
        if concurrency == 1:
            #     !!  BYTE-IDENTICAL TO BEFORE feat/sink-concurrency-ui.  !!
            for chunk in chunks:
                partial, chunk_records, error = self._run_delete_chunk(
                    chunk, dry_run, codes, pairs
                )
                if error is not None:
                    if on_chunk is not None:
                        on_chunk(chunk, None, error)
                    continue
                merge(partial)
                results.extend(chunk_records or [])
                if on_chunk is not None:
                    on_chunk(chunk, chunk_records, None)
        else:
            # Plan 34 - the POSTs run on pool threads, whose release cannot
            # reach this thread's session: end its read transaction here.
            release_read_transactions()
            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                futures = [
                    executor.submit(self._run_delete_chunk, chunk, dry_run, codes, pairs)
                    for chunk in chunks
                ]
                try:
                    for chunk, future in zip(chunks, futures):
                        partial, chunk_records, error = future.result()
                        if error is not None:
                            if on_chunk is not None:
                                on_chunk(chunk, None, error)
                            continue
                        merge(partial)
                        results.extend(chunk_records or [])
                        if on_chunk is not None:
                            on_chunk(chunk, chunk_records, None)
                except BaseException:
                    # Same reasoning as `write_batch`: cancel every
                    # NOT-YET-STARTED future, let anything already running
                    # finish in the background, propagate unchanged.
                    for pending in futures:
                        pending.cancel()
                    raise
        return {"dry_run": dry_run, "summary": summary, "records": results}

    def _run_delete_chunk(
        self,
        chunk: List[str],
        dry_run: bool,
        codes: Optional[Dict[str, str]] = None,
        pairs: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Tuple[Optional[Dict[str, int]], Optional[List[Dict[str, Any]]], Optional[BaseException]]:
        """One deletion chunk POST, shared by ``delete_batch``'s sequential
        and concurrent paths so a ``SinkUnknownEntity`` (addendum section 5)
        is handled identically either way: every ref in the chunk reports
        ``retryable`` rather than raising. Returns
        ``(partial_summary, chunk_records, error)`` - ``error`` set means the
        other two are ``None`` (a transient 5xx exhausted every retry
        attempt); anything else NOT transient re-raises straight through, on
        whichever thread is running it.
        """
        body_out: Dict[str, Any] = {"source_refs": chunk}
        if codes:
            # sprint-5/10 (AC-10-72) - restricted to THIS chunk's own refs,
            # never the caller's whole map; a ref absent from ``codes`` is
            # simply omitted from the sub-map rather than sent as ``null``.
            restricted = {ref: codes[ref] for ref in chunk if ref in codes}
            if restricted:
                body_out["codes"] = restricted
        if pairs:
            # plan 13 (AC-13-05) - same restriction, for `stock_balance`.
            restricted_pairs = {ref: pairs[ref] for ref in chunk if ref in pairs}
            if restricted_pairs:
                body_out["pairs"] = restricted_pairs
        try:
            body, error = self._post_with_retry(
                f"ingest/{self._path_segment}/deletions",
                body_out,
                dry_run=dry_run,
            )
        except SinkUnknownEntity:
            chunk_records = [{"source_ref": ref, "outcome": "retryable"} for ref in chunk]
            return {"total": len(chunk), "retryable": len(chunk)}, chunk_records, None
        if error is not None:
            return None, None, error
        partial: Dict[str, int] = {}
        for key, value in (body.get("summary") or {}).items():
            if isinstance(value, int):
                partial[key] = partial.get(key, 0) + value
        return partial, (body.get("records") or []), None

    # ── doc-feed deletions (sprint-5/14, D3, contract 13.10) ─────────────────

    def delete_doc_keys(
        self,
        doc_keys: Sequence[int],
        *,
        doc_date_from: str,
        doc_date_to: str,
        dry_run: bool = False,
        on_chunk: Optional[Callable[[List[int]], None]] = None,
    ) -> Dict[str, Any]:
        """``POST /api/v1/external/ingest/{entity}/deletions`` with the
        doc-feed's OWN body shape (13.10) - ``{doc_date_from, doc_date_to,
        doc_keys}``, never ``source_refs`` (that is ``delete_batch`` above,
        the master/document ETL shape). Chunked at ``batch_size`` (<= 1000,
        the ruling); each chunk's ``summary`` is merged VERBATIM from the
        CRM's own answer (it already counts a malformed or duplicate key as
        `failed` on its own side, so this never re-derives a count).

        Per-key verdict matching (C1, AC-14-42) is the CALLER's job (the
        sweep runner): a verdict echoes ONLY ``source_ref`` =
        ``{book}:DO:{DocKey}`` / ``{book}:GRN:{DocKey}`` - no ``doc_key``
        field - so the runner parses the integer after the last ``:``.
        """
        keys = [int(k) for k in doc_keys]
        summary: Dict[str, int] = {
            "total": 0, "deleted": 0, "deactivated": 0, "not_found": 0, "failed": 0,
        }
        records: List[Dict[str, Any]] = []
        chunks = [
            keys[start : start + self.batch_size]
            for start in range(0, len(keys), self.batch_size)
        ]
        for chunk in chunks:
            body, error = self._post_with_retry(
                f"ingest/{self._path_segment}/deletions",
                {
                    "doc_date_from": doc_date_from,
                    "doc_date_to": doc_date_to,
                    "doc_keys": chunk,
                },
                dry_run=dry_run,
            )
            if error is not None:
                raise error
            for key, value in (body.get("summary") or {}).items():
                if isinstance(value, int):
                    summary[key] = summary.get(key, 0) + value
            records.extend(body.get("records") or [])
            if on_chunk is not None:
                on_chunk(chunk)
        return {"dry_run": dry_run, "summary": summary, "records": records}

    # ── contract (addendum section 11/12, AC-02-14) ──────────────────────────

    def fetch_contract_detail(self) -> Optional["SorentoContractInfo"]:
        """``GET /api/v1/external/contract`` -> the FULL version (a float,
        e.g. ``2.3`` - ``fetch_contract`` below truncates to the major int,
        which cannot ever satisfy a ``>= 2.3`` gate) plus the advertised
        ``entities`` list, or ``None`` on ANY failure (network, non-200,
        malformed body) - the SAME "unprovable = not yet provable" contract
        ``fetch_contract`` follows.

        S2 (sprint-5/08 review round 1) - ``sorento_supports_entity``'s
        ``contract_version``/``contract_entities`` kwargs (AC-08-33) existed
        with nothing feeding them: every call site only ever called
        ``fetch_contract()`` (major-only) or nothing at all, so the
        ``brand`` gate could never open even against a genuinely-2.3
        consumer.
        """
        url = f"{self._base_url}/api/v1/external/contract"
        headers = {"X-API-Key": self._api_key}
        release_read_transactions()  # plan 34
        try:
            with self._client() as client:
                response = client.get(url, headers=headers)
            if response.status_code != 200:
                return None
            body = response.json()
            if not isinstance(body, dict):
                return None
            raw_version = body.get("version")
            stated = not (isinstance(raw_version, bool) or raw_version is None)
            if not stated:
                version = ContractVersion(1, 0)
            else:
                # BL-SS-289 - (major, minor) integers, never a float parse:
                # ``"2.10"`` is 2.10, not 2.1. A patch part (``"2.3.1"``) is
                # ignored, as before.
                parsed = ContractVersion.parse(raw_version)
                if parsed is None:
                    return None
                version = parsed
            entities = body.get("entities")
            entities_list = [str(e) for e in entities] if isinstance(entities, list) else []
            return SorentoContractInfo(
                version=version, entities=entities_list, version_stated=stated,
            )
        except Exception:  # noqa: BLE001 - advisory only, must never propagate
            return None

    def read_contract_detail(self) -> Optional["SorentoContractInfo"]:
        """``fetch_contract_detail`` for a push that must not go out without
        the answer: a failed read is retried like a chunk POST
        (``autocount_sink_retry_attempts``, the same backoff) because the CRM's
        proxy answers a bare 502 now and then. A read that was itself slow is
        not repeated. ``None`` = still unreadable, an answer that names no
        version included."""
        from app.config import settings as _settings

        started = time.monotonic()
        attempts = max(1, int(_settings.autocount_sink_retry_attempts))
        for attempt in range(1, attempts + 1):
            info = self.fetch_contract_detail()
            if info is not None and info.version_stated:
                return info
            if attempt == attempts or time.monotonic() - started > CONTRACT_READ_RETRY_SECONDS:
                break
            time.sleep(min(2 ** (attempt - 1), 4))
        return None

    def fetch_work_calendar(self) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """AUTOCOUNT-LOAD-STRATEGY - the CRM's office hours:
        ``GET /api/v1/external/work-calendar`` and
        ``GET /api/v1/external/work-calendar/is-working-day`` (holidays).
        Returns ``(calendar, working_day)`` bodies; raises
        ``SorentoWorkCalendarError`` with a plain reason on any failure."""
        from app.services.url_guard import UrlGuardError

        from .http_client import OpenProbeError

        try:
            client = self._client()
        except OpenProbeError as exc:
            raise SorentoWorkCalendarError("the Sorento base URL is not allowed") from exc
        headers = {"X-API-Key": self._api_key}
        release_read_transactions()  # plan 34
        bodies: List[Optional[Dict[str, Any]]] = []
        with client:
            for path in ("/api/v1/external/work-calendar", "/api/v1/external/work-calendar/is-working-day"):
                try:
                    response = client.get(f"{self._base_url}{path}", headers=headers)
                except UrlGuardError as exc:
                    raise SorentoWorkCalendarError("the Sorento base URL is not allowed") from exc
                except httpx.HTTPError as exc:
                    raise SorentoWorkCalendarError("Sorento CRM could not be reached") from exc
                if response.status_code in (401, 403):
                    raise SorentoWorkCalendarError(
                        "the Sorento API key has no access to the work calendar"
                    )
                if response.status_code != 200:
                    raise SorentoWorkCalendarError(
                        f"Sorento CRM answered HTTP {response.status_code}"
                    )
                try:
                    body = response.json()
                except ValueError as exc:
                    raise SorentoWorkCalendarError("Sorento CRM did not answer JSON") from exc
                if not isinstance(body, dict):
                    raise SorentoWorkCalendarError("Sorento CRM answered an unexpected shape")
                bodies.append(body)
        return bodies[0], bodies[1]

    def fetch_contract(self) -> Optional[int]:
        """``GET /api/v1/external/contract`` -> the version Sorento advertises,
        or ``None`` on ANY failure (network, non-200, malformed body).

        ADVISORY ONLY - never gates a push, never raised as a task-level
        error. The caller compares it to ``self.contract_version`` (the
        connection's own authoritative setting) and surfaces a mismatch as a
        non-blocking preview warning only.
        """
        url = f"{self._base_url}/api/v1/external/contract"
        headers = {"X-API-Key": self._api_key}
        release_read_transactions()  # plan 34
        try:
            with self._client() as client:
                response = client.get(url, headers=headers)
            if response.status_code != 200:
                return None
            body = response.json()
            if not isinstance(body, dict):
                return None
            # ``{"version": 2}`` (contract 2) or ``{"version": "2.1"}`` (2.1,
            # a STRING - a point release of the same major); majors only. A
            # contract endpoint that answers but names no version is a
            # contract-1 Sorento.
            return contract_major(body.get("version"), default=1)
        except Exception:  # noqa: BLE001 - advisory only, must never propagate
            return None

    # ── concurrency (feat/sink-concurrency-ui) ────────────────────────────────

    def _resolve_concurrency(self, num_chunks: int) -> int:
        """How many chunk POSTs may run WITH REAL OVERLAP, resolved fresh on
        every call (never cached on the instance beyond the one-time warning
        below): the connection's own stored ``sinkConcurrency`` when it is
        present and a valid ``"1".."4"``, else the LIVE platform setting
        (``settings.autocount_sink_concurrency``, read at call time so a
        setting flipped after construction still takes effect).

        Either source is then clamped to 1..4 (a forced platform value past
        the validator's own bound, or a future stored value outside the
        select's options, never leaks through) AND to ``num_chunks`` (no
        point opening more workers than there is work).

        An unset connection value (``None``/blank) is NOT invalid - it is
        the intended "use the platform default" state and never warns. A
        genuinely invalid stored value ("0", "9", "abc") falls back to the
        platform setting and logs exactly ONE warning for the lifetime of
        this sink instance, naming the bad value, so an operator who typed
        garbage into `config_json` by hand (there is no PATCH-level
        validation hook yet) finds out without the log flooding on every
        chunk of a large push.
        """
        raw = self._concurrency_config
        value: Optional[int] = None
        if raw not in (None, ""):
            candidate: Optional[int] = None
            try:
                candidate = int(str(raw).strip())
            except (TypeError, ValueError):
                candidate = None
            if candidate is not None and 1 <= candidate <= 4:
                value = candidate
            elif not self._concurrency_warned:
                logger.warning(
                    "Sorento connection has an invalid %s '%s'; using the "
                    "platform default instead.",
                    SINK_CONCURRENCY_KEY, raw,
                )
                self._concurrency_warned = True
        if value is None:
            from app.config import settings as _settings

            value = int(getattr(_settings, "autocount_sink_concurrency", 1) or 1)
        return max(1, min(value, 4, num_chunks))

    # ── retry (fix/push-marks-per-chunk, prod 2026-09-07) ────────────────────

    def _post_with_retry(
        self, path: str, payload: Dict[str, Any], *, dry_run: bool
    ) -> Tuple[Optional[Dict[str, Any]], Optional[SorentoSinkError]]:
        """One chunk POST, retrying a TRANSIENT 5xx (``_TRANSIENT_HTTP_STATUS``)
        up to ``settings.autocount_sink_retry_attempts`` (default 3, read at
        CALL time) attempts total, with a short bounded backoff between
        attempts (``time.sleep`` - the SAME seam the 429 wait already uses, so
        a test can patch one thing). Returns ``(body, None)`` on eventual
        success.

        A TRANSIENT status that is STILL failing once every attempt is spent
        returns ``(None, exc)`` - the CALLER's chunk loop treats this as ONE
        failed chunk and continues to the next one (a lone upstream hiccup
        must not re-offer every chunk that already succeeded). Anything else
        - a plain 500 (guard-rail error until the companion Sorento fix
        lands), a 4xx, an anchor/unknown-entity error, a bare transport fault
        - is NOT retried and is RE-RAISED on the first attempt, unchanged:
        the whole push stops there, exactly as before this fix.
        """
        from app.config import settings as _settings

        attempts = max(1, int(getattr(_settings, "autocount_sink_retry_attempts", 3) or 3))
        last_exc: Optional[SorentoSinkError] = None
        for attempt in range(1, attempts + 1):
            try:
                return self._call(path, payload, dry_run=dry_run), None
            except SorentoSinkError as exc:
                if exc.status_code not in _TRANSIENT_HTTP_STATUS:
                    raise
                last_exc = exc
                if attempt < attempts:
                    # 1s, 2s, 4s, ... - three attempts (the default) sleep
                    # 1s + 2s = 3s total, comfortably under any run budget.
                    time.sleep(min(2 ** (attempt - 1), 4))
        return None, last_exc

    # ── real push (AC-14-16/18) ──────────────────────────────────────────────

    def _chunk_results(
        self, chunk: Sequence[CanonicalRecord], body: Dict[str, Any]
    ) -> List[WriteResult]:
        # S6 (Sorento's 2026-09-25 review, correction 6) - a bare
        # ``{ref: record}`` dict keeps only the LAST verdict for a ref that
        # appears twice in one batch, so BOTH request records would read
        # that same last verdict. Sorento processes duplicates IN ORDER, so
        # match by OCCURRENCE instead (bucket + pop), exactly like
        # ``SyncService._auto_push_upserts``/``_auto_push_deletes`` already
        # do for the STAGED-row side of this same duplicate-ref problem.
        by_ref: Dict[str, List[Dict[str, Any]]] = {}
        for verdict in body.get("records", []):
            by_ref.setdefault(str(verdict.get("source_ref") or ""), []).append(verdict)
        results: List[WriteResult] = []
        for record in chunk:
            ref = getattr(record, "source_ref", "")
            bucket = by_ref.get(ref)
            verdict = bucket.pop(0) if bucket else None
            results.append(self._result_for(ref, verdict))
        return results

    def _ingest_payload(
        self, chunk: Sequence[CanonicalRecord], *, backfill: bool
    ) -> Dict[str, Any]:
        """One ingest chunk's payload; ``backfill: true`` only when asked
        (DO-BACKFILL-SS), so a non-backfill body is byte-identical to before."""
        payload: Dict[str, Any] = {"records": self._to_records(chunk)}
        if backfill:
            payload["backfill"] = True
        return payload

    def write_batch(
        self,
        records: Sequence[CanonicalRecord],
        *,
        request_id: str,
        on_chunk: Optional[
            Callable[
                [Sequence[CanonicalRecord], Optional[List[WriteResult]], Optional[BaseException]],
                None,
            ]
        ] = None,
        # sprint-5/14 (D3) - passes through to `_post_with_retry`'s own
        # `dry_run` kwarg (every pre-plan-14 caller hard-coded `False`, so
        # this default keeps them byte-identical). A doc-feed dry run posts
        # `?dry_run=true` on every ingest chunk and never advances any local
        # state - the CALLER (the runner) is what actually withholds the
        # ledger/issue writes; this flag only controls the wire query param.
        dry_run: bool = False,
        # DO-BACKFILL-SS - True ONLY for a doc-feed backfill run
        # (`runner.run_backfill`, delivery orders and goods receive notes):
        # adds `"backfill": true` to every ingest envelope so the CRM takes its
        # quiet ingest mode (no cancel relink / receipt hook, no embeddings).
        # Poll, sweep re-check and sync pushes all leave it False and post the
        # exact same body as before - the key is omitted, never sent as
        # `false`.
        backfill: bool = False,
    ) -> List[WriteResult]:
        """Deliver a batch and return one ``WriteResult`` per input record that
        a chunk actually resolved, in order. Chunks at the vendor batch ceiling.

        A record's ``delivered`` is True only for a ``created``/``updated``
        outcome - Sorento's own verdict, never inferred from the HTTP status.

        ``on_chunk`` (fix/push-marks-per-chunk, merged with fix/job-lease-
        orphan-sweep's liveness ping: ``SyncService.apply_chunk`` marks +
        COMMITS the chunk first, THEN calls ``self._chunk_beat(job_id)()`` -
        a lost lease can only stop the push AFTER a chunk is durable, never
        instead of committing it) fires once per chunk as it resolves:
        ``on_chunk(chunk_records, chunk_results, None)`` on a delivered
        chunk, ``on_chunk(chunk_records, None, exc)`` on a chunk that failed
        AFTER exhausting its retry attempts (``_post_with_retry``) - the
        caller marks + COMMITS per chunk so a later chunk's fault can never
        undo an earlier chunk's delivery (prod finding 2026-09-07: one 502
        out of 25 chunk POSTs discarded a whole clean run).

        Failure handling, per ``_post_with_retry``:
        * a TRANSIENT 5xx that exhausts every attempt fails ONLY that chunk -
          the loop continues to the next one;
        * anything else (a plain 500, a 4xx, an anchor error, a bare
          transport fault) is NOT retried and stops the WHOLE push
          immediately, propagating exactly like before this fix - no verdict
          for any chunk from this point on.

        Concurrency (S5b, performance round; feat/sink-concurrency-ui) lets
        up to N chunk POSTs run WITH REAL OVERLAP instead of one at a time -
        resolved per call via ``_resolve_concurrency`` (the connection's own
        stored override, else ``settings.autocount_sink_concurrency``); a
        chunk that stops the whole push still cancels every NOT-YET-STARTED
        future, same as before.
        """
        record_list = list(records)
        # INGEST-LINE-DROP-GUARD - refuse the WHOLE batch before any POST, so
        # a concurrent push can never deliver earlier chunks (unmarked) and
        # then stop on a later one. `_to_records` re-checks per chunk.
        self._refuse_contract_1_line_drop(record_list)
        self._customer_contract(record_list)  # F172 - the same reason: before any POST
        chunks = chunk_for_entity(self.entity_type, record_list, self.batch_size)
        if not chunks:
            return []

        concurrency = self._resolve_concurrency(len(chunks))

        results: List[WriteResult] = []
        if concurrency == 1:
            #     !!  BYTE-IDENTICAL TO BEFORE S5b - ONE POST AT A TIME, THE
            #         SAME ORDER.  !!
            for chunk in chunks:
                body, error = self._post_with_retry(
                    f"ingest/{self._path_segment}",
                    self._ingest_payload(chunk, backfill=backfill),
                    dry_run=dry_run,
                )
                if error is not None:
                    if on_chunk is not None:
                        on_chunk(chunk, None, error)
                    continue
                chunk_results = self._chunk_results(chunk, body)
                results.extend(chunk_results)
                if on_chunk is not None:
                    on_chunk(chunk, chunk_results, None)
        else:
            # Plan 34 - the POSTs run on pool threads, whose release cannot
            # reach this thread's session: end its read transaction here.
            release_read_transactions()
            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                futures = [
                    executor.submit(
                        self._post_with_retry,
                        f"ingest/{self._path_segment}",
                        self._ingest_payload(chunk, backfill=backfill),
                        dry_run=dry_run,
                    )
                    for chunk in chunks
                ]
                try:
                    for chunk, future in zip(chunks, futures):
                        body, error = future.result()
                        if error is not None:
                            if on_chunk is not None:
                                on_chunk(chunk, None, error)
                            continue
                        chunk_results = self._chunk_results(chunk, body)
                        results.extend(chunk_results)
                        if on_chunk is not None:
                            on_chunk(chunk, chunk_results, None)
                except BaseException:
                    # A chunk failed OUTRIGHT (not the transient-exhausted
                    # case, which returns a tuple rather than raising) -
                    # never submit/await anything further than the context
                    # manager already will: cancel every NOT-YET-STARTED
                    # future (a genuine no-op call to Sorento avoided), let
                    # anything already running finish in the background (the
                    # ``with`` block's own exit waits for it), and propagate
                    # exactly like the sequential path always did - no
                    # verdict for any later chunk reaches the caller either
                    # way.
                    for pending in futures:
                        pending.cancel()
                    raise

        return results

    def finish_receivable_run(self, *, source_ref: str, as_of: datetime, accounts_sent: int) -> None:
        """SS-RECEIVABLE-FEED - the one record that ends a finished run (contract
        section 3): the statement page's "Updated" time. Raises
        ``SorentoSinkError`` when the CRM did not take it."""
        record = {"source_ref": source_ref, "as_of": as_of.isoformat(), "accounts_sent": accounts_sent}
        body, error = self._post_with_retry("ingest/receivable_syncs", {"records": [record]}, dry_run=False)
        if error is not None:
            raise error
        verdicts = (body or {}).get("records") or [{}]
        outcome = str(verdicts[0].get("outcome") or "no answer")
        if outcome not in ("created", "updated", "unchanged"):
            raise SorentoSinkError(f"Sorento did not take the end-of-run record: {outcome}")

    def _result_for(self, ref: str, verdict: Optional[Dict[str, Any]]) -> WriteResult:
        if verdict is None:
            # Sorento did not report this record at all - treat as a
            # batch-level anomaly for this row, never as a silent success.
            return WriteResult(
                ok=False, sink=self.name, external_id=None, delivered=False,
                # No verdict at all is a batch-level ANOMALY, not a data
                # rejection - re-offering it next run is the safe reading.
                outcome="retryable",
                message=f"Sorento returned no verdict for {ref}.",
            )
        outcome = str(verdict.get("outcome") or "")
        delivered = outcome in _OUTCOME_DELIVERED
        if delivered:
            # sprint-5/10 (AC-10-70) - carried through verbatim on the
            # DELIVERED branch only; an unknown code is informational and
            # never downgrades this outcome.
            warnings = tuple(str(w) for w in (verdict.get("warnings") or ()))
            return WriteResult(
                ok=True, sink=self.name, external_id=verdict.get("entity_id"),
                delivered=True, message=outcome, outcome=outcome, warnings=warnings,
            )
        if outcome == "retryable":
            if self.entity_type in _DEPENDENT_ENTITIES:
                # EXPECTED for a product whose category/UOM has not synced yet
                # (AC-22-23), or for a document referencing a master (customer/
                # supplier/product/warehouse/sales agent) that has not synced
                # yet (AC-22-24, Appendix A6 item 3) - stays STAGED and
                # re-offers on the next run, never quarantined
                # (``SyncService._auto_push_upserts``).
                if self.entity_type == ENTITY_PRODUCT:
                    dependency = "its category or unit of measure"
                elif self.entity_type == ENTITY_STOCK_BALANCE:
                    dependency = "its product"
                elif self.entity_type in (
                    DOC_FEED_DELIVERY_ORDERS, DOC_FEED_GOODS_RECEIVE_NOTES,
                ):
                    dependency = "its product or warehouse"
                else:
                    dependency = "a referenced master (customer/supplier/product/warehouse/agent)"
                return WriteResult(
                    ok=False, sink=self.name, external_id=None, delivered=False,
                    outcome=outcome,
                    message=(
                        f"Sorento reported '{ref}' retryable - {dependency} has "
                        "not synced yet. It resolves automatically once that "
                        "dependency lands."
                    ),
                    errors=verdict.get("errors") or None,
                )
            if self.entity_type == DOC_FEED_PROJECT_REGISTRATIONS:
                # Plan 72 (contract 2.15 section 4) - a transient CRM-side
                # condition: re-sent from the held issue row next run.
                return WriteResult(
                    ok=False, sink=self.name, external_id=None, delivered=False,
                    outcome=outcome,
                    message=f"Sorento reported '{ref}' retryable; it is sent again on the next run.",
                    errors=verdict.get("errors") or None,
                )
            # Must not happen for masters with no dependency reference
            # (AC-14-24). Loud, not re-queued.
            return WriteResult(
                ok=False, sink=self.name, external_id=None, delivered=False,
                outcome=outcome,
                message=(
                    f"Sorento reported '{ref}' retryable - a referenced master is "
                    "unsynced. This should be unreachable for this entity; "
                    "investigate rather than retry."
                ),
                errors=verdict.get("errors") or None,
            )
        if self.entity_type == DOC_FEED_PROJECT_REGISTRATIONS and outcome in (
            "skipped", "failed",
        ):
            # Plan 72 (contract 2.15 section 4) - `skipped` is a final CRM
            # verdict here (listed for a person there, never retried), and
            # its `code` matters: `switched_off` holds the backfill cursor.
            # A `failed` keeps its code too (`needs_review`).
            errors = verdict.get("errors")
            errors = dict(errors) if isinstance(errors, dict) else {}
            code = verdict.get("code") or errors.get("code")
            if not code:
                # The CRM as built (S1) names the reason as an `errors` KEY:
                # `{"switched_off": "..."}` / `{"needs_review": "..."}`.
                code = next((k for k in ("switched_off", "needs_review") if k in errors), None)
            if not code:
                # The contract names the code but not its field: a warning
                # word counts too, so a switched-off answer can never be
                # mistaken for a final skip (which would move the cursor on).
                words = {str(w) for w in (verdict.get("warnings") or ())}
                code = next((w for w in ("switched_off", "needs_review") if w in words), None)
            if code:
                errors["code"] = str(code)
            return WriteResult(
                ok=False, sink=self.name, external_id=None, delivered=False,
                outcome=outcome,
                message=f"Sorento {outcome} '{ref}'" + (f": {code}" if code else ""),
                errors=errors or None,
            )
        if outcome == "failed":
            errors = verdict.get("errors") or {}
            return WriteResult(
                ok=False, sink=self.name, external_id=None, delivered=False,
                outcome="failed",
                message=f"Sorento rejected '{ref}': {json.dumps(errors) if errors else outcome}",
                errors=errors or None,
            )
        #     !!  QUARANTINE ONLY ON THE EXPLICIT "failed" WORD.  !!
        # A BLANK outcome or a word outside our known vocabulary (S2 review
        # SHOULD-FIX 9 - a future Sorento outcome we haven't shipped support
        # for yet, or a malformed record) reads the SAME safe way as no
        # verdict at all: retryable. Defaulting an unrecognised word to
        # "failed" would permanently quarantine a record over our own
        # ignorance of the vocabulary, not proof the DATA was rejected.
        return WriteResult(
            ok=False, sink=self.name, external_id=None, delivered=False,
            outcome="retryable",
            message=(
                f"Sorento returned an unrecognised outcome "
                f"'{outcome or '(blank)'}' for '{ref}'."
            ),
        )


def _anchor_error(response: httpx.Response) -> Optional[SinkAnchorError]:
    """A 422 that is a COMPANY-ANCHOR failure → the typed error, else None.

    The body is FLAT (Appendix A6 - ``{"message", "detail": null, "code"}``),
    deliberately NOT FastAPI's usual ``{"detail": ...}`` wrapper, so it is read
    at the top level. Anything else with a 422 falls through to the generic
    batch-level error - never mislabelled as an anchor problem.
    """
    try:
        body = response.json()
    except (ValueError, TypeError):
        return None
    if not isinstance(body, dict):
        return None
    code = str(body.get("code") or "")
    if code not in ANCHOR_ERROR_CODES:
        return None
    return SinkAnchorError(
        code, str(body.get("message") or "Sorento could not resolve the company.")
    )


def _unknown_entity_error(response: httpx.Response) -> Optional[SinkUnknownEntity]:
    """A 404 that is Sorento's ``UNKNOWN_ENTITY`` code (addendum section 5) ->
    the typed error, else ``None`` (an ordinary 404 falls through to the
    generic batch-level error)."""
    try:
        body = response.json()
    except (ValueError, TypeError):
        return None
    if not isinstance(body, dict):
        return None
    if str(body.get("code") or "") != "UNKNOWN_ENTITY":
        return None
    return SinkUnknownEntity(str(body.get("message") or "Unknown entity."))


def _decimalize(value: Any) -> Any:
    """JSON numbers → ``Decimal`` via ``str()``, recursively.

    Through ``str()`` and never ``Decimal(float)``: a 4-dp quantity round-tripped
    through binary floating point comes back as 12.340000000000000497379915032,
    and the diff layer then reports a change that does not exist. Booleans are
    left alone (``isinstance(True, int)`` is True).
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, float) or isinstance(value, int):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_decimalize(v) for v in value]
    if isinstance(value, dict):
        return {k: _decimalize(v) for k, v in value.items()}
    return value


def _retry_after_seconds(response: httpx.Response) -> int:
    """1..60s, whatever the header says - S5 (review round 2): an
    uncooperative or misconfigured ``Retry-After`` (Sorento sent 3600 once)
    must never park a chunk POST for an hour; 60s is already the
    conservative default below, so capping the header at the same ceiling
    keeps the ONE bound this method promises."""
    raw = response.headers.get("Retry-After", "")
    try:
        return min(max(1, int(float(raw))), 60)
    except (TypeError, ValueError):
        # No/!int header - a conservative default beats hammering.
        return 60


def _safe_body(response: httpx.Response) -> str:
    try:
        return json.dumps(response.json())[:500]
    except (ValueError, TypeError):
        return (response.text or "")[:500]


_CONSUMER_SNIPPET_MAX = 300
_URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://\S+")


_HTTP_STATUS_RE = re.compile(r"\bHTTP (\d{3})\b")


def describe_consumer_failure(
    exc: BaseException, *, sink: Optional[Any] = None
) -> Tuple[str, Optional[int], str]:
    """The operator-facing account of a failed dry run / push:
    ``(line, status_code, detail)``.

    Shared by ``EtlService.preview_task`` (activation preview -> 502) and
    ``SyncService``'s approve-gate dry run (-> 502) so the two never word
    the same failure differently (prod 2026-09-06: a fixed generic sentence
    left the operator unable to tell a 504 from an unknown SO failure).

    Built from STATUS + captured BODY, never from an error string that might
    embed a header or URL:

    * a TRANSPORT error (``httpx.HTTPError`` - the sink does not wrap these,
      so the caller catches them beside ``SorentoSinkError``) ->
      ``Consumer unreachable: <Class>: <text>``, status ``None``;
    * a ``SorentoSinkError`` carrying ``status_code`` (any non-200 answer,
      a 429, an ``UNKNOWN_ENTITY`` 404) -> ``Consumer said: HTTP <n>
      <captured body>``;
    * a ``SorentoSinkError`` WITHOUT the attribute but whose text names an
      ``HTTP <n>`` (an older sink, a test double) -> ``Consumer said: HTTP
      <n>`` and nothing else - the text is not trusted onto the surface;
    * a database error (on the exception or anywhere on its cause/context
      chain) -> ``Consumer error (<Class>, code <c>).`` from
      ``stored_error_text``, never the driver's message; the full exception
      is logged and ``detail`` carries the same fixed text;
    * a ``SorentoSinkError`` with no HTTP answer at all (an unroutable
      entity, a record without a projection - the sink's own key-free
      strings) -> ``Consumer error: <text>``.

    ``detail`` is whitespace-collapsed, capped at exactly
    ``_CONSUMER_SNIPPET_MAX`` characters (after ``_safe_body``'s own 500),
    scrubbed through the sink's public ``redact`` when it has one (never a
    private attribute), and any ``scheme://...`` token is replaced - the
    sink's own strings carry only the request PATH and this keeps a consumer
    body from re-introducing a URL.
    """
    if db_error_in(exc) is not None:
        logger.warning("consumer step hit a database error", exc_info=exc)
        line = stored_error_text(exc, "Consumer error")
        return line, None, line
    if isinstance(exc, httpx.HTTPError):
        status: Optional[int] = None
        raw = f"{type(exc).__name__}: {exc}"
        prefix = "Consumer unreachable: "
    else:
        status = getattr(exc, "status_code", None)
        body = getattr(exc, "body", None)
        if status is not None:
            raw = body or ""
            prefix = f"Consumer said: HTTP {status} "
        else:
            match = _HTTP_STATUS_RE.search(str(exc))
            if match:
                status = int(match.group(1))
                raw = ""
                prefix = f"Consumer said: HTTP {status} "
            else:
                raw = str(exc)
                prefix = "Consumer error: "
    detail = " ".join(str(raw).split())
    redact = getattr(sink, "redact", None)
    if callable(redact):
        detail = redact(detail)
    detail = _URL_RE.sub("[url]", detail)[:_CONSUMER_SNIPPET_MAX]
    return f"{prefix}{detail}".rstrip(), status, detail


class SorentoWorkCalendarError(Exception):
    """The CRM's work calendar could not be read; the message is plain."""


def sorento_sink_from_connection(
    config: Dict[str, Any],
    credentials: Dict[str, Any],
    *,
    entity_type: str,
    company_code: Optional[str] = None,
    transport: Optional[httpx.BaseTransport] = None,
    timeout: Optional[float] = None,
    # sprint-5/14 (D3) - the doc-feed's own book (a plain passthrough kwarg;
    # every pre-plan-14 caller omits it, and `SorentoSink.__init__`'s own
    # `None` default keeps the body byte-identical for them).
    book: Optional[str] = None,
) -> SorentoSink:
    """Build a sink from a ``consumer`` connection's config + DECRYPTED creds.

    Credentials arrive already decrypted via ``app/secrets.py`` - this module
    never handles ciphertext. ``apiKey`` is refused if it is the legacy
    ``EXTERNAL_API_KEY`` shape is out of scope here; the operator supplies the
    integration's own minted key. ``timeout`` overrides the LIVE push setting
    below - SF-1 (sprint-5/08 review round 2): a READ-path advisory probe
    (``CompanyService.brand_contract_gate``) must never share the push
    budget (300s, sized for a real ingest batch) with a plain task-view GET.
    """
    from app.config import settings  # read at CALL time (round 5), never cached

    return SorentoSink(
        base_url=str(config.get("baseUrl", "")).strip(),
        api_key=str(credentials.get("apiKey", "")).strip(),
        entity_type=entity_type,
        # From ``ac_company.sorento_company_code`` - the per-COMPANY anchor
        # (Appendix A6). Deliberately not read off the connection: one Sorento
        # connection legitimately serves several AutoCount companies, so binding
        # the code to the connection would anchor them all to one Sorento
        # company and silently cross-post their masters.
        company_code=company_code,
        # The LIVE setting (round 5), never the class default - an operator
        # whose Sorento endpoint needs a longer (or shorter) budget retunes
        # it without a code change. An explicit ``timeout`` (the read-path
        # probe) always wins.
        timeout=(
            timeout if timeout is not None else settings.autocount_sink_timeout_seconds
        ),
        # Records per ingest POST, read at CALL time like ``timeout`` (default
        # 200 since the 2026-09-06 prod 504; ceiling ``SORENTO_MAX_BATCH``).
        batch_size=settings.autocount_sink_batch_size,
        transport=transport,
        # AC-02-14 - the connection's own authoritative gate. The integrations
        # form stores the select's value as the STRING "1" / "2"; "2" (and a
        # hand-set "2.0"/"2.1") resolves to 2. INGEST-LINE-DROP-GUARD: no
        # stored value, or one that is not a version ("abc" - the config PATCH
        # merges verbatim), resolves to contract 2, never 1. Contract 1 strips
        # product_code from every document line and the CRM drops such lines
        # silently, so a connection saved before the field existed must not
        # quietly run at 1. Picking 1 explicitly is still possible; the sink
        # then refuses documents with lines (see `_refuse_contract_1_line_drop`).
        contract_version=resolve_contract_version(config.get("sorentoContractVersion")),
        # feat/sink-concurrency-ui - the connection's own override, else the
        # platform default resolved lazily inside the sink (see
        # `SorentoSink._resolve_concurrency`). Passed through verbatim
        # (raw string or `None`); validity is checked at resolve time, not
        # here.
        concurrency_config=config.get(SINK_CONCURRENCY_KEY),
        book=book,
    )
