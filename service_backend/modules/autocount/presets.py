"""AutoCount document mapping PRESETS (sprint-5/02, AC-02-16/17).

A brand-new SO/PO task's first clean save seeds its header+line mapping from
the documented AutoCount SQL pack, so an operator opening the Mapping tab for
the first time sees a complete, editable starting point rather than an empty
table. From that moment the DATABASE is the source of truth (the D5 rule
every other seed in this module already follows) - a preset is a STARTING
POINT, never re-applied, never a fallback an operator's edits could be
silently reverted to.

A row whose source column the task's ACTUAL query does not return lands
``is_enabled=False`` (still an ordinary, editable row - a stale
column-not-found chip in the UI, never a save-time error) rather than being
omitted, so a customer whose query differs slightly from the documented pack
still sees the full shape and fixes the picker in place.

``list_mapping_presets`` (sprint-5/02 S3, AC-02-16 "Use preset" action) is the
SAME registry read-only, database-substituted - the mapping editor's picker
and ``seed_document_mapping``'s first-save seed are two views of ONE table,
never two copies to drift apart.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from .canonical.documents import (
    ENTITY_CANCEL_PURCHASE_ORDER,
    ENTITY_CANCEL_SALES_ORDER,
    ENTITY_CONSIGNMENT,
    ENTITY_CONSIGNMENT_RETURN,
    ENTITY_PURCHASE_ORDER,
    ENTITY_SALES_ORDER,
    ENTITY_SHIPPING_ORDER,
    ENTITY_AR_OUTSTANDING,
    ENTITY_AR_DOCUMENTS,
    ENTITY_RECEIVABLE_ACCOUNTS,
    ENTITY_AR_KNOCKOFFS,
    ENTITY_GL_ACCOUNTS,
    ENTITY_GL_JOURNAL_LINES,
    ENTITY_CASH_SALE,
    ENTITY_CREDIT_NOTE,
    ENTITY_DEBIT_NOTE,
    ENTITY_INVOICE,
)
from .canonical.masters import (
    LOCKED_MAPPING_SOURCES,
    ENTITY_BRAND,
    ENTITY_BRANCH,
    ENTITY_CUSTOMER,
    ENTITY_ITEM_CLASS,
    ENTITY_PAYMENT_TERM,
    ENTITY_PRODUCT,
    ENTITY_PRODUCT_CATEGORY,
    ENTITY_STOCK_BALANCE,
    ENTITY_USER,
    ENTITY_UNIT_OF_MEASURE,
    ENTITY_WAREHOUSE,
    USER_SOURCE_COLUMNS,
)
from .mapping import DEFAULT_STATUS_FORMULA, SCOPE_HEADER, SCOPE_LINE
from .mapping_catalog import (
    accepted_fields,
    line_accepted_fields,
    line_required_field_names,
    required_field_names,
)
from .models import SOURCE_IMPL_AUTOCOUNT_HTTP, AcEntityConfig, AcFieldMapping


@dataclass(frozen=True)
class PresetField:
    """One preset-seeded mapping row."""

    source_path: str
    canonical_field: str
    transform: str
    formula: Optional[str] = None
    required: bool = False
    # sprint-5/10 (AC-10-74, R10) - present but seeded DISABLED, never
    # omitted: the operator can SEE the row exists and turn it on
    # deliberately, which an absent row cannot express. ANDed into
    # ``_seed_rows``'s own column-not-found ``is_enabled`` computation, so a
    # disabled preset row stays disabled even on a genuinely-first save
    # (``available_columns=None``, "nothing proven wrong yet" would
    # otherwise enable everything).
    #
    # review round 1 should-fix 7 - NOT ``repr=False``: hiding a real field
    # from ``repr()`` blinds `tests/test_autocount_so_ref.py`'s
    # ``sha256(repr(PO_PRESET))``/``SPO_PRESET`` drift guard to a genuine
    # future edit of any SO/PO/SPO preset row (the very thing that fingerprint
    # exists to catch). The fingerprint constants are RE-BASELINED instead
    # (their `enabled=True` is now visible on every row, zero row content
    # change) - see that file's own commit note.
    enabled: bool = True


@dataclass(frozen=True)
class DocumentPreset:
    label: str
    header_query: str
    line_query: str
    key_columns: Tuple[str, ...]
    watermark_column: str
    doc_date_column: str
    from_date: str
    filter_formula: Optional[str]
    header: Tuple[PresetField, ...]
    line: Tuple[PresetField, ...]
    # feat/line-fingerprint-sweep - a cheap GROUP BY over the line table,
    # scoped by the SAME header cut the fingerprint mismatch guard already
    # rides (`from_date`, `ItemCode`/`Qty NOT NULL`), run on an interval by
    # the incremental sweep to catch a line-only edit AutoCount never bumps
    # the header's `LastModified` for (prod finding: `SODTL.TransferedQty`
    # rising with no `SO.LastModified` change - see `sql_source/source.py`'s
    # own sweep docstring for the full mechanism).
    fingerprint_query: str = ""
    # SS-OPEN-BELOW-FLOOR - the keys (one column) of this entity's documents
    # AutoCount's AR still lists open. A reconcile also reads a document dated
    # before `from_date` when its key is here, header-only, so the AR
    # outstanding push can point at it (`SqlDbSource`, "open below the floor").
    open_query: str = ""
    # AR-DOCS-FEED-SS - one number (bound `:from_date`): the documents this feed
    # leaves out on purpose. A run reads it once and names it in its result.
    left_out_query: str = ""


# ``LineCount`` fingerprint mismatch guard (S2, review round 4) - a plain
# COLUMN-NAME CONVENTION, not an engine concept: both presets below select a
# ``LineCount`` aggregate over the OUTER APPLY (see the "LINE FINGERPRINT"
# note ahead of ``_SO_HEADER_QUERY``) purely for change detection. A paged
# document run (``SqlDbSource.fetch_page``) additionally treats a header row
# carrying this EXACT column name, with a value greater than zero, whose own
# ``lineQuery`` fetch came back with ZERO rows, as a genuine mismatch (a
# broken line query/join, not a real zero-line document) - staged FAILED,
# never silently accepted and never pushed. A task with no such column, or
# one reporting zero, is untouched by the guard - the engine itself stays
# fingerprint-agnostic.
LINE_COUNT_FINGERPRINT_COLUMN = "LineCount"

#     !!  ADDING A SELECTED COLUMN CHANGES THE ROW HASH (feat/spo-container-
#         number).  !!
# `_PO_HEADER_QUERY` now selects `h.Ref AS Ref` where it did not before; the
# change-detection engine hashes a header row over its OWN `result_columns`
# with no special knowledge of any one column (the same mechanism the
# `LineCount` fingerprint above rides), so every EXISTING shipping_order
# task re-stages every SPO once, as an update, the first run after this
# lane's backfill adds `Ref` to its `result_columns` - intended, not a bug:
# it is exactly how the newly-populated container number reaches Sorento.


# ── Sales Order ───────────────────────────────────────────────────────────────
#
#     !!  TABLE NAMES + AutoKey JOINS MATCH THE SQL PACK (S2, review round).  !!
# (`documentation/plans/sprint-4/22-autocount-db-etl-autocount-sql.md`.)
# Real AutoCount tables are `SO`/`SODTL`/`PO`/`PODTL` - the earlier
# `SO_Header`/`SO_Dtl`/`PO_Header`/`PO_Dtl` names (and a bare `DebtorAutoKey`/
# `ItemAutoKey`/`LocationAutoKey` column, as if AutoCount stored a master's
# key directly on the document) were placeholders that never matched a real
# schema OR the live tasks built against the pack. `ref_customer`/
# `ref_supplier`/`ref_product`/`ref_warehouse` mint `{database}:{AutoKey}` -
# a wrong/missing AutoKey means the reference can never resolve against the
# ALREADY-SYNCED master, so this is a functional-correctness fix, not a
# cosmetic one. `RequestedDeliveryDate`/`ExpectedDate` are simplified to the
# header's own UDF override column (never the pack's OUTER APPLY "first
# line's delivery date" fallback) - line-derived aggregates belong to the
# mapping engine's OWN `lines.*` facts (`DEFAULT_STATUS_FORMULA` already
# reads `lines.count`/`lines.open_count` that way), not a second SQL-side
# computation of the same shape.
#     !!  LINE FINGERPRINT (plan sprint-5/03 S4, AC-03-20).  !!
# Live 2026-09-05: header `LastModified` moved for only 19% of fulfilled
# June-2026 SOs - fulfilment (`TransferedQty` rising) is a LINE fact and
# would otherwise reach the sync only through a full reconcile pass whose
# HEADER hash happens to change for some unrelated reason. `LineCount`/
# `QtySum`/`TransferedSum`/`SubTotalSum`/`MaxDtlKey` are computed here, over
# the OUTER APPLY, so a line-only edit (a new line, a qty change, fulfilment)
# changes the HEADER row's own hash - the change-detection engine has no
# special knowledge of these columns at all, they are just ordinary result
# columns that happen to be line-derived. `ItemCode IS NOT NULL` drops
# description-only/sub-total display lines from the aggregate so a cosmetic
# note does not masquerade as a fulfilment/qty change.
#     !!  PSEUDO-LINE EXCLUSION (live finding, 2026-09).  !!
# AutoCount also lets a header carry a "pseudo-line" whose `ItemCode` IS
# present (the cut above alone does not drop it) but whose `Qty` is NULL
# and price is zero - a marker/bundle item such as `ItemCode 'PP'
# "PROMOTION PACKAGE"` that exists to group the real lines underneath it,
# never a real quantity to deliver. Left uncut, it inflates `LineCount`
# past what `lineQuery` (below) actually fetches once ITS OWN `Qty IS NOT
# NULL` cut drops the same row - a disagreement the LineCount-mismatch
# guard (S2, review round 4) reads as a broken line query on a perfectly
# normal document. 570 real SOs (18.6k marker lines) tripped exactly this
# before both queries carried the SAME `Qty IS NOT NULL` cut. The MIRROR
# gap (live 2026-09-06): a `NULL`-`ItemCode` display line (e.g. `Description
# 'CURRENCY ROUNDING DIFFERENCE'`, `Qty 1`) is dropped from the header
# aggregate by `ItemCode IS NOT NULL` but, before this fix, `lineQuery`
# carried no such cut - the row reached the mapper and failed the required
# `product_ref`. `lineQuery` now carries the SAME `ItemCode IS NOT NULL AND
# Qty IS NOT NULL` filter as the header fingerprint's `OUTER APPLY`, so a
# row either counts in both places or neither.
_SO_HEADER_QUERY = (
    "SELECT h.DocKey AS DocKey, h.DocNo AS DocNo, c.AutoKey AS DebtorAutoKey, "
    "h.SalesAgent AS SalesAgent, h.DocDate AS DocDate, "
    "h.UDF_DelDate AS RequestedDeliveryDate, h.Note AS Note, h.Ref AS Ref, "
    "h.Transferable AS Transferable, h.ShipInfo AS ShipInfo, "
    # DELIVERY-BRANCH-S5-SS - the SO's own customer branch (contract 2.20).
    "h.BranchCode AS BranchCode, "
    # SS-SO-MODIFIED-BY - who last changed / created the SO (`modified_by`).
    "h.LastModifiedUserID AS LastModifiedUserID, h.CreatedUserID AS CreatedUserID, "
    "h.Cancelled AS Cancelled, h.DebtorCode AS DebtorCode, "
    "h.DebtorName AS DebtorName, h.LastModified AS LastModified, "
    "l.LineCount AS LineCount, l.QtySum AS QtySum, l.TransferedSum AS TransferedSum, "
    "l.SubTotalSum AS SubTotalSum, l.MaxDtlKey AS MaxDtlKey "
    "FROM {database}.dbo.SO AS h "
    "LEFT JOIN {database}.dbo.Debtor AS c ON c.AccNo = h.DebtorCode "
    "OUTER APPLY ("
    "SELECT COUNT(*) AS LineCount, SUM(d.Qty) AS QtySum, "
    "SUM(d.TransferedQty) AS TransferedSum, SUM(d.SubTotal) AS SubTotalSum, "
    "MAX(d.DtlKey) AS MaxDtlKey "
    "FROM {database}.dbo.SODTL AS d "
    "WHERE d.DocKey = h.DocKey AND d.ItemCode IS NOT NULL AND d.Qty IS NOT NULL"
    ") AS l"
)
_SO_LINE_QUERY = (
    "SELECT d.DtlKey AS DtlKey, i.AutoKey AS ItemAutoKey, "
    "w.AutoKey AS LocationAutoKey, d.Qty AS Qty, "
    "d.TransferedQty AS TransferedQty, d.UnitPrice AS UnitPrice, "
    "d.DiscountAmt AS DiscountAmt, d.SubTotal AS SubTotal, d.UOM AS UOM, "
    "d.DeliveryDate AS DeliveryDate, d.ItemCode AS ItemCode, "
    "d.Description AS Description, d.Location AS Location, d.Seq AS Seq, "
    "d.FurtherDescription AS FurtherDescription, sh.SectionHeading AS SectionHeading "
    "FROM {database}.dbo.SODTL AS d "
    "LEFT JOIN {database}.dbo.Item AS i ON i.ItemCode = d.ItemCode "
    "LEFT JOIN {database}.dbo.Location AS w ON w.Location = d.Location "
    "OUTER APPLY (SELECT TOP 1 x.Description AS SectionHeading "
    "FROM {database}.dbo.SODTL AS x WHERE x.DocKey = d.DocKey AND x.Seq < d.Seq "
    "AND (x.ItemCode IS NULL OR x.Qty IS NULL) "
    "AND LTRIM(RTRIM(ISNULL(x.Description, ''))) <> '' "
    "ORDER BY x.Seq DESC, x.DtlKey DESC) AS sh "
    "WHERE d.DocKey = :doc_key AND d.ItemCode IS NOT NULL AND d.Qty IS NOT NULL"
)

# feat/line-fingerprint-sweep - prod finding SO419208 (DocKey 45672056):
# AutoCount updates `SODTL.TransferedQty` (a delivery transfer) WITHOUT
# bumping `SO.LastModified`, so a plain `LastModified > :since` incremental
# never sees the change and the CRM copy stays stale until the next daily
# reconcile. A cheap `GROUP BY` over the line table, scoped by the SAME
# `from_date`/`ItemCode`/`Qty NOT NULL` cuts the header's own OUTER APPLY
# fingerprint already makes (so a pseudo-line/display-line can never move
# this fingerprint either, the same live findings the header cuts closed),
# run once per sweep interval to CATCH what the header hash cannot.
#
# PO-FURTHER-DESC - the last two columns read the line notes, so a note-only edit
# re-sends its document. A note over 8,000 bytes (pictures) counts by length only:
# reading it on every check is slow, and a normal AutoCount save also moves the
# header's `LastModified`.
_LINE_NOTE_AGGREGATES = (
    ", SUM(CAST(DATALENGTH(d.FurtherDescription) AS bigint)) AS NoteBytes, "
    "CHECKSUM_AGG(CASE WHEN DATALENGTH(d.FurtherDescription) <= 8000 THEN "
    "BINARY_CHECKSUM(d.DtlKey, CAST(d.FurtherDescription AS varbinary(8000))) END) AS NoteSum"
)
_SO_FINGERPRINT_QUERY = (
    "SELECT d.DocKey AS DocKey, COUNT(*) AS LineCount, SUM(d.Qty) AS QtySum, "
    "SUM(d.TransferedQty) AS TransferedSum, MAX(d.DtlKey) AS MaxDtlKey"
    + _LINE_NOTE_AGGREGATES +
    " FROM {database}.dbo.SODTL AS d JOIN {database}.dbo.SO AS h ON h.DocKey = d.DocKey "
    "WHERE h.DocDate >= :from_date AND d.ItemCode IS NOT NULL AND d.Qty IS NOT NULL "
    "GROUP BY d.DocKey"
)

SO_PRESET = DocumentPreset(
    label="AutoCount SO",
    header_query=_SO_HEADER_QUERY,
    line_query=_SO_LINE_QUERY,
    key_columns=("DocKey",),
    watermark_column="LastModified",
    doc_date_column="DocDate",
    from_date="2026-01-01",
    filter_formula=None,
    header=(
        PresetField("DocNo", "so_number", "string", required=True),
        PresetField("DebtorAutoKey", "customer_ref", "ref_customer"),
        PresetField("SalesAgent", "sales_agent_ref", "ref_sales_agent"),
        PresetField("DocDate", "doc_date", "date"),
        PresetField("RequestedDeliveryDate", "requested_delivery_date", "date"),
        PresetField("Note", "internal_note", "string"),
        PresetField("Ref", "ref", "string"),
        PresetField("Transferable", "transferable", "bool"),
        # FULFIL-SO-REMARK - the Shipping Info text (PR number pattern).
        PresetField("ShipInfo", "ship_info", "string"),
        # DELIVERY-BRANCH-S5-SS - `SO.BranchCode` (contract 2.20).
        PresetField("BranchCode", "branch_code", "string"),
        # SS-SO-MODIFIED-BY - the two users behind the derived `modified_by`.
        PresetField("LastModifiedUserID", "last_modified_user_id", "string"),
        PresetField("CreatedUserID", "created_user_id", "string"),
        # SS-PO-REF - a per-company UDF the shared header query never selects
        # (SQL pack section 4b): `plan_rows` seeds it DISABLED unless the
        # task's own query returns a `UDFNote` column.
        PresetField("UDFNote", "po_ref", "string"),
        PresetField("Cancelled", "status", "string", formula=DEFAULT_STATUS_FORMULA, required=True),
        PresetField("DebtorCode", "customer_code", "string"),
        PresetField("DebtorName", "customer_name", "string"),
        PresetField("SalesAgent", "agent_code", "string"),
    ),
    line=(
        PresetField("DtlKey", "source_ref", "string", required=True),
        PresetField("ItemAutoKey", "product_ref", "ref_product", required=True),
        PresetField("LocationAutoKey", "warehouse_ref", "ref_warehouse"),
        PresetField("Qty", "qty_ordered", "decimal", required=True),
        PresetField("TransferedQty", "qty_delivered", "decimal"),
        PresetField("UnitPrice", "unit_price", "decimal"),
        PresetField("DiscountAmt", "discount", "decimal"),
        PresetField("SubTotal", "line_total", "decimal"),
        PresetField("UOM", "uom", "string"),
        PresetField("DeliveryDate", "required_date", "date"),
        PresetField("ItemCode", "product_code", "string"),
        PresetField("Description", "product_name", "string"),
        PresetField("Location", "warehouse_code", "string"),
        # S3 (AC-02-27) - the line queries already SELECT Seq; without a
        # preset row consuming it, line_number never reaches Sorento.
        PresetField("Seq", "line_number", "string"),
        # FULFIL-SO-REMARK - raw `FurtherDescription` (the CRM strips RTF) and
        # the nearest earlier text-only line's Description of the same document.
        PresetField("FurtherDescription", "line_remark", "string"),
        PresetField("SectionHeading", "section_heading", "string"),
        # SS-FURTHER-DESC-SEND - the same column, RAW (RTF bytes unchanged),
        # for the CRM's rich rendering (contract 2.16).
        PresetField("FurtherDescription", "further_description_rtf", "raw_text"),
    ),
    fingerprint_query=_SO_FINGERPRINT_QUERY,
)


# ── Purchase Order ────────────────────────────────────────────────────────────
# Same S2 table-name/AutoKey-join fix as SO above. `PurchaseAgent` (not
# `SalesAgent` - the earlier query's copy-paste from the SO header) is the
# pack's real PO agent column.
#
#     !!  ExpectedDate + currency MATCH THE PACK EXACTLY (SF2, security
#         re-review round) - PO HAS NO UDF_DelDate/UDF_Currency COLUMN.  !!
# The earlier version of this query invented `h.UDF_DelDate`/`h.UDF_Currency`
# by copying SO's "header UDF override" shape - PO has no such columns at
# all (documentation/plans/sprint-4/22-autocount-db-etl-autocount-sql.md
# section 3). The pack derives `ExpectedDate` via `OUTER APPLY MIN(d.
# DeliveryDate)` over PODTL (the first line's delivery date) and reads
# `currency` straight off `h.CurrencyCode` with NO override at the header
# level at all - `CanonicalPurchaseOrderLine` separately carries its OWN
# per-line `currency` (`COALESCE(d.UDF_Currency, h.CurrencyCode)`, pack
# section 4's line query) which is a LINE concern, not this header's.
# Line fingerprint (plan sprint-5/03 S4, AC-03-20 - see the SO header's own
# comment above for the 19%-of-fulfilled-SOs finding this closes) - added to
# the SAME `OUTER APPLY` that already computes `FirstDeliveryDate`, with the
# SAME `ItemCode IS NOT NULL` line filter, and the SAME pseudo-line
# exclusion (`Qty IS NOT NULL` - see the SO header's own comment above for
# the PROMOTION PACKAGE marker-item finding) PO/SPO share with SO.
# `_PO_LINE_QUERY` below (shared by PO and SPO) carries the SAME
# `ItemCode IS NOT NULL AND Qty IS NOT NULL` cut as this header's `OUTER
# APPLY` - see the SO header's own comment above for the live finding
# (`ItemCode NULL` display lines such as 'CURRENCY ROUNDING DIFFERENCE')
# this closes.
#     !!  LINE LINKAGE (sprint-5/06, AC-06-12/13) - PO/SPO ONLY.  !!
# `FromSODtlKey` (populated by AutoCount's stock "Transfer from S/O") points
# at the SODTL row a PO/SPO line was raised for; `FromDocType`/
# `FromDocDtlKey` (populated for an SPO transferred FROM a PO) point at the
# source PODTL row. Both are resolved to their OWN header's `DocKey`/`DocNo`
# here (never left as bare keys) so a mapped line carries enough to mint a
# ref (`mapping.py`) without a second round-trip. Four header-level
# aggregates (below) mirror this at the OUTER APPLY / fingerprint level, so
# change detection sees a link added/removed/re-pointed with NO line-level
# watermark. No `UDF_*` column here (D5, AC-06-24) - a per-company UDF
# (AED_SORENTO's ICB plugin) is a documented operator addition to the LIVE
# query, mapped to `from_so_external_*`, never baked into this shared text.
_PO_HEADER_QUERY = (
    "SELECT h.DocKey AS DocKey, h.DocNo AS DocNo, s.AutoKey AS CreditorAutoKey, "
    "h.PurchaseAgent AS SalesAgent, h.DocDate AS DocDate, "
    "CAST(l.FirstDeliveryDate AS date) AS ExpectedDate, h.Cancelled AS Cancelled, "
    "h.CreditorCode AS CreditorCode, h.CreditorName AS CreditorName, "
    "h.CurrencyCode AS CurrencyCode, h.LastModified AS LastModified, h.Ref AS Ref, "
    "l.LineCount AS LineCount, l.QtySum AS QtySum, l.TransferedSum AS TransferedSum, "
    "l.SubTotalSum AS SubTotalSum, l.MaxDtlKey AS MaxDtlKey, "
    "l.LinkedSOCount AS LinkedSOCount, l.FromSOKeySum AS FromSOKeySum, "
    "l.LinkedPOCount AS LinkedPOCount, l.FromPOKeySum AS FromPOKeySum "
    "FROM {database}.dbo.PO AS h "
    "LEFT JOIN {database}.dbo.Creditor AS s ON s.AccNo = h.CreditorCode "
    "OUTER APPLY ("
    "SELECT MIN(d.DeliveryDate) AS FirstDeliveryDate, COUNT(*) AS LineCount, "
    "SUM(d.Qty) AS QtySum, SUM(d.TransferedQty) AS TransferedSum, "
    "SUM(d.SubTotal) AS SubTotalSum, MAX(d.DtlKey) AS MaxDtlKey, "
    "SUM(CASE WHEN d.FromSODtlKey IS NOT NULL THEN 1 ELSE 0 END) AS LinkedSOCount, "
    "SUM(d.FromSODtlKey) AS FromSOKeySum, "
    "SUM(CASE WHEN d.FromDocType = 'PO' AND d.FromDocDtlKey IS NOT NULL THEN 1 ELSE 0 END) AS LinkedPOCount, "
    "SUM(CASE WHEN d.FromDocType = 'PO' THEN d.FromDocDtlKey END) AS FromPOKeySum "
    "FROM {database}.dbo.PODTL AS d "
    "WHERE d.DocKey = h.DocKey AND d.ItemCode IS NOT NULL AND d.Qty IS NOT NULL"
    ") AS l"
)
_PO_LINE_QUERY = (
    "SELECT d.DtlKey AS DtlKey, i.AutoKey AS ItemAutoKey, "
    "w.AutoKey AS LocationAutoKey, d.Qty AS Qty, "
    "d.TransferedQty AS TransferedQty, d.UnitPrice AS UnitPrice, "
    "d.DiscountAmt AS DiscountAmt, d.SubTotal AS SubTotal, d.UOM AS UOM, "
    "d.DeliveryDate AS ExpectedDate, d.ItemCode AS ItemCode, "
    "d.Description AS Description, d.Location AS Location, d.Seq AS Seq, "
    "d.FromSODtlKey AS FromSODtlKey, so.DocKey AS FromSODocKey, "
    "so.DocNo AS FromSODocNo, d.FromSODocList AS FromSODocList, "
    "CASE WHEN d.FromDocType = 'PO' THEN d.FromDocDtlKey END AS FromPODtlKey, "
    "sh.DocKey AS FromPODocKey, sh.DocNo AS FromPODocNo "
    "FROM {database}.dbo.PODTL AS d "
    "LEFT JOIN {database}.dbo.Item AS i ON i.ItemCode = d.ItemCode "
    "LEFT JOIN {database}.dbo.Location AS w ON w.Location = d.Location "
    "LEFT JOIN {database}.dbo.SODTL AS sd ON sd.DtlKey = d.FromSODtlKey "
    "LEFT JOIN {database}.dbo.SO AS so ON so.DocKey = sd.DocKey "
    "LEFT JOIN {database}.dbo.PODTL AS src ON src.DtlKey = d.FromDocDtlKey AND d.FromDocType = 'PO' "
    "LEFT JOIN {database}.dbo.PO AS sh ON sh.DocKey = src.DocKey "
    "WHERE d.DocKey = :doc_key AND d.ItemCode IS NOT NULL AND d.Qty IS NOT NULL"
)

# SS-FURTHER-DESC-SEND - the PO task's OWN line query: the shared PO/SPO text
# plus the raw `FurtherDescription` (RTF; `further_description_rtf`, 2.16). SPO
# keeps `_PO_LINE_QUERY` unchanged (out of this lane's scope).
_PO_ONLY_LINE_QUERY = _PO_LINE_QUERY.replace(
    "sh.DocKey AS FromPODocKey, sh.DocNo AS FromPODocNo ",
    "sh.DocKey AS FromPODocKey, sh.DocNo AS FromPODocNo, "
    "d.FurtherDescription AS FurtherDescription ", 1,
)

# feat/line-fingerprint-sweep - the PO/PODTL equivalent of `_SO_FINGERPRINT_
# QUERY` above (see that constant's own comment for the mechanism), shared
# by PO and SPO exactly like their header/line queries already are. Same
# four link aggregates as the header's own OUTER APPLY (AC-06-13) - a link
# added/removed/re-pointed with NO other column change still moves this
# fingerprint, catching what the header hash alone might miss between
# reconciles.
_PO_FINGERPRINT_QUERY = (
    "SELECT d.DocKey AS DocKey, COUNT(*) AS LineCount, SUM(d.Qty) AS QtySum, "
    "SUM(d.TransferedQty) AS TransferedSum, MAX(d.DtlKey) AS MaxDtlKey, "
    "SUM(CASE WHEN d.FromSODtlKey IS NOT NULL THEN 1 ELSE 0 END) AS LinkedSOCount, "
    "SUM(d.FromSODtlKey) AS FromSOKeySum, "
    "SUM(CASE WHEN d.FromDocType = 'PO' AND d.FromDocDtlKey IS NOT NULL THEN 1 ELSE 0 END) AS LinkedPOCount, "
    "SUM(CASE WHEN d.FromDocType = 'PO' THEN d.FromDocDtlKey END) AS FromPOKeySum "
    "FROM {database}.dbo.PODTL AS d JOIN {database}.dbo.PO AS h ON h.DocKey = d.DocKey "
    "WHERE h.DocDate >= :from_date AND d.ItemCode IS NOT NULL AND d.Qty IS NOT NULL "
    "GROUP BY d.DocKey"
)

# PO-FURTHER-DESC - the PO task's own line check also reads the notes it sends;
# SPO sends none and keeps the shared text.
_PO_ONLY_FINGERPRINT_QUERY = _PO_FINGERPRINT_QUERY.replace(
    " FROM {database}.dbo.PODTL AS d", _LINE_NOTE_AGGREGATES + " FROM {database}.dbo.PODTL AS d", 1,
)

# addendum §3/§9 - a PO task filters OUT the SPO-numbered documents its
# sibling SPO task owns (and vice versa, once ENTITY_SHIPPING_ORDER exists in
# slice S3). Seeded now so a PO task created in this slice already carries
# the documented string - not yet EVALUATED at fetch time (AC-02-11, S3).
_PO_FILTER_FORMULA = 'not(startswith(upper(trim(DocNo)), "SPO-"))'

PO_PRESET = DocumentPreset(
    label="AutoCount PO",
    header_query=_PO_HEADER_QUERY,
    line_query=_PO_ONLY_LINE_QUERY,
    key_columns=("DocKey",),
    watermark_column="LastModified",
    doc_date_column="DocDate",
    from_date="2026-01-01",
    filter_formula=_PO_FILTER_FORMULA,
    header=(
        PresetField("DocNo", "po_number", "string", required=True),
        PresetField("CreditorAutoKey", "supplier_ref", "ref_supplier"),
        PresetField("DocDate", "issue_date", "date"),
        PresetField("ExpectedDate", "expected_date", "date"),
        # SF2 (security re-review round) - matches the pack exactly: PO
        # has no UDF currency override at the HEADER level (that lives on
        # PODTL's own line, a separate concern - see the header query's
        # own comment above).
        PresetField("CurrencyCode", "currency", "string"),
        # SF-a (code-review round) - the pack is explicit: "Do NOT map
        # internal_note on PO" (section 3). A Note->internal_note row was
        # left over from copying SO's shape; PO's header query no longer
        # even selects Note (SF2), so this row would have sat is_enabled
        # =False forever - deleted outright rather than left disabled.
        PresetField("Cancelled", "status", "string", formula=DEFAULT_STATUS_FORMULA, required=True),
        PresetField("CreditorCode", "supplier_code", "string"),
        PresetField("CreditorName", "supplier_name", "string"),
        PresetField("SalesAgent", "agent_code", "string"),
    ),
    line=(
        PresetField("DtlKey", "source_ref", "string", required=True),
        PresetField("ItemAutoKey", "product_ref", "ref_product", required=True),
        PresetField("LocationAutoKey", "warehouse_ref", "ref_warehouse"),
        PresetField("Qty", "qty_ordered", "decimal", required=True),
        PresetField("TransferedQty", "qty_received", "decimal"),
        PresetField("UnitPrice", "unit_cost", "decimal"),
        PresetField("DiscountAmt", "discount", "decimal"),
        PresetField("SubTotal", "line_total", "decimal"),
        PresetField("UOM", "uom", "string"),
        PresetField("ExpectedDate", "expected_date", "date"),
        PresetField("ItemCode", "product_code", "string"),
        PresetField("Description", "product_name", "string"),
        PresetField("Location", "warehouse_code", "string"),
        # S3 (AC-02-27) - the line queries already SELECT Seq; without a
        # preset row consuming it, line_number never reaches Sorento.
        PresetField("Seq", "line_number", "string"),
        # sprint-5/06 (AC-06-14) - line linkage: enabled, not-required (an
        # unlinked line is the common case, never a save-time error).
        PresetField("FromSODocKey", "from_so_doc_key", "int"),
        PresetField("FromSODtlKey", "from_so_line_key", "int"),
        PresetField("FromSODocList", "from_so_numbers", "string_list"),
        PresetField("FromPODocKey", "from_po_doc_key", "int"),
        PresetField("FromPODtlKey", "from_po_line_key", "int"),
        PresetField("FromPODocNo", "from_po_number", "string"),
        # SS-FURTHER-DESC-SEND - the raw line Further Description (RTF, bytes
        # unchanged), same field as the SO line's (contract 2.16).
        PresetField("FurtherDescription", "further_description_rtf", "raw_text"),
    ),
    fingerprint_query=_PO_ONLY_FINGERPRINT_QUERY,
)

# ── Shipping Order ────────────────────────────────────────────────────────────
# addendum §3/§9 - the PO task's sibling: same PO_Header/PO_Dtl tables (a
# shipping order is a specially-numbered PO in AutoCount), split by the
# OPPOSITE `filterFormula` (SPO- prefix IN, not out). No `internal_note` -
# Sorento's shipping-order schema carries no such field either (same rule as
# PO's own).
_SPO_FILTER_FORMULA = 'startswith(upper(trim(DocNo)), "SPO-")'

# SS-SPO-CONTAINER-SHIPINFO - some SPOs carry no `PO.Ref` but hold the
# container number in the header `PO.ShipInfo` (e.g. "CSNU7568570" or
# "18.06.26 CSNU7568570"). The SPO header's `Ref` column is therefore: `h.Ref`
# when not blank (byte-identical to before, so no other SPO's row hash moves),
# else the first ISO 6346-shaped token in `h.ShipInfo` (3 letters + U/J/Z + 7
# digits, not inside a longer code; padded with spaces so a token at either
# end still has a boundary), uppercased, else `h.Ref`. Free text such as
# "BY COURIER" never becomes a container. Same column name, so the existing
# `Ref -> container_number` row, `result_columns` and the compared set stay
# as they are: only an SPO whose container actually changes re-stages.
# Built-ins only (PATINDEX/SUBSTRING/CASE) - nothing missing below
# compatibility level 110 (the 0059 TRY_CONVERT lesson).
_ISO6346_LIKE = (
    "%[^A-Z0-9][A-Z][A-Z][A-Z][UJZ]"
    "[0-9][0-9][0-9][0-9][0-9][0-9][0-9][^A-Z0-9]%"
)
_PADDED_SHIP_INFO = "' ' + h.ShipInfo + ' '"
_SPO_CONTAINER_REF = (
    "CASE WHEN LTRIM(RTRIM(ISNULL(h.Ref, ''))) <> '' THEN h.Ref "
    f"WHEN PATINDEX('{_ISO6346_LIKE}', {_PADDED_SHIP_INFO}) > 0 "
    f"THEN UPPER(SUBSTRING({_PADDED_SHIP_INFO}, "
    f"PATINDEX('{_ISO6346_LIKE}', {_PADDED_SHIP_INFO}) + 1, 11)) "
    "ELSE h.Ref END AS Ref, "
)
_SPO_HEADER_QUERY = _PO_HEADER_QUERY.replace("h.Ref AS Ref, ", _SPO_CONTAINER_REF, 1)

SPO_PRESET = DocumentPreset(
    label="AutoCount SPO",
    header_query=_SPO_HEADER_QUERY,
    line_query=_PO_LINE_QUERY,
    key_columns=("DocKey",),
    watermark_column="LastModified",
    doc_date_column="DocDate",
    from_date="2026-01-01",
    filter_formula=_SPO_FILTER_FORMULA,
    header=(
        PresetField("DocNo", "spo_number", "string", required=True),
        PresetField("CreditorAutoKey", "supplier_ref", "ref_supplier"),
        PresetField("DocDate", "issue_date", "date"),
        PresetField("ExpectedDate", "expected_date", "date"),
        # SF2 (security re-review round) - matches the pack exactly: PO
        # has no UDF currency override at the HEADER level (that lives on
        # PODTL's own line, a separate concern - see the header query's
        # own comment above).
        PresetField("CurrencyCode", "currency", "string"),
        PresetField("Cancelled", "status", "string", formula=DEFAULT_STATUS_FORMULA, required=True),
        PresetField("CreditorCode", "supplier_code", "string"),
        PresetField("CreditorName", "supplier_name", "string"),
        PresetField("SalesAgent", "agent_code", "string"),
        # feat/spo-container-number - AutoCount's generic `PO.Ref` is where
        # Sorento's 68,519-allocation gap traces to: nothing selected it, so
        # every SPO reached Sorento with no container. SPO-only (a PO is not
        # a container booking) - PO_PRESET deliberately carries no row
        # sourced from Ref. `PO.UDF_ShipOrder` ('T'/'F', a per-company UDF)
        # would let a company route non-SPO-numbered documents through this
        # same field too; that is a documented backlog follow-up
        # (BL-SS-*, "PO.UDF_ShipOrder routing"), not built here.
        PresetField("Ref", "container_number", "string"),
    ),
    line=(
        PresetField("DtlKey", "source_ref", "string", required=True),
        PresetField("ItemAutoKey", "product_ref", "ref_product", required=True),
        PresetField("LocationAutoKey", "warehouse_ref", "ref_warehouse"),
        PresetField("Qty", "qty_ordered", "decimal", required=True),
        PresetField("TransferedQty", "qty_received", "decimal"),
        PresetField("UnitPrice", "unit_cost", "decimal"),
        PresetField("UOM", "uom", "string"),
        PresetField("ExpectedDate", "expected_date", "date"),
        PresetField("ItemCode", "product_code", "string"),
        PresetField("Description", "product_name", "string"),
        PresetField("Location", "warehouse_code", "string"),
        # S3 (AC-02-27) - the line queries already SELECT Seq; without a
        # preset row consuming it, line_number never reaches Sorento.
        PresetField("Seq", "line_number", "string"),
        # sprint-5/06 (AC-06-14) - line linkage: enabled, not-required (an
        # unlinked line is the common case, never a save-time error).
        PresetField("FromSODocKey", "from_so_doc_key", "int"),
        PresetField("FromSODtlKey", "from_so_line_key", "int"),
        PresetField("FromSODocList", "from_so_numbers", "string_list"),
        PresetField("FromPODocKey", "from_po_doc_key", "int"),
        PresetField("FromPODtlKey", "from_po_line_key", "int"),
        PresetField("FromPODocNo", "from_po_number", "string"),
    ),
    fingerprint_query=_PO_FINGERPRINT_QUERY,
)

# ── AC-CANCEL-PULL - Cancel SO / Cancel PO / Consignment / Consignment Return ──
#
# Four LINKED documents on the SAME shape (schema read live from the SORENTO
# book 2026-10-13, counts and column names only):
#
#   XS / XSDTL                               Cancel SO     - Debtor side
#   XP / XPDTL                               Cancel PO     - Creditor side
#   Consignment / ConsignmentDTL             CG- notes     - Debtor side, no source doc
#   ConsignmentReturn / ConsignmentReturnDTL CG returns    - Debtor side, FromDocType 'CG'
#
# Every header has `DocKey` (PK), `DocNo`, `DocDate`, `Cancelled` ('T'/'F'),
# `Ref`, `Note` and `LastModified datetime NOT NULL` - the same incremental
# cursor SO/PO ride. Every DTL has `DtlKey`, `DocKey`, `Seq`, `ItemCode`,
# `Location`, `Qty`, `UOM`, `UnitPrice`, `SubTotal`, `Description` and the
# link triple `FromDocType`/`FromDocNo`/`FromDocDtlKey`, all selected verbatim.
# `FromDocDtlKey` facts (XSDTL, SORENTO, crew read-only count 2026-10-13):
# every line keyed until Oct 2024 (2023: 7,898/7,898; 2024: 5,420/6,544,
# Nov 2024 only 208/658), and ALWAYS NULL from Dec 2024 on (2025: 0/7,553;
# 2026: 0/5,510) while `FromDocNo` stays filled. The other DTL tables were not
# broken down by year. The API's DO lines carry `FromDocDtlKey` 0 always. The
# link triple is sent verbatim; how a line is linked to its source line is the
# CRM's rule (owner: exact links only - decision on recovering line keys is
# pending), never inferred here.
#
# The SAME pseudo/display-line cut as SO/PO (`ItemCode IS NOT NULL AND Qty IS
# NOT NULL`) in BOTH the header `LineCount` aggregate and the line fetch:
# XSDTL carries 56 item lines with a NULL Qty and 123 NULL-item lines with a
# Qty, exactly the two shapes the SO live findings closed.
#
# WIRE (CRM #1623): the record sent is these SELECTed rows themselves (the
# DO/GRN doc-feed shape - header columns + `Details`), so every column keeps
# its AutoCount name (`PurchaseAgent`, not an alias) and every line carries
# its `DocKey`. The master-ref joins (`*AutoKey`) and fingerprint aggregates
# are stripped before sending (`canonical.documents.LINKED_*_INTERNAL_COLUMNS`).
#
# Table and column names below are CODE CONSTANTS - never operator input.
# `{database}` is substituted from the task's own company, exactly like the
# SO/PO/SPO presets above.

# Status for a document that has no "fulfilled" quantity: voided or not.
LINKED_DOCUMENT_STATUS_FORMULA = 'if(Cancelled == "T", "cancelled", "open")'

_DEBTOR_PARTY = (
    "c.AutoKey AS DebtorAutoKey, h.DebtorCode AS DebtorCode, "
    "h.DebtorName AS DebtorName, h.SalesAgent AS SalesAgent",
    "LEFT JOIN {database}.dbo.Debtor AS c ON c.AccNo = h.DebtorCode",
)
_CREDITOR_PARTY = (
    "s.AutoKey AS CreditorAutoKey, h.CreditorCode AS CreditorCode, "
    "h.CreditorName AS CreditorName, h.PurchaseAgent AS PurchaseAgent",
    "LEFT JOIN {database}.dbo.Creditor AS s ON s.AccNo = h.CreditorCode",
)

_LINKED_LINE_CUT = "d.ItemCode IS NOT NULL AND d.Qty IS NOT NULL"


def _linked_header_query(
    header_table: str, line_table: str, party: Tuple[str, str], *, transferred: bool = False,
) -> str:
    """``transferred`` (AC-CONSIGN-PULL, consignment only): a
    ``TransferedSum`` aggregate - a transfer out of a consignment may not
    bump the header ``LastModified``, so the header hash must move on it."""
    party_columns, party_join = party
    transferred_out = ", l.TransferedSum AS TransferedSum" if transferred else ""
    transferred_in = ", SUM(d.TransferedQty) AS TransferedSum" if transferred else ""
    return (
        "SELECT h.DocKey AS DocKey, h.DocNo AS DocNo, h.DocDate AS DocDate, "
        f"{party_columns}, h.Ref AS Ref, h.Description AS Description, "
        "h.RefDocNo AS RefDocNo, h.CurrencyCode AS CurrencyCode, "
        "h.Note AS Note, h.Cancelled AS Cancelled, "
        "h.LastModified AS LastModified, "
        "l.LineCount AS LineCount, l.QtySum AS QtySum, "
        "l.SubTotalSum AS SubTotalSum, l.MaxDtlKey AS MaxDtlKey, "
        "l.LinkedLineCount AS LinkedLineCount, l.FromDocKeySum AS FromDocKeySum"
        f"{transferred_out} "
        f"FROM {{database}}.dbo.{header_table} AS h "
        f"{party_join} "
        "OUTER APPLY ("
        "SELECT COUNT(*) AS LineCount, SUM(d.Qty) AS QtySum, "
        "SUM(d.SubTotal) AS SubTotalSum, MAX(d.DtlKey) AS MaxDtlKey, "
        "COUNT(d.FromDocDtlKey) AS LinkedLineCount, "
        "SUM(d.FromDocDtlKey) AS FromDocKeySum"
        f"{transferred_in} "
        f"FROM {{database}}.dbo.{line_table} AS d "
        f"WHERE d.DocKey = h.DocKey AND {_LINKED_LINE_CUT}"
        ") AS l"
    )


def _linked_line_query(line_table: str, *, transferred: bool = False) -> str:
    transferred_col = "d.TransferedQty AS TransferedQty, " if transferred else ""
    return (
        "SELECT d.DocKey AS DocKey, d.DtlKey AS DtlKey, d.Seq AS Seq, "
        "i.AutoKey AS ItemAutoKey, "
        "d.ItemCode AS ItemCode, d.Description AS Description, "
        "w.AutoKey AS LocationAutoKey, d.Location AS Location, d.Qty AS Qty, "
        "d.UOM AS UOM, d.UnitPrice AS UnitPrice, d.SubTotal AS SubTotal, "
        f"{transferred_col}"
        "d.FromDocType AS FromDocType, d.FromDocNo AS FromDocNo, "
        "d.FromDocDtlKey AS FromDocDtlKey "
        f"FROM {{database}}.dbo.{line_table} AS d "
        "LEFT JOIN {database}.dbo.Item AS i ON i.ItemCode = d.ItemCode "
        "LEFT JOIN {database}.dbo.Location AS w ON w.Location = d.Location "
        f"WHERE d.DocKey = :doc_key AND {_LINKED_LINE_CUT}"
    )


def _linked_fingerprint_query(
    header_table: str, line_table: str, *, transferred: bool = False,
) -> str:
    """The line-only-edit sweep (see `_SO_FINGERPRINT_QUERY`). Catches a line
    added/removed, a qty change and a change to a FILLED `FromDocDtlKey`;
    it does NOT see a text-only edit of `FromDocNo`/`ItemCode`/`Location`
    on an existing line (no portable text aggregate) - those reach the CRM
    on the next reconcile or the next header `LastModified` bump."""
    return (
        "SELECT d.DocKey AS DocKey, COUNT(*) AS LineCount, SUM(d.Qty) AS QtySum, "
        "MAX(d.DtlKey) AS MaxDtlKey, SUM(d.FromDocDtlKey) AS FromDocKeySum, "
        "COUNT(d.FromDocDtlKey) AS LinkedLineCount"
        f"{', SUM(d.TransferedQty) AS TransferedSum' if transferred else ''} "
        f"FROM {{database}}.dbo.{line_table} AS d "
        f"JOIN {{database}}.dbo.{header_table} AS h ON h.DocKey = d.DocKey "
        f"WHERE h.DocDate >= :from_date AND {_LINKED_LINE_CUT} "
        "GROUP BY d.DocKey"
    )


def _linked_header_fields(
    party_prefix: str, party_source: str, ref_transform: str, agent_column: str,
) -> Tuple[PresetField, ...]:
    return (
        PresetField("DocNo", "doc_no", "string", required=True),
        PresetField("DocDate", "doc_date", "date"),
        PresetField(
            "Cancelled", "status", "string", formula=LINKED_DOCUMENT_STATUS_FORMULA,
        ),
        PresetField(f"{party_source}AutoKey", f"{party_prefix}_ref", ref_transform),
        PresetField(f"{party_source}Code", f"{party_prefix}_code", "string"),
        PresetField(f"{party_source}Name", f"{party_prefix}_name", "string"),
        PresetField(agent_column, "agent_code", "string"),
        PresetField("Ref", "ref", "string"),
        PresetField("Note", "note", "string"),
    )


_LINKED_LINE_FIELDS: Tuple[PresetField, ...] = (
    PresetField("DtlKey", "source_ref", "string", required=True),
    PresetField("Seq", "line_number", "string"),
    PresetField("ItemAutoKey", "product_ref", "ref_product"),
    PresetField("ItemCode", "product_code", "string", required=True),
    PresetField("Description", "product_name", "string"),
    PresetField("LocationAutoKey", "warehouse_ref", "ref_warehouse"),
    PresetField("Location", "warehouse_code", "string"),
    PresetField("Qty", "qty", "decimal", required=True),
    PresetField("UOM", "uom", "string"),
    PresetField("UnitPrice", "unit_price", "decimal"),
    PresetField("SubTotal", "line_total", "decimal"),
    PresetField("FromDocType", "from_doc_type", "string"),
    PresetField("FromDocNo", "from_doc_no", "string"),
    PresetField("FromDocDtlKey", "from_doc_line_key", "int"),
)


# AC-CONSIGN-PULL - the consignment preset's extra line row (contract 2.9,
# sorento-crm#1654): the quantity already transferred out of the consignment.
_CONSIGNMENT_TRANSFERRED_LINE_FIELD = PresetField("TransferedQty", "qty_transferred", "decimal")


def _linked_preset(
    label: str, header_table: str, line_table: str, *, debtor_side: bool,
    transferred: bool = False,
) -> DocumentPreset:
    party = _DEBTOR_PARTY if debtor_side else _CREDITOR_PARTY
    header = (
        _linked_header_fields("customer", "Debtor", "ref_customer", "SalesAgent")
        if debtor_side
        else _linked_header_fields("supplier", "Creditor", "ref_supplier", "PurchaseAgent")
    )
    return DocumentPreset(
        label=label,
        header_query=_linked_header_query(header_table, line_table, party, transferred=transferred),
        line_query=_linked_line_query(line_table, transferred=transferred),
        key_columns=("DocKey",),
        watermark_column="LastModified",
        doc_date_column="DocDate",
        from_date="2026-01-01",
        filter_formula=None,
        header=header,
        line=_LINKED_LINE_FIELDS + ((_CONSIGNMENT_TRANSFERRED_LINE_FIELD,) if transferred else ()),
        fingerprint_query=_linked_fingerprint_query(header_table, line_table, transferred=transferred),
    )


CANCEL_SO_PRESET = _linked_preset("AutoCount Cancel SO", "XS", "XSDTL", debtor_side=True)
CANCEL_PO_PRESET = _linked_preset("AutoCount Cancel PO", "XP", "XPDTL", debtor_side=False)
CONSIGNMENT_PRESET = _linked_preset(
    "AutoCount Consignment", "Consignment", "ConsignmentDTL", debtor_side=True,
    transferred=True,
)
CONSIGNMENT_RETURN_PRESET = _linked_preset(
    "AutoCount Consignment Return", "ConsignmentReturn", "ConsignmentReturnDTL",
    debtor_side=True,
)

# ── Plan 32 - billing documents IV / CS / CN / DN (CRM contract 2.6) ─────────
#
# REF `documentation/plans/sprint-5/32-autocount-billing-feed-contract.md`
# (copied from the CRM's REF-autocount-billing-schema.md). Nothing here has
# been run against the billing tables yet (SELECT is granted after 25 Oct);
# the column names are the REF's [C-off]/[C-3p]/[I] reading, so the text is a
# PRESET - operator-editable after the REF section 6 checks.
#
# * Header: `NetTotal` (incl. tax, before cash rounding) is `total`, never
#   `FinalTotal` (= NetTotal + RoundAdj) or the CRM's `total = net_total +
#   tax_total` check fails. `local_net_total` = `LocalNetTotal - LocalTax`
#   (REF [?]: LocalNetTotal almost certainly includes tax). `DocStatus` is
#   selected so the `filterFormula` drops drafts: REF check 6.2 (scout
#   AC-BILLING-ACCESS-CHECK, 27 Oct) names `D` (19 IV + 3 CN in Oct 2026, none
#   with an AR row). `E` (5 IV in 2025, one with an AR row) is KEPT until the
#   owner says what it means. `CS` has no `DocStatus` column: it selects NULL
#   under the same name, which the filter keeps.
# * Billing line cut (differs from the order family): keep any line with a
#   non-zero `SubTotal` - a charge/discount/rounding line has no `ItemCode`
#   and may have a NULL `Qty` - and drop pure text lines (`SubTotal` NULL/0
#   AND `Qty` NULL). The SAME predicate in the header aggregate, the line
#   fetch and the sweep. `NULL <> 0` is unknown, so a NULL-SubTotal line
#   survives only on a non-NULL `Qty`.
# * Line fingerprint (contract 14.3): COUNT, SUM(Qty), SUM(SubTotal),
#   SUM(Tax), MAX(DtlKey), COUNT(FromDocDtlKey), plus SUM(TransferedQty) on
#   IVDTL/CSDTL - a line-only edit never bumps the header `LastModified`
#   (proven on SO). Named `LineFp*`, never `LineCount`: the LineCount guard
#   keys on that exact name.
# * Line links (contract 14.3, owner ruling 20 Oct: exact links only): each
#   source line table is joined ONLY on its own `FromDocType`, by DtlKey, to
#   read the DocKey of the header that owns the source line; the engine mints
#   `from_line_ref` from it (`mapping.MappingEngine._mint_plan32_line_refs`).
#   IV/CS lines come from SO or DO (QT has no ref), CN lines from IV. `DNDTL`
#   has no `FromDocType` / `FromDocNo` / `FromDocDtlKey` at all (REF check 6),
#   so DN reads none of them and has no `LineFpLinked`. The DO hop is the
#   `DODTL` join (plan 35, crew ruling 27 Oct: the grant now exists; the
#   25 Oct DO-feed-ledger lookup is gone): a line with `FromDocDtlKey` links
#   to its DO line; a 2025-26 line carries only `FromDocNo` (key 100% NULL)
#   and sends type + number, the DO header link, with no line ref.
# * Package lines (SS-PACKAGE-LINES, crew evidence 7 Nov on db2 M2601-0858):
#   a package sale is one PARENT row (blank `ItemCode`, `ParentDtlKey` 0,
#   carrying Qty / UnitPrice / SubTotal) plus N CHILD rows whose
#   `ParentDtlKey` is the parent's `DtlKey`; the FIRST child repeats the
#   parent's SubTotal, the others are 0. The line cut keeps the parent and
#   that first child, so summing lines double counts. The shared service does
#   NOT drop or rewrite either line: the line query selects the package
#   columns listed for its table in `BILLING_PACKAGE_COLUMNS` and the line
#   carries `parent_line_ref` (`{header ref}:{ParentDtlKey}`, the parent
#   line's own `source_ref`) and `line_type` (raw `DtlType`); the CRM decides
#   what counts (`invoiced_sales.counted_line()`). `Seq` is not a safe key
#   (M2601-1517: parent Seq 48, first child Seq 16). Not in the header
#   aggregate nor the sweep: a package edit moves SubTotal/Qty/MAX(DtlKey).

BILLING_DOCUMENT_STATUS_FORMULA = 'if(Cancelled == "T", "cancelled", "posted")'

# A draft is not a posted document (REF check 6.2: `D`). NULL (CS) passes.
BILLING_DRAFT_FILTER_FORMULA = 'DocStatus != "D"'

_BILLING_LINE_CUT = "(d.SubTotal <> 0 OR d.Qty IS NOT NULL)"

# (link column alias, source line table, join alias, FromDocType) per entity.
_BILLING_LINKS: Dict[str, Tuple[Tuple[str, str, str, str], ...]] = {
    ENTITY_INVOICE: (("LinkSODocKey", "SODTL", "so", "SO"), ("LinkDODocKey", "DODTL", "dd", "DO")),
    ENTITY_CASH_SALE: (("LinkSODocKey", "SODTL", "so", "SO"), ("LinkDODocKey", "DODTL", "dd", "DO")),
    ENTITY_CREDIT_NOTE: (("LinkIVDocKey", "IVDTL", "ivl", "IV"),),
    ENTITY_DEBIT_NOTE: (),
}

_BILLING_LINK_FIELDS: Dict[str, PresetField] = {
    "LinkSODocKey": PresetField("LinkSODocKey", "link_so_doc_key", "int"),
    "LinkDODocKey": PresetField("LinkDODocKey", "link_do_doc_key", "int"),
    "LinkIVDocKey": PresetField("LinkIVDocKey", "link_iv_doc_key", "int"),
}

_BILLING_FROM_DOC_COLUMNS = ("FromDocType", "FromDocNo", "FromDocDtlKey")


def _billing_line_aggregates(*, transferred: bool, from_doc: bool) -> str:
    return (
        "COUNT(*) AS LineFpCount, SUM(d.Qty) AS LineFpQty, "
        "SUM(d.SubTotal) AS LineFpSubTotal, SUM(d.Tax) AS LineFpTax, "
        "MAX(d.DtlKey) AS LineFpMaxDtlKey"
        + (", COUNT(d.FromDocDtlKey) AS LineFpLinked" if from_doc else "")
        + (", SUM(d.TransferedQty) AS LineFpTransfered" if transferred else "")
    )


def _billing_header_query(
    header_table: str, line_table: str, *, transferred: bool, against: bool,
    doc_status: bool, from_doc: bool,
) -> str:
    fingerprint_out = (
        "l.LineFpCount AS LineFpCount, l.LineFpQty AS LineFpQty, "
        "l.LineFpSubTotal AS LineFpSubTotal, l.LineFpTax AS LineFpTax, "
        "l.LineFpMaxDtlKey AS LineFpMaxDtlKey"
        + (", l.LineFpLinked AS LineFpLinked" if from_doc else "")
        + (", l.LineFpTransfered AS LineFpTransfered" if transferred else "")
    )
    return (
        "SELECT h.DocKey AS DocKey, h.DocNo AS DocNo, h.DocDate AS DocDate, "
        + ("h.DocStatus AS DocStatus, " if doc_status else "NULL AS DocStatus, ")
        + "c.AutoKey AS DebtorAutoKey, "
        "h.DebtorCode AS DebtorCode, h.DebtorName AS DebtorName, "
        "h.SalesAgent AS SalesAgent, h.CurrencyCode AS CurrencyCode, "
        "h.CurrencyRate AS CurrencyRate, h.TotalExTax AS TotalExTax, h.Tax AS Tax, "
        "h.NetTotal AS NetTotal, h.LocalNetTotal - h.LocalTax AS LocalNetExTax, "
        "h.Ref AS Ref, h.Description AS Description, "
        # DELIVERY-BRANCH-S5-SS - the document's own customer branch (2.20).
        "h.BranchCode AS BranchCode, "
        + ("h.OurInvoiceNo AS OurInvoiceNo, " if against else "")
        + "h.Cancelled AS Cancelled, h.LastModified AS LastModified, "
        f"{fingerprint_out}, "
        # EINVOICE-LINK-SS - the e-invoice columns, read null-safe (below).
        f"{_einvoice_select(header_table)} "
        f"FROM {{database}}.dbo.{header_table} AS h "
        "LEFT JOIN {database}.dbo.Debtor AS c ON c.AccNo = h.DebtorCode "
        "OUTER APPLY (SELECT "
        f"{_billing_line_aggregates(transferred=transferred, from_doc=from_doc)} "
        f"FROM {{database}}.dbo.{line_table} AS d "
        f"WHERE d.DocKey = h.DocKey AND {_BILLING_LINE_CUT}) AS l"
        f"{_einvoice_apply(header_table)}"
    )


# EINVOICE-LINK-SS - AutoCount's e-invoice (MyInvois) header columns on IV /
# CS / CN / DN: (column, canonical field, transform, SQL type of the NULL
# default). A book on an AutoCount version without e-invoice has none of them,
# and a bare `h.EInvoiceUuid` would fail that book's whole query ("Invalid
# column name"). So each column is read UNQUALIFIED inside a re-read of the
# document's own header row (`e`); T-SQL resolves an unqualified name innermost
# scope first, so it binds to `e`'s column when the book has it and otherwise
# to the NULL default row `ed` one scope out (`ed` is nearer than `h`/`c`).
# No dynamic SQL, no TRY_ functions (prod error 195).
#
# A NULL from the default row must not CLEAR the CRM's copy (absent key = keep,
# null = clear), so the query also returns `EInvoiceColumns`: the e-invoice
# columns the header table really has (`COL_LENGTH`, comma list). The engine
# sends a key only for a column listed there (`MappingEngine._einvoice_keys`).
# Widening = one entry here plus a stored-query backfill for existing tasks.
EINVOICE_HEADER_COLUMNS: Tuple[Tuple[str, str, str, str], ...] = (
    ("EInvoiceValidationLink", "einvoice_link", "string", "nvarchar(500)"),
    ("EInvoiceUuid", "einvoice_uuid", "string", "nvarchar(64)"),
    ("EInvoiceStatus", "einvoice_status", "string", "nvarchar(20)"),
    ("EInvoiceValidatedDateTime", "einvoice_validated_at", "datetime", "datetime"),
)
EINVOICE_PRESENCE_COLUMN = "EInvoiceColumns"


def _einvoice_select(header_table: str) -> str:
    present = " + ".join(
        f"CASE WHEN COL_LENGTH('{{database}}.dbo.{header_table}', '{column}') IS NULL "
        f"THEN '' ELSE '{column},' END"
        for column, _, _, _ in EINVOICE_HEADER_COLUMNS
    )
    return ", ".join(
        f"ei.{column} AS {column}" for column, _, _, _ in EINVOICE_HEADER_COLUMNS
    ) + f", {present} AS {EINVOICE_PRESENCE_COLUMN}"


def _einvoice_apply(header_table: str) -> str:
    defaults = ", ".join(
        f"CAST(NULL AS {sql_type}) AS {column}"
        for column, _, _, sql_type in EINVOICE_HEADER_COLUMNS
    )
    picks = ", ".join(f"{column} AS {column}" for column, _, _, _ in EINVOICE_HEADER_COLUMNS)
    outs = ", ".join(f"ex.{column} AS {column}" for column, _, _, _ in EINVOICE_HEADER_COLUMNS)
    return (
        f" OUTER APPLY (SELECT {outs} FROM (SELECT {defaults}) AS ed "
        f"OUTER APPLY (SELECT {picks} FROM {{database}}.dbo.{header_table} AS e "
        "WHERE e.DocKey = h.DocKey) AS ex) AS ei"
    )


# SS-PACKAGE-LINES - the package columns each billing line query selects,
# per detail table. ONLY columns confirmed on the real AutoCount schema: an
# unknown column fails the whole document query. Crew ruling 7 Nov: only
# `ParentDtlKey` on IVDTL is confirmed (hapi Details[] on db2); `DtlType`,
# `PackageDocKey` and CSDTL/CNDTL/DNDTL wait for the INFORMATION_SCHEMA check.
# Widening = one entry here (the line rows follow from it) plus a stored-query
# backfill for existing tasks; an operator can also add the column to one
# task's line query and map it on the Mapping tab with no code change.
BILLING_PACKAGE_COLUMNS: Dict[str, Tuple[str, ...]] = {
    "IVDTL": ("ParentDtlKey",),
}
# Every package column a billing line can map, with its line row.
_BILLING_PACKAGE_FIELDS: Dict[str, PresetField] = {
    "ParentDtlKey": PresetField("ParentDtlKey", "parent_dtl_key", "int"),
    "DtlType": PresetField("DtlType", "line_type", "string"),
}


def _billing_line_query(
    line_table: str, links: Tuple[Tuple[str, str, str, str], ...], *, from_doc: bool,
) -> str:
    link_columns = "".join(f", {alias}.DocKey AS {column}" for column, _, alias, _ in links)
    link_joins = "".join(
        f" LEFT JOIN {{database}}.dbo.{table} AS {alias} "
        f"ON d.FromDocType = '{kind}' AND {alias}.DtlKey = d.FromDocDtlKey"
        for _, table, alias, kind in links
    )
    return (
        "SELECT d.DocKey AS DocKey, d.DtlKey AS DtlKey, d.Seq AS Seq, "
        "i.AutoKey AS ItemAutoKey, d.ItemCode AS ItemCode, "
        "d.Description AS Description, d.UOM AS UOM, d.Qty AS Qty, "
        "d.UnitPrice AS UnitPrice, d.DiscountAmt AS DiscountAmt, "
        "d.SubTotalExTax AS SubTotalExTax, d.TaxCode AS TaxCode, "
        "d.TaxRate AS TaxRate, d.Tax AS Tax, d.SubTotal AS SubTotal, "
        # SS-ACCOUNT-NO: the LINE's own posting account (never the item's,
        # the debtor's or GL's). Confirmed on IVDTL/CSDTL/CNDTL/DNDTL in both
        # live books (nvarchar(12), nullable).
        "d.AccNo AS AccNo"
        + "".join(f", d.{column} AS {column}" for column in _BILLING_FROM_DOC_COLUMNS if from_doc)
        + "".join(f", d.{column} AS {column}" for column in BILLING_PACKAGE_COLUMNS.get(line_table, ()))
        + f"{link_columns} "
        f"FROM {{database}}.dbo.{line_table} AS d "
        "LEFT JOIN {database}.dbo.Item AS i ON i.ItemCode = d.ItemCode"
        f"{link_joins} "
        f"WHERE d.DocKey = :doc_key AND {_BILLING_LINE_CUT}"
    )


def _billing_fingerprint_query(
    header_table: str, line_table: str, *, transferred: bool, from_doc: bool,
) -> str:
    return (
        "SELECT d.DocKey AS DocKey, "
        f"{_billing_line_aggregates(transferred=transferred, from_doc=from_doc)} "
        f"FROM {{database}}.dbo.{line_table} AS d "
        f"JOIN {{database}}.dbo.{header_table} AS h ON h.DocKey = d.DocKey "
        f"WHERE h.DocDate >= :from_date AND {_BILLING_LINE_CUT} "
        "GROUP BY d.DocKey"
    )


_BILLING_HEADER_FIELDS: Tuple[PresetField, ...] = (
    PresetField("DocNo", "doc_no", "string", required=True),
    PresetField("DocDate", "doc_date", "date", required=True),
    PresetField(
        "Cancelled", "status", "string", formula=BILLING_DOCUMENT_STATUS_FORMULA, required=True,
    ),
    PresetField("LastModified", "source_modified_at", "datetime"),
    PresetField("DebtorAutoKey", "customer_ref", "ref_customer"),
    PresetField("DebtorCode", "customer_code", "string"),
    PresetField("DebtorName", "customer_name", "string"),
    PresetField("SalesAgent", "agent_code", "string"),
    PresetField("CurrencyCode", "currency_code", "string"),
    PresetField("CurrencyRate", "currency_rate", "decimal"),
    PresetField("TotalExTax", "net_total", "decimal", required=True),
    PresetField("Tax", "tax_total", "decimal", required=True),
    PresetField("NetTotal", "total", "decimal", required=True),
    PresetField("LocalNetExTax", "local_net_total", "decimal", required=True),
    PresetField("Ref", "ref", "string"),
    PresetField("Description", "description", "string"),
    # DELIVERY-BRANCH-S5-SS - the header's `BranchCode` (contract 2.20).
    PresetField("BranchCode", "branch_code", "string"),
    # EINVOICE-LINK-SS - the e-invoice columns (`EINVOICE_HEADER_COLUMNS`).
    *(
        PresetField(column, field, transform)
        for column, field, transform, _ in EINVOICE_HEADER_COLUMNS
    ),
)

_BILLING_LINE_FIELDS: Tuple[PresetField, ...] = (
    PresetField("DtlKey", "source_ref", "string", required=True),
    PresetField("Seq", "line_number", "int"),
    PresetField("ItemAutoKey", "product_ref", "ref_product"),
    PresetField("ItemCode", "product_code", "string"),
    PresetField("Description", "description", "string"),
    PresetField("UOM", "uom", "string"),
    PresetField("Qty", "quantity", "decimal"),
    PresetField("UnitPrice", "unit_price", "decimal"),
    PresetField("DiscountAmt", "discount_amount", "decimal"),
    PresetField("SubTotalExTax", "net_amount", "decimal"),
    PresetField("TaxCode", "tax_code", "string"),
    PresetField("TaxRate", "tax_rate", "decimal"),
    PresetField("Tax", "tax_amount", "decimal"),
    PresetField("SubTotal", "line_total", "decimal"),
    PresetField("AccNo", "account_no", "string"),
    PresetField("FromDocType", "from_doc_type", "string"),
    PresetField("FromDocNo", "from_doc_no", "string"),
    PresetField("FromDocDtlKey", "from_doc_line_key", "int"),
)


# SS-OPEN-BELOW-FLOOR - (AR table, open-amount expression) per billing header
# table: the SAME item rule as the AR outstanding sweep's `_AR_LINE_QUERY`
# (not cancelled, amount <> 0, matched by `DocNo` + `DebtorCode`), so a
# document read below the floor is one that sweep can list.
_BILLING_AR_OPEN: Dict[str, Tuple[str, str]] = {
    "IV": ("ARInvoice", "a.Outstanding"),
    "CS": ("ARInvoice", "a.Outstanding"),
    "DN": ("ARDN", "a.Outstanding"),
    "CN": ("ARCN", "a.NetTotal - COALESCE(a.KnockOffAmt, 0)"),
}


def _billing_open_query(header_table: str) -> str:
    ar_table, amount = _BILLING_AR_OPEN[header_table]
    return (
        f"SELECT h.DocKey AS DocKey FROM {{database}}.dbo.{header_table} AS h "
        f"JOIN {{database}}.dbo.{ar_table} AS a "
        "ON a.DocNo = h.DocNo AND a.DebtorCode = h.DebtorCode "
        f"WHERE COALESCE(a.Cancelled, 'F') <> 'T' AND {amount} <> 0"
    )


def _billing_preset(
    label: str, entity_type: str, header_table: str, line_table: str, *,
    transferred: bool = False, against: bool = False, doc_status: bool = True,
    from_doc: bool = True,
) -> DocumentPreset:
    links = _BILLING_LINKS[entity_type]
    header = _BILLING_HEADER_FIELDS + (
        (PresetField("OurInvoiceNo", "against_doc_no", "string"),) if against else ()
    )
    line = tuple(
        field for field in _BILLING_LINE_FIELDS
        if from_doc or field.source_path not in _BILLING_FROM_DOC_COLUMNS
    ) + tuple(
        _BILLING_PACKAGE_FIELDS[column] for column in BILLING_PACKAGE_COLUMNS.get(line_table, ())
    )
    return DocumentPreset(
        label=label,
        header_query=_billing_header_query(
            header_table, line_table, transferred=transferred, against=against,
            doc_status=doc_status, from_doc=from_doc,
        ),
        line_query=_billing_line_query(line_table, links, from_doc=from_doc),
        key_columns=("DocKey",),
        watermark_column="LastModified",
        doc_date_column="DocDate",
        # Contract 12 "Backfill": the start date is shared-service
        # configuration (owner ruling Q2, 1 Jan 2023).
        from_date="2023-01-01",
        filter_formula=BILLING_DRAFT_FILTER_FORMULA,
        header=header,
        line=line + tuple(_BILLING_LINK_FIELDS[column] for column, *_ in links),
        fingerprint_query=_billing_fingerprint_query(
            header_table, line_table, transferred=transferred, from_doc=from_doc,
        ),
        open_query=_billing_open_query(header_table),
    )


INVOICE_PRESET = _billing_preset(
    "AutoCount Invoice", ENTITY_INVOICE, "IV", "IVDTL", transferred=True,
)
CASH_SALE_PRESET = _billing_preset(
    "AutoCount Cash Sale", ENTITY_CASH_SALE, "CS", "CSDTL", transferred=True, doc_status=False,
)
CREDIT_NOTE_PRESET = _billing_preset(
    "AutoCount Credit Note", ENTITY_CREDIT_NOTE, "CN", "CNDTL", against=True,
)
DEBIT_NOTE_PRESET = _billing_preset(
    "AutoCount Debit Note", ENTITY_DEBIT_NOTE, "DN", "DNDTL", against=True, from_doc=False,
)


# ── Plan 32 - AR outstanding sweep (CRM contract 2.10) ───────────────────────
#
# One record per DEBTOR (contract 14.2, the whole truth for that debtor), run
# as a document task: the header row is the debtor, its lines are its OPEN AR
# items. Owner rulings 20 Oct:
# * Scope = every debtor with ANY AR row, open or not, so a debtor whose last
#   item is paid re-stages (its fingerprint moves) and pushes `0` / `[]`.
# * `TotalOutstanding` = SUM(ARInvoice.Outstanding) + SUM(ARDN.Outstanding)
#   - SUM(ARCN.NetTotal - ARCN.KnockOffAmt) (Q1 (a)). REF section 4 names no
#   rate column on the AR tables, so this is right for MYR debtors only until
#   the REF section 6 check names the debtor figure (or a rate column).
# * `Outstanding` per item stays in the document's own currency (CRM displays
#   it with the document's `currency_code`).
# An AR row maps to its billing document by `DocNo` + `DebtorCode` with
# EXACTLY one match across the table(s) it can come from (`SourceType`/
# `SourceKey` are REF [I], unconfirmed); an ARInvoice row can be an IV or a CS.
# An AR row with no single match (hand-keyed AR, ambiguous number) is in the
# total but not in the lines. A CN's item is the unapplied amount, negative.
# The debtor's latest AR `LastModified` is the watermark AND the date floor;
# a knock-off may bump no `LastModified`, which the fingerprint sweep (SUM,
# open COUNT, MAX(LastModified), contract 14.3) catches on its interval. The
# read time (`as_of`) is stamped at mapping time - never a SQL column, which
# would move every debtor's row hash on every run.
# REF section 6 (scout AC-BILLING-ACCESS-CHECK, 27 Oct): ARDN and ARCN DO
# carry `Cancelled` (333 cancelled ARCN, 15 cancelled ARDN on AED_SORENTO), so
# a cancelled row is out of the total and the lines on all three tables; a
# knock-off bumps no `LastModified` (0 of 4,923 in 30 days), so the sweep's SUM
# is what catches a payment.

# A NULL `LastModified` reads as the floor date, so a debtor whose AR rows
# carry none is still extracted (the date floor drops a NULL max).
_AR_NO_MODIFIED = "CAST('2000-01-01' AS datetime)"

_AR_ITEMS = (
    "SELECT i.DebtorCode AS DebtorCode, i.Outstanding AS Amount, "
    f"COALESCE(i.LastModified, {_AR_NO_MODIFIED}) AS LastModified "
    "FROM {database}.dbo.ARInvoice AS i WHERE COALESCE(i.Cancelled, 'F') <> 'T' "
    f"UNION ALL SELECT n.DebtorCode, n.Outstanding, COALESCE(n.LastModified, {_AR_NO_MODIFIED}) "
    "FROM {database}.dbo.ARDN AS n WHERE COALESCE(n.Cancelled, 'F') <> 'T' "
    "UNION ALL SELECT r.DebtorCode, -(r.NetTotal - COALESCE(r.KnockOffAmt, 0)), "
    f"COALESCE(r.LastModified, {_AR_NO_MODIFIED}) "
    "FROM {database}.dbo.ARCN AS r WHERE COALESCE(r.Cancelled, 'F') <> 'T'"
)

_AR_DEBTOR_TOTALS = (
    "SELECT a.DebtorCode AS DebtorCode, SUM(a.Amount) AS TotalOutstanding, "
    "SUM(CASE WHEN a.Amount <> 0 THEN 1 ELSE 0 END) AS OpenCount, "
    "MAX(a.LastModified) AS LastModified "
    f"FROM ({_AR_ITEMS}) AS a GROUP BY a.DebtorCode"
)

_AR_HEADER_QUERY = (
    "SELECT c.AutoKey AS DebtorKey, c.AccNo AS DebtorCode, "
    "s.TotalOutstanding AS TotalOutstanding, s.OpenCount AS OpenCount, "
    "s.LastModified AS LastModified "
    "FROM {database}.dbo.Debtor AS c "
    f"JOIN ({_AR_DEBTOR_TOTALS}) AS s ON s.DebtorCode = c.AccNo"
)


def _ar_side_hits(ar_table: str, ar_alias: str) -> str:
    """How many rows of the SAME AR table carry this row's DocNo + DebtorCode.
    The match must be one-to-one both ways (review S4): two AR rows pointing
    at one billing document would mint a duplicate line ref and reject the
    debtor's whole snapshot, so neither is listed (both stay in the total)."""
    return (
        f"(SELECT COUNT(*) FROM {{database}}.dbo.{ar_table} AS a2 "
        f"WHERE a2.DocNo = {ar_alias}.DocNo AND a2.DebtorCode = {ar_alias}.DebtorCode) AS ArHits"
    )


