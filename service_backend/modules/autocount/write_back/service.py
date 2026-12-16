"""Write-back service flow (plan 55 section 6b, AC-55-20..28).

company -> write connection -> db3 guard -> per-document busy check -> staged
DocDate -> fresh GET -> stale check -> derive outstanding / SPO reference ->
S2 builder -> PUT -> GET back -> verify -> stage the read-back and push once.

AC-55-27: no AutoCount call is made while the session holds a transaction; the
``in_flight`` action row is committed before the PUT, and every outcome is
committed as it is reached.
"""

from __future__ import annotations

import logging
from contextlib import ExitStack
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modules.autocount.canonical.documents import (
    ENTITY_PURCHASE_ORDER,
    ENTITY_SALES_ORDER,
    ENTITY_SHIPPING_ORDER,
)
from modules.autocount.models import (
    AcCompany,
    AcWriteAction,
)
from modules.autocount.provider import PROVIDER_KEY
from modules.autocount.repositories import CompanyRepository, ConnectionRepository
from modules.autocount.write_back import capabilities, payloads
from modules.autocount.write_back.client import (
    AutoCountWriteClient,
    WriteTransportError,
)
from modules.autocount.write_back.constants import EDIT_PO_PATH
from modules.autocount.write_back.frame import (  # noqa: F401  (re-exported names)
    ACTION_DEADLINE_SECONDS,
    BUSY_WINDOW_SECONDS,  # noqa: F401
    DEADLINE_EXCEEDED,  # noqa: F401
    DOC_BUSY,
    DOC_KIND_MISMATCH,
    DOC_STALE,
    DOC_UNKNOWN,
    INTERNAL_ERROR,
    LOCATION_NOT_MOVED,
    LOCATION_UNKNOWN,
    OUTCOME_DONE,
    OUTCOME_MISMATCH,
    OUTCOME_PENDING,
    OUTCOME_REFUSED,
    OUTCOME_VENDOR_ERROR,
    ROW_ALREADY_AT_LOCATION,
    SO_LOCATION_AMBIGUOUS,
    VENDOR_UNSUPPORTED,
    WRITE_DISABLED,
    WriteActionResult,
    WriteFrame,
    _Stop,
    _dec,
    _doc_date,
    _lines,
    _safe_body,
    _same,
    clean_location,
    known_locations,
    unknown_location_message,
)
from modules.autocount.write_back import guard
from modules.autocount.write_back.guard import WriteConnectionError, WriteNotAllowed, assert_write_allowed
from modules.autocount.write_back.line_notes import stored_fields_changed
from modules.autocount.write_back.link_index import refresh_po_links_from_doc
from modules.autocount.write_back.link_lock import SoRowBusy, link_locks, so_row_locks
from modules.autocount.write_back.payloads import WriteRefusal
from modules.autocount.write_back.reader import AutoCountDocReader, DocReadError
from modules.autocount.write_back.primitives import VENDOR_TIMEOUT, is_vendor_timeout, vendor_class_of, vendor_message
from modules.autocount.write_back.primitives import doc_unchanged
from modules.autocount.write_back import timeout_readback
from modules.autocount.write_back.repository import OUTCOME_IN_FLIGHT, OperationRepository, PoSoLinkRepository

if TYPE_CHECKING:  # operations imports this module
    from modules.autocount.write_back.operations import OperationService

logger = logging.getLogger("foundryx.autocount")

Doc = Dict[str, Any]


ACTION_LINK = "link"
ACTION_UNLINK = "unlink"
ACTION_SPO_UNLINK = "spo_unlink"
ACTION_RELOCATE = "relocate"

# vendor kind -> (action-log doc_type, staged entity type)
_PO = ("PO", ENTITY_PURCHASE_ORDER)
_SPO = ("SPO", ENTITY_SHIPPING_ORDER)
_SO = ("SO", ENTITY_SALES_ORDER)

_VERIFY_FIELDS = ("ItemCode", "Location", "UOM", "Qty")
# B4: a sent row must also read back with the price and delivery date it was sent with.
_VERIFY_VALUE_FIELDS = ("UnitPrice", "DeliveryDate")
ROW_VALUES_NOT_KEPT = "ROW_VALUES_NOT_KEPT"
# plan 73: the Further Description is carried on every re-sent row but is not a read-back field (UNREADABLE_ROW_KEYS)
_UNTOUCHED_FIELDS = tuple(k for k in payloads.ROW_KEYS if k not in payloads.UNREADABLE_ROW_KEYS) + ("FromSODtlKey",)
_MAX_TEXT = 2000




class _SkipMove(Exception):
    """Internal: the location move is not attempted (deadline passed)."""




@dataclass
class _Plan:
    """What one flow needs: the action, the PO-side document and the builder."""

    action: str
    kind: Tuple[str, str]
    doc_key: int
    dtl_key: int
    so_doc_key: Optional[int] = None
    so_dtl_key: Optional[int] = None
    qty: Optional[Decimal] = None
    so_doc_date: Optional[date] = None  # AC-57-44: DocDate of an SO that is not staged
    doc_date: Optional[date] = None  # the caller's DocDate of the PO / SPO side when it is not staged
    location: Optional[str] = None  # plan 70: the caller's location for the linked / moved row (None = the SO row's)










def _staged_doc_no(staged: Any) -> Optional[str]:
    """The DocNo of a staged copy (the bydocno read key, plan 61 section 4.4)."""
    if staged is None:
        return None
    number = (staged.raw_json or {}).get("DocNo") or staged.doc_no
    return str(number) if number else None


def _whole_row(plan: "_Plan", doc: Doc) -> bool:
    """The link covers the whole PO row (a replace, not a split)."""
    po_row = next((r for r in doc.get("Details") or [] if r.get("DtlKey") == plan.dtl_key), None)
    return po_row is not None and plan.qty is not None and _dec(po_row.get("Qty")) == plan.qty


def linked_detail(document: Optional[Doc], po_dtl_key: int, replaced: List[Tuple[int, int]]) -> Optional[Doc]:
    """Plan 64: the PO row a whole-row link landed on, from ``replaced`` (old -> new), as
    read back in ``document``. Used when the flow did not name the row itself (a replay
    of an operation stored before plan 64). None when it cannot be named exactly."""
    rows = [r for r in (document or {}).get("Details") or [] if isinstance(r, dict)]
    for old, new in replaced:
        if old == po_dtl_key:
            return next((r for r in rows if r.get("DtlKey") == new), None)
    return None


def row_of(document: Optional[Doc], dtl_key: Optional[int]) -> Optional[Doc]:
    """The row ``dtl_key`` of ``document`` as read back, or None."""
    if dtl_key is None:
        return None
    return next((r for r in (document or {}).get("Details") or [] if isinstance(r, dict)
                 and r.get("DtlKey") == dtl_key), None)