def _ar_match(table: str, ar_alias: str, prefix: str) -> str:
    return (
        f"(SELECT COUNT(*) FROM {{database}}.dbo.{table} AS b "
        f"WHERE b.DocNo = {ar_alias}.DocNo AND b.DebtorCode = {ar_alias}.DebtorCode) AS {prefix}Hits, "
        f"(SELECT MIN(b.DocKey) FROM {{database}}.dbo.{table} AS b "
        f"WHERE b.DocNo = {ar_alias}.DocNo AND b.DebtorCode = {ar_alias}.DebtorCode) AS {prefix}Key"
    )


_AR_LINE_QUERY = (
    "SELECT x.DocType AS DocType, x.BillingDocKey AS BillingDocKey, "
    "x.Outstanding AS Outstanding, x.DueDate AS DueDate FROM ("
    "SELECT CASE WHEN m.IvHits = 1 THEN 'IV' ELSE 'CS' END AS DocType, "
    "CASE WHEN m.IvHits = 1 THEN m.IvKey ELSE m.CsKey END AS BillingDocKey, "
    "i.Outstanding AS Outstanding, i.DueDate AS DueDate, i.DebtorCode AS DebtorCode "
    "FROM {database}.dbo.ARInvoice AS i "
    f"CROSS APPLY (SELECT {_ar_match('IV', 'i', 'Iv')}, {_ar_match('CS', 'i', 'Cs')}, "
    f"{_ar_side_hits('ARInvoice', 'i')}) AS m "
    "WHERE COALESCE(i.Cancelled, 'F') <> 'T' AND i.Outstanding <> 0 "
    "AND m.IvHits + m.CsHits = 1 AND m.ArHits = 1 "
    "UNION ALL SELECT 'DN', m.DnKey, n.Outstanding, n.DueDate, n.DebtorCode "
    "FROM {database}.dbo.ARDN AS n "
    f"CROSS APPLY (SELECT {_ar_match('DN', 'n', 'Dn')}, {_ar_side_hits('ARDN', 'n')}) AS m "
    "WHERE COALESCE(n.Cancelled, 'F') <> 'T' AND n.Outstanding <> 0 "
    "AND m.DnHits = 1 AND m.ArHits = 1 "
    "UNION ALL SELECT 'CN', m.CnKey, -(r.NetTotal - COALESCE(r.KnockOffAmt, 0)), NULL, r.DebtorCode "
    "FROM {database}.dbo.ARCN AS r "
    f"CROSS APPLY (SELECT {_ar_match('CN', 'r', 'Cn')}, {_ar_side_hits('ARCN', 'r')}) AS m "
    "WHERE COALESCE(r.Cancelled, 'F') <> 'T' AND r.NetTotal - COALESCE(r.KnockOffAmt, 0) <> 0 "
    "AND m.CnHits = 1 AND m.ArHits = 1"
    ") AS x JOIN {database}.dbo.Debtor AS c ON c.AccNo = x.DebtorCode "
    "WHERE c.AutoKey = :doc_key"
)

# The sweep's first column MUST be aliased `DocKey`: `SqlDbSource.
# fetch_fingerprints` reads the raw key from that exact name for every
# document task (review B1 - `DebtorKey` here silently swept nothing).
_AR_FINGERPRINT_QUERY = (
    "SELECT c.AutoKey AS DocKey, s.TotalOutstanding AS FpOutstanding, "
    "s.OpenCount AS FpOpenCount, s.LastModified AS FpLastModified "
    "FROM {database}.dbo.Debtor AS c "
    f"JOIN ({_AR_DEBTOR_TOTALS}) AS s ON s.DebtorCode = c.AccNo "
    "WHERE s.LastModified >= :from_date"
)

AR_OUTSTANDING_PRESET = DocumentPreset(
    label="AutoCount AR Outstanding",
    header_query=_AR_HEADER_QUERY,
    line_query=_AR_LINE_QUERY,
    key_columns=("DebtorKey",),
    watermark_column="LastModified",
    doc_date_column="LastModified",
    # A floor every live debtor clears: an open item is open whatever its age.
    from_date="2000-01-01",
    filter_formula=None,
    header=(
        PresetField("DebtorKey", "customer_ref", "ref_customer", required=True),
        PresetField("DebtorCode", "customer_code", "string"),
        PresetField("TotalOutstanding", "total_outstanding", "decimal", required=True),
    ),
    line=(
        PresetField("DocType", "ar_doc_type", "string", required=True),
        PresetField("BillingDocKey", "ar_doc_key", "int", required=True),
        PresetField("Outstanding", "outstanding", "decimal", required=True),
        PresetField("DueDate", "due_date", "date"),
    ),
    fingerprint_query=_AR_FINGERPRINT_QUERY,
)