def _expected_link(row: Doc, is_spo: bool) -> int:
    """The link key the row must read back with: on a PO row AutoCount moves an
    SO link into ``FromSODtlKey``; an SPO row keeps ``FromDocDtlKey``."""
    if is_spo:
        return int(row.get("FromDocDtlKey") or 0)
    return int(row.get("FromDocDtlKey") or 0) if row.get("FromDocType") == "SO" else 0


_HEADER_FREE_PREFIXES = ("LastModified", "Created")
_HEADER_FREE_TOTALS = frozenset({
    "Total", "NetTotal", "LocalNetTotal", "Tax", "LocalTax", "ExTax", "LocalExTax",
    "TotalExTax", "TaxableAmt", "LocalTaxableAmt", "FinalTotal", "RoundAdj",
})


def _header_unchanged(before: Doc, after: Doc, body: Doc) -> bool:
    """Every header field read before the write (and every one we sent) reads
    back unchanged, except the audit stamps, the vendor-computed totals and the
    vendor's Remark1 mirror (plan 65 D1, the one helper every PO verify uses)."""
    keys = {k for k in list(before) + list(body) if k != "Details"
            and k not in payloads.INTERNAL_MARKERS}
    for key in keys:
        if key.startswith(_HEADER_FREE_PREFIXES) or key in _HEADER_FREE_TOTALS:
            continue
        if payloads._remark_mirror(key, after, "PO"):  # the plan 55 flows verify PO / SPO documents
            continue
        expected = body[key] if key in body else before.get(key)
        if not _same(expected, after.get(key)):
            return False
    return True


def _row_ok(sent: Doc, got: Doc, is_spo: bool, check_location: bool = True) -> bool:
    """``check_location`` False = a new SO-transferred row in the split's first write:
    AutoCount resets its location, price and date (``TRANSFER_RESET_FIELDS``), the
    second write restores them and is verified on its own (B4)."""
    if check_location:
        fields = _VERIFY_FIELDS + _VERIFY_VALUE_FIELDS
    else:
        fields = tuple(f for f in _VERIFY_FIELDS if f not in payloads.TRANSFER_RESET_FIELDS)
    if not all(payloads.same_row_value(k, sent.get(k), got.get(k)) for k in fields if k in sent):
        return False
    key = "FromDocDtlKey" if is_spo else "FromSODtlKey"
    return int(got.get(key) or 0) == _expected_link(sent, is_spo)


def verify_readback(
    before: Doc, after: Doc, body: Doc, *, ignore_new_row_location: bool = False
) -> bool:
    """AC-55-22: every sent row reads back as sent (a new row, ``DtlKey 0``,
    appears exactly once) and every untouched row reads back unchanged.
    ``ignore_new_row_location``: the vendor may force a new linked row's
    location (db3 forces HQ); the split flow moves it in a second write."""
    is_spo = before.get("ShippingPO") == "T"
    if not _header_unchanged(before, after, body):
        return False
    before_rows = {r.get("DtlKey"): r for r in before.get("Details") or []}
    after_rows = {r.get("DtlKey"): r for r in after.get("Details") or []}
    sent = body.get("Details") or []
    sent_keys = {r["DtlKey"] for r in sent if r.get("DtlKey")}
    # plan 61: a row sent with FullTransferOption "D" must be gone
    gone = {r["DtlKey"] for r in sent if r.get("DtlKey") and r.get("FullTransferOption") == payloads.DELETE_ROW}
    new_sent = [r for r in sent if not r.get("DtlKey")]
    added = [r for k, r in after_rows.items() if k not in before_rows]
    if len(added) != len(new_sent) or len(after_rows) != len(before_rows) + len(new_sent) - len(gone):
        return False
    if any(key in after_rows for key in gone):
        return False
    for row in sent:
        if row.get("DtlKey") and row["DtlKey"] not in gone and not (
            row["DtlKey"] in after_rows and _row_ok(row, after_rows[row["DtlKey"]], is_spo)
        ):
            return False
    if not all(
        any(_row_ok(s, a, is_spo, not ignore_new_row_location) for a in added) for s in new_sent
    ):
        return False
    for key, row in before_rows.items():
        if key in sent_keys:
            continue
        got = after_rows.get(key)
        if got is None or not all(_same(row.get(f), got.get(f)) for f in _UNTOUCHED_FIELDS):
            return False
    return True


# PO-LINK-STUCK-RECONCILE-B: one short re-read of a split that did not verify (patched to 0 by tests).
SPLIT_REREAD_WAIT_SECONDS = 2.0


def split_lines(body: Doc) -> List[Doc]:
    """The new tied rows a split body asked for, in the shape ``payloads.verify_link_batch`` compares."""
    return [{"FromDocDtlKey": int(r.get("FromDocDtlKey") or 0), "Qty": r.get("Qty"), "ItemCode": r.get("ItemCode"),
             "UOM": r.get("UOM")} for r in body.get("Details") or [] if not r.get("DtlKey")]


def verify_split(before: Doc, after: Doc, body: Doc, po_dtl_key: int) -> bool:
    """PO-LINK-STUCK-RECONCILE-B s5: the split link's first write, judged by the ONE comparator the link
    batches use (``payloads.verify_link_batch``): the cut row holds its rest (or is gone when all was taken),
    exactly one new row per link with its SO line, item, unit and quantity, no other row and no allow-listed
    header field moved. What AutoCount derives on such a save is not judged: the vendor totals, tax fields and
    stamps of the header, and the new row's location, price, date and note (the second write restores them and
    is judged on its own)."""
    return payloads.verify_link_batch("PO", before, po_dtl_key, split_lines(body), after).outcome == payloads.DONE


def verify_relocate(
    before: Doc, after: Doc, dtl_key: int, location: Optional[str], body: Doc,
    values: Optional[Doc] = None,
) -> bool:
    """The row is at ``location`` (and carries ``values``, the split's restored
    price / date) with everything else as before, and no other row or header
    field changed."""
    wanted: Doc = dict(values or {})
    if location is not None:
        wanted["Location"] = location
    sent_row = next((r for r in body.get("Details") or [] if r.get("DtlKey") == dtl_key), {})
    for key in payloads.NORMAL_ROW_KEYS:  # plan 61 AC-61-16: we send the row as a normal row
        if key in sent_row:
            wanted.setdefault(key, sent_row[key])
    if not _header_unchanged(before, after, body):
        return False
    before_rows = {r.get("DtlKey"): r for r in before.get("Details") or []}
    after_rows = {r.get("DtlKey"): r for r in after.get("Details") or []}
    if set(before_rows) != set(after_rows):
        return False
    for key, row in before_rows.items():
        got = after_rows[key]
        for field in _UNTOUCHED_FIELDS:
            if key == dtl_key and field in wanted:
                if not payloads.same_row_value(field, wanted[field], got.get(field)):
                    return False
            elif not _same(row.get(field), got.get(field)):
                return False
    return True




ALREADY_LINKED_MESSAGE = "This sales order line is already linked to this purchase order line for this quantity."