# ── SS-AR-KNOCKOFFS - knock-off feed (CRM contract 2.17, beside 2.10) ────────
#
# One record per knocked-off AR invoice / debit note (the bill the CRM's
# `paid_on` is about), listing every payment and credit note knocked off onto
# it with the PAYING document's own date (owner 5 Dec 19:08). Read-only.
# Schema confirmed on the live book (crew, 5 Dec): `ARPaymentKnockOff` /
# `ARCNKnockOff` carry `DocKey` (the paying doc) -> `KnockOffDocType` (`RI` =
# ARInvoice, `RD` = ARDN) + `KnockOffDocKey`, `Amount` (nullable), and on
# payments `DiscountAmt`; no `LastModified`; no duplicate (doc, type, key)
# groups; a cancelled paying document keeps no knock-off rows (the cut stays,
# defensively). An AR row maps to its billing document by `DocNo` +
# `DebtorCode`, one-to-one both ways - the 2.10 helpers above, reused. An
# ARInvoice row of a CASH SALE is not a bill (CRM contract: IV | DN only).
# * The key `DocRef` is `IV:{DocKey}` / `DN:{DocKey}` of the billing document,
#   so `flat_source_ref` mints its 2.6 ref and the line query can SEEK the
#   billing table by parsing `:doc_key` (no whole-ledger pass per document).
#   Not named `DocKey`, so the fingerprint fast window never applies (full
#   sweep on its interval, like the AR outstanding snapshot).
# * A payment's settlement discount settles the bill too: AutoCount's
#   `Outstanding` = `NetTotal` - knocked-off `Amount` - `DiscountAmt`.
# * A draft paying document (`DocStatus` `D`, the billing presets' rule)
#   settles nothing.
# * Watermark = the later of the AR row's and its paying documents'
#   `LastModified` (a new or edited payment re-sends); the fingerprint sweep
#   (count, sum, latest paying LastModified, total, outstanding, cancelled)
#   catches a deleted payment, which moves no `LastModified` at all.
# * Crew ruling s4 (live book: 63 invoices settle outside the knock-off
#   tables): fully paid = AutoCount's own `Outstanding` 0, so every record
#   carries `Outstanding` and `Cancelled`; a cancelled AR document is SENT,
#   flagged, never cut.

_KO_ITEMS = (
    "SELECT ko.KnockOffDocType AS KoType, ko.KnockOffDocKey AS KoDocKey, "
    "'payment' AS Kind, CONCAT('PAY:', p.DocKey) AS KoRef, p.DocNo AS PayingDocNo, "
    "p.DocDate AS PayingDate, COALESCE(ko.Amount, 0) + COALESCE(ko.DiscountAmt, 0) AS Amount, "
    f"COALESCE(p.LastModified, {_AR_NO_MODIFIED}) AS PayingModified "
    "FROM {database}.dbo.ARPaymentKnockOff AS ko "
    "JOIN {database}.dbo.ARPayment AS p ON p.DocKey = ko.DocKey "
    "WHERE ko.KnockOffDocType IN ('RI', 'RD') AND COALESCE(p.Cancelled, 'F') <> 'T' "
    "AND COALESCE(p.DocStatus, '') <> 'D' "
    "UNION ALL SELECT ko.KnockOffDocType, ko.KnockOffDocKey, 'credit_note', "
    "CONCAT('CN:', r.DocKey), r.DocNo, r.DocDate, COALESCE(ko.Amount, 0), "
    f"COALESCE(r.LastModified, {_AR_NO_MODIFIED}) "
    "FROM {database}.dbo.ARCNKnockOff AS ko "
    "JOIN {database}.dbo.ARCN AS r ON r.DocKey = ko.DocKey "
    "WHERE ko.KnockOffDocType IN ('RI', 'RD') AND COALESCE(r.Cancelled, 'F') <> 'T' "
    "AND COALESCE(r.DocStatus, '') <> 'D'"
)

_KO_DOCUMENTS = (
    "SELECT CONCAT('IV:', m.IvKey) AS DocRef, 'RI' AS KoType, i.DocKey AS ArDocKey, "
    "i.DocNo AS DocNo, i.DocDate AS DocDate, i.NetTotal AS Total, "
    "i.Outstanding AS Outstanding, COALESCE(i.Cancelled, 'F') AS Cancelled, "
    f"COALESCE(i.LastModified, {_AR_NO_MODIFIED}) AS ArModified "
    "FROM {database}.dbo.ARInvoice AS i "
    f"CROSS APPLY (SELECT {_ar_match('IV', 'i', 'Iv')}, {_ar_match('CS', 'i', 'Cs')}, "
    f"{_ar_side_hits('ARInvoice', 'i')}) AS m "
    "WHERE m.IvHits = 1 AND m.CsHits = 0 AND m.ArHits = 1 "
    "UNION ALL SELECT CONCAT('DN:', m.DnKey), 'RD', n.DocKey, n.DocNo, n.DocDate, n.NetTotal, "
    "n.Outstanding, COALESCE(n.Cancelled, 'F'), "
    f"COALESCE(n.LastModified, {_AR_NO_MODIFIED}) "
    "FROM {database}.dbo.ARDN AS n "
    f"CROSS APPLY (SELECT {_ar_match('DN', 'n', 'Dn')}, {_ar_side_hits('ARDN', 'n')}) AS m "
    "WHERE m.DnHits = 1 AND m.ArHits = 1"
)

# The fingerprint deliberately counts and sums the RAW knock-off rows (review
# should-fix 1), not the grouped lines: every change to a sent line moves a raw
# row's count, sum or the latest LastModified, so the sweep never misses one;
# at worst a zero-amount row re-stages an unchanged record.
_KO_AGGREGATES = (
    "SELECT COUNT(*) AS KoCount, SUM(o.Amount) AS KoAmount, MAX(o.PayingModified) AS KoModified "
    f"FROM ({_KO_ITEMS}) AS o WHERE o.KoType = x.KoType AND o.KoDocKey = x.ArDocKey"
)

_KO_HEADER_QUERY = (
    "SELECT x.DocRef AS DocRef, x.DocNo AS DocNo, x.DocDate AS DocDate, x.Total AS Total, "
    "x.Outstanding AS Outstanding, x.Cancelled AS Cancelled, "
    "COALESCE(k.KoCount, 0) AS KoCount, COALESCE(k.KoAmount, 0) AS KoAmount, "
    "CASE WHEN k.KoModified > x.ArModified THEN k.KoModified ELSE x.ArModified END "
    "AS LastModified "
    f"FROM ({_KO_DOCUMENTS}) AS x OUTER APPLY ({_KO_AGGREGATES}) AS k"
)

# The header's ONE AR row, found from `:doc_key` (`IV:{DocKey}` / `DN:{DocKey}`)
# by seeking the billing table's DocKey; the header already guaranteed the
# DocNo + DebtorCode match is one-to-one.
#
# SS-KNOCKOFFS-NULL-KEY: "Test line query" and the Source-tab Save bind
# `:doc_key` NULL, and pymssql inlines it, so a bare `SUBSTRING(:doc_key, ...)`
# reached SQL Server as `SUBSTRING(NULL, ...)` -> Msg 8116 (a bind-time type
# error a CASE guard cannot hide). `_KO_KEY` types the NULL first: LEFT and
# SUBSTRING then return NULL, the WHERE is unknown, zero rows. A real
# `IV:{DocKey}` / `DN:{DocKey}` key is unchanged. No TRY_ functions (error 195
# below compatibility level 110): the CASE hands the CAST only a digit-only
# tail (else NULL), so a hand-typed sample key such as `IV:abc` on Test line
# query gives zero rows like the old TRY_CAST, never Msg 245.
_KO_KEY = "CAST(:doc_key AS nvarchar(40))"
_KO_KEY_TAIL = f"SUBSTRING({_KO_KEY}, 4, 20)"
_KO_KEY_NUMBER = f"CAST(CASE WHEN {_KO_KEY_TAIL} NOT LIKE '%[^0-9]%' THEN {_KO_KEY_TAIL} END AS bigint)"
_KO_LINE_TARGET = (
    "SELECT 'RI' AS KoType, i.DocKey AS ArDocKey FROM {database}.dbo.IV AS b "
    "JOIN {database}.dbo.ARInvoice AS i ON i.DocNo = b.DocNo AND i.DebtorCode = b.DebtorCode "
    f"WHERE LEFT({_KO_KEY}, 3) = 'IV:' AND b.DocKey = {_KO_KEY_NUMBER} "
    "UNION ALL SELECT 'RD', n.DocKey FROM {database}.dbo.DN AS b "
    "JOIN {database}.dbo.ARDN AS n ON n.DocNo = b.DocNo AND n.DebtorCode = b.DebtorCode "
    f"WHERE LEFT({_KO_KEY}, 3) = 'DN:' AND b.DocKey = {_KO_KEY_NUMBER}"
)

# One line per paying document (its rows summed). The CRM refuses a
# non-positive amount, so such a group is never sent.
_KO_LINE_QUERY = (
    "SELECT o.KoRef AS KoRef, o.Kind AS Kind, o.PayingDocNo AS PayingDocNo, "
    "o.PayingDate AS PayingDate, SUM(o.Amount) AS Amount "
    f"FROM ({_KO_ITEMS}) AS o JOIN ({_KO_LINE_TARGET}) AS t "
    "ON o.KoType = t.KoType AND o.KoDocKey = t.ArDocKey "
    "GROUP BY o.KoRef, o.Kind, o.PayingDocNo, o.PayingDate "
    "HAVING SUM(o.Amount) > 0 ORDER BY o.PayingDate, o.KoRef"
)

# First column aliased `DocKey` (`SqlDbSource.fetch_fingerprints` reads that
# exact name); its value is the `DocRef` key.
_KO_FINGERPRINT_QUERY = (
    "SELECT x.DocRef AS DocKey, COALESCE(k.KoCount, 0) AS FpKoCount, "
    "COALESCE(k.KoAmount, 0) AS FpKoAmount, k.KoModified AS FpKoModified, x.Total AS FpTotal, "
    "x.Outstanding AS FpOutstanding, x.Cancelled AS FpCancelled "
    f"FROM ({_KO_DOCUMENTS}) AS x OUTER APPLY ({_KO_AGGREGATES}) AS k "
    "WHERE x.DocDate >= :from_date"
)

AR_KNOCKOFFS_PRESET = DocumentPreset(
    label="AutoCount AR Knock-offs",
    header_query=_KO_HEADER_QUERY,
    line_query=_KO_LINE_QUERY,
    key_columns=("DocRef",),
    watermark_column="LastModified",
    doc_date_column="DocDate",
    # The earliest open target window (CRM contract 2.17 section 5: the 2026
    # dealer schemes). The operator moves it on the task before the first run,
    # which IS the one-off history backfill.
    from_date="2026-01-01",
    filter_formula=None,
    header=(
        PresetField("DocNo", "doc_no", "string"),
        PresetField("Total", "gross_total", "decimal", required=True),
        # Crew ruling s4 - AutoCount's own figure (fully paid = 0); a NULL is
        # a named error, never read as paid.
        PresetField("Outstanding", "outstanding", "decimal", required=True),
        PresetField("Cancelled", "cancelled", "bool", required=True),
    ),
    line=(
        PresetField("KoRef", "source_ref", "string"),
        PresetField("Kind", "kind", "string", required=True),
        PresetField("PayingDocNo", "doc_no", "string", required=True),
        PresetField("PayingDate", "doc_date", "date", required=True),
        PresetField("Amount", "amount", "decimal", required=True),
    ),
    fingerprint_query=_KO_FINGERPRINT_QUERY,
)

# ── AR-DOCS-FEED-SS - receivable documents feed (CRM contract 2.26) ─────────
AR_DOCUMENTS_FROM_DATE = "2024-07-01"
#
# One record per receivable document, both sides of a collection: six kinds,
# each with its own figures and the WHOLE list of matches it makes. Columns
# confirmed by crew on 24 Dec. Read-only.
# * `DocRef` is the record's ref without the book: the billing document's own
#   (`SourceType` + `SourceKey`, the link the GL feed already reads), so an
#   invoice, cash sale, debit note or credit note carries the ref its billing
#   push uses; an AR row with none behind it keeps its receivable key (`RI` /
#   `RD` / `RC`), and so does one whose billing document the book no longer
#   holds. AutoCount marks no opening balance, so nothing detects one: it goes
#   out as that receivable row, under its own number.
# * `KnockOffDocType` names the paid document: `RI` invoice, `RD` debit note,
#   `RC` credit note, `RP` receipt (the last two only from a refund). A match
#   is dated by `GainLossDate`; only a receipt's carries a discount.
# * Figures are AutoCount's own ringgit columns. `Outstanding`, `KnockOffAmt`
#   and a match's `Amount` have no ringgit twin, so for a document in another
#   currency they are NULL here and the record is refused by name.
# * Which documents: dated from 1 July 2024, plus every older one still open
#   that day. `ScopeDate` is what the date floor reads: an older document gets
#   the floor itself when it is open now, or was matched on or after that day,
#   or was cancelled since; `DocDate` stays the document's own.
# * A match moves no `LastModified`, so the fingerprint counts, sums and dates
#   the matches, sums their keys (a match moved to another document for the
#   same money) and takes the paid documents' latest change (a new salesperson
#   there re-sends the receipt). It has no date floor: see the query.
# * A cancelled document is SENT, flagged. A draft is not a document yet.
_AD_START = f"CAST('{AR_DOCUMENTS_FROM_DATE}' AS datetime)"


def _ad_ref(alias: str, ar_code: str, *billing: str) -> str:
    """`{code}:{DocKey}` of an AR row; NULL when a LEFT JOIN found no row.
    `billing` names the joined billing documents (alias = the code in lower
    case): one the book no longer holds is not a ref any billing push used."""
    linked = "".join(
        f"WHEN {code.lower()}.DocKey IS NOT NULL THEN CONCAT('{code}:', {code.lower()}.DocKey) "
        for code in billing
    )
    return f"CASE {linked}WHEN {alias}.DocKey IS NOT NULL THEN CONCAT('{ar_code}:', {alias}.DocKey) END"


def _ad_agent(column: str) -> str:
    return f"NULLIF(LTRIM(RTRIM({column})), '')"


def _ad_ringgit(open_amount: str, total: str, local: str) -> str:
    """An amount held in the document's own currency, as ringgit: itself when
    the document is in ringgit, 0 when it is 0, else NULL (never a wrong one)."""
    return f"CASE WHEN {local} = {total} OR {open_amount} = 0 THEN {open_amount} END"


_AD_RI_REF = _ad_ref("ri", "RI", "IV", "CS")
_AD_RD_REF = _ad_ref("rd", "RD", "DN")
_AD_RC_REF = _ad_ref("rc", "RC", "CN")
# The salesperson ON the document (owner R25): the billing document's, else the
# receivable row's own.
_AD_RI_AGENT = _ad_agent(
    "CASE WHEN iv.DocKey IS NOT NULL THEN iv.SalesAgent "
    "WHEN cs.DocKey IS NOT NULL THEN cs.SalesAgent ELSE ri.SalesAgent END"
)
_AD_RI_BILLS = (
    "LEFT JOIN {database}.dbo.IV AS iv ON ri.SourceType = 'IV' AND iv.DocKey = ri.SourceKey "
    "LEFT JOIN {database}.dbo.CS AS cs ON ri.SourceType = 'CS' AND cs.DocKey = ri.SourceKey "
)
_AD_RD_BILL = "LEFT JOIN {database}.dbo.DN AS dn ON rd.SourceType = 'DN' AND dn.DocKey = rd.SourceKey "
_AD_RC_BILL = "LEFT JOIN {database}.dbo.CN AS cn ON rc.SourceType = 'CN' AND cn.DocKey = rc.SourceKey "

_AD_RC_LEFT = "rc.NetTotal - COALESCE(rc.KnockOffAmt, 0) - COALESCE(rc.RefundAmt, 0)"
_AD_RF_LEFT = "rf.PaymentAmt - COALESCE(rf.KnockOffAmt, 0)"
_AD_CT_LEFT = "ct.NetTotal - COALESCE(ct.ARKnockOffAmt, 0)"

# `ArCode` + `ArDocKey` are how a match names a document. `BillModified` is the
# change date of the document holding the salesperson.
_AD_DOCUMENTS = (
    f"SELECT 'RI' AS ArCode, ri.DocKey AS ArDocKey, {_AD_RI_REF} AS DocRef, 'invoice' AS Kind, "
    "ri.DocNo AS DocNo, ri.DocDate AS DocDate, ri.DebtorCode AS DebtorCode, "
    "ri.Description AS Description, COALESCE(ri.Cancelled, 'F') AS Cancelled, "
    "ri.LocalNetTotal AS Debit, 0 AS Credit, "
    f"{_ad_ringgit('ri.Outstanding', 'ri.NetTotal', 'ri.LocalNetTotal')} AS Unapplied, "
    "ri.Outstanding AS OpenAmount, ri.LastModified AS SourceModified, "
    "COALESCE(iv.LastModified, cs.LastModified, ri.LastModified) AS BillModified "
    f"FROM {{database}}.dbo.ARInvoice AS ri {_AD_RI_BILLS}"
    "WHERE COALESCE(ri.DocStatus, '') <> 'D' "
    f"UNION ALL SELECT 'RD', rd.DocKey, {_AD_RD_REF}, 'debit_note', rd.DocNo, rd.DocDate, "
    "rd.DebtorCode, rd.Description, COALESCE(rd.Cancelled, 'F'), rd.LocalNetTotal, 0, "
    f"{_ad_ringgit('rd.Outstanding', 'rd.NetTotal', 'rd.LocalNetTotal')}, "
    "rd.Outstanding, rd.LastModified, rd.LastModified "
    f"FROM {{database}}.dbo.ARDN AS rd {_AD_RD_BILL}"
    "WHERE COALESCE(rd.DocStatus, '') <> 'D' "
    f"UNION ALL SELECT 'RC', rc.DocKey, {_AD_RC_REF}, 'credit_note', rc.DocNo, rc.DocDate, "
    "rc.DebtorCode, rc.Description, COALESCE(rc.Cancelled, 'F'), 0, rc.LocalNetTotal, "
    f"{_ad_ringgit(_AD_RC_LEFT, 'rc.NetTotal', 'rc.LocalNetTotal')}, "
    f"{_AD_RC_LEFT}, rc.LastModified, COALESCE(cn.LastModified, rc.LastModified) "
    f"FROM {{database}}.dbo.ARCN AS rc {_AD_RC_BILL}"
    "WHERE COALESCE(rc.DocStatus, '') <> 'D' "
    "UNION ALL SELECT 'RP', rp.DocKey, CONCAT('OR:', rp.DocKey), 'receipt', rp.DocNo, rp.DocDate, "
    "rp.DebtorCode, rp.Description, COALESCE(rp.Cancelled, 'F'), 0, rp.LocalPaymentAmt, "
    "rp.LocalUnappliedAmount, rp.LocalUnappliedAmount, rp.LastModified, rp.LastModified "
    "FROM {database}.dbo.ARPayment AS rp WHERE COALESCE(rp.DocStatus, '') <> 'D' "
    "UNION ALL SELECT 'RF', rf.DocKey, CONCAT('RF:', rf.DocKey), 'refund', rf.DocNo, rf.DocDate, "
    "rf.DebtorCode, rf.Description, COALESCE(rf.Cancelled, 'F'), rf.LocalPaymentAmt, 0, "
    f"{_ad_ringgit(_AD_RF_LEFT, 'rf.PaymentAmt', 'rf.LocalPaymentAmt')}, "
    f"{_AD_RF_LEFT}, rf.LastModified, rf.LastModified "
    "FROM {database}.dbo.ARRefund AS rf WHERE COALESCE(rf.DocStatus, '') <> 'D' "
    "UNION ALL SELECT 'CT', ct.DocKey, CONCAT('CT:', ct.DocKey), 'contra', ct.DocNo, ct.DocDate, "
    "ct.DebtorCode, ct.Description, COALESCE(ct.Cancelled, 'F'), 0, ct.ARLocalNetTotal, "
    f"{_ad_ringgit(_AD_CT_LEFT, 'ct.NetTotal', 'ct.ARLocalNetTotal')}, "
    f"{_AD_CT_LEFT}, ct.LastModified, ct.LastModified "
    "FROM {database}.dbo.ARAPContra AS ct WHERE COALESCE(ct.DocStatus, '') <> 'D'"
)


def _ad_matches(pay_code: str, table: str, discount: str = "0") -> str:
    return (
        f"SELECT '{pay_code}' AS PayCode, k.DocKey AS PayKey, k.KnockOffKey AS MatchKey, "
        "k.KnockOffDocType AS PaidCode, k.KnockOffDocKey AS PaidKey, "
        f"COALESCE(k.Amount, 0) AS Amount, {discount} AS Discount, k.GainLossDate AS MatchedOn "
        f"FROM {{database}}.dbo.{table} AS k"
    )


_AD_MATCHES = " UNION ALL ".join((
    _ad_matches("RP", "ARPaymentKnockOff", "COALESCE(k.DiscountAmt, 0)"),
    _ad_matches("RF", "ARRefundKnockOff"),
    _ad_matches("RC", "ARCNKnockOff"),
    _ad_matches("CT", "ARContraKnockOff"),
))

# The matches a document makes. `PaidKeys` tells the paid document AND its type
# apart (`RI` 5 is not `RD` 5). Plain sums miss two matches trading places, so
# each match's cash, paid document and day are also summed weighted by its key
# (cut to 5 digits, so no sum can overflow a decimal(38)).
_AD_WEIGHT = "CAST(a.MatchKey % 99991 AS decimal(5, 0))"
_AD_PAID_KEY = (
    "(CAST(a.PaidKey AS decimal(20, 0)) * 2 "
    "+ CASE WHEN a.PaidCode IN ('RD', 'RP') THEN 1 ELSE 0 END)"
)
_AD_MADE = (
    "SELECT a.PayCode AS PayCode, a.PayKey AS PayKey, COUNT(*) AS MatchCount, "
    "SUM(a.Amount) AS MatchCash, SUM(a.Discount) AS MatchDiscount, "
    "SUM(CAST(a.MatchKey AS decimal(38, 0))) AS MatchKeys, "
    f"SUM({_AD_PAID_KEY}) AS PaidKeys, "
    f"SUM({_AD_WEIGHT} * CAST(a.Amount AS decimal(18, 2))) AS CashMix, "
    f"SUM({_AD_WEIGHT} * {_AD_PAID_KEY}) AS PaidMix, "
    f"SUM({_AD_WEIGHT} * DATEDIFF(day, '2000-01-01', a.MatchedOn)) AS DayMix, "
    "MIN(a.MatchedOn) AS FirstMatchedOn, MAX(a.MatchedOn) AS LastMatchedOn, "
    "MAX(d.BillModified) AS PaidModified "
    f"FROM ({_AD_MATCHES}) AS a LEFT JOIN ({_AD_DOCUMENTS}) AS d "
    "ON d.ArCode = a.PaidCode AND d.ArDocKey = a.PaidKey "
    "GROUP BY a.PayCode, a.PayKey"
)
_AD_TAKEN = (
    "SELECT b.PaidCode AS PaidCode, b.PaidKey AS PaidKey, MAX(b.MatchedOn) AS LastTakenOn "
    f"FROM ({_AD_MATCHES}) AS b GROUP BY b.PaidCode, b.PaidKey"
)
_AD_PAYMENT_LINES = (
    "SELECT 'RP' AS PayCode, l.DocKey AS PayKey, l.DtlKey AS LineKey, l.LocalPaymentAmt AS Amount, "
    "l.ChequeNo AS ChequeNo, COALESCE(l.IsRCHQ, 'F') AS Returned, l.RCHQDate AS ReturnedOn "
    "FROM {database}.dbo.ARPaymentDTL AS l "
    "UNION ALL SELECT 'RF', l.DocKey, l.DtlKey, l.LocalPaymentAmt, l.ChequeNo, "
    "COALESCE(l.IsRCHQ, 'F'), l.RCHQDate FROM {database}.dbo.ARRefundDTL AS l"
)
_AD_PAID_IN = (
    "SELECT p.PayCode AS PayCode, p.PayKey AS PayKey, COUNT(*) AS PaymentCount, "
    "SUM(p.Amount) AS PaymentAmount, "
    "SUM(CASE WHEN p.Returned = 'T' THEN 1 ELSE 0 END) AS ReturnedCount, "
    "SUM(CASE WHEN p.Returned = 'T' THEN CAST(p.LineKey AS decimal(38, 0)) ELSE 0 END) "
    "AS ReturnedKeys, MAX(p.ReturnedOn) AS LastReturnedOn "
    f"FROM ({_AD_PAYMENT_LINES}) AS p GROUP BY p.PayCode, p.PayKey"
)

_AD_SCOPED = (
    "SELECT d.DocRef AS DocRef, d.Kind AS Kind, d.DocNo AS DocNo, d.DocDate AS DocDate, "
    f"CASE WHEN d.DocDate >= {_AD_START} THEN d.DocDate "
    f"WHEN d.Cancelled = 'T' AND d.SourceModified >= {_AD_START} THEN {_AD_START} "
    "WHEN d.Cancelled <> 'T' AND (d.OpenAmount <> 0 "
    f"OR m.LastMatchedOn >= {_AD_START} OR t.LastTakenOn >= {_AD_START}) THEN {_AD_START} "
    "ELSE d.DocDate END AS ScopeDate, "
    "d.DebtorCode AS DebtorCode, d.Description AS Description, d.Cancelled AS Cancelled, "
    "d.Debit AS Debit, d.Credit AS Credit, d.Unapplied AS Unapplied, "
    "d.SourceModified AS SourceModified, "
    "COALESCE(m.MatchCount, 0) AS MatchCount, COALESCE(m.MatchCash, 0) AS MatchCash, "
    "COALESCE(m.MatchDiscount, 0) AS MatchDiscount, COALESCE(m.MatchKeys, 0) AS MatchKeys, "
    "COALESCE(m.PaidKeys, 0) AS PaidKeys, COALESCE(m.CashMix, 0) AS CashMix, "
    "COALESCE(m.PaidMix, 0) AS PaidMix, COALESCE(m.DayMix, 0) AS DayMix, m.FirstMatchedOn AS FirstMatchedOn, "
    "m.LastMatchedOn AS LastMatchedOn, m.PaidModified AS PaidModified, "
    "COALESCE(l.PaymentCount, 0) AS PaymentCount, COALESCE(l.PaymentAmount, 0) AS PaymentAmount, "
    "COALESCE(l.ReturnedCount, 0) AS ReturnedCount, "
    "COALESCE(l.ReturnedKeys, 0) AS ReturnedKeys, l.LastReturnedOn AS LastReturnedOn, "
    f"COALESCE(d.SourceModified, {_AR_NO_MODIFIED}) AS LastModified "
    f"FROM ({_AD_DOCUMENTS}) AS d "
    f"LEFT JOIN ({_AD_MADE}) AS m ON m.PayCode = d.ArCode AND m.PayKey = d.ArDocKey "
    f"LEFT JOIN ({_AD_TAKEN}) AS t ON t.PaidCode = d.ArCode AND t.PaidKey = d.ArDocKey "
    f"LEFT JOIN ({_AD_PAID_IN}) AS l ON l.PayCode = d.ArCode AND l.PayKey = d.ArDocKey"
)

_AD_MATCH_COLUMNS = (
    "MatchCount", "MatchCash", "MatchDiscount", "MatchKeys", "PaidKeys", "CashMix", "PaidMix",
    "DayMix", "FirstMatchedOn", "LastMatchedOn", "PaidModified",
)
_AD_WATCHED_COLUMNS = (
    "Cancelled", "Debit", "Credit", "Unapplied", *_AD_MATCH_COLUMNS,
    "PaymentCount", "PaymentAmount", "ReturnedCount", "ReturnedKeys", "LastReturnedOn",
)
_AD_HEADER_COLUMNS = (
    "DocRef", "Kind", "DocNo", "DocDate", "ScopeDate", "DebtorCode", "Description",
    "SourceModified", *_AD_WATCHED_COLUMNS, "LastModified",
)
_AD_HEADER_QUERY = (
    f"SELECT {', '.join(f'x.{c} AS {c}' for c in _AD_HEADER_COLUMNS)} FROM ({_AD_SCOPED}) AS x"
)
# First column aliased `DocKey` (`SqlDbSource.fetch_fingerprints` reads that
# exact name); its value is the `DocRef` key. No date floor, unlike every other
# fingerprint: an older document leaves the July 2024 scope the moment it closes,
# and the CRM must hear of that last change. The sweep acts only on documents
# already sent, so an older one never sent stays unsent.
_AD_FINGERPRINT_QUERY = (
    f"SELECT x.DocRef AS DocKey, {', '.join(f'x.{c} AS Fp{c}' for c in _AD_WATCHED_COLUMNS)} "
    f"FROM ({_AD_SCOPED}) AS x"
)


# One document's lines, found by its key (typed and digit-checked as in the
# knock-off line query above), so no document reads a whole table of matches.
def _ad_paying(code: str) -> str:
    return f"LEFT({_KO_KEY}, 3) = '{code}:' AND "


def _ad_payment_lines(code: str, table: str) -> str:
    return (
        "SELECT 'payment' AS LineType, l.DtlKey AS LineKey, l.LocalPaymentAmt AS Amount, "
        "l.ChequeNo AS ChequeNo, COALESCE(l.IsRCHQ, 'F') AS Returned, l.RCHQDate AS ReturnedOn, "
        "NULL AS PaidCode, NULL AS PaidKey, NULL AS Cash, NULL AS Discount, NULL AS MatchedOn, "
        f"1 AS InRinggit FROM {{database}}.dbo.{table} AS l "
        f"WHERE {_ad_paying(code)}l.DocKey = {_KO_KEY_NUMBER}"
    )


def _ad_match_lines(table: str, payer: str, total: str, local: str, where: str, discount: str = "0") -> str:
    return (
        "SELECT 'match', k.KnockOffKey, NULL, NULL, 'F', NULL, k.KnockOffDocType, k.KnockOffDocKey, "
        f"COALESCE(k.Amount, 0), {discount}, k.GainLossDate, "
        f"CASE WHEN h.{local} = h.{total} THEN 1 ELSE 0 END "
        f"FROM {{database}}.dbo.{payer} AS h JOIN {{database}}.dbo.{table} AS k ON k.DocKey = h.DocKey "
        f"WHERE {where} = {_KO_KEY_NUMBER}"
    )


_AD_HAS_CN = (
    "COALESCE(h.SourceType, '') = 'CN' "
    "AND EXISTS (SELECT 1 FROM {database}.dbo.CN AS b WHERE b.DocKey = h.SourceKey)"
)
_AD_ONE_DOCUMENT = " UNION ALL ".join((
    _ad_payment_lines("OR", "ARPaymentDTL"),
    _ad_payment_lines("RF", "ARRefundDTL"),
    _ad_match_lines("ARPaymentKnockOff", "ARPayment", "PaymentAmt", "LocalPaymentAmt",
                    f"{_ad_paying('OR')}h.DocKey", "COALESCE(k.DiscountAmt, 0)"),
    _ad_match_lines("ARRefundKnockOff", "ARRefund", "PaymentAmt", "LocalPaymentAmt",
                    f"{_ad_paying('RF')}h.DocKey"),
    _ad_match_lines("ARCNKnockOff", "ARCN", "NetTotal", "LocalNetTotal",
                    f"{_ad_paying('CN')}{_AD_HAS_CN} AND h.SourceKey"),
    _ad_match_lines("ARCNKnockOff", "ARCN", "NetTotal", "LocalNetTotal",
                    f"{_ad_paying('RC')}NOT ({_AD_HAS_CN}) AND h.DocKey"),
    _ad_match_lines("ARContraKnockOff", "ARAPContra", "NetTotal", "ARLocalNetTotal",
                    f"{_ad_paying('CT')}h.DocKey"),
))

_AD_LINE_QUERY = (
    "SELECT CONCAT(CASE x.LineType WHEN 'match' THEN 'M:' ELSE 'P:' END, x.LineKey) AS LineRef, "
    "x.LineType AS LineType, x.LineKey AS LineKey, x.Amount AS Amount, x.ChequeNo AS ChequeNo, "
    # No AutoCount table holds a post-dated cheque's date (crew, 24 Dec).
    "CAST(NULL AS datetime) AS PostDatedOn, "
    "x.ReturnedOn AS ReturnedOn, x.Returned AS Returned, "
    f"CASE x.PaidCode WHEN 'RI' THEN {_AD_RI_REF} WHEN 'RD' THEN {_AD_RD_REF} "
    f"WHEN 'RC' THEN {_AD_RC_REF} "
    "WHEN 'RP' THEN CASE WHEN rp.DocKey IS NOT NULL THEN CONCAT('OR:', rp.DocKey) END END AS TargetKey, "
    "CASE x.PaidCode WHEN 'RI' THEN 'invoice' WHEN 'RD' THEN 'debit_note' "
    "WHEN 'RC' THEN 'credit_note' WHEN 'RP' THEN 'receipt' END AS TargetKind, "
    "COALESCE(ri.DocNo, rd.DocNo, rc.DocNo, rp.DocNo) AS TargetDocNo, "
    "COALESCE(ri.DocDate, rd.DocDate, rc.DocDate, rp.DocDate) AS TargetDate, "
    f"CASE x.PaidCode WHEN 'RI' THEN {_AD_RI_AGENT} WHEN 'RD' THEN {_ad_agent('rd.SalesAgent')} "
    f"WHEN 'RC' THEN {_ad_agent('cn.SalesAgent')} END AS TargetAgentCode, "
    "x.MatchedOn AS MatchedOn, "
    # Unknown paid document: the cash stays, so the failure names the document.
    "CASE WHEN x.InRinggit = 1 AND COALESCE(ri.LocalNetTotal, rd.LocalNetTotal, rc.LocalNetTotal, "
    "rp.LocalPaymentAmt, 0) = COALESCE(ri.NetTotal, rd.NetTotal, rc.NetTotal, rp.PaymentAmt, 0) "
    "THEN x.Cash END AS Cash, x.Discount AS Discount "
    f"FROM ({_AD_ONE_DOCUMENT}) AS x "
    "LEFT JOIN {database}.dbo.ARInvoice AS ri ON x.PaidCode = 'RI' AND ri.DocKey = x.PaidKey "
    f"{_AD_RI_BILLS}"
    "LEFT JOIN {database}.dbo.ARDN AS rd ON x.PaidCode = 'RD' AND rd.DocKey = x.PaidKey "
    f"{_AD_RD_BILL}"
    "LEFT JOIN {database}.dbo.ARCN AS rc ON x.PaidCode = 'RC' AND rc.DocKey = x.PaidKey "
    f"{_AD_RC_BILL}"
    "LEFT JOIN {database}.dbo.ARPayment AS rp ON x.PaidCode = 'RP' AND rp.DocKey = x.PaidKey "
    "ORDER BY x.LineType, x.LineKey"
)

# A cash sale carries its own payment, which no receivable table holds. Every
# one not cancelled is counted, whatever its payment columns say.
_AD_LEFT_OUT_QUERY = (
    "SELECT COUNT(*) AS CashSales FROM {database}.dbo.CS AS c "
    "WHERE COALESCE(c.Cancelled, 'F') <> 'T' AND c.DocDate >= :from_date"
)
AR_DOCUMENTS_PRESET = DocumentPreset(
    label="AutoCount AR Documents",
    header_query=_AD_HEADER_QUERY,
    line_query=_AD_LINE_QUERY,
    key_columns=("DocRef",),
    watermark_column="LastModified",
    doc_date_column="ScopeDate",
    from_date=AR_DOCUMENTS_FROM_DATE,
    filter_formula=None,
    header=(
        PresetField("Kind", "kind", "string", required=True),
        PresetField("DocNo", "doc_no", "string", required=True),
        PresetField("DocDate", "doc_date", "date", required=True),
        PresetField("DebtorCode", "debtor_code", "string", required=True),
        PresetField("Description", "description", "string"),
        PresetField("Cancelled", "cancelled", "bool", required=True),
        PresetField("Debit", "debit", "decimal", required=True),
        PresetField("Credit", "credit", "decimal", required=True),
        PresetField("Unapplied", "unapplied", "decimal", required=True),
        PresetField("SourceModified", "source_modified_at", "datetime"),
    ),
    line=(
        PresetField("LineRef", "source_ref", "string", required=True),
        PresetField("LineType", "line_type", "string", required=True),
        PresetField("LineKey", "line_ref", "string", required=True),
        PresetField("Amount", "amount", "decimal"),
        PresetField("ChequeNo", "cheque_no", "string"),
        PresetField("PostDatedOn", "post_dated_on", "date"),
        PresetField("ReturnedOn", "returned_on", "date"),
        PresetField("Returned", "returned", "bool"),
        PresetField("TargetKey", "target_key", "string"),
        PresetField("TargetKind", "target_kind", "string"),
        PresetField("TargetDocNo", "target_doc_no", "string"),
        PresetField("TargetDate", "target_date", "date"),
        PresetField("TargetAgentCode", "target_agent_code", "string"),
        PresetField("MatchedOn", "matched_on", "date"),
        PresetField("Cash", "cash", "decimal"),
        PresetField("Discount", "discount", "decimal"),
    ),
    fingerprint_query=_AD_FINGERPRINT_QUERY,
    left_out_query=_AD_LEFT_OUT_QUERY,
)

# ── SS-RECEIVABLE-FEED - whole accounts for the Debtor statement (CRM 2.27) ──
#
# One record per customer account: its documents of six types, the matches they
# make and the cheques of its receipts. Read-only. The CRM read door
# (`debtor_statement_service`) runs the same three reads for the codes asked.
# * Cancelled and draft documents are left out, and so is a match with one on
#   either side. A cash sale's invoice is left out but a match to it stays: the
#   CRM then sees that a document is missing. So does a match whose paid row is
#   gone (every LEFT JOIN null -> a null date).
# * A match belongs to the account of the document that PAYS.
# * The line query reads the whole history; the record leaves out what was closed
#   before the start. The opening balance is summed here, in the header, from
#   the ledger itself, so the CRM's add-up check compares two ways.
# * The header carries counts, sums and change stamps of everything on the
#   account, because a match made or removed moves no document's date. It is the
#   row hash, and under other names the fingerprint. A sum weighted by the key
#   tells two equal matches apart that trade places.
# * `ScopeDate` puts an account in the first load when it has a document since
#   the start or an opening balance. The fingerprint has no such floor: an
#   account that empties must be sent once more.
_RA_START = f"CAST('{AR_DOCUMENTS_FROM_DATE}' AS datetime)"
_RA_NONE_MONEY = "CAST(NULL AS decimal(19, 2))"
_RA_NONE_TEXT = "CAST(NULL AS nvarchar(100))"
_RA_NONE_DATE = "CAST(NULL AS datetime)"


def _ra_money(expression: str) -> str:
    return f"CAST({expression} AS decimal(19, 2))"


def _ra_live(alias: str) -> str:
    return f"COALESCE({alias}.Cancelled, 'F') <> 'T' AND COALESCE({alias}.DocStatus, '') <> 'D'"