class WriteBackService(WriteFrame):
    #: True when the caller (an operation) already holds the SO row lock for this link
    so_lock_held: bool = False
    # plan 70: set by the operation that already checked ``location`` against the Location master (split_link)
    location_checked: bool = False
    # SS-LINK-TRUST-AC: set by the split_link operation: a PO row AutoCount already shows linked to this SO line
    # for this qty refuses ``ROW_ALREADY_LINKED`` (judged on the link's own fresh PO read, no extra GET)
    refuse_standing_link: bool = False
    _lock_stack: ExitStack = ExitStack()

    # ── public flows ─────────────────────────────────────────────────────────

    def link(
        self,
        *,
        tenant_id: str,
        company_id: str,
        po_doc_key: int,
        po_dtl_key: int,
        so_doc_key: int,
        so_dtl_key: int,
        qty: Decimal,
        expected_last_modified: Optional[str] = None,
        key_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        operations: Optional["OperationService"] = None,
        so_doc_date: Optional[date] = None,
        doc_date: Optional[date] = None,
        location: Optional[str] = None,
    ) -> WriteActionResult:
        """Part of a row: the plan 55 split link (idempotent when a key is given).
        The whole row: the ``link_row`` operation (delete + add, plan 57). The gateway
        passes ``operations`` (the plan 57 service); without it the plan 55 flow runs.
        Plan 64: a ``done`` answer carries ``detail``, the PO row the link landed on."""
        result = self._link(
            tenant_id=tenant_id, company_id=company_id, po_doc_key=po_doc_key, po_dtl_key=po_dtl_key,
            so_doc_key=so_doc_key, so_dtl_key=so_dtl_key, qty=qty, expected_last_modified=expected_last_modified,
            key_id=key_id, idempotency_key=idempotency_key, operations=operations, so_doc_date=so_doc_date,
            doc_date=doc_date, location=clean_location(location),
        )
        if result.outcome != OUTCOME_DONE:
            result.detail = None
        elif result.detail is None:
            result.detail = linked_detail(result.document, po_dtl_key, result.replaced_lines)
        return result

    def _link(
        self,
        *,
        tenant_id: str,
        company_id: str,
        po_doc_key: int,
        po_dtl_key: int,
        so_doc_key: int,
        so_dtl_key: int,
        qty: Decimal,
        expected_last_modified: Optional[str],
        key_id: Optional[str],
        idempotency_key: Optional[str],
        operations: Optional["OperationService"],
        so_doc_date: Optional[date],
        doc_date: Optional[date],
        location: Optional[str] = None,
    ) -> WriteActionResult:
        where = {"location": location} if location else {}  # plan 70; absent = today's idempotency hash
        if operations is not None:
            op = self._link_operation(operations, tenant_id, company_id, key_id, idempotency_key,
                                      po_doc_key, po_dtl_key, qty, doc_date)
            if op == "link_row":
                return self._operation(
                    operations, op, tenant_id, company_id, key_id, idempotency_key,
                    {"doc_key": po_doc_key, "dtl_key": po_dtl_key, "so_doc_key": so_doc_key,
                     "so_dtl_key": so_dtl_key, "qty": qty, "whole_row": True, "target_doc_date": so_doc_date,
                     "doc_date": doc_date,
                     "expected_last_modified": expected_last_modified, **where},
                )
            if op == "split_link":
                return self._operation(
                    operations, op, tenant_id, company_id, key_id, idempotency_key,
                    {"po_doc_key": po_doc_key, "po_dtl_key": po_dtl_key, "so_doc_key": so_doc_key,
                     "so_dtl_key": so_dtl_key, "qty": qty, "target_doc_date": so_doc_date, "doc_date": doc_date,
                     "expected_last_modified": expected_last_modified, **where},
                )
        plan = _Plan(ACTION_LINK, _PO, po_doc_key, po_dtl_key, so_doc_key, so_dtl_key, qty, so_doc_date, doc_date,
                     location)
        return self._run(plan, tenant_id, company_id, expected_last_modified, key_id)

    def _link_operation(
        self, operations: "OperationService", tenant_id: str, company_id: str, key_id: Optional[str],
        idempotency_key: Optional[str], po_doc_key: int, po_dtl_key: int, qty: Decimal,
        doc_date: Optional[date] = None,
    ) -> Optional[str]:
        """Which operation a link request runs (AC-57-44). A stored key keeps its
        operation (a replay must not flip because the row changed since). Else the
        qty is compared with the FRESH row qty: equal = ``link_row`` (delete + add),
        anything else = the split link (an operation when a key is given, else the
        plan 55 flow). An invalid qty, or a row that cannot be read, takes the plan
        55 flow, which refuses it with its own recorded code and no further request."""
        if idempotency_key is not None:
            stored = operations.ops.by_key(tenant_id, company_id, key_id, idempotency_key)
            if stored is not None and stored.op in ("link_row", "split_link"):
                return stored.op
        fresh = self._fresh_row_qty(tenant_id, company_id, po_doc_key, po_dtl_key, qty, doc_date, key_id)
        if fresh is not None and fresh == qty:
            return "link_row"
        return "split_link" if idempotency_key is not None else None

    def _fresh_row_qty(
        self, tenant_id: str, company_id: str, po_doc_key: int, po_dtl_key: int, qty: Decimal,
        doc_date: Optional[date] = None, key_id: Optional[str] = None,
    ) -> Optional[Decimal]:
        try:
            payloads.validate_qty(qty)
        except WriteRefusal:
            return None
        company = CompanyRepository(self.db).get(tenant_id, company_id)
        if company is None:
            return None
        base_url, _refusal = self._resolve_write_base_url(company)
        staged = self.staged.newest(tenant_id, company.id, _PO[1], f"{company.database_name}:{po_doc_key}")
        day = _doc_date(staged.raw_json if staged else None) or doc_date
        if base_url is None or day is None:
            return None
        doc_no = _staged_doc_no(staged)
        log = self.new_call_log(company, kind="PO", doc_key=po_doc_key, doc_no=doc_no, key_id=key_id)
        self.db.commit()  # no transaction open during the GET
        try:
            fresh = self._reader_for(base_url, log).get_document("PO", po_doc_key, day, doc_no=doc_no)
        except DocReadError:
            return None
        row = next((r for r in fresh.get("Details") or [] if r.get("DtlKey") == po_dtl_key), None)
        return None if row is None else _dec(row.get("Qty"))

    @staticmethod
    def _operation(
        operations: "OperationService", op: str, tenant_id: str, company_id: str, key_id: Optional[str],
        idempotency_key: Optional[str], params: Dict[str, Any],
    ) -> WriteActionResult:
        """Run a plan 57 operation and answer in the plan 55 shape (plus the
        operation fields); no key given = a fresh one (not idempotent, as before)."""
        result = operations.run(
            tenant_id=tenant_id, company_id=company_id, key_id=key_id,
            idempotency_key=idempotency_key or uuid.uuid4().hex, op=op, params=params,
        )
        return WriteActionResult(
            None, result.outcome, result.error_code, result.message, result.document,
            operation_id=result.operation_id, warnings=result.warnings,
            replaced_lines=result.replaced_lines, doc_key=result.doc_key, doc_no=result.doc_no,
            detail=result.detail, returned_to=result.returned_to,
        )

    def unlink(
        self,
        *,
        tenant_id: str,
        company_id: str,
        po_doc_key: int,
        po_dtl_key: int,
        expected_last_modified: Optional[str] = None,
        key_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        operations: Optional["OperationService"] = None,
        doc_date: Optional[date] = None,
        pool_location: Optional[str] = None,
        return_to_dtl_key: Optional[int] = None,
    ) -> WriteActionResult:
        """With ``operations`` (the gateway): the ``unlink_row`` operation runs. Without
        it the plan 55 flow. Both send ONE replace PUT (plan 61 F4): AutoCount never
        edits a link in place."""
        if operations is None:  # plan 55 path (live runner only): no pool return; the gateway always has operations
            plan = _Plan(ACTION_UNLINK, _PO, po_doc_key, po_dtl_key)
            return self._run(plan, tenant_id, company_id, expected_last_modified, key_id)
        return self._operation(
            operations, "unlink_row", tenant_id, company_id, key_id, idempotency_key,
            {"doc_key": po_doc_key, "dtl_key": po_dtl_key, "doc_date": doc_date,
             "expected_last_modified": expected_last_modified,
             **({"pool_location": pool_location} if pool_location else {}),  # absent = today's hash
             **({"return_to_dtl_key": return_to_dtl_key} if return_to_dtl_key is not None else {})},  # plan 71
        )

    def spo_unlink(
        self,
        *,
        tenant_id: str,
        company_id: str,
        spo_doc_key: int,
        spo_dtl_key: int,
        expected_last_modified: Optional[str] = None,
        key_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        operations: Optional["OperationService"] = None,
        doc_date: Optional[date] = None,
    ) -> WriteActionResult:
        """With ``operations``: the ``spo_unlink_row`` operation (delete + add unlinked)."""
        if operations is None:
            plan = _Plan(ACTION_SPO_UNLINK, _SPO, spo_doc_key, spo_dtl_key)
            return self._run(plan, tenant_id, company_id, expected_last_modified, key_id)
        return self._operation(
            operations, "spo_unlink_row", tenant_id, company_id, key_id, idempotency_key,
            {"spo_doc_key": spo_doc_key, "spo_dtl_key": spo_dtl_key, "doc_date": doc_date,
             "expected_last_modified": expected_last_modified},
        )

    def relocate(
        self,
        *,
        tenant_id: str,
        company_id: str,
        po_doc_key: int,
        po_dtl_key: int,
        expected_last_modified: Optional[str] = None,
        key_id: Optional[str] = None,
        location: Optional[str] = None,
    ) -> WriteActionResult:
        """Move a linked PO row to its SO row's location (taken from staging); plan 70: to ``location``
        when the caller names one (checked against the Location master first)."""
        plan = _Plan(ACTION_RELOCATE, _PO, po_doc_key, po_dtl_key, location=clean_location(location))
        return self._run(plan, tenant_id, company_id, expected_last_modified, key_id)

    # ── flow ─────────────────────────────────────────────────────────────────

    def _run(
        self,
        plan: _Plan,
        tenant_id: str,
        company_id: str,
        expected_last_modified: Optional[str],
        key_id: Optional[str],
    ) -> WriteActionResult:
        company = CompanyRepository(self.db).get(tenant_id, company_id)
        if company is None:
            return WriteActionResult(None, OUTCOME_REFUSED, WRITE_DISABLED)
        self._settle_dead_operations(tenant_id, company.id, plan)
        row = self._new_row(plan, tenant_id, company.id, key_id)
        self._deadline = time.monotonic() + ACTION_DEADLINE_SECONDS
        self._put_sent = False
        self._call_log = self.new_call_log(
            company, kind=plan.kind[0], doc_key=plan.doc_key, key_id=key_id, action_id=row.id,
        )
        try:
            self._check_qty(plan, row)
            base_url = self._write_base_url(row, company)
            self._check_test_company(row, company)
            self._check_capability(plan, row)
            self._check_not_busy(row, tenant_id, company.id, plan.doc_key)
            self._check_no_operation(row, tenant_id, company.id, plan)
            row.outcome = OUTCOME_IN_FLIGHT
            try:
                self.db.commit()
            except IntegrityError:
                # lost the race to another in_flight action on this document
                self.db.rollback()
                return self._busy_after_race(plan, tenant_id, company.id, key_id)
        except _Stop as stop:
            return stop.result
        row_id = row.id
        self._lock_stack = ExitStack()
        po_lock = ExitStack()  # held to the end of the flow (the SO row lock is released after PUT 1)
        try:
            if plan.kind[0] == "PO":
                # the per-PO-document lock first (link_lock: PO, then SO rows); inside an operation that already
                # holds it, the held lock connection is reused
                try:
                    po_lock.enter_context(link_locks(self.db, company.id, po_doc_keys=[plan.doc_key]))
                except SoRowBusy:
                    return self._finish(row, OUTCOME_REFUSED, DOC_BUSY)
            if plan.action == ACTION_LINK and plan.so_dtl_key and not self.so_lock_held:
                # the over-link guard and PUT 1 run under the per-SO-row lock (link_lock), released once PUT 1
                # is verified and the index follows it; an operation that already holds it (split_link)
                # sets ``so_lock_held``
                try:
                    self._lock_stack.enter_context(so_row_locks(self.db, company.id, [plan.so_dtl_key]))
                except SoRowBusy:
                    return self._finish(row, OUTCOME_REFUSED, DOC_BUSY)
            return self._execute(plan, company, base_url, row, expected_last_modified)
        except _Stop as stop:
            return stop.result
        except Exception:  # noqa: BLE001 - the in_flight row must never be stranded
            logger.exception("autocount write-back flow failed (action %s)", row_id)
            self.db.rollback()
            # nothing was written yet: a refusal that does not block the document
            outcome = OUTCOME_PENDING if self._put_sent else OUTCOME_REFUSED
            return self._finish(row, outcome, INTERNAL_ERROR)
        finally:
            self._lock_stack.close()
            po_lock.close()
            self.db.rollback()

    def _settle_dead_operations(self, tenant_id: str, company_id: str, plan: _Plan) -> None:
        """SS-WRITE-STUCK-FREE: a dead never-applied run on the document is settled first (then it holds nothing
        for ``_check_no_operation``); called before the action row exists, so a settle commit never stores it."""
        from modules.autocount.write_back.operations import settle_never_applied_ops

        settle_never_applied_ops(self.db, tenant_id=tenant_id, company_id=company_id, doc_type=plan.kind[0],
                                 doc_key=plan.doc_key)

    def _check_no_operation(self, row: AcWriteAction, tenant_id: str, company_id: str, plan: _Plan) -> None:
        """An ``in_progress`` operation on the document (other than the one running this flow) holds it: its
        steps are not always ``in_flight`` actions, so the action busy check alone does not see it."""
        window = datetime.now(timezone.utc) - timedelta(seconds=BUSY_WINDOW_SECONDS)
        if OperationRepository(self.db).has_in_progress(
            tenant_id, company_id, plan.kind[0], plan.doc_key, window, exclude_id=self._operation_id,
        ):
            raise self._refuse(row, DOC_BUSY)

    def _check_capability(self, plan: _Plan, row: AcWriteAction) -> None:
        """Unlink and SPO unlink are refused outright while the vendor does not
        apply them (no request at all)."""
        flag = {ACTION_UNLINK: "unlink", ACTION_SPO_UNLINK: "spo_unlink"}.get(plan.action)
        if flag and not capabilities.VENDOR_CAPABILITIES[flag]:
            raise self._refuse(row, VENDOR_UNSUPPORTED)

    def _check_qty(self, plan: _Plan, row: AcWriteAction) -> None:
        """Quantity bounds before any document is read (H5)."""
        if plan.qty is None:
            return
        try:
            plan.qty = payloads.validate_qty(plan.qty)
        except WriteRefusal as exc:
            raise self._refuse(row, exc.code, str(exc)) from None


    def _busy_after_race(
        self, plan: _Plan, tenant_id: str, company_id: str, key_id: Optional[str]
    ) -> WriteActionResult:
        row = self._new_row(plan, tenant_id, company_id, key_id)
        return self._finish(row, OUTCOME_REFUSED, DOC_BUSY)

    def _new_row(
        self, plan: _Plan, tenant_id: str, company_id: str, key_id: Optional[str]
    ) -> AcWriteAction:
        return self.actions.add(
            AcWriteAction(
                tenant_id=tenant_id,
                company_id=company_id,
                action=plan.action,
                doc_type=plan.kind[0],
                doc_key=plan.doc_key,
                dtl_key=plan.dtl_key,
                outcome=OUTCOME_REFUSED,
                key_id=key_id,
                # PO-LINK-STUCK-RECONCILE-B: run by an operation (the split link), the action carries it from its
                # first commit, so a Resume finds the write even when the worker died before it was attached
                **({"operation_id": self._operation_id, "step": "split_link"} if self._operation_id else {}),
                **self._trace_columns(),
            )
        )




    def _execute(
        self,
        plan: _Plan,
        company: AcCompany,
        base_url: str,
        row: AcWriteAction,
        expected_last_modified: Optional[str],
    ) -> WriteActionResult:
        reader = self._reader_for(base_url)
        if plan.location and not self.location_checked:
            plan = replace(plan, location=self._checked_location(plan.location, row, reader))
        doc = self._read_fresh(plan.kind, plan.doc_key, company, row, reader, plan.doc_date)
        if expected_last_modified and doc.get("LastModified") != expected_last_modified:
            raise self._refuse(row, DOC_STALE)
        if plan.action == ACTION_LINK and not capabilities.VENDOR_CAPABILITIES["link_existing_row"] \
                and _whole_row(plan, doc):  # the whole-row switch off: refused after the one PO read
            raise self._refuse(row, VENDOR_UNSUPPORTED)
        so_doc = None
        if plan.so_doc_key is not None:
            so_doc = self._read_fresh(_SO, plan.so_doc_key, company, row, reader, plan.so_doc_date)
            self._log_doc(plan.kind[0], plan.doc_key, doc.get("DocNo"))  # back to the written document
        body = self._build(plan, company, row, doc, so_doc)
        row.before_json = payloads.public_doc(doc)
        row.request_json = body
        self.db.commit()  # in_flight + body committed before any PUT (AC-55-27)
        return self._put_and_verify(plan, company, base_url, row, reader, doc, body, so_doc)

    def _checked_location(self, code: str, row: AcWriteAction, reader: AutoCountDocReader) -> str:
        """Plan 70: AutoCount's own spelling of ``code``; an unknown code refuses ``LOCATION_UNKNOWN``, a
        failed read refuses with the read's code (nothing written either way: the key is released)."""
        self._check_deadline(row)
        self.db.commit()  # no transaction open during the GET (AC-55-27)
        try:
            found = known_locations(reader, [code]).get(code.casefold())
        except DocReadError as exc:
            raise self._refuse(row, exc.code) from None
        if found is None:
            raise self._refuse(row, LOCATION_UNKNOWN, unknown_location_message(code))
        return found

    def _read_fresh(
        self,
        kind: Tuple[str, str],
        doc_key: int,
        company: AcCompany,
        row: AcWriteAction,
        reader: AutoCountDocReader,
        date_hint: Optional[date] = None,
    ) -> Doc:
        ref = f"{company.database_name}:{doc_key}"
        staged = self.staged.newest(company.tenant_id, company.id, kind[1], ref)
        doc_date = _doc_date(staged.raw_json if staged else None) or date_hint
        if doc_date is None:
            raise self._refuse(row, self._missing_code(kind, company, ref))
        doc_no = _staged_doc_no(staged)
        self._log_doc(kind[0], doc_key, doc_no)
        self._check_deadline(row)
        self.db.commit()  # no transaction open during the GET (AC-55-27)
        try:
            return reader.get_document(kind[0], doc_key, doc_date, doc_no=doc_no)
        except DocReadError as exc:
            raise self._refuse(row, exc.code) from None

    def _log_doc(self, kind: str, doc_key: int, doc_no: Optional[str]) -> None:
        """The document the next logged calls belong to (plan 61 section 4.8)."""
        if self._call_log is not None:
            ctx = self._call_log.context
            ctx.doc_type, ctx.doc_key, ctx.doc_no = kind, doc_key, doc_no

    def _missing_code(self, kind: Tuple[str, str], company: AcCompany, ref: str) -> str:
        """``DOC_KIND_MISMATCH`` when the DocKey is staged as the OTHER PO-family
        entity (a PO key sent as an SPO, or the reverse), else ``DOC_UNKNOWN``."""
        other = {_PO[1]: _SPO[1], _SPO[1]: _PO[1]}.get(kind[1])
        if other and self.staged.newest(company.tenant_id, company.id, other, ref):
            return DOC_KIND_MISMATCH
        return DOC_UNKNOWN

    def _build(
        self,
        plan: _Plan,
        company: AcCompany,
        row: AcWriteAction,
        doc: Doc,
        so_doc: Optional[Doc],
    ) -> Doc:
        tenant_id = company.tenant_id
        try:
            if plan.action == ACTION_SPO_UNLINK:  # db3 cannot make an SPO: nothing proven (F14)
                raise WriteRefusal(VENDOR_UNSUPPORTED, "SPO unlink not applied by the vendor")
            spo_ref = self._spo_ref(tenant_id, company.id, plan.dtl_key)
            if plan.action == ACTION_RELOCATE:
                return payloads.build_relocate(
                    doc, plan.dtl_key, plan.location or self._so_location(company, doc, plan.dtl_key), spo_ref=spo_ref
                )
            if plan.action == ACTION_UNLINK:
                return payloads.build_unlink_row(doc, plan.dtl_key, spo_ref=spo_ref)
            assert so_doc is not None and plan.so_dtl_key is not None and plan.qty is not None
            if self.refuse_standing_link and payloads.take_standing_link(
                    payloads.standing_links(doc), plan.so_dtl_key, plan.qty):
                # SS-LINK-TRUST-AC: AutoCount already shows a PO row linked to this SO line for this qty
                raise WriteRefusal("ROW_ALREADY_LINKED", ALREADY_LINKED_MESSAGE)
            linked = self._so_linked_qty(company, doc, plan.so_dtl_key)
            so_row = next((r for r in so_doc.get("Details") or [] if r.get("DtlKey") == plan.so_dtl_key), None)
            return payloads.build_link(
                doc, plan.dtl_key, so_doc, plan.so_dtl_key, plan.qty, so_linked_qty=linked, spo_ref=spo_ref,
                note=payloads.so_link_note(so_doc, so_row) if so_row is not None else None,  # plan 66
                location=plan.location,  # plan 70
            )
        except WriteRefusal as exc:
            raise self._refuse(row, exc.code, str(exc)) from None

    def _so_location(self, company: AcCompany, po: Doc, dtl_key: int) -> str:
        """Location of the SO row the PO row links to, from the NEWEST staged SO
        record that holds that DtlKey; equally new records that disagree refuse
        ``SO_LOCATION_AMBIGUOUS``. Empty when the row is not linked or unstaged."""
        po_row = next((r for r in po.get("Details") or [] if r.get("DtlKey") == dtl_key), None)
        so_key = (po_row or {}).get("FromSODtlKey")
        if not so_key:
            return ""
        found = self._so_row(company.tenant_id, company.id, int(so_key))  # C.d: one indexed query
        if found is None:
            return ""
        _doc_no, location, ambiguous = found
        if ambiguous:
            raise WriteRefusal(SO_LOCATION_AMBIGUOUS, "staged sales order copies disagree")
        return location or ""

    def _so_linked_qty(self, company: AcCompany, fresh_po: Doc, so_dtl_key: int) -> Decimal:
        """Qty of the SO row already covered by PO rows: the fresh edited PO plus the
        indexed rows of every OTHER PO (``ac_po_so_link``, plan 62 D8)."""
        own_ref = f"{company.database_name}:{fresh_po.get('DocKey')}"
        total = sum(
            (_dec(r.get("Qty")) for r in fresh_po.get("Details") or [] if r.get("FromSODtlKey") == so_dtl_key),
            Decimal(0),
        )
        pending = OperationRepository(self.db).pending_link_qty(
            company.tenant_id, company.id, so_dtl_key, fresh_po.get("DocKey"))
        return total + pending + PoSoLinkRepository(self.db).linked_qty(
            company.tenant_id, company.id, so_dtl_key, except_ref=own_ref
        )

    def _put_and_verify(
        self,
        plan: _Plan,
        company: AcCompany,
        base_url: str,
        row: AcWriteAction,
        reader: AutoCountDocReader,
        before: Doc,
        body: Doc,
        so_doc: Optional[Doc] = None,
    ) -> WriteActionResult:
        client = self._client_for(base_url)
        self._check_deadline(row)
        self._put_sent = True
        try:  # a timeout is read back; only an idempotent edit is ever sent twice (timeout_readback)
            settled = self._send_settled(client, body, plan, reader, before)
        except WriteTransportError as exc:
            return self._finish(row, OUTCOME_PENDING, exc.code)
        if settled.pending is not None:
            message = timeout_readback.check_message(before.get("DocNo")) if settled.retried else ""
            return self._finish(row, OUTCOME_PENDING, settled.pending, message=message)
        if settled.after is not None:  # the PO changed after a timeout: the normal verify decides
            return self._verify_put(plan, company, base_url, client, row, reader, before, body, so_doc, settled.after,
                                    timeout_client=client)
        response = settled.response
        row.response_status = response.status_code
        # a failure keeps its status and the redacted text only (AC-57-47); a success as it came
        row.response_json = _safe_body(response.stored) if response.ok else {"text": vendor_message(response.stored, base_url)}
        if not response.ok:  # carry AutoCount's own (redacted, capped) text to the answer
            text = row.response_json["text"]
            # an AutoCount SQL timeout may commit later: unknown, the operation reads the PO before anything else
            code = VENDOR_TIMEOUT if is_vendor_timeout(text, vendor_class_of(response.body)) else "VENDOR_ERROR"
            return self._finish(row, OUTCOME_VENDOR_ERROR, code, message=text)
        self.db.commit()
        self._check_deadline(row)
        after = self._read_back(plan, reader, before)
        if isinstance(after, WriteActionResult):
            return self._finish(row, OUTCOME_PENDING, after.error_code)
        return self._verify_put(plan, company, base_url, client, row, reader, before, body, so_doc, after)

    def _send_settled(
        self, client: Any, body: Doc, plan: _Plan, reader: AutoCountDocReader, before: Doc,
        unchanged_from: Optional[Doc] = None,
    ) -> "timeout_readback.Settled":
        """One edit PUT through ``timeout_readback.send_settled``: on a timeout the PO is read back (``_read_back``)
        and compared with ``unchanged_from`` (default ``before``)."""
        base = before if unchanged_from is None else unchanged_from

        def read() -> Doc:
            after = self._read_back(plan, reader, before)
            if isinstance(after, WriteActionResult):
                raise DocReadError(after.error_code or "READ_FAILED")
            return after

        return timeout_readback.send_settled(
            client, "PUT", EDIT_PO_PATH, body, send=lambda: client.put(EDIT_PO_PATH, body), read=read,
            unchanged=lambda after: doc_unchanged(base, after), in_time=lambda: not self._expired(),
            before_read=self.db.commit,
        )

    @staticmethod
    def _partly_after_timeout(client: Any, result: WriteActionResult, doc_no: Any) -> WriteActionResult:
        """A PUT that timed out and then read back changed but NOT as sent: never retried, "Check in AutoCount"."""
        timeout_readback.note(client, "PUT", EDIT_PO_PATH, timeout_readback.PARTLY_SAVED)
        result.message = timeout_readback.check_message(doc_no) + (f" ({result.message})" if result.message else "")
        return result

    def _verify_put(
        self,
        plan: _Plan,
        company: AcCompany,
        base_url: str,
        client: Any,
        row: AcWriteAction,
        reader: AutoCountDocReader,
        before: Doc,
        body: Doc,
        so_doc: Optional[Doc],
        after: Doc,
        *,
        timeout_client: Any = None,
    ) -> WriteActionResult:
        """The PO as read back after the PUT, judged (moved out of ``_put_and_verify``). ``timeout_client`` = the PUT
        timed out and this is the timeout read-back: THIS PUT's own verdict is its decision row (a split's restore
        PUT that follows writes its own)."""
        row.after_json = payloads.public_doc(after)  # a read-back in hand is always verified, whatever the clock says
        changed = self._shipping_po_changed(row, before, after)
        if changed is not None:
            if timeout_client is not None:
                return self._partly_after_timeout(timeout_client, changed, after.get("DocNo"))
            return changed
        is_split = plan.action == ACTION_LINK and any(
            not r.get("DtlKey") for r in body.get("Details") or []
        )
        if plan.action == ACTION_RELOCATE:
            ok = verify_relocate(
                before, after, plan.dtl_key, str(body["Details"][0].get("Location")), body
            )
        elif is_split:
            # PO-LINK-STUCK-RECONCILE-B s5: the split is judged by the ONE link comparator the batches use
            ok, after = self._verify_split(plan, reader, before, body, after)
            row.after_json = payloads.public_doc(after)
        else:
            ok = verify_readback(before, after, body, ignore_new_row_location=is_split)
        if not ok:
            result = self._finish(row, OUTCOME_MISMATCH, "READBACK_MISMATCH")
            if timeout_client is not None:
                return self._partly_after_timeout(timeout_client, result, after.get("DocNo"))
            return result
        if timeout_client is not None:
            timeout_readback.note(timeout_client, "PUT", EDIT_PO_PATH, timeout_readback.SAVED_AFTER_TIMEOUT)
        if plan.action == ACTION_LINK:  # the next guard sees PUT 1 before the SO row lock is released
            refresh_po_links_from_doc(self.db, company.tenant_id, company.id,
                                      f"{company.database_name}:{plan.doc_key}", after)
            self.db.commit()
        self._lock_stack.close()
        if is_split and so_doc is not None and plan.so_dtl_key is not None:
            return self._finish_split(plan, company, client, row, reader, before, after, body, so_doc)
        result = self._finish(row, OUTCOME_DONE, document=after)
        self._note_stored_changes(result, row, before, after)
        self._stage(company, plan.kind[0], after)
        return result

    @staticmethod
    def _note_stored_changes(result: WriteActionResult, row: AcWriteAction, before: Doc, after: Doc) -> None:
        """Plan 73: a landed write that changed a stored field it did not intend to is a warning (names only in the
        log, the outcome unchanged)."""
        changed = stored_fields_changed(before, after)
        if changed:
            result.warnings.append(payloads.STORED_FIELDS_CHANGED)
            logger.warning("autocount stored fields changed op=%s doc=%s fields=%s",
                           row.id, after.get("DocKey"), ",".join(changed))

    def _verify_split(
        self, plan: _Plan, reader: AutoCountDocReader, before: Doc, body: Doc, after: Doc
    ) -> Tuple[bool, Doc]:
        """``(verified, the read judged)``. A read that does not verify is read ONCE more after a short wait
        (bounded by the action deadline) before it is called a mismatch: AutoCount may still be finishing the
        save when the first read runs (prod 20 Nov, op split_link)."""
        if verify_split(before, after, body, plan.dtl_key):
            return True, after
        if SPLIT_REREAD_WAIT_SECONDS <= 0 or self._expired():
            return False, after
        time.sleep(SPLIT_REREAD_WAIT_SECONDS)
        if self._expired():
            return False, after
        again = self._read_back(plan, reader, before)
        if isinstance(again, WriteActionResult):
            return False, after
        return verify_split(before, again, body, plan.dtl_key), again

    def _shipping_po_changed(self, row: AcWriteAction, before: Doc, after: Doc) -> Optional[WriteActionResult]:
        """SS-SHIPPINGPO-PRESERVE: a write that turned the PO into an SPO (or back) is never
        ``done``; both flags are logged."""
        if not payloads.shipping_po_changed(before, after):
            return None
        was, now = payloads.shipping_po_values(before, after)
        logger.error("autocount write changed ShippingPO %s -> %s (action %s, DocKey %s)",
                     was, now, row.id, after.get("DocKey"))
        return self._finish(row, OUTCOME_MISMATCH, payloads.SHIPPING_PO_CHANGED,
                            message=payloads.SHIPPING_PO_CHANGED_MESSAGE)

    def _read_back(
        self, plan: _Plan, reader: AutoCountDocReader, before: Doc
    ) -> "Doc | WriteActionResult":
        """The document as it reads now, or a pending result naming why not."""
        doc_date = _doc_date(before)
        if doc_date is None:
            return WriteActionResult(None, OUTCOME_PENDING, "READ_FAILED")
        try:
            return reader.get_document(plan.kind[0], plan.doc_key, doc_date, doc_no=before.get("DocNo"))
        except DocReadError as exc:
            return WriteActionResult(None, OUTCOME_PENDING, exc.code)

    @staticmethod
    def _with_sent_note(after: Doc, dtl_key: int, sent_row: Doc) -> Doc:
        """Plan 73 F2: ``after`` with the Further Description of row ``dtl_key`` taken from the row PUT 1 SENT
        (it already holds the merged note) when the read-back row lacks it. Never mutates ``after``."""
        row = next((r for r in after.get("Details") or [] if r.get("DtlKey") == dtl_key), None)
        if row is None or payloads.FURTHER_DESC in row or payloads.FURTHER_DESC not in sent_row:
            return after
        out = dict(after)
        out["Details"] = [dict(r, **{payloads.FURTHER_DESC: sent_row[payloads.FURTHER_DESC]}) if r is row else r
                          for r in after["Details"]]
        return out

    def _finish_split(
        self,
        plan: _Plan,
        company: AcCompany,
        client: AutoCountWriteClient,
        row: AcWriteAction,
        reader: AutoCountDocReader,
        before: Doc,
        after1: Doc,
        body1: Doc,
        so_doc: Doc,
    ) -> WriteActionResult:
        """Second write of a split link: put the vendor-placed new row back to what
        the split sent, at the SO row's location. AutoCount resets a new
        SO-transferred row to HQ, price 0 and an empty date (B4). Sent once; after a timeout it is
        read back and, unchanged, sent once more (it names its row: AUTOCOUNT-PO-TIMEOUT-READBACK).
        Only the location not landing is ``done`` with ``LOCATION_NOT_MOVED`` (the
        link stands); a price / date not landing is ``mismatch``
        ``ROW_VALUES_NOT_KEPT``, never a quiet ``done`` on a zero-priced row. The values are
        the batch's rule (plan 65 D2 / D4: the SO row's date, a percentage discount, the note)."""
        so_row = next((r for r in so_doc.get("Details") or [] if r.get("DtlKey") == plan.so_dtl_key), None)
        target = plan.location or (so_row.get("Location") if so_row is not None else None)  # plan 70
        so_link = payloads.so_link_values(so_doc, so_row) if so_row is not None else None
        before_keys = {r.get("DtlKey") for r in before.get("Details") or []}
        new_row = next(
            (
                r for r in after1.get("Details") or []
                if r.get("DtlKey") not in before_keys and r.get("FromSODtlKey") == plan.so_dtl_key
            ),
            None,
        )
        sent_new = next((r for r in body1.get("Details") or [] if not r.get("DtlKey")), {})
        wanted = payloads.transfer_restore(sent_new, target, so_link)
        restore = payloads.transfer_row_drift(wanted, new_row) if new_row is not None else {}
        if not restore:
            result = self._finish(row, OUTCOME_DONE, document=after1)
            self._note_stored_changes(result, row, before, after1)
            result.detail = new_row
            self._stage(company, plan.kind[0], after1)
            return result
        new_key = int(new_row["DtlKey"])  # type: ignore[index]
        values = {k: v for k, v in restore.items() if k != "Location"}
        # the note is never read back (plan 65 P3): sent, never judged
        readable = {k: v for k, v in restore.items() if k not in payloads.UNREADABLE_ROW_KEYS}
        readable_values = {k: v for k, v in values.items() if k not in payloads.UNREADABLE_ROW_KEYS}
        try:
            body2 = payloads.build_restore_transfer_row(self._with_sent_note(after1, new_key, sent_new), new_key, restore)
        except WriteRefusal:  # plan 73: the link landed, its read-back has no line notes and PUT 1 sent none: no restore
            self.db.commit()
            return self._finish(row, OUTCOME_MISMATCH, ROW_VALUES_NOT_KEPT, document=after1)
        first_status = row.response_status
        row.request_json = [body1, body2]
        row.response_json = [row.response_json, None]
        row.response_status = [first_status, None]
        row.after_json = [payloads.public_doc(after1), None]
        self.db.commit()  # no transaction open during the second write
        final, code = after1, LOCATION_NOT_MOVED
        verified = False
        # The link is verified: past the deadline the restore is simply not attempted
        # (no vendor call after it).
        settled_after: Optional[Doc] = None
        unknown_after_retry = False
        try:
            if self._expired():
                raise _SkipMove()
            # a timeout is read back against the PO after PUT 1; this PUT names its row: retried once when unchanged
            settled = self._send_settled(client, body2, plan, reader, before, unchanged_from=after1)
            if settled.pending is not None:
                unknown_after_retry = settled.retried
                raise WriteTransportError(settled.pending)
            if settled.after is not None:
                settled_after = settled.after
                raise _SkipMove()
            response = settled.response
        except _SkipMove:
            if settled_after is not None:  # the restore landed (in full or in part) after a timeout
                row.response_json = [row.response_json[0], {"error": timeout_readback.WRITE_TIMEOUT}]
                row.after_json = [payloads.public_doc(after1), payloads.public_doc(settled_after)]
                changed = self._shipping_po_changed(row, after1, settled_after)
                if changed is not None:
                    self.db.commit()
                    return self._partly_after_timeout(client, changed, settled_after.get("DocNo"))
                final = settled_after
                verified = True
                if verify_relocate(after1, settled_after, new_key, restore.get("Location"), body2, values):
                    code = None
        except WriteTransportError as exc:
            row.response_json = [row.response_json[0], {"error": exc.code}]
        else:
            row.response_json = [
                row.response_json[0],
                _safe_body(response.stored) if response.ok
                else {"text": vendor_message(response.stored, getattr(client, "base_url", ""))},
            ]
            row.response_status = [first_status, response.status_code]
            if response.ok and not self._expired():
                self.db.commit()
                after2 = self._read_back(plan, reader, before)
                if not isinstance(after2, WriteActionResult):
                    row.after_json = [payloads.public_doc(after1), payloads.public_doc(after2)]
                    changed = self._shipping_po_changed(row, after1, after2)
                    if changed is not None:
                        self.db.commit()
                        return changed
                    final = after2
                    verified = True
                    if verify_relocate(after1, after2, new_key, restore.get("Location"), body2, values):
                        code = None
        result = self._split_verdict(plan, company, row, before, final, new_key, code, verified, readable,
                                     readable_values)
        if settled_after is not None:  # the restore PUT timed out and read back changed: its decision row
            if result.outcome == OUTCOME_DONE and result.error_code is None:
                timeout_readback.note(client, "PUT", EDIT_PO_PATH, timeout_readback.SAVED_AFTER_TIMEOUT)
            else:
                self._partly_after_timeout(client, result, final.get("DocNo"))
        elif unknown_after_retry:  # sent twice, both timed out, still as before: only a person can tell
            result.message = timeout_readback.check_message(after1.get("DocNo")) + (
                f" ({result.message})" if result.message else "")
        return result

    def _split_verdict(
        self, plan: _Plan, company: AcCompany, row: AcWriteAction, before: Doc, final: Doc, new_key: int,
        code: Optional[str], verified: bool, readable: Doc, readable_values: Doc,
    ) -> WriteActionResult:
        """The split's answer once its restore PUT is settled (moved out of ``_finish_split`` unchanged)."""
        landed = next((r for r in final.get("Details") or [] if r.get("DtlKey") == new_key), {})
        if readable_values and (not verified or payloads.transfer_row_drift(readable_values, landed)):
            self.db.commit()
            return self._finish(row, OUTCOME_MISMATCH, ROW_VALUES_NOT_KEPT, document=final)
        if verified and code is not None and not payloads.transfer_row_drift(readable, landed):
            self.db.commit()  # restored, but something else moved
            return self._finish(row, OUTCOME_MISMATCH, "READBACK_MISMATCH")
        result = self._finish(row, OUTCOME_DONE, code, document=final)
        self._note_stored_changes(result, row, before, final)
        result.detail = row_of(final, new_key)
        self._stage(company, plan.kind[0], final)
        return result

    # ── staging + push ───────────────────────────────────────────────────────



def set_write_connection(
    db: Session, *, tenant_id: str, company_id: str, connection_id: str
) -> AcCompany:
    """Point a company's writes at a connection: same-tenant ``autocount``
    connection whose base URL passes the write guard (db3 only), else a
    ``WriteConnectionError`` with the company unchanged."""
    company = CompanyRepository(db).get(tenant_id, company_id)
    if company is None:
        raise WriteConnectionError("CONNECTION_NOT_FOUND")
    # AC-57-22: company-scoped data first. A company that reads SQL, or already holds
    # documents staged by another job, is a live book: it never gets a write connection.
    conn = ConnectionRepository(db).get_for_provider(tenant_id, connection_id, PROVIDER_KEY)
    base_url = "" if conn is None else str((conn.config_json or {}).get("baseUrl") or "")
    if conn is not None:
        try:  # the URL gate first: a book that may not be written is reported as such
            assert_write_allowed(base_url)
        except WriteNotAllowed as exc:
            raise WriteConnectionError(exc.code) from None
    guard.assert_test_company(db, tenant_id, company.id, book=guard.book_of(base_url))
    if conn is None:
        raise WriteConnectionError("CONNECTION_NOT_FOUND")
    company.write_connection_id = conn.id
    db.commit()
    return company