def _ra_documents(whose: str) -> str:
    """Every live document; `whose` limits `p.DebtorCode`."""
    def one(code: str, table: str, amount: str, open_: str = "", refund: str = "", also: str = "") -> str:
        return (
            f"SELECT '{code}' AS DocType, p.DocKey AS DocKey, p.DocNo AS DocNo, p.DocDate AS DocDate, "
            "p.DebtorCode AS DebtorCode, p.Description AS Description, "
            f"{_ra_money('p.' + amount)} AS Amount, p.CurrencyCode AS CurrencyCode, "
            f"{_ra_money(open_) if open_ else _RA_NONE_MONEY} AS Outstanding, "
            f"{_ra_money(refund) if refund else _RA_NONE_MONEY} AS RefundAmount, "
            f"p.LastModified AS LastModified FROM {{database}}.dbo.{table} AS p "
            f"WHERE {_ra_live('p')} AND {whose}{also}"
        )

    return " UNION ALL ".join((
        one("RI", "ARInvoice", "NetTotal", open_="p.Outstanding", also=" AND COALESCE(p.SourceType, '') <> 'CS'"),
        one("RD", "ARDN", "NetTotal", open_="p.Outstanding"),
        one("RF", "ARRefund", "PaymentAmt"),
        one("RC", "ARCN", "NetTotal", refund="COALESCE(p.RefundAmt, 0)"),
        one("RP", "ARPayment", "PaymentAmt", refund="COALESCE(p.RefundAmt, 0)"),
        one("CT", "ARAPContra", "NetTotal"),
    ))


def _ra_matches(whose: str) -> str:
    """Every match a live document of the account makes, with the paid
    document's day, number, account and salesperson."""
    def one(code: str, table: str, payer: str, discount: str = "0") -> str:
        return (
            f"SELECT '{code}' AS DocType, k.DocKey AS DocKey, k.KnockOffKey AS MatchKey, p.DocDate AS DocDate, "
            "p.DebtorCode AS DebtorCode, k.KnockOffDocType AS TargetType, k.KnockOffDocKey AS TargetKey, "
            f"{_ra_money('COALESCE(k.Amount, 0)')} AS Amount, {_ra_money(discount)} AS Discount "
            f"FROM {{database}}.dbo.{payer} AS p JOIN {{database}}.dbo.{table} AS k ON k.DocKey = p.DocKey "
            f"WHERE {_ra_live('p')} AND {whose}"
        )

    made = " UNION ALL ".join((
        one("RP", "ARPaymentKnockOff", "ARPayment", "COALESCE(k.DiscountAmt, 0)"),
        one("RC", "ARCNKnockOff", "ARCN"),
        one("CT", "ARContraKnockOff", "ARAPContra"),
        one("RF", "ARRefundKnockOff", "ARRefund"),
    ))
    return (
        "SELECT m.DocType AS DocType, m.DocKey AS DocKey, m.MatchKey AS MatchKey, m.DocDate AS DocDate, "
        "m.DebtorCode AS DebtorCode, m.TargetType AS TargetType, m.TargetKey AS TargetKey, "
        "m.Amount AS Amount, m.Discount AS Discount, "
        "COALESCE(ri.DocDate, rd.DocDate, rc.DocDate, rp.DocDate) AS TargetDate, "
        "COALESCE(ri.DocNo, rd.DocNo, rc.DocNo, rp.DocNo) AS TargetNumber, "
        f"CASE m.TargetType WHEN 'RI' THEN {_AD_RI_AGENT} WHEN 'RD' THEN {_ad_agent('rd.SalesAgent')} "
        f"WHEN 'RC' THEN {_ad_agent('cn.SalesAgent')} END AS TargetAgent, "
        # Listed on the same account's statement: +1 / -1 by its side, else 0.
        "CASE WHEN ri.DebtorCode = m.DebtorCode AND COALESCE(ri.SourceType, '') <> 'CS' THEN 1 "
        "WHEN rd.DebtorCode = m.DebtorCode THEN 1 "
        "WHEN rc.DebtorCode = m.DebtorCode OR rp.DebtorCode = m.DebtorCode THEN -1 ELSE 0 END AS TargetSide, "
        "COALESCE(ri.LastModified, rd.LastModified, rc.LastModified, rp.LastModified) AS TargetModified, "
        "COALESCE(iv.LastModified, cs.LastModified, cn.LastModified) AS BillModified "
        f"FROM ({made}) AS m "
        "LEFT JOIN {database}.dbo.ARInvoice AS ri ON m.TargetType = 'RI' AND ri.DocKey = m.TargetKey "
        f"{_AD_RI_BILLS}"
        "LEFT JOIN {database}.dbo.ARDN AS rd ON m.TargetType = 'RD' AND rd.DocKey = m.TargetKey "
        "LEFT JOIN {database}.dbo.ARCN AS rc ON m.TargetType = 'RC' AND rc.DocKey = m.TargetKey "
        f"{_AD_RC_BILL}"
        "LEFT JOIN {database}.dbo.ARPayment AS rp ON m.TargetType = 'RP' AND rp.DocKey = m.TargetKey "
        "WHERE COALESCE(ri.Cancelled, rd.Cancelled, rc.Cancelled, rp.Cancelled, 'F') <> 'T' "
        "AND COALESCE(ri.DocStatus, rd.DocStatus, rc.DocStatus, rp.DocStatus, '') <> 'D'"
    )


def _ra_cheques(whose: str) -> str:
    """The payment lines with a cheque number, or returned. The line keeps the
    cheque's own amount; the receipt's is reduced when one comes back."""
    return (
        "SELECT p.DocKey AS DocKey, l.DtlKey AS LineKey, p.DebtorCode AS DebtorCode, l.ChequeNo AS ChequeNo, "
        "COALESCE(l.IsRCHQ, 'F') AS Returned, l.RCHQDate AS ReturnedOn, "
        f"{_ra_money('COALESCE(l.PaymentAmt, 0)')} AS Amount "
        "FROM {database}.dbo.ARPayment AS p JOIN {database}.dbo.ARPaymentDTL AS l ON l.DocKey = p.DocKey "
        f"WHERE {_ra_live('p')} AND {whose} "
        "AND (LTRIM(RTRIM(COALESCE(l.ChequeNo, ''))) <> '' OR l.IsRCHQ = 'T')"
    )


def receivable_lines_query(whose: str) -> str:
    """Documents, matches and cheques as rows of one shape, unordered."""
    return (
        "SELECT x.DebtorCode AS DebtorCode, 'document' AS LineType, "
        "CONCAT('D:', x.DocType, ':', x.DocKey) AS LineRef, x.DocKey AS SortKey, x.DocType AS DocType, "
        "x.DocKey AS DocKey, x.DocNo AS DocNo, x.DocDate AS DocDate, x.Description AS Description, "
        "x.Amount AS Amount, x.CurrencyCode AS CurrencyCode, x.Outstanding AS Outstanding, "
        f"x.RefundAmount AS RefundAmount, {_RA_NONE_TEXT} AS TargetType, CAST(NULL AS bigint) AS TargetKey, "
        f"{_RA_NONE_DATE} AS TargetDate, {_RA_NONE_TEXT} AS TargetNumber, {_RA_NONE_TEXT} AS TargetAgent, "
        f"{_RA_NONE_MONEY} AS Discount, {_RA_NONE_TEXT} AS ChequeNo, {_RA_NONE_TEXT} AS Returned, "
        f"{_RA_NONE_DATE} AS ReturnedOn FROM ({_ra_documents(whose)}) AS x "
        "UNION ALL SELECT y.DebtorCode, 'match', CONCAT('M:', y.DocType, ':', y.MatchKey), y.MatchKey, y.DocType, "
        f"y.DocKey, {_RA_NONE_TEXT}, y.DocDate, {_RA_NONE_TEXT}, y.Amount, {_RA_NONE_TEXT}, {_RA_NONE_MONEY}, "
        f"{_RA_NONE_MONEY}, y.TargetType, y.TargetKey, y.TargetDate, y.TargetNumber, y.TargetAgent, y.Discount, "
        f"{_RA_NONE_TEXT}, {_RA_NONE_TEXT}, {_RA_NONE_DATE} FROM ({_ra_matches(whose)}) AS y "
        "UNION ALL SELECT z.DebtorCode, 'cheque', CONCAT('C:RP:', z.LineKey), z.LineKey, 'RP', z.DocKey, "
        f"{_RA_NONE_TEXT}, {_RA_NONE_DATE}, {_RA_NONE_TEXT}, z.Amount, {_RA_NONE_TEXT}, {_RA_NONE_MONEY}, "
        f"{_RA_NONE_MONEY}, {_RA_NONE_TEXT}, CAST(NULL AS bigint), {_RA_NONE_DATE}, {_RA_NONE_TEXT}, "
        f"{_RA_NONE_TEXT}, {_RA_NONE_MONEY}, z.ChequeNo, z.Returned, z.ReturnedOn "
        f"FROM ({_ra_cheques(whose)}) AS z"
    )


# How the account itself is read, for the record and for the read door.
RECEIVABLE_HEADER_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("DebtorCode", "AccNo"), ("CompanyName", "CompanyName"), ("Address1", "Address1"),
    ("Address2", "Address2"), ("Address3", "Address3"), ("Address4", "Address4"), ("PostCode", "PostCode"),
    ("Terms", "DisplayTerm"),
    ("StatementType", "StatementType"), ("AgingOn", "AgingOn"), ("AccountCurrency", "CurrencyCode"),
)

_RA_LINE_QUERY = (
    "SELECT w.* FROM ("
    + receivable_lines_query(
        "p.DebtorCode = (SELECT c.AccNo FROM {database}.dbo.Debtor AS c WHERE c.AutoKey = :doc_key)"
    )
    + ") AS w ORDER BY w.LineType, w.DocType, w.SortKey"
)


def _ra_seconds(column: str) -> str:
    return f"SUM(CAST(COALESCE(DATEDIFF(second, '2000-01-01', {column}), 0) AS bigint))"


def _ra_weight(key: str) -> str:
    return f"CAST({key} % 99991 AS decimal(5, 0))"


_RA_DOCUMENT_SUMS = (
    "SELECT d.DebtorCode AS DebtorCode, COUNT(*) AS DocCount, "
    f"SUM(CASE WHEN d.DocDate >= {_RA_START} THEN 1 ELSE 0 END) AS NewCount, "
    f"SUM(CASE WHEN d.DocDate < {_RA_START} THEN "
    "CASE WHEN d.DocType IN ('RI', 'RD', 'RF') THEN d.Amount ELSE -d.Amount END ELSE 0 END) AS OlderTotal, "
    "SUM(d.Amount) AS DocAmount, SUM(COALESCE(d.Outstanding, 0)) AS DocOutstanding, "
    f"SUM({_ra_weight('d.DocKey')} * COALESCE(d.Outstanding, 0)) AS OutstandingMix, "
    "SUM(COALESCE(d.RefundAmount, 0)) AS DocRefund, SUM(CAST(d.DocKey AS decimal(38, 0))) AS DocKeys, "
    f"{_ra_seconds('d.LastModified')} AS DocStamps, MAX(d.LastModified) AS DocModified "
    f"FROM ({_ra_documents('1 = 1')}) AS d GROUP BY d.DebtorCode"
)
_RA_MATCH_SUMS = (
    "SELECT a.DebtorCode AS DebtorCode, COUNT(*) AS MatchCount, SUM(a.Amount) AS MatchAmount, "
    "SUM(a.Discount) AS MatchDiscount, SUM(CAST(a.MatchKey AS decimal(38, 0))) AS MatchKeys, "
    f"SUM({_ra_weight('a.MatchKey')} * a.Amount) AS MatchMix, "
    f"SUM({_ra_weight('a.MatchKey')} * (CAST(a.TargetKey AS decimal(20, 0)) * 2 "
    "+ CASE WHEN a.TargetType IN ('RD', 'RP') THEN 1 ELSE 0 END)) AS TargetMix, "
    f"{_ra_seconds('a.TargetModified')} AS TargetStamps, {_ra_seconds('a.BillModified')} AS BillStamps, "
    # Between two older documents: what it took off either side's open amount.
    f"SUM(CASE WHEN a.DocDate < {_RA_START} AND a.TargetDate < {_RA_START} THEN "
    "CASE WHEN a.DocType = 'RF' THEN a.Amount ELSE -a.Amount END "
    "+ a.TargetSide * (a.Amount + a.Discount) ELSE 0 END) AS OlderMatched "
    f"FROM ({_ra_matches('1 = 1')}) AS a GROUP BY a.DebtorCode"
)
_RA_CHEQUE_SUMS = (
    "SELECT q.DebtorCode AS DebtorCode, COUNT(*) AS ChequeCount, SUM(q.Amount) AS ChequeAmount, "
    "SUM(CASE WHEN q.Returned = 'T' THEN CAST(q.LineKey AS decimal(38, 0)) ELSE 0 END) AS ReturnedKeys, "
    f"SUM({_ra_weight('q.LineKey')} * COALESCE(DATEDIFF(day, '2000-01-01', q.ReturnedOn), 0)) AS ReturnedMix "
    f"FROM ({_ra_cheques('1 = 1')}) AS q GROUP BY q.DebtorCode"
)
_RA_WATCHED: Tuple[Tuple[str, str], ...] = tuple(
    (name, f"COALESCE({alias}.{name}, 0)")
    for alias, names in (
        ("d", ("DocCount", "NewCount", "DocAmount", "DocOutstanding", "OutstandingMix", "DocRefund", "DocKeys", "DocStamps")),
        ("m", ("MatchCount", "MatchAmount", "MatchDiscount", "MatchKeys", "MatchMix", "TargetMix", "TargetStamps", "BillStamps")),
        ("q", ("ChequeCount", "ChequeAmount", "ReturnedKeys", "ReturnedMix")),
    )
    for name in names
)
_RA_ACCOUNTS = (
    "SELECT c.AutoKey AS DebtorKey, "
    + ", ".join(f"c.{column} AS {name}" for name, column in RECEIVABLE_HEADER_COLUMNS)
    + f", {_ra_money('COALESCE(d.OlderTotal, 0) - COALESCE(m.OlderMatched, 0)')} AS OpeningBalance, "
    + ", ".join(f"{expression} AS {name}" for name, expression in _RA_WATCHED)
    + ", CASE WHEN d.DocModified > COALESCE(c.LastModified, "
    f"{_AR_NO_MODIFIED}) THEN d.DocModified ELSE COALESCE(c.LastModified, {_AR_NO_MODIFIED}) END AS LastModified "
    "FROM {database}.dbo.Debtor AS c "
    f"LEFT JOIN ({_RA_DOCUMENT_SUMS}) AS d ON d.DebtorCode = c.AccNo "
    f"LEFT JOIN ({_RA_MATCH_SUMS}) AS m ON m.DebtorCode = c.AccNo "
    f"LEFT JOIN ({_RA_CHEQUE_SUMS}) AS q ON q.DebtorCode = c.AccNo"
)
_RA_COMPARED = (
    *(name for name, _ in RECEIVABLE_HEADER_COLUMNS), "OpeningBalance", *(name for name, _ in _RA_WATCHED), "LastModified",
)
_RA_HEADER_QUERY = (
    f"SELECT x.DebtorKey AS DebtorKey, {', '.join(f'x.{c} AS {c}' for c in _RA_COMPARED)}, "
    f"CASE WHEN x.NewCount > 0 OR x.OpeningBalance <> 0 THEN {_RA_START} ELSE {_AR_NO_MODIFIED} END AS ScopeDate "
    f"FROM ({_RA_ACCOUNTS}) AS x"
)
# First column aliased `DocKey` (`SqlDbSource.fetch_fingerprints` reads that name).
_RA_FINGERPRINT_QUERY = (
    f"SELECT x.DebtorKey AS DocKey, {', '.join(f'x.{c} AS Fp{c}' for c in _RA_COMPARED)} FROM ({_RA_ACCOUNTS}) AS x"
)
RECEIVABLE_ACCOUNTS_PRESET = DocumentPreset(
    label="AutoCount Receivable Accounts",
    header_query=_RA_HEADER_QUERY,
    line_query=_RA_LINE_QUERY,
    key_columns=("DebtorKey",),
    watermark_column="LastModified",
    doc_date_column="ScopeDate",
    from_date=AR_DOCUMENTS_FROM_DATE,
    filter_formula=None,
    header=(
        PresetField("DebtorCode", "customer_code", "string", required=True),
        PresetField("CompanyName", "name", "string"),
        PresetField("Address1", "address1", "string"),
        PresetField("Address2", "address2", "string"),
        PresetField("Address3", "address3", "string"),
        PresetField("Address4", "address4", "string"),
        PresetField("PostCode", "post_code", "string"),
        PresetField("Terms", "terms", "string"),
        PresetField("StatementType", "statement_type", "string"),
        PresetField("AgingOn", "aging_on", "string"),
        PresetField("AccountCurrency", "currency_code", "string"),
        PresetField("OpeningBalance", "opening_balance", "decimal", required=True),
    ),
    line=(
        PresetField("LineRef", "source_ref", "string", required=True),
        PresetField("LineType", "line_type", "string", required=True),
        PresetField("DocType", "doc_type", "string", required=True),
        PresetField("DocKey", "doc_key", "string", required=True),
        PresetField("DocNo", "doc_no", "string"),
        PresetField("DocDate", "doc_date", "date"),
        PresetField("Description", "description", "string"),
        PresetField("Amount", "amount", "decimal", required=True),
        PresetField("CurrencyCode", "currency_code", "string"),
        PresetField("Outstanding", "outstanding", "decimal"),
        PresetField("RefundAmount", "refund_amount", "decimal"),
        PresetField("TargetType", "target_type", "string"),
        PresetField("TargetKey", "target_key", "string"),
        PresetField("TargetDate", "target_date", "date"),
        PresetField("TargetNumber", "target_number", "string"),
        PresetField("TargetAgent", "target_salesperson_code", "string"),
        PresetField("Discount", "discount", "decimal"),
        PresetField("ChequeNo", "cheque_no", "string"),
        PresetField("Returned", "returned", "bool"),
        PresetField("ReturnedOn", "returned_on", "date"),
    ),
    fingerprint_query=_RA_FINGERPRINT_QUERY,
)

# ── SS-GL-JOURNALS - GL journal lines feed (CRM contract 2.19) ──────────────
#
# FETCH ONLY (owner 6 Dec): every `GLDTL` row with `SourceType` `JE`, one
# record per month, pushed raw; the record keeps the lines on the sales and
# return accounts named by the `account_prefixes` mapping row (default
# 500,510,520; the CRM re-checks its own prefixes). No totals, no include / exclude rules here.
# * Key `Period` (`YYYY-MM`) -> `{db}:JE:{YYYY-MM}`; the line query reads the
#   month back from `:doc_key` as a seekable `TransDate` window.
# * A record exists for EVERY month with any `GLDTL` posting (no source type
#   or account filter), so a month whose journals were all deleted is re-sent
#   with `lines: []` (the contract has no deletions door).
# * Watermark = the month's latest `JE` / `ARCN` / `ARDN` `LastModified` (a
#   new / edited journal or A/R note re-sends its month); the fingerprint
#   sweep (count, sum, latest change) catches a deleted one, which moves no
#   `LastModified`.
# * A line ref is `{SourceKey}:{GLDtlKey}`, scoped to `{db}:JE:` by the
#   mapping engine (`line_ref_marker`); `journal_no` is the JE's (or the A/R
#   note's) `DocNo`. SS-GL-FEED-520: A/R credit / debit note rows (`RC` /
#   `RD`) ride the same record, kept by `note_account_prefixes` (default 520).

_GL_MONTH = "CONVERT(char(7), g.TransDate, 120)"

# SS-GL-FEED-520 (plan 82): AutoCount posts 520 Discount Allowed only on
# standalone A/R credit notes (`RC`, `SourceKey` = `ARCN.DocKey`; debit notes
# `RD` / `ARDN`). The feed reads JE + RC + RD; each header is joined on its own
# source type (a DocKey is only unique inside its own table). Which accounts a
# note line keeps is the `note_account_prefixes` row (default 520), never its
# 500 / 510 rows (the Sales CN / DN returns the CRM counts from the documents).
_GL_SOURCE_TYPES = "g.SourceType IN ('JE', 'RC', 'RD')"
_GL_SOURCES = (
    "{database}.dbo.GLDTL AS g "
    "LEFT JOIN {database}.dbo.JE AS h ON g.SourceType = 'JE' AND h.DocKey = g.SourceKey "
    "LEFT JOIN {database}.dbo.ARCN AS c ON g.SourceType = 'RC' AND c.DocKey = g.SourceKey "
    "LEFT JOIN {database}.dbo.ARDN AS d ON g.SourceType = 'RD' AND d.DocKey = g.SourceKey"
)

_GL_MONTHS = (
    f"SELECT {_GL_MONTH} AS Period, CAST(CONCAT({_GL_MONTH}, '-01') AS date) AS DocDate "
    f"FROM {{database}}.dbo.GLDTL AS g GROUP BY {_GL_MONTH}"
)

_GL_AGGREGATES = (
    "SELECT COUNT(*) AS JeCount, SUM(COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0)) AS JeAmount, "
    "MAX(COALESCE(h.LastModified, c.LastModified, d.LastModified)) AS JeModified "
    f"FROM {_GL_SOURCES} "
    f"WHERE {_GL_SOURCE_TYPES} "
    "AND g.TransDate >= m.DocDate AND g.TransDate < DATEADD(month, 1, m.DocDate)"
)

_GL_HEADER_QUERY = (
    "SELECT m.Period AS Period, m.DocDate AS DocDate, COALESCE(j.JeCount, 0) AS JeCount, "
    "COALESCE(j.JeAmount, 0) AS JeAmount, j.JeModified AS JeModified, "
    f"COALESCE(j.JeModified, {_AR_NO_MODIFIED}) AS LastModified "
    f"FROM ({_GL_MONTHS}) AS m OUTER APPLY ({_GL_AGGREGATES}) AS j"
)

# SALES-CN-AGENT-8DEC (plan 83, contract 2.21): who a line belongs to. An A/R
# debit note line (`RD`) has the note's own `SalesAgent`. A credit note line
# (`RC`) has the salesperson of what the note was knocked off against
# (`ARCNKnockOff`: type `RI` -> `ARInvoice`, whose sales document (`IV` / `CS`
# by `SourceType`) holds the `SalesAgent`; type `RD` -> `ARDN.SalesAgent`), one
# row per salesperson with that salesperson's knock-off sum and the note's
# total; a note with no knock-off takes the debtor's own `SalesAgent`. A blank
# agent is NULL. A journal line carries neither debtor nor agent. The canonical
# record folds the rows of one GL line (`CanonicalGlJournalLines`).
_GL_AGENT_SHARES = (
    "SELECT x.AgentCode AS AgentCode, SUM(x.Amount) AS KoAmount, "
    "SUM(SUM(x.Amount)) OVER () AS KoTotal, COUNT(*) AS KoCount "
    "FROM (SELECT k.Amount AS Amount, NULLIF(LTRIM(RTRIM(CASE k.KnockOffDocType "
    "WHEN 'RD' THEN rd.SalesAgent "
    "ELSE CASE ri.SourceType WHEN 'IV' THEN iv.SalesAgent WHEN 'CS' THEN cs.SalesAgent "
    "ELSE ri.SalesAgent END END)), '') AS AgentCode "
    "FROM {database}.dbo.ARCNKnockOff AS k "
    "LEFT JOIN {database}.dbo.ARDN AS rd ON k.KnockOffDocType = 'RD' AND rd.DocKey = k.KnockOffDocKey "
    "LEFT JOIN {database}.dbo.ARInvoice AS ri ON k.KnockOffDocType = 'RI' AND ri.DocKey = k.KnockOffDocKey "
    "LEFT JOIN {database}.dbo.IV AS iv ON ri.SourceType = 'IV' AND iv.DocKey = ri.SourceKey "
    "LEFT JOIN {database}.dbo.CS AS cs ON ri.SourceType = 'CS' AND cs.DocKey = ri.SourceKey "
    "WHERE g.SourceType = 'RC' AND k.DocKey = g.SourceKey AND k.KnockOffDocType IN ('RI', 'RD')) AS x "
    "GROUP BY x.AgentCode"
)

_GL_LINE_QUERY = (
    "SELECT CONCAT(g.SourceKey, ':', g.GLDtlKey) AS LineRef, "
    "COALESCE(h.DocNo, c.DocNo, d.DocNo) AS JournalNo, g.SourceType AS SourceType, "
    "g.TransDate AS TransDate, g.AccNo AS AccNo, "
    "COALESCE(NULLIF(LTRIM(RTRIM(g.Description)), ''), h.Description) AS Description, "
    "COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0) AS Amount, "
    "NULLIF(LTRIM(RTRIM(COALESCE(c.DebtorCode, d.DebtorCode))), '') AS DebtorCode, "
    "CASE g.SourceType WHEN 'RD' THEN NULLIF(LTRIM(RTRIM(d.SalesAgent)), '') "
    "WHEN 'RC' THEN CASE WHEN s.KoCount IS NULL THEN NULLIF(LTRIM(RTRIM(db.SalesAgent)), '') "
    "ELSE s.AgentCode END END AS AgentCode, "
    "s.KoAmount AS KoAmount, s.KoTotal AS KoTotal "
    f"FROM {_GL_SOURCES} "
    "LEFT JOIN {database}.dbo.Debtor AS db ON g.SourceType = 'RC' AND db.AccNo = c.DebtorCode "
    f"OUTER APPLY ({_GL_AGENT_SHARES}) AS s "
    f"WHERE {_GL_SOURCE_TYPES} "
    "AND g.TransDate >= CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END "
    "AND g.TransDate < DATEADD(month, 1, CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END) "
    "ORDER BY g.TransDate, g.SourceKey, g.GLDtlKey, s.AgentCode"
)

# First column aliased `DocKey` (`SqlDbSource.fetch_fingerprints` reads that
# exact name); its value is the `Period` key.
# SALES-CN-AGENT-8DEC (AC-16): a knock-off added to (or moved on) an OLD credit
# note moves no GL line and no `LastModified`, yet changes who the note's lines
# belong to; the month's credit note knock-offs (count, sum, key sum) join the
# fingerprint so that month is re-sent.
_GL_KO_AGGREGATES = (
    "SELECT COUNT(*) AS KoCount, SUM(k.Amount) AS KoAmount, "
    "SUM(CAST(k.KnockOffDocKey AS decimal(38, 0))) AS KoKeys "
    "FROM {database}.dbo.ARCNKnockOff AS k "
    "WHERE k.KnockOffDocType IN ('RI', 'RD') AND k.DocKey IN ("
    "SELECT n.SourceKey FROM {database}.dbo.GLDTL AS n WHERE n.SourceType = 'RC' "
    "AND n.TransDate >= m.DocDate AND n.TransDate < DATEADD(month, 1, m.DocDate))"
)

_GL_FINGERPRINT_QUERY = (
    "SELECT m.Period AS DocKey, COALESCE(j.JeCount, 0) AS FpJeCount, "
    "COALESCE(j.JeAmount, 0) AS FpJeAmount, j.JeModified AS FpJeModified, "
    "COALESCE(ko.KoCount, 0) AS FpKoCount, COALESCE(ko.KoAmount, 0) AS FpKoAmount, "
    "COALESCE(ko.KoKeys, 0) AS FpKoKeys "
    f"FROM ({_GL_MONTHS}) AS m OUTER APPLY ({_GL_AGGREGATES}) AS j "
    f"OUTER APPLY ({_GL_KO_AGGREGATES}) AS ko "
    "WHERE m.DocDate >= :from_date"
)

GL_JOURNAL_LINES_PRESET = DocumentPreset(
    label="AutoCount GL Journal Lines",
    header_query=_GL_HEADER_QUERY,
    line_query=_GL_LINE_QUERY,
    key_columns=("Period",),
    watermark_column="LastModified",
    doc_date_column="DocDate",
    # The contract's resend reaches back to Nov 2025; operator-editable.
    from_date="2025-11-01",
    filter_formula=None,
    header=(
        PresetField("Period", "period", "string", required=True),
        PresetField("JeModified", "source_modified_at", "datetime"),
        # SS-GL-JOURNALS-FEED B: which accounts the record keeps (comma-split
        # prefixes, applied in Python; never part of the SQL).
        # SS-GL-FEED-520 / crew ruling s1: 520 Discount Allowed counts (AutoCount Net Sales).
        PresetField("Period", "account_prefixes", "string", formula='"500,510,520"', required=True),
        # SS-GL-FEED-520: which accounts an A/R credit / debit note line keeps.
        PresetField("Period", "note_account_prefixes", "string", formula='"520"'),
    ),
    line=(
        PresetField("LineRef", "source_ref", "string", required=True),
        PresetField("JournalNo", "journal_no", "string", required=True),
        PresetField("TransDate", "trans_date", "date", required=True),
        PresetField("AccNo", "account_no", "string", required=True),
        PresetField("Description", "description", "string"),
        PresetField("Amount", "amount", "decimal", required=True),
        # SS-GL-FEED-520: JE / RC / RD, never on the wire (picks the prefix row).
        PresetField("SourceType", "source_type", "string"),
        # SALES-CN-AGENT-8DEC (contract 2.21): the line's debtor and salesperson
        # (the last two are the split basis, internal).
        PresetField("DebtorCode", "debtor_code", "string"),
        PresetField("AgentCode", "agent_code", "string"),
        PresetField("KoAmount", "ko_amount", "decimal"),
        PresetField("KoTotal", "ko_total", "decimal"),
    ),
    fingerprint_query=_GL_FINGERPRINT_QUERY,
)

# ── GL-ACCOUNTS-SS - chart of accounts feed (CRM contract 2.20) ─────────────
#
# Read-only SELECT on `GLMast` (crew, 7 Dec, live books: AccNo nvarchar(12),
# ParentAccNo, Description, Desc2, AccType nvarchar(2), SpecialAccType; NO
# active flag, NO LastModified; the read-only login is DENIED on `AccType`, so
# the type travels as its code). ONE record per book carrying the WHOLE chart
# (~5900 accounts on the largest book).
# * Key `Book` = the constant `GL` -> `{db}:GL`; the line query binds
#   `:doc_key` (the engine requires it) and lists every account by `AccNo`.
# * No change time on GLMast: the watermark is a constant floor, so after the
#   first run the incremental pass never re-reads the header; a change is
#   caught by the fingerprint sweep (`FpCount` + `FpChecksum`, every run once
#   its interval passes) and the daily reconcile (the header's `LineCount` +
#   `AccountChecksum` move its row hash). BINARY_CHECKSUM, not CHECKSUM: a
#   case-only rename must count on a case-insensitive book collation. The
#   record's `source_modified_at` is the read time (stamped at mapping).
# * One account with a blank `AccType` fails the whole record (contract: the
#   type is required); accepted, GLMast declares the column NOT NULL.
# * A blank Description falls back to the account number (the CRM requires a
#   name); a blank parent is NULL. The CRM's own marking is never read or sent.

_GLA_SENT_COLUMNS = "a.AccNo, a.ParentAccNo, a.Description, a.AccType"

_GLA_HEADER_QUERY = (
    "SELECT 'GL' AS Book, CAST('2000-01-01' AS date) AS DocDate, COUNT(*) AS LineCount, "
    f"CHECKSUM_AGG(BINARY_CHECKSUM({_GLA_SENT_COLUMNS})) AS AccountChecksum, "
    f"{_AR_NO_MODIFIED} AS LastModified "
    "FROM {database}.dbo.GLMast AS a"
)

_GLA_LINE_QUERY = (
    "SELECT LTRIM(RTRIM(a.AccNo)) AS LineRef, a.AccNo AS AccNo, "
    "COALESCE(NULLIF(LTRIM(RTRIM(a.Description)), ''), LTRIM(RTRIM(a.AccNo))) AS Name, "
    "a.AccType AS AccType, NULLIF(LTRIM(RTRIM(a.ParentAccNo)), '') AS ParentAccNo "
    "FROM {database}.dbo.GLMast AS a WHERE :doc_key = 'GL' "
    "ORDER BY a.AccNo"
)

# First column aliased `DocKey` (`SqlDbSource.fetch_fingerprints` reads that
# exact name); its value is the `Book` key.
_GLA_FINGERPRINT_QUERY = (
    "SELECT 'GL' AS DocKey, COUNT(*) AS FpCount, "
    f"CHECKSUM_AGG(BINARY_CHECKSUM({_GLA_SENT_COLUMNS})) AS FpChecksum "
    "FROM {database}.dbo.GLMast AS a"
)

GL_ACCOUNTS_PRESET = DocumentPreset(
    label="AutoCount GL Accounts",
    header_query=_GLA_HEADER_QUERY,
    line_query=_GLA_LINE_QUERY,
    key_columns=("Book",),
    watermark_column="LastModified",
    doc_date_column="DocDate",
    # The constant DocDate clears this floor: the chart has no age.
    from_date="2000-01-01",
    filter_formula=None,
    header=(),
    line=(
        PresetField("LineRef", "source_ref", "string", required=True),
        PresetField("AccNo", "account_no", "string", required=True),
        PresetField("Name", "name", "string", required=True),
        PresetField("AccType", "account_type", "string", required=True),
        PresetField("ParentAccNo", "parent_account_no", "string"),
    ),
    fingerprint_query=_GLA_FINGERPRINT_QUERY,
)

DOCUMENT_PRESETS: Dict[str, DocumentPreset] = {
    ENTITY_SALES_ORDER: SO_PRESET,
    ENTITY_PURCHASE_ORDER: PO_PRESET,
    ENTITY_SHIPPING_ORDER: SPO_PRESET,
    ENTITY_CANCEL_SALES_ORDER: CANCEL_SO_PRESET,
    ENTITY_CANCEL_PURCHASE_ORDER: CANCEL_PO_PRESET,
    ENTITY_CONSIGNMENT: CONSIGNMENT_PRESET,
    ENTITY_CONSIGNMENT_RETURN: CONSIGNMENT_RETURN_PRESET,
    ENTITY_INVOICE: INVOICE_PRESET,
    ENTITY_CASH_SALE: CASH_SALE_PRESET,
    ENTITY_CREDIT_NOTE: CREDIT_NOTE_PRESET,
    ENTITY_DEBIT_NOTE: DEBIT_NOTE_PRESET,
    ENTITY_AR_OUTSTANDING: AR_OUTSTANDING_PRESET,
    ENTITY_AR_KNOCKOFFS: AR_KNOCKOFFS_PRESET,
    ENTITY_AR_DOCUMENTS: AR_DOCUMENTS_PRESET,
    ENTITY_RECEIVABLE_ACCOUNTS: RECEIVABLE_ACCOUNTS_PRESET,
    ENTITY_GL_JOURNAL_LINES: GL_JOURNAL_LINES_PRESET,
    ENTITY_GL_ACCOUNTS: GL_ACCOUNTS_PRESET,
}


@dataclass(frozen=True)
class SqlMasterPreset:
    """A flat master read by ONE query (no lines, no from-date)."""

    label: str
    query: str
    key_columns: Tuple[str, ...]
    rows: Tuple[PresetField, ...]


# AUTOCOUNT-USERS-SS - AutoCount's `Users` table. The columns are NAMED, never
# `*`: the table also holds passwords and signatures. No LastModified exists,
# so every run reads the whole (small) list, inactive users included.
USER_SQL_PRESET = SqlMasterPreset(
    label="AutoCount Users",
    query=(
        "SELECT " + ", ".join(f"u.{column}" for column in USER_SOURCE_COLUMNS)
        + " FROM {database}.dbo.Users AS u"
    ),
    key_columns=("UserID",),
    rows=(
        PresetField("UserID", "login", "string", required=True),
        PresetField("UserName", "display_name", "string"),
        PresetField("Department", "department", "string"),
        PresetField("EmailAddress", "email", "string"),
        PresetField("IsActive", "is_active", "t_f_bool", required=True),
        PresetField("Guid", "external_guid", "string"),
    ),
)


def is_plain_users_query(query: str, database_name: str) -> bool:
    """Whether ``query`` only reads known columns of this book's ``Users``.

    Checked on the TEXT, before anything runs: a check on the result's column
    names alone would let ``Passwd AS UserName`` through. No alias, function,
    subquery or WHERE is accepted, so every user arrives and no secret does.
    """
    book = re.escape(database_name)
    column = rf"(?:u\.)?(?:{'|'.join(USER_SOURCE_COLUMNS)})"
    return re.fullmatch(
        rf"\s*SELECT\s+{column}(?:\s*,\s*{column})*"
        rf"\s+FROM\s+(?:(?:{book}|\[{book}\])\.dbo\.)?Users(?:\s+AS\s+u)?\s*",
        query, re.IGNORECASE,
    ) is not None


def users_task_errors(
    *, query: str, key_columns: Sequence[str], watermark_column: Optional[str], database_name: str,
) -> Dict[str, str]:
    """What is wrong with a users task, by field. Used at save AND at run time."""
    errors: Dict[str, str] = {}
    if query and not is_plain_users_query(query, database_name):
        errors["query"] = "Use the preset query. Only its columns may be read."
    if key_columns and list(key_columns) != list(USER_SQL_PRESET.key_columns):
        # Another key would give a renamed user a new reference.
        errors["keyColumns"] = "Use UserID as the only key."
    if watermark_column:
        errors["watermarkColumn"] = "Leave this empty. The whole user list is read."
    return errors


SQL_MASTER_PRESETS: Dict[str, SqlMasterPreset] = {ENTITY_USER: USER_SQL_PRESET}


# sprint-5/12 (AC-12-12/15, UAC amendment 2026-09-22) - the TWO distinct
# causes a preset row lands disabled. Never one string for both: the reset
# dialog must not tell an operator a column is missing when the preset is
# simply withholding the row, because adding the lookup would change nothing.
# Mirrored on the frontend by `services/autocount-service.mock.ts`.
DISABLED_REASON_MISSING_COLUMN = "column not returned by the source"
DISABLED_REASON_WITHHELD = "withheld by the preset"


@dataclass(frozen=True)
class PlannedRow:
    """One preset row as ``_seed_rows`` WOULD create it (sprint-5/12, D1).

    Pure: no DB, no session. ``reset_mapping_to_preset``'s dry run and the
    seed itself both read this, so "would this row land enabled, and why
    not" can never drift between the preview an operator approves and the
    rows the apply writes.
    """

    spec: PresetField
    is_enabled: bool
    sort_order: int
    #: ``None`` when the row lands ENABLED.
    disabled_reason: Optional[str] = None
    #: What ``ac_field_mapping.is_required`` gets - the CATALOG's answer, not
    #: the preset's, whenever the catalog knows this entity (see
    #: ``planned_is_required``).
    is_required: bool = False


def planned_is_required(
    spec: PresetField, entity_type: Optional[str], scope: str
) -> bool:
    """Whether a seeded row is REQUIRED (sprint-5/12, owner ruling
    2026-09-22).

    ``mapping_catalog`` is the single source of truth: ``replace_mapping``
    already writes ``is_required = target in required_field_names(entity)``
    (``line_required_field_names`` for line scope), so deriving it the same
    way here makes first-save seeding, a reset and an ordinary Save agree.
    Before this, a seeded ``name``/``is_active`` row carried
    ``is_required=False`` (the preset's own flag) while a Save rewrote it to
    True, and the reset's dry run then reported those rows as ``changed``
    forever with no visible difference in the dialog.

    Falls back to ``PresetField.required`` only when the catalog has NO
    entry for that (entity, scope) - e.g. GRN's deliberately empty accepted
    set, where treating "no entry" as "nothing is required" would silently
    drop a preset's own intent. ``entity_type=None`` (a caller with no
    entity in hand) takes the same fallback.
    """
    if entity_type is None:
        return spec.required
    if scope == SCOPE_LINE:
        catalog = line_accepted_fields(entity_type)
        required = line_required_field_names(entity_type)
    else:
        catalog = accepted_fields(entity_type)
        required = required_field_names(entity_type)
    if not catalog:
        return spec.required
    return spec.canonical_field in required


def plan_rows(
    fields: Sequence[PresetField],
    # A plain sequence of COLUMN NAMES (review round 1 nit - the annotation
    # said ``Dict[str, str]`` while every live caller passes a list:
    # ``_preset_available_columns``'s ``effective_result_columns(...)``,
    # ``EtlService.update_task``'s stored ``result_columns``). ``None`` =
    # never previewed.
    available_columns: Optional[Sequence[str]],
    *,
    entity_type: Optional[str] = None,
    scope: str = SCOPE_HEADER,
    sort_start: int = 0,
) -> List[PlannedRow]:
    """The enable + required rules, split out of ``_seed_rows`` (sprint-5/12,
    D1).

    A column the task's ACTUAL query does not return lands disabled - still
    an ordinary editable row, never omitted (AC-02-16). ``available_columns
    =None`` (query never previewed) enables every row, matching "nothing
    proven wrong yet", EXCEPT a row the preset itself withholds
    (``PresetField.enabled=False``, AC-10-74's ``uom_code``), which is a
    policy orthogonal to column availability.

    The preset's own withholding wins the ``disabled_reason`` when BOTH
    causes apply - configuring the missing column would not enable the row,
    so naming it would send the operator down a dead end.

    ``is_required`` comes from the mapping catalog (``planned_is_required``)
    so a seeded row matches what a Save would write for the same field.
    """
    known = set(available_columns or ())
    planned: List[PlannedRow] = []
    for order, spec in enumerate(fields, start=sort_start):
        column_known = available_columns is None or spec.source_path in known
        if spec.canonical_field in LOCKED_MAPPING_SOURCES.get(entity_type, {}):
            # A locked identity row (branch AccNo/BranchCode) is ALWAYS seeded
            # enabled: the mapping save refuses to disable it, so a disabled
            # seed would 422 every plain Save with no way out.
            column_known = True
        reason: Optional[str] = None
        if not spec.enabled:
            reason = DISABLED_REASON_WITHHELD
        elif not column_known:
            reason = DISABLED_REASON_MISSING_COLUMN
        planned.append(
            PlannedRow(
                spec=spec,
                is_enabled=spec.enabled and column_known,
                sort_order=order,
                disabled_reason=reason,
                is_required=planned_is_required(spec, entity_type, scope),
            )
        )
    return planned


def _seed_rows(
    db: Session,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    scope: str,
    fields: Sequence[PresetField],
    available_columns: Optional[Sequence[str]],
    *,
    sort_start: int = 0,
) -> int:
    planned = plan_rows(
        fields,
        available_columns,
        entity_type=entity_type,
        scope=scope,
        sort_start=sort_start,
    )
    for row in planned:
        spec = row.spec
        db.add(
            AcFieldMapping(
                tenant_id=tenant_id,
                company_id=company_id,
                entity_type=entity_type,
                scope=scope,
                source_path=spec.source_path,
                canonical_field=spec.canonical_field,
                transform=spec.transform,
                formula=spec.formula,
                is_required=row.is_required,
                is_enabled=row.is_enabled,
                sort_order=row.sort_order,
            )
        )
    return len(planned)


def seed_document_mapping(
    db: Session,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    *,
    header_columns: Optional[Sequence[str]],
    line_columns: Optional[Sequence[str]],
    seed_header: bool = True,
    seed_line: bool = True,
) -> int:
    """Seed the entity's preset header+line mapping rows. Returns the count
    created (0 when no preset is registered for ``entity_type``, e.g. a
    non-document entity).

    No ``database_name`` param (review nit - was accepted but unused): a
    mapping ROW is source_path/canonical_field only, never a query string -
    only ``list_mapping_presets`` (the "Use preset" read view) needs the
    company's database name, to substitute it into the documented query text.

    The CALLER (``EtlService.update_task``) is responsible for only invoking
    this on a genuinely first save (the entity's mapping is empty) - this
    function itself does not re-check, matching ``_seed_mapping_rows``'s
    existing seed-if-absent contract for masters.
    """
    preset = DOCUMENT_PRESETS.get(entity_type)
    if preset is None:
        return 0
    # Per-scope (sprint-5/02 hotfix): the caller passes which scopes are still
    # empty. Migration 0010 backfilled LINE rows onto every existing document
    # task, so "the mapping is empty" was never true again for those tasks and
    # a header that was never mapped could not be seeded - the operator saw an
    # empty header section with no formula to edit.
    created = 0
    if seed_header:
        created += _seed_rows(
            db, tenant_id, company_id, entity_type, SCOPE_HEADER, preset.header,
            header_columns,
        )
    if seed_line:
        created += _seed_rows(
            db, tenant_id, company_id, entity_type, SCOPE_LINE, preset.line, line_columns,
            sort_start=len(preset.header),
        )
    db.flush()
    return created


def seed_sql_master_mapping(
    db: Session,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    *,
    columns: Optional[Sequence[str]],
) -> int:
    """Seed a SQL master's preset mapping rows on its first clean save - the
    SAME seed-if-absent contract as ``seed_document_mapping``. Returns the
    count created (0 when no preset is registered)."""
    preset = SQL_MASTER_PRESETS.get(entity_type)
    if preset is None:
        return 0
    created = _seed_rows(
        db, tenant_id, company_id, entity_type, SCOPE_HEADER, preset.rows, columns
    )
    db.flush()
    return created


def list_mapping_presets(entity_type: str, database_name: str) -> List[Dict[str, object]]:
    """The mapping editor's "Use preset" action (sprint-5/02 S3, AC-02-16) -
    a READ-ONLY, database-substituted view of the SAME registry
    ``seed_document_mapping`` seeds from. ``{database}`` in the documented
    query text is filled in with the company's OWN database name so the
    picker offers a statement ready to paste, never a placeholder the
    operator has to hand-edit. Empty for any entity with no registered
    preset (a non-document entity, or a document family not yet documented).
    """
    preset = DOCUMENT_PRESETS.get(entity_type)
    if preset is not None:
        return [
            {
                "entityType": entity_type,
                "label": preset.label,
                "headerQuery": preset.header_query.replace("{database}", database_name),
                "lineQuery": preset.line_query.replace("{database}", database_name),
                "keyColumns": list(preset.key_columns),
                "watermarkColumn": preset.watermark_column,
                "docDateColumn": preset.doc_date_column,
                "fromDate": preset.from_date or None,
                "filterFormula": preset.filter_formula,
                "fingerprintQuery": (
                    preset.fingerprint_query.replace("{database}", database_name)
                    if preset.fingerprint_query else None
                ),
            }
        ]
    sql_master = SQL_MASTER_PRESETS.get(entity_type)
    if sql_master is not None:
        return [
            {
                "entityType": entity_type,
                "label": sql_master.label,
                "headerQuery": sql_master.query.replace("{database}", database_name),
                "lineQuery": None,
                "keyColumns": list(sql_master.key_columns),
                "watermarkColumn": None,
                "docDateColumn": None,
                "fromDate": None,
                "filterFormula": None,
                "fingerprintQuery": None,
            }
        ]
    # S7 (sprint-5/08 review round 1, AC-08-16 second clause) - this endpoint
    # used to answer ``[]`` for every HTTP entity (product/customer/
    # warehouse/product_category/brand/unit_of_measure): it only ever
    # checked ``DOCUMENT_PRESETS``, so the Mapping tab's "Use preset" action
    # had nothing to show for the entities this plan actually added. No
    # ``{database}`` substitution applies to an HTTP preset - there is no
    # query text, only the endpoint path + field picks.
    http_preset = HTTP_PRESETS.get(entity_type)
    if http_preset is not None:
        return [
            {
                "entityType": entity_type,
                "label": http_preset.label,
                "path": http_preset.path,
                "keyFields": list(http_preset.key_fields),
                "watermarkField": http_preset.watermark_field,
                "distinctOf": (
                    list(http_preset.distinct_of) if http_preset.distinct_of else None
                ),
            }
        ]
    return []


# ── open REST API presets (sprint-5/08, AC-08-16) ─────────────────────────────
#
# The six confirmed ``autocount-wrapper.example.com`` entities' default task config
# (endpoint path + key/watermark/distinctOf) and seeded mapping rows - the
# HTTP-source counterpart of ``DOCUMENT_PRESETS`` above, seeded the SAME
# seed-if-absent way (``EtlService.update_task``'s HTTP branch), never
# re-applied once an operator has edited the mapping.


@dataclass(frozen=True)
class HttpPreset:
    """One HTTP-source entity's default task config + seeded mapping rows."""

    label: str
    path: str
    key_fields: Tuple[str, ...]
    watermark_field: Optional[str]
    distinct_of: Optional[Tuple[str, ...]]
    rows: Tuple[PresetField, ...]
    # sprint-5/10 (AC-10-04, R9) - ANY preset MAY carry pre-filled lookups;
    # defaults empty so every OTHER preset in this file is unaffected. Each
    # entry is the SAME operator-editable shape ``http_source.lookups.
    # validate_lookups`` checks (``{path, as, on, fields}``) - a preset row,
    # never a special code path.
    lookups: Tuple[Dict[str, Any], ...] = ()
    # sprint-5/10 S5b (AC-10-40/41, R11) - ANY preset MAY carry a pre-filled
    # ``combine`` block (the SAME operator-editable shape
    # ``http_source.combine.validate_combine`` checks); ``None`` for every
    # OTHER preset in this file, unaffected.
    combine: Optional[Dict[str, Any]] = None


PRODUCT_HTTP_PRESET = HttpPreset(
    label="Item (open REST API)",
    path="/itembypage",
    key_fields=("ItemCode",),
    watermark_field="LastModified",
    distinct_of=None,
    lookups=(
        {
            "path": "/itemuombypage",
            "as": "uom",
            "on": [
                {"local": "ItemCode", "remote": "ItemCode"},
                {"local": "BaseUOM", "remote": "UOM", "match": "casefold_trim"},
            ],
            # Item reorder level / qty (partner of sorento-crm #3183): the
            # API carries ``ReOLevel``/``ReOQty`` on the UNIT row only (never
            # on ``/itembypage``); the base unit row is the right one.
            # Existing tasks get these two fields from
            # ``backfill_product_reorder`` (module Alembic 0053).
            "fields": [
                {"remote": "Price", "as": "BaseUOMPrice"},
                {"remote": "ReOLevel", "as": "BaseUOMReorderLevel"},
                {"remote": "ReOQty", "as": "BaseUOMReorderQty"},
            ],
        },
    ),
    rows=(
        PresetField("ItemCode", "code", "string", required=True),
        PresetField("Description", "name", "string"),
        # AC-10-73 (R10) - REPLACES the old `Desc2 -> description` row: the
        # manual Excel path writes `Description + " " + Desc2` (RAW join,
        # `.strip()` on the ENDS only - inner whitespace, e.g. a double
        # space, is NEVER collapsed) when `Desc2` is non-empty, else plain
        # `Description`. Sorento derives `is_discontinued`/L-W-H from this
        # TEXT, so parity is won here, not by a second code path.
        #
        #     !!  THIS ROW IS WHY THERE IS NO `Discontinued ->
        #         is_discontinued` ROW (BL-SS-260, owner ruling
        #         2026-09-22).  !!
        # Sorento reads "discontinued" off the `****` prefix of the
        # description TEXT this formula produces (plan 10 D22 + the Sorento
        # addendum; 2,882 live `SRT` descriptions carry it, pinned by
        # `test_s10_product_preset.py::test_description_starting_with_stars
        # _passes_through_unchanged`). `is_discontinued` is therefore absent
        # from `CanonicalProduct.SINK_FIELDS` and NEVER sent. Seeding a row
        # for it produced a mapping row the save gate refuses on a PUT and
        # every ordinary "Save mapping" silently swept away - a lie the
        # operator had to discover. `CanonicalProduct` still DECLARES the
        # field (staging/visibility, unchanged); only the preset row is
        # gone.
        PresetField(
            "Description",
            "description",
            "string",
            formula=(
                'trim(if(default(Desc2, "") != "", concat(Description, " ", '
                'Desc2), Description))'
            ),
        ),
        PresetField("ItemGroup", "category_code", "string"),
        PresetField("ItemBrand", "brand_code", "string"),
        # ITEM-TYPE-SS (partner of sorento #1450) - every `/itembypage` row
        # carries `ItemType`; existing tasks get this row from
        # `backfill_product_item_type` (module Alembic 0028).
        PresetField("ItemType", "item_type_code", "string"),
        # ITEM-CLASS (partner of sorento-crm ITEM-CLASS) - every `/itembypage`
        # row carries `ItemClass` (often ""); existing tasks get this row from
        # `backfill_product_item_class` (module Alembic 0034).
        PresetField("ItemClass", "item_class_code", "string"),
        # AC-10-74 (R10) - withheld during the check period: sending
        # `uom_code` would make a pull diverge from a manual upload on every
        # product (the manual template carries no UOM column). Seeded
        # PRESENT but DISABLED so the operator can see and re-enable it
        # deliberately - one item on the push-flip checklist.
        PresetField("BaseUOM", "uom_code", "string", enabled=False),
        PresetField("IsActive", "is_active", "t_f_bool"),
        # AC-10-59 (R5) - the pre-filled ItemUOM lookup's own alias, clamped
        # to 0 on a negative source price (a vendor sentinel, `-1.0`, not a
        # genuine price) as a VISIBLE, editable formula - never a coercion
        # hidden in `CanonicalProduct`. `<= 0` (not `< 0`) deliberately:
        # `-0.0` passes the model's `ge=0` bound and would otherwise be
        # delivered as the string `"-0.0"`.
        PresetField(
            "BaseUOMPrice", "list_price", "string",
            formula="if(number(value) <= 0, 0, number(value))",
        ),
        # The unit lookup's reorder aliases. ``decimal``: the API sends JSON
        # numbers (a blank AutoCount cell arrives as 0 and is sent as 0); an
        # item with no base unit row never gets the alias, so the key is left
        # out and the CRM keeps its value.
        PresetField("BaseUOMReorderLevel", "reorder_level", "decimal"),
        PresetField("BaseUOMReorderQty", "reorder_qty", "decimal"),
    ),
)

CUSTOMER_HTTP_PRESET = HttpPreset(
    label="Debtor (open REST API)",
    path="/debtorbypage",
    key_fields=("AccNo",),
    watermark_field="LastModified",
    distinct_of=None,
    rows=(
        PresetField("AccNo", "code", "string", required=True),
        PresetField("CompanyName", "name", "string"),
        PresetField("Phone1", "phone_number", "string"),
        # SS-DEBTOR-AGENT - every `/debtorbypage` row carries `SalesAgent`;
        # existing tasks get this row from `backfill_customer_sales_agent`
        # (module Alembic 0029).
        PresetField("SalesAgent", "sales_agent_code", "string"),
        # SS-DEBTOR-TYPE - every `/debtorbypage` row carries `DebtorType`;
        # existing tasks get this row from `backfill_customer_debtor_type`
        # (module Alembic 0035).
        PresetField("DebtorType", "market_segment_code", "string"),
        # SS-PAYMENT-TERMS (CRM #2305, contract 2.14) - every `/debtorbypage`
        # row carries `DisplayTerm`; existing tasks get this row from
        # `backfill_customer_display_term` (module Alembic 0043). The push
        # strips it below 2.14 (`CanonicalCustomer.sink_payload`).
        PresetField("DisplayTerm", "payment_terms_code", "string"),
        # SS-DEBTOR-AREA-REGION - every `/debtorbypage` row carries
        # `AreaCode`; existing tasks get this row from
        # `backfill_customer_area_region` (module Alembic 0054).
        PresetField("AreaCode", "region", "string"),
        # AR-CREDIT-LIMIT-SS (contract 2.25) - a row without the key sends
        # nothing; existing tasks get both from `backfill_customer_limits`
        # (module Alembic 0067). The push strips them below 2.25.
        PresetField("CreditLimit", "credit_limit", "decimal"),
        PresetField("OverdueLimit", "overdue_limit", "decimal"),
        PresetField("IsActive", "is_active", "t_f_bool"),
    ),
)

WAREHOUSE_HTTP_PRESET = HttpPreset(
    label="Location (open REST API)",
    path="/location",
    key_fields=("Location",),
    watermark_field=None,
    distinct_of=None,
    rows=(
        PresetField("Location", "code", "string", required=True),
        PresetField("Description", "name", "string"),
        PresetField("Address1", "location", "string"),
        PresetField("IsActive", "is_active", "t_f_bool"),
    ),
)

PRODUCT_CATEGORY_HTTP_PRESET = HttpPreset(
    label="Item group (open REST API)",
    path="/ItemGroup",
    key_fields=("ItemGroup",),
    watermark_field=None,
    distinct_of=None,
    rows=(
        PresetField("ItemGroup", "code", "string", required=True),
        PresetField("Description", "name", "string", required=True),
        PresetField("Desc2", "description", "string"),
    ),
)

BRAND_HTTP_PRESET = HttpPreset(
    label="Item brand (open REST API)",
    path="/ItemBrand",
    key_fields=("ItemBrand",),
    watermark_field=None,
    distinct_of=None,
    rows=(
        PresetField("ItemBrand", "code", "string", required=True),
        # The vendor list's own ``Description`` is blank on every probed row
        # (UAC AC-08-16) - name = code, matching what Sorento's product path
        # already auto-creates today.
        PresetField("ItemBrand", "name", "string"),
        PresetField("Description", "description", "string"),
    ),
)

# Plan 37 (ITEM-CLASS-SS, CRM contract 2.11) - the ItemGroup shape: a plain
# list, no paging, no LastModified, no active flag. The two formula rows read
# the always-filled `ItemClass`, because a formula row whose own source is
# blank short-circuits to None (`MappingRow.coerce`): the name falls back to
# the code (the brand rule) and a listed class is active (it also reactivates
# one an earlier sweep deactivated). A blank `Desc2` is sent as "" by
# `CanonicalItemClass.sink_payload`.
ITEM_CLASS_HTTP_PRESET = HttpPreset(
    label="Item class (open REST API)",
    path="/ItemClass",
    key_fields=("ItemClass",),
    watermark_field=None,
    distinct_of=None,
    rows=(
        PresetField("ItemClass", "code", "string", required=True),
        PresetField(
            "ItemClass",
            "name",
            "string",
            formula='if(trim(default(Description, "")) != "", trim(Description), value)',
        ),
        PresetField("Desc2", "description", "string"),
        PresetField("ItemClass", "is_active", "bool", formula="true"),
    ),
)

# Plan 60 (SS-PAYMENT-TERMS, CRM #2305 contract 2.14) - AutoCount's Terms
# master, the ItemClass shape: a plain list, no paging, no LastModified, no
# active flag, read with GETs only. The recorded row (crew GET, 10 Nov) is
# `{DisplayTerm, Terms}` only: `DisplayTerm` is the printed label, the key and
# the CRM `code`; `Terms` is AutoCount's calculation rule, the CRM `rule`
# (contract 2.14 revised). A listed term is active (the formula reads the
# always-filled key, and it reactivates a term an earlier sweep deactivated).
PAYMENT_TERM_HTTP_PRESET = HttpPreset(
    label="Payment terms (open REST API)",
    path="/terms",
    key_fields=("DisplayTerm",),
    watermark_field=None,
    distinct_of=None,
    rows=(
        PresetField("DisplayTerm", "code", "string", required=True),
        PresetField("Terms", "rule", "string"),
        PresetField("DisplayTerm", "is_active", "bool", formula="true"),
    ),
)

# sprint-5/14 section 11 (D23) - the paged `branchbypage` address records, a
# regular master like product. The vendor row is unique on (AccNo, BranchCode)
# (BranchCode alone repeats), so both key the row; the raw row travels to the
# CRM (`CanonicalBranch.sink_payload`), these three are only what mapping
# reads and lets a tenant override.
BRANCH_HTTP_PRESET = HttpPreset(
    label="Branches (open REST API)",
    path="/branchbypage",
    key_fields=("AccNo", "BranchCode"),
    watermark_field=None,
    distinct_of=None,
    rows=(
        PresetField("AccNo", "acc_no", "string", required=True),
        PresetField("BranchCode", "code", "string", required=True),
        PresetField("BranchName", "name", "string"),
    ),
)

UNIT_OF_MEASURE_HTTP_PRESET = HttpPreset(
    label="Item UOM (open REST API, distinct)",
    path="/itembypage",
    key_fields=("value",),
    watermark_field=None,
    distinct_of=("BaseUOM", "SalesUOM", "PurchaseUOM"),
    rows=(
        PresetField("value", "code", "string", required=True),
        PresetField("value", "name", "string"),
    ),
)

# sprint-5/10 S5b (AC-10-40/41) - the stock balance preset: two ordered
# lookups (item master for BaseUOM/Description, then ItemUOM for the
# conversion Rate) + a PRE-FILLED ``combine`` block that expresses exactly
# what the old named reducer did (D4/D5) - the owner configures nothing.
# Every formula/shape here is byte-identical to
# ``test_s10_s5a_preview_funnel.py``'s own already-GREEN ``STOCK_COMBINE``
# fixture (S5a) - the two must never quietly drift apart.
_STOCK_ITEM_LOOKUP: Dict[str, Any] = {
    "path": "/itembypage",
    "as": "item",
    "on": [{"local": "ItemCode", "remote": "ItemCode"}],
    "fields": [
        {"remote": "BaseUOM", "as": "ItemBaseUOM"},
        {"remote": "Description", "as": "ItemDescription"},
    ],
}
_STOCK_ITEM_UOM_LOOKUP: Dict[str, Any] = {
    "path": "/itemuombypage",
    "as": "uom",
    "on": [
        {"local": "ItemCode", "remote": "ItemCode"},
        {"local": "UOM", "remote": "UOM", "match": "casefold_trim"},
    ],
    "fields": [{"remote": "Rate", "as": "UomRate"}],
}
_STOCK_COMBINE: Dict[str, Any] = {
    "computed": [
        {"alias": "item_code", "formula": "trim(ItemCode)"},
        {"alias": "location_code", "formula": "trim(Location)"},
        {
            "alias": "base_qty",
            "formula": (
                "if(lower(trim(UOM)) == lower(trim(ItemBaseUOM)), "
                "number(BalQty), number(BalQty) * number(UomRate))"
            ),
        },
    ],
    "require": [
        {
            "name": "uom_rate",
            "formula": (
                "lower(trim(UOM)) == lower(trim(ItemBaseUOM)) or "
                "number(default(UomRate, 0)) > 0"
            ),
            "reason": "uom_rate_unresolved",
        }
    ],
    "measure": "base_qty",
    "groupBy": ["item_code", "location_code"],
    "measures": [{"source": "base_qty", "op": "sum", "alias": "qty"}],
    "carry": ["ItemDescription", "ItemBaseUOM"],
    "round": [{"measure": "qty", "mode": "half_up", "dp": 0}],
    "drop": [
        {"name": "zero", "formula": "qty == 0"},
        {"name": "negative", "formula": "qty < 0", "listRows": True},
    ],
}

STOCK_BALANCE_HTTP_PRESET = HttpPreset(
    label="Stock balance (open REST API)",
    path="/itembatchbalqtybypage",
    # AC-10-40 - key fields are DERIVED from `combine.groupBy` at save time
    # (`EtlService._update_http_task`), never typed on the preset itself.
    key_fields=(),
    watermark_field=None,
    distinct_of=None,
    lookups=(_STOCK_ITEM_LOOKUP, _STOCK_ITEM_UOM_LOOKUP),
    combine=_STOCK_COMBINE,
    rows=(
        PresetField("item_code", "item_code", "string", required=True),
        PresetField("location_code", "location_code", "string", required=True),
        PresetField("ItemDescription", "item_description", "string"),
        PresetField("ItemBaseUOM", "uom_code", "string"),
        PresetField("qty", "qty", "int", required=True),
    ),
)

HTTP_PRESETS: Dict[str, HttpPreset] = {
    ENTITY_PRODUCT: PRODUCT_HTTP_PRESET,
    ENTITY_CUSTOMER: CUSTOMER_HTTP_PRESET,
    ENTITY_WAREHOUSE: WAREHOUSE_HTTP_PRESET,
    ENTITY_PRODUCT_CATEGORY: PRODUCT_CATEGORY_HTTP_PRESET,
    ENTITY_BRAND: BRAND_HTTP_PRESET,
    ENTITY_ITEM_CLASS: ITEM_CLASS_HTTP_PRESET,
    ENTITY_PAYMENT_TERM: PAYMENT_TERM_HTTP_PRESET,
    ENTITY_UNIT_OF_MEASURE: UNIT_OF_MEASURE_HTTP_PRESET,
    ENTITY_STOCK_BALANCE: STOCK_BALANCE_HTTP_PRESET,
    ENTITY_BRANCH: BRANCH_HTTP_PRESET,
}

# Parity-pinned (AC-08-17): backend keys == frontend `AC_HTTP_ENTITY_TYPES`.
HTTP_ENTITY_TYPES: Tuple[str, ...] = tuple(HTTP_PRESETS.keys())


def seed_http_preset_mapping(
    db: Session,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    *,
    columns: Optional[Sequence[str]],
) -> int:
    """Seed an HTTP task's preset mapping rows on its first clean save
    (AC-08-16) - the SAME seed-if-absent contract as ``seed_document_mapping``
    (the caller only invokes this when the entity's mapping is empty).
    Returns the count created (0 when no preset is registered)."""
    preset = HTTP_PRESETS.get(entity_type)
    if preset is None:
        return 0
    created = _seed_rows(
        db, tenant_id, company_id, entity_type, SCOPE_HEADER, preset.rows, columns
    )
    db.flush()
    return created


def resolve_preset_rows(
    config: AcEntityConfig,
) -> Optional[Tuple[str, Tuple[PresetField, ...]]]:
    """The HEADER-scope preset for one task, or ``None`` when none is
    registered (sprint-5/12, AC-12-11, D1/D5).

    The rule is EXACTLY the one first-save seeding already follows, read off
    the SAME two registries: an ``autocount_http`` task gets
    ``HTTP_PRESETS[entity_type].rows`` (what ``seed_http_preset_mapping``
    seeds), anything else gets ``DOCUMENT_PRESETS[entity_type].header``
    (what ``seed_document_mapping`` seeds into ``SCOPE_HEADER``). So the
    covered set is exactly TWO families, both honestly reset-able: the HTTP
    presets (product/customer/warehouse/product_category/brand/
    unit_of_measure/stock_balance) and the DOCUMENT presets (sales_order/
    purchase_order/shipping_order, HEADER scope only - a reset never touches
    a line row, AC-12-13/27). AUTOCOUNT-USERS-SS adds a third, the SQL master
    presets (``SQL_MASTER_PRESETS``: external_user).

    Everything else answers ``None`` - the route turns that into a 422 and
    ``MappingViewResponse.hasPreset`` into ``False``, so the UI never has to
    guess "does this entity have a preset" from its entity type (D5: an HTTP
    task and a DB task of the SAME entity can legitimately differ).

    NOT a preset, deliberately: ``company_service._seed_mapping_rows``'s own
    ``DEFAULT_MAPPINGS`` starter rows for ``goods_received_note``/
    ``supplier``/``customer`` on a legacy ``autocount_read`` company. Those
    are a one-off convenience seed with no registry entry here, so such a
    task answers ``hasPreset=False``, the menu item never appears and a
    hand-posted reset 422s. That is the SAFE direction: resetting to a table
    this resolver does not own would silently overwrite an operator's rows
    with a shape nothing else in this module treats as authoritative.

    Row CONTENT lives in one place per source type (the registries above) and
    the enable rule in one place for everyone (``plan_rows``) - the two
    things D1 exists to keep from drifting.
    """
    if config.source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP:
        http_preset = HTTP_PRESETS.get(config.entity_type)
        return (http_preset.label, http_preset.rows) if http_preset else None
    sql_master = SQL_MASTER_PRESETS.get(config.entity_type)
    if sql_master is not None:
        return sql_master.label, sql_master.rows
    document_preset = DOCUMENT_PRESETS.get(config.entity_type)
    return (document_preset.label, document_preset.header) if document_preset else None


# ── plan 55: wrapper document preset fields (IN MEMORY, never seeded) ─────────
# A document read back through the AutoCount wrapper (write-back, day pull) has
# CODE-keyed fields (ItemCode, Location, CreditorCode), not the SQL AutoKey
# aliases the presets above map. These field tuples are mapped in memory
# (``write_back.doc_mapping``) through the unchanged ``MappingEngine``; they are
# deliberately NOT in ``HTTP_PRESETS`` and are never written to
# ``ac_field_mapping``, so the task UI and its parity are untouched. The
# wrapper-only source keys ``FromSODocKey`` / ``FromPODocKey`` are resolved
# from staged documents before mapping.


@dataclass(frozen=True)
class WrapperPreset:
    header: Tuple[PresetField, ...]
    line: Tuple[PresetField, ...]


_WRAPPER_LINE_COMMON: Tuple[PresetField, ...] = (
    PresetField("DtlKey", "source_ref", "string", required=True),
    PresetField("ItemCode", "product_ref", "ref_product", required=True),
    PresetField("Location", "warehouse_ref", "ref_warehouse"),
    PresetField("Qty", "qty_ordered", "decimal", required=True),
    PresetField("UOM", "uom", "string"),
    PresetField("ItemCode", "product_code", "string"),
    PresetField("Description", "product_name", "string"),
    PresetField("Location", "warehouse_code", "string"),
    PresetField("Seq", "line_number", "string"),
)
_WRAPPER_PO_LINE_LINKS: Tuple[PresetField, ...] = (
    PresetField("UnitPrice", "unit_cost", "decimal"),
    PresetField("DeliveryDate", "expected_date", "date"),
    PresetField("FromSODocKey", "from_so_doc_key", "int"),
    PresetField("FromSODtlKey", "from_so_line_key", "int"),
    PresetField("FromSODocList", "from_so_numbers", "string_list"),
    PresetField("FromPODocKey", "from_po_doc_key", "int"),
    PresetField("FromPODtlKey", "from_po_line_key", "int"),
    PresetField("FromPODocNo", "from_po_number", "string"),
)
_WRAPPER_PO_HEADER: Tuple[PresetField, ...] = (
    PresetField("CreditorCode", "supplier_ref", "ref_supplier"),
    PresetField("DocDate", "issue_date", "date"),
    PresetField("CurrencyCode", "currency", "string"),
    PresetField("Cancelled", "status", "string", formula=DEFAULT_STATUS_FORMULA, required=True),
    PresetField("CreditorCode", "supplier_code", "string"),
    PresetField("CreditorName", "supplier_name", "string"),
    PresetField("PurchaseAgent", "agent_code", "string"),
)

WRAPPER_PO = WrapperPreset(
    header=(PresetField("DocNo", "po_number", "string", required=True),) + _WRAPPER_PO_HEADER,
    line=_WRAPPER_LINE_COMMON + _WRAPPER_PO_LINE_LINKS,
)
WRAPPER_SPO = WrapperPreset(
    header=(
        (PresetField("DocNo", "spo_number", "string", required=True),)
        + _WRAPPER_PO_HEADER
        + (PresetField("Ref", "container_number", "string"),)
    ),
    line=_WRAPPER_LINE_COMMON + _WRAPPER_PO_LINE_LINKS,
)
WRAPPER_SO = WrapperPreset(
    header=(
        PresetField("DocNo", "so_number", "string", required=True),
        PresetField("DebtorCode", "customer_ref", "ref_customer"),
        PresetField("SalesAgent", "sales_agent_ref", "ref_sales_agent"),
        PresetField("DocDate", "doc_date", "date"),
        PresetField("Note", "internal_note", "string"),
        PresetField("Ref", "ref", "string"),
        PresetField("ShipInfo", "ship_info", "string"),
        # DELIVERY-BRANCH-S5-SS - the API's SO header carries `BranchCode`
        # (`write_back/payloads.SO_HEADER_KEYS`); contract 2.20.
        PresetField("BranchCode", "branch_code", "string"),
        # SS-SO-MODIFIED-BY - the API's SO header carries both user ids.
        PresetField("LastModifiedUserID", "last_modified_user_id", "string"),
        PresetField("CreatedUserID", "created_user_id", "string"),
        PresetField("Cancelled", "status", "string", formula=DEFAULT_STATUS_FORMULA, required=True),
        PresetField("DebtorCode", "customer_code", "string"),
        PresetField("DebtorName", "customer_name", "string"),
    ),
    line=_WRAPPER_LINE_COMMON
    + (
        PresetField("UnitPrice", "unit_price", "decimal"),
        PresetField("SubTotal", "line_total", "decimal"),
        PresetField("DeliveryDate", "required_date", "date"),
        PresetField("FurtherDescription", "line_remark", "string"),
    ),
)
