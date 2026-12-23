# AutoCount write layer gateway (cross-repo contract, later CRM lanes)

Status: FINAL for the shipped wire, 2026-11-04, lane AC-WRITE-QTSO, plan `57-autocount-write-qtso.md`
section 5.6, UAC AC-57-60..63. Extends `55-autocount-write-link-contract.md`: auth (`X-API-Key` with the
`write_back` scope), company resolution (`companyCode`), the flat error body (its section 6), `no-store`
and the size cap are unchanged and not repeated here. Names below are quoted from the shipped code.

## Changes

- 2026-12-19 (lane SS-PDF-DOOR): new read route `GET /documents/{kind}/{docKey}/pdf` (section 1b) and `pdf`
  entries in write-capabilities (section 7). Additive: no existing route or answer changes. Switched off
  until a company's AutoCount connection sets a print door; it needs no write connection. The door contract the vendor builds is
  `documentation/plans/sprint-5/57-autocount-print-door-contract.md`.
- 2026-12-10 (lane SS-AUTOCOUNT-SO-WRITE): new routes for till-order Sales Orders, idempotent on the
  consumer order number whatever API key sends it (section 9): `POST /api/v1/autocount/till-orders`,
  `POST /till-orders/{orderRef}/cancel`, `GET /till-orders/{orderRef}`. Additive: no existing route or
  answer changes. Behaviour card `ss-autocount-so-write.md`.
- 2026-12-08 (lane PO-LINK-REMARK-SS, amendment): `po-links/move` sets the copy's delivery date to the SO
  line's, like the direct link (none when the SO line has none), not the source row's.
- 2026-12-08 (lane PO-LINK-REMARK-SS): new operation `POST /api/v1/autocount/po-links/move` (section 3.4):
  the remark-only Link PO. It copies the whole PO row (every field; delivery date = the SO line's, like the direct link) to a
  location with the sales order note appended to Further Description and links nothing to the SO row. New
  refusal `QTY_ABOVE_OPEN` (section 5). Additive: no existing route or answer changes. UDF columns are not
  copied (follow-up item). Plan `ss-po-link-remark-move.md`.
- 2026-11-24 (plan 73): every PO / SPO write (link, unlink, relink, move, batch link, edit, add line, delete
  line, restore) is read-modify-write from the AutoCount DB: header fields and every existing line field,
  including `FurtherDescription`, are sent back as stored. New refusal `AUTOCOUNT_DB_UNREAD` (`refused`, 409,
  nothing sent to AutoCount, retry-safe) with the plain `message` "The purchase order could not be read from AutoCount, so the change was not made. Try again.". A split whose restore cannot read
  the DB ends `mismatch` `ROW_VALUES_NOT_KEPT` (resumable). The S/O note goes into `FurtherDescription` of the
  new linked row after the source line's text. Additive.
- 2026-11-12 (plan 63): two optional request headers, `X-Acting-User-Id` and `X-Acting-User-Name`
  (section 2a), on every write route of this contract and on the plan 55 routes; `X-Request-ID` is now
  also stored on the write action rows (new section 8). Additive: nothing changes in the answer. No
  version bump (this contract keeps a change log, not a version number; the sink `ContractVersion` in
  section 6 is unchanged).
- 2026-11-10 (plan 61 section 4.8): optional request header `X-Request-ID` (section 2a) on every write
  and read route of this contract and on the plan 55 routes. Additive: nothing changes in the answer.
- 2026-11-10 (plan 61, AutoCount write API v2, db3 probes F1..F15): delete line, cancel, whole-row link,
  unlink and relink are switched ON for quotations, sales orders and purchase orders (SPO stays off).
  Delete line = one PUT with the row marked `FullTransferOption "D"` (removing the last line is allowed:
  the document then reads back with no lines). Cancel = AutoCount's `DELETE /Cancel<Doc>bydocno?DocNo=`.
  Whole-row link, unlink and relink = ONE PUT that deletes the row and adds its replacement (all or
  nothing), then a second write puts the new row's location and delivery date back. Answer shape,
  statuses and `replacedLines` are unchanged; `DOC_HAS_TRANSFERS`, `DOC_CANCELLED` and
  `ROW_HAS_TRANSFERS` can now also come from AutoCount's own refusal (section 5).
- 2026-11-05: `GET /write-capabilities` adds top-level `book`, the AutoCount book SS writes to for
  the company (`null` when writes are off). Additive; refuse writes on documents keyed to another book.
- 2026-11-04 (final review round): field names in `message` and `warnings` are the caller's camelCase
  (`FIELD_IGNORED`, `QT_ROW_VALUES_INHERITED`). `QTY_INVALID` and `PRICE_INVALID` are `422`, checked before
  any read. `/po-links`, `/po-links/unlink` and `/spo-links/unlink` accept optional `docDate`. A split link
  on a PO whose date is unknown is `409 DOC_DATE_REQUIRED`. `write-capabilities` uses the URL slugs as
  `kind` and lists `split_link`. An operation that passes its deadline ends `pending_verification`
  (resumable).
- 2026-11-04: first complete version. Describes the routes, bodies, answer, statuses and codes as
  shipped. `GET /write-capabilities` is built (no longer proposed). The plan 55 routes
  `/po-links`, `/po-links/unlink` and `/spo-links/unlink` now run through the operation layer: optional
  `Idempotency-Key`, and when an operation answers, the body also carries `operationId`, `message`,
  `warnings`, `docKey`, `docNo` and `replacedLines`. `/po-links` takes optional `soDocDate`.

## 1. What it adds

| Route | Level | Does |
|---|---|---|
| `POST /api/v1/autocount/documents/{kind}` | primitive | Create a document |
| `PATCH /api/v1/autocount/documents/{kind}/{docKey}` | primitive | Edit header fields and existing lines |
| `POST /api/v1/autocount/documents/{kind}/{docKey}/lines` | primitive | Add one line |
| `POST /api/v1/autocount/documents/{kind}/{docKey}/lines/{dtlKey}/delete` | primitive | Delete one line (quotations, sales orders, purchase orders) |
| `POST /api/v1/autocount/documents/{kind}/{docKey}/cancel` | primitive | Cancel the document (quotations, sales orders, purchase orders) |
| `POST /api/v1/autocount/po-links` | operation | Plan 55 body. Part of a row: split link. Whole row: one replace PUT (row deleted, linked row added) + a move PUT restoring the old row's location, unit price and delivery date |
| `POST /api/v1/autocount/po-links/unlink` | operation | Plan 55 body; one replace PUT (linked row deleted, normal row added) |
| `POST /api/v1/autocount/po-links/relink` | operation | New: move a PO row's link to another SO row (one replace PUT + the same move PUT: location, unit price, delivery date) |
| `POST /api/v1/autocount/po-links/move` | operation | PO-LINK-REMARK-SS: move `qty` of an unlinked PO row to `location`, the copy carrying every field of the row; its Further Description is the sales order note alone, the note the direct link writes for the same SO line (part move and whole row; a part move's cut row keeps its own); nothing is linked to the SO row |
| `POST /api/v1/autocount/spo-links` | operation | New: link an SPO row to a PO row |
| `POST /api/v1/autocount/spo-links/unlink` | operation | Plan 55 body; switched off (`VENDOR_UNSUPPORTED`): no SPO write is proven |
| `POST /api/v1/autocount/spo-links/relink` | operation | New: move an SPO row's link to another PO row |
| `POST /api/v1/autocount/spo-links/move` | operation | Plan 71: move `qty` of an SPO row onto another PO row; below the row's open qty = split (the rest stays on the old PO row). Switched off (`VENDOR_UNSUPPORTED`) until the db3 probe |
| `GET /api/v1/autocount/write-operations/{operationId}?companyCode=` | read | One operation's state and answer |
| `POST /api/v1/autocount/write-operations/{operationId}/resume` | operation | Resume a `needs_attention` or `pending_verification` operation |
| `GET /api/v1/autocount/write-capabilities?companyCode=` | read | Which primitives and operations are available, and why not (section 7) |
| `GET /api/v1/autocount/documents/{kind}/{docKey}?companyCode=&docDate=` | read | The document as AutoCount holds it now (section 1a) |

`/po-links/relocate` (plan 55) is unchanged. `{kind}`: `quotations`, `sales-orders`, `purchase-orders`,
`shipping-purchase-orders`; any other value is `404 UNKNOWN_KIND` (flat body). `{docKey}` and `{dtlKey}`
are integers in 1..9223372036854775807, else `422 INVALID_REQUEST`. There is no route that deletes a
document: cancel is the only way a document ends. Today the switched-on primitives are create, edit, add
line, delete line and cancel for quotations, sales orders and purchase orders, and edit for shipping
purchase orders.

### 1a. Read a document

`GET /api/v1/autocount/documents/{kind}/{docKey}?companyCode=SRT[&docDate=YYYY-MM-DD]` reads the document
fresh from AutoCount (never the staged copy) so a caller can take `LastModified` (for
`expectedLastModified`) and the row keys before an edit. `{kind}` also accepts `qt`, `so`, `po`, `spo` on
this route. Same key, `write_back` scope, company resolution and write guard as the write routes; it
never writes, records no action and stages nothing. `docDate` follows the edit rule: needed when the
document is not staged and SS never wrote it (always for a quotation SS did not create), else `409
DOC_DATE_REQUIRED`. The answer is the primitive shape (section 4) with `outcome: "done"`, `operationId`
and `actionId` null and `document` = AutoCount's fields as read (`DocKey`, `DocNo`, `DocDate`,
`LastModified`, `Details[].DtlKey`, ...). A refusal uses the same shape and status mapping:
`403 WRITE_DISABLED` / `WRITE_NOT_ALLOWED`, `409 DOC_DATE_REQUIRED`, `DOC_NOT_FOUND`, `DOC_AMBIGUOUS`,
`DOC_KIND_MISMATCH`, `READ_FAILED`. A cancelled document is returned (`Cancelled "T"`), not refused.

### 1b. Read a document as AutoCount's own PDF

`GET /api/v1/autocount/documents/{kind}/{docKey}/pdf?companyCode=SRT[&reportName=<layout>]` for `{kind}` in
`iv`, `cs`, `cn`, `dn` answers the print AutoCount itself draws, `200 application/pdf`,
`Content-Disposition: attachment; filename="<DocNo>.pdf"`, `Cache-Control: no-store`. Same key,
`write_back` scope, company resolution and call log as 1a, but no write gate: no write connection, write-book
list or test-company check applies, because the door is a read (a book outside the write list gets its PDF too).
It never writes and stores no PDF.
`reportName` picks a layout (at most 100 characters); without it the company's default layout for the kind
is used. The bytes come from the print door set on the company's AutoCount connection, its own source connection or else its write connection (door contract:
`57-autocount-print-door-contract.md`) and must start with `%PDF-`, be at most 10 MB and arrive within 60
seconds. Errors are the flat `{code, message}` body: `503 PDF_NOT_SET_UP` (no door address, no default
layout for the kind, or a saved default layout the door does not have), `404 DOC_NOT_FOUND`, `422 INVALID_REQUEST` (an unknown `reportName` the caller sent, a `docKey` that is not an integer, a `reportName` over 100 characters), `503 UNREACHABLE`, `503 RENDER_TIMEOUT`, `503 NOT_A_PDF`, plus
`404 UNKNOWN_KIND`. 1a's write refusals (`WRITE_DISABLED`, `WRITE_NOT_ALLOWED`, `WRITE_COMPANY_NOT_TEST`) never apply.

## 2. Idempotency

Header `Idempotency-Key: <1..128 printable ASCII characters, space to tilde>`, scoped to the API key and
company.

- Required on every route above that writes and is new in plan 57 (the five `documents` routes,
  `po-links/relink`, `spo-links`, `spo-links/relink`, plan 71 `spo-links/move`): absent = `422
  IDEMPOTENCY_KEY_REQUIRED`.
- Optional on `/po-links`, `/po-links/unlink`, `/spo-links/unlink` (absent = not idempotent, as in plan 55).
  Ignored on the two GET routes and on resume.
- Blank, longer than 128 or containing a non-printable or non-ASCII character: `422
  IDEMPOTENCY_KEY_INVALID`. The header is checked before the body.
- Same key, same body: the stored answer comes back (same `operationId` / `actionId`, same status), and
  nothing is sent to AutoCount.
- Same key, different route or body: `409 IDEMPOTENCY_CONFLICT`. Same key while that call still runs:
  `409 OPERATION_IN_PROGRESS`. Both are answer-shaped (section 4), `outcome: refused`.
- Busy answers (`409 OPERATION_IN_PROGRESS`, `409 DOC_BUSY`) also carry `retryAfterSeconds` (an integer,
  1 to 30): ask again after that many seconds (SS-WRITE-STUCK-FREE). A row operation whose run died before
  it wrote anything stops holding the document after 4 minutes (it is settled `recovered` /
  `OPERATION_NOT_APPLIED`; the same-key look-up then runs fresh), not 10.
- On `/po-links` a stored key keeps its first operation (split or whole row), even if the row changed since.
- Use a new key per user intent; reuse it only to retry the same intent after a timeout.

## 2a. Request id (optional)

Header `X-Request-ID: <1..128 printable ASCII characters>` on any route of this contract (and on the plan
55 routes `po-links`, `po-links/unlink`, `spo-links/unlink`). SS stores it on every AutoCount call it makes
for the request (its own per-call log, plan 61 section 4.8) so a CRM trace can be matched to what SS sent
to AutoCount. Absent, blank, longer than 128 or not printable = ignored (never a refusal); SS then uses
the `Idempotency-Key` when one was sent. It changes nothing else: not idempotency, not the answer.

### 2a.1 Acting user (optional)

Two further optional headers on the same routes, naming the CRM user who acted:

- `X-Acting-User-Id: <1..64 printable ASCII characters>` (the CRM user id).
- `X-Acting-User-Name: <display name>`, UTF-8 percent-encoded exactly as Python
  `urllib.parse.quote(name, safe="")` does. After decoding it is at most 128 characters; Unicode control
  and format characters (categories Cc, Cf) are removed.

SS stores both on the write action row and in its per-call log, for audit only. Absent or invalid
= stored empty, never a refusal; they change nothing else: not idempotency, not the answer. The CRM does
not send or see any AutoCount-side API key: SS holds it on its own AutoCount connection.

## 3. Bodies (camelCase on the wire, mapped to AutoCount field names by an allowlist)

Every body carries `companyCode` (the two GET routes take it as a query parameter). Calls on an existing
document take optional `docDate` (`YYYY-MM-DD`; AutoCount reads documents by date) and optional
`expectedLastModified` (the document version the user acted on; differs = `409 DOC_STALE`). A malformed
`docDate`, or one that is not a plain date, is `422 INVALID_REQUEST`. Without `docDate` the service uses
the date it staged or last read back; if it has none: `409 DOC_DATE_REQUIRED` (the other code of this kind
is `DOC_KIND_MISMATCH`, a PO key sent as an SPO or the reverse). A date that AutoCount has no document for:
`409 DOC_NOT_FOUND`. Unknown keys inside `header`, `line` and `lines[]` of a create or add line are
`422 INVALID_REQUEST` (`header.x is not a known field`).

### 3.1 Create

```json
{ "companyCode": "SRT",
  "header": { "docNo": "optional, absent = AutoCount numbers it", "docDate": "2026-11-04",
              "debtorCode": "301-B018", "displayTerm": "30 DAYS", "currencyCode": "MYR",
              "currencyRate": 1, "salesAgent": "optional", "ref": "optional", "description": "optional",
              "remark1": "optional", "remark2": "", "remark3": "", "remark4": "" },
  "lines": [ { "itemCode": "SRTUB6213-BI", "uom": "UNIT", "qty": 1, "unitPrice": 900.00,
               "discount": "optional, e.g. 5%", "location": "HQ", "description": "optional",
               "deliveryDate": "optional", "fromQuotation": { "docNo": "QT-...", "dtlKey": 12061 } } ] }
```

Header names accepted: `docNo`, `docDate`, `debtorCode`, `creditorCode`, `displayTerm`, `currencyCode`,
`currencyRate`, `salesAgent`, `purchaseAgent`, `ref`, `description`, `remark1`..`remark4`, `yourPONo`,
`invAddr1`..`invAddr4`, `deliverAddr1`..`deliverAddr4`, `attention`, `phone1`, `fax1`, `branchCode`,
`deliverContact`, `deliverPhone1`, `deliverFax1`, `shipVia`, `shipInfo`, `refDocNo`, `inclusiveTax`.
Line names accepted: `itemCode`, `uom`, `qty`, `unitPrice`, `discount`, `location`, `description`,
`deliveryDate`, `taxCode`, `desc2`, `projNo`, `focQty`, and `fromQuotation` (sales-order lines only).
`docDate` and `deliveryDate` are `YYYY-MM-DD`.

Required: header `docDate`, `currencyCode`, `currencyRate`, and `debtorCode` (quotations,
sales orders) or `creditorCode` (purchase orders, shipping purchase orders); `displayTerm` for purchase
orders and shipping purchase orders; at least one line; per line
`itemCode`, `uom`, `qty` above zero, `unitPrice` not negative, `location`. A miss is `422 FIELD_REQUIRED`
and the field is named in `message` (`FIELD_REQUIRED: debtorCode`; a missing line list is `details`).
A numeric field outside its rule (qty not above zero, negative price) is also `FIELD_REQUIRED`, naming it.

`displayTerm` on quotations and sales orders (SS-QTSO-DISPLAYTERM) is optional. Sent and not blank: it is
sent to AutoCount as is. Absent, `null` or blank: the service reads the debtor from the same AutoCount
book (`GET /debtorbypage`, matched on `AccNo`, trimmed and case-insensitive) and sends that debtor's own
`DisplayTerm` code. A debtor with no term, or not in the book, is `422 DEBTOR_TERM_MISSING` with the
debtor code in `message` (`debtor 300-1001 has no credit term in AutoCount; send displayTerm`); a failed
debtor read is `409 READ_FAILED`. Nothing is written on either. Every other refusal above wins first,
so a bad request never costs a debtor read.
The vendor's full row shape (project, FOC quantity, tax, transfer fields and the like) is filled by the
service; callers send only the names above. Without `docNo`, AutoCount numbers the document (`docNo` in the
answer).

A sales-order line made `fromQuotation` inherits unit price and location from the quotation row: the
answer is `done` with warning `QT_ROW_VALUES_INHERITED` and `message` `taken from the quotation row:
unitPrice, location` (the fields that differed, camelCase). If AutoCount did not keep the
link to the quotation row the answer is `done` with warning `QT_ROW_LINK_UNCONFIRMED`.

### 3.2 Edit

```json
{ "companyCode": "SRT", "docDate": "2026-11-04", "expectedLastModified": "2026-11-04T17:40:01.120",
  "header": { "ref": "new ref", "remark1": "..." },
  "lines": [ { "dtlKey": 12061, "qty": 2, "unitPrice": 850.00, "discount": "5%", "location": "HQ" } ] }
```

Header fields allowed: `ref`, `description`, `remark1`..`remark4`, `displayTerm`, `salesAgent`,
`purchaseAgent`, `yourPONo`, `invAddr1`..`invAddr4`, `deliverAddr1`..`deliverAddr4`. Line fields allowed
(each line needs an integer `dtlKey`): `qty`, `unitPrice`, `discount`, `location`, `description`,
`deliveryDate`. Anything else (including `itemCode`, `uom`, `docNo`, `docDate`, party codes): `422
FIELD_NOT_EDITABLE`, the name in `message`. `qty` not above zero (or over 8 decimal places): `422 QTY_INVALID`; negative `unitPrice`:
`422 PRICE_INVALID`. Both are checked before AutoCount is read. A change AutoCount accepts but does not apply: `503`, `outcome: mismatch`,
`errorCode: FIELD_IGNORED`, `message` `ignored: <names>` and the same names in `warnings`; the names are camelCase
(for example `ref`).
AutoCount copies `remark1` into `remark2`..`remark4` on an edit. When the edit sets `remark1`, a `remark2`..`remark4`
the caller did not send that reads back as the new `remark1` is that copy, not an ignored field (F13, db3 6 Nov). The previous `remark2`..`remark4` values are lost.
On a quotation or sales order, a `displayTerm` changed to blank (or a document that has none) takes the
debtor's own AutoCount term the same way as a create (`DEBTOR_TERM_MISSING` / `READ_FAILED` as there).

### 3.3 Add line, delete line, cancel

Add: `{ companyCode, docDate?, expectedLastModified?, line: { ...as a create line } }`. The new row number
is not a separate field: read it from `document.Details` (the row that was not there before).
Delete line (the row is the `{dtlKey}` in the path) and cancel: `{ companyCode, docDate?,
expectedLastModified? }`. Delete line sends one PUT with only that row, marked deleted; the read-back must
show the row gone and every other row unchanged (else `mismatch LINE_NOT_DELETED` / `COLLATERAL_CHANGE`).
The last remaining line may be deleted (the document then has no lines). A row AutoCount reports as
transferred onward (a sales order row taken into a purchase order, a quotation row taken into a sales
order) is refused `409 ROW_HAS_TRANSFERS` with AutoCount's text in `message`; SS's own checks still run
first, with no request: `ROW_RECEIVED` (a received purchase order row or a delivered sales order row),
`ROW_ON_SPO` (a purchase order row a shipping purchase order points at) and `ROW_HAS_TRANSFERS` (a sales
order row the synced copy shows linked by purchase order rows). Cancel asks
AutoCount to cancel the document by its number and reads it back: `Cancelled "T"` = `done`, otherwise
`mismatch CANCEL_IGNORED`. AutoCount refusing because the document was transferred onward =
`409 DOC_HAS_TRANSFERS`; because it is already void = `409 DOC_CANCELLED`; any other refusal =
`vendor_error VENDOR_REFUSED` with its text. Shipping purchase orders: both `409 VENDOR_UNSUPPORTED`.

### 3.4 Operations

All keys are integers (1..9223372036854775807).

- `po-links`: plan 55 body `{ companyCode, poDocKey, poDtlKey, soDocKey, soDtlKey, qty, docDate?, soDocDate?,
  expectedLastModified? }`. `soDocDate` (`YYYY-MM-DD`) is the date to read the sales order by when its date
  is not known to the service.
- `po-links/unlink`: `{ companyCode, poDocKey, poDtlKey, docDate?, expectedLastModified? }`.
- `spo-links/unlink`: `{ companyCode, spoDocKey, spoDtlKey, docDate?, expectedLastModified? }` (switched
  off: `409 VENDOR_UNSUPPORTED`, no request).
- `po-links/relink`: `{ companyCode, poDocKey, poDtlKey, soDocKey, soDtlKey, docDate?, soDocDate?,
  expectedLastModified? }` (`docDate` = the PO's date, `soDocDate` = the target sales order's date).
- `spo-links` and `spo-links/relink`: `{ companyCode, spoDocKey, spoDtlKey, poDocKey, poDtlKey, docDate?,
  poDocDate?, expectedLastModified? }` (`docDate` = the SPO's date, `poDocDate` = the target PO's date).
- `po-links/move` (PO-LINK-REMARK-SS): `{ companyCode, poDocKey, poDtlKey, soDocKey, soDtlKey, qty, location,
  docDate?, soDocDate?, expectedLastModified? }`. The SO row is read for the note text and its item only;
  nothing is linked to it and its quantity is not checked. `location` is required (an exact Location code,
  else `422`); `qty` follows the house rule. take = `qty`, open = the row qty minus received. A whole row
  (take = row qty, nothing received) is ONE replace PUT (the row `"D"` plus its copy) and `replacedLines` lists
  the pair; otherwise the row is cut to qty minus take and the copy of the take is added (`replacedLines` empty).
  The copy carries every field of the source row (description, unit, price, tax code, project, discount on
  a split only when a percentage, delivery date = the SO line's, like the direct link, none when the SO line has none), no From link, the new `location`, and
  Further Description = the source's + the sales order note. If AutoCount reads back a different location,
  price or date, one move PUT sets them (warnings `LOCATION_NOT_MOVED` / `ROW_VALUES_NOT_KEPT`, never a
  failure). The answer adds `detail` = the new PO row as read back (`DtlKey`, `Location`, `Qty`). Refusals
  (nothing sent): `QTY_INVALID`, `ROW_NOT_FOUND`, `DOC_CANCELLED`, `ROW_ALREADY_LINKED`, `ROW_ON_SPO`,
  `ROW_RECEIVED`, `QTY_ABOVE_OPEN`, `NO_CHANGE` (the whole row is already at `location`), `FOC_ON_ROW`,
  `ITEM_MISMATCH`, plus the common ones. Resume / get work as for every operation. Plan:
  `ss-po-link-remark-move.md`.
- `spo-links/move` (plan 71): `{ companyCode, spoDocKey, spoDtlKey, toPoDocKey, toPoDtlKey, qty, docDate?,
  poDocDate?, expectedLastModified? }`. take = min(`qty`, the row's open qty = qty minus received); `qty`
  follows the house rule (above 0, at most 1e9, at most 8 decimal places, else `QTY_INVALID`). ONE PUT on the SPO: the row deleted when all of it moves, else kept with its
  rest on its own PO row, plus one new row of the take tied to the target PO row; no PO document is
  written. The answer adds `moved { spoDtlKey (the NEW row), fromPoDtlKey, toPoDtlKey, qty }` and
  `remainder { spoDtlKey (the original row), poDtlKey, qty } | null` (both null unless `done`; a whole
  move has `remainder: null`; on a partly received row the received part is the remainder). Refusals
  (nothing sent): `ROW_NOT_LINKED`, `NO_CHANGE`, `ROW_RECEIVED`, `ITEM_MISMATCH`, `UOM_MISMATCH`,
  `TARGET_RECEIVED`, `QTY_ABOVE_OUTSTANDING`, `ROW_NOT_FOUND`, `DOC_CANCELLED`, `QTY_INVALID`,
  `ROW_NEEDS_ATTENTION` (the target is the new PO row a batch link's shipping purchase order row has not
  followed onto yet, plan 71 slice 2; `spo-links` and `spo-links/relink` too), plus the common ones. Plan:
  `71-autocount-spo-link-move.md`.

The plan 55 routes `po-links`, `po-links/unlink` and `spo-links/unlink` also take optional `docDate`
(the PO's or SPO's date; malformed = `422 INVALID_REQUEST`); `po-links` additionally takes `soDocDate`. A
split link on a PO whose date is not known is `409 DOC_DATE_REQUIRED`.

Whole row versus part of a row on `po-links`: the service reads the PO row fresh and compares the caller's
`qty` with the row's own quantity at that moment. Equal = the whole row: ONE PUT deletes the row and adds
it back linked (a new row number, listed in `replacedLines`). AutoCount puts a new linked row at HQ with
unit price 0 and no delivery date, so a second write moves it to the target sales order row's location
and puts the old row's unit price and delivery date back (only when something differs); if that second
write fails the link stands, the answer is `done` with warning `LOCATION_NOT_MOVED` (and
`ROW_VALUES_NOT_KEPT` when the price or date did not go back); there is no third write. `po-links/unlink` and `po-links/relink` are the same single replace PUT (an unlinked
row keeps its own location and date, so unlink needs no second write). AutoCount applies the PUT all or
nothing: a refusal there is `vendor_error VENDOR_REFUSED` with nothing changed and no second write.
Different = part of the row: the plan 55 split link, no delete, no `replacedLines`. Without an
`Idempotency-Key` the split case answers in the plain plan 55 shape (`actionId`, no `operationId`); with a
key it is an operation and answers with `operationId`. `qty` must be above zero with at most 8 decimal
places, else `422 QTY_INVALID`. A partly received PO row is cut to the received quantity and the open
remainder added as a new linked row (no `replacedLines` for that case).

## 4. Answer

```json
{ "operationId": "uuid (operations) or null", "actionId": "uuid (primitives) or null",
  "outcome": "done | refused | mismatch | pending_verification | vendor_error | recovered | needs_attention",
  "errorCode": "null or a code from section 5",
  "message": "short text, see below",
  "warnings": ["LOCATION_NOT_MOVED", "QT_ROW_LINK_UNCONFIRMED"],
  "docKey": 12060, "docNo": "FXT-1104q-QT1",
  "replacedLines": [ { "oldDtlKey": 12044, "newDtlKey": 12080 } ],
  "document": { "...": "the document as AutoCount read it back (done only; operations also on recovered)" } }
```

`message` is a string, empty when there is nothing to say. It carries AutoCount's own refusal text for
`VENDOR_REFUSED` (first line only, control characters removed, capped at 300 characters, and cut at the
first internal detail such as a URL, host, address, account, drive or network path, with ` [redacted]`
appended), the field name for `FIELD_REQUIRED` / `FIELD_NOT_EDITABLE` (camelCase), the ignored names for
`FIELD_IGNORED`, and the `taken from the quotation row` note. Show it to a person; do not parse it. Branch
on `errorCode` and `outcome`. A primitive answers `operationId: null`; an operation answers `actionId: null`.
The plan 55 routes answer the plan 55 shape, plus `operationId`, `message`, `warnings`, `docKey`, `docNo`
and `replacedLines` whenever an operation answered.

`replacedLines` lists every row whose number changed (a replace PUT, or a recovery). Anything the CRM
pinned to an old row moves to the new one; the same fact also arrives on the sink (section 6).

Status mapping:

| outcome | errorCode | HTTP |
|---|---|---|
| `done` | null or none of section 5 (warnings may be set) | 200 |
| `pending_verification` | (a transport or read-back code, section 5) | 202 |
| `refused` | `FIELD_REQUIRED`, `FIELD_NOT_EDITABLE`, `INVALID_PARAMS`, `DOCNO_REQUIRED`, `QTY_INVALID`, `PRICE_INVALID`, `DEBTOR_TERM_MISSING` | 422 |
| `refused` | `WRITE_DISABLED`, `WRITE_NOT_ALLOWED` | 403 |
| `refused` | any other code of section 5 | 409 |
| `vendor_error`, `mismatch`, `recovered`, `needs_attention` | (section 5) | 503 |

`recovered` = the intent failed, the original line is back under a new row number. `needs_attention` =
the line is missing in AutoCount; an alert mail was sent; use resume. `GET /write-operations/{id}` always
answers 200 with the stored answer, whatever its outcome. `POST .../resume`: a resume that ends `done` or
`recovered` answers 200 (the line is safe again); every other resume outcome maps as in the table (still
`needs_attention` = 503, a resume while the operation runs = `409 OPERATION_IN_PROGRESS`, an operation
that is neither `needs_attention` nor `pending_verification` returns its stored answer unchanged). Resume
takes `{ "companyCode": "SRT" }` and no other field; `Idempotency-Key` is not used. An unknown or other
company's operation id is `404 UNKNOWN_OPERATION` (flat body).

Errors outside the answer shape use the plan 55 flat body (`code`, `message`, `companyCode`, `entity`):
`401 INVALID_API_KEY`, `403 SCOPE_REQUIRED`, `403 SERVICE_NOT_ENABLED`, `403 COMPANY_NOT_ALLOWED`, `404
UNKNOWN_COMPANY`, `404 UNKNOWN_KIND`, `404 UNKNOWN_OPERATION`, `409 AMBIGUOUS_COMPANY`, `413
PAYLOAD_TOO_LARGE`, `422 INVALID_REQUEST` (missing `companyCode`, body not a JSON object, a key not an
integer, a wrong type, an unknown field name, a bad date), `422 IDEMPOTENCY_KEY_REQUIRED`, `422
IDEMPOTENCY_KEY_INVALID`, `429 TOO_MANY_REQUESTS`, `500` internal.

## 5. Codes

Refusals (`outcome: refused`, no AutoCount write was made). 403: `WRITE_DISABLED` (no active write
connection for the company), `WRITE_NOT_ALLOWED` (the connection is not the test book). 422: `FIELD_REQUIRED`,
`FIELD_NOT_EDITABLE`, `INVALID_PARAMS`, `DOCNO_REQUIRED`, `QTY_INVALID`, `PRICE_INVALID`, `DEBTOR_TERM_MISSING`
(quotation / sales order without `displayTerm` whose debtor has no AutoCount term, section 3.1). All the rest are 409:

- Switched off: `VENDOR_UNSUPPORTED` (every shipping purchase order write except edit: SPO create, add
  line, delete line, cancel, and the SPO link / unlink / relink operations; delete of a whole document;
  any switch a deployment turns off).
- Company: `WRITE_COMPANY_NOT_TEST` (the company now has SQL source data, so it is not a test book).
- Document: `AUTOCOUNT_DB_UNREAD` (plan 73: a PO / SPO write could not read the document from the AutoCount DB; nothing sent, retry-safe), `DOC_BUSY`, `DOC_STALE`, `DOC_CANCELLED`, `DOC_NOT_FOUND`, `DOC_DATE_REQUIRED`,
  `DOC_KIND_MISMATCH`, `DOC_AMBIGUOUS`, `DOC_UNKNOWN` (the linked sales order row is not in the synced
  copy), `DOC_HAS_TRANSFERS` (also AutoCount refusing a cancel of a document transferred onward),
  `DEADLINE_EXCEEDED`, `READ_FAILED` (the document, or the debtor for a
  missing `displayTerm`, could not be read before writing), `DOC_KIND_UNKNOWN`.
- Row and quantity: `ROW_NOT_FOUND`, `ROW_HAS_TRANSFERS` (also AutoCount refusing to delete a row
  transferred onward), `QTY_BELOW_TRANSFERRED`, `ROW_RECEIVED`,
  `ROW_ON_SPO`, `ROW_ALREADY_LINKED`, `ROW_NOT_LINKED`, `ROW_HAS_OTHER_TRANSFER`, `NO_CHANGE`,
  `ITEM_MISMATCH`, `UOM_MISMATCH`, `QTY_ABOVE_OUTSTANDING`, `QTY_ABOVE_FREE`, `QTY_ABOVE_OPEN` (PO-LINK-REMARK-SS:
  `po-links/move` takes more than the row's open quantity),
  `ROW_ALREADY_AT_LOCATION`, `SO_LOCATION_AMBIGUOUS`.
- Idempotency and operations: `IDEMPOTENCY_CONFLICT`, `OPERATION_IN_PROGRESS`, `UNKNOWN_OPERATION` (an
  operation name the service does not run; the 404 above is for an id), `OPERATION_NOT_APPLIED` (a resume found the line unchanged, nothing was written: `recovered` and
  200 for a whole-row operation, `refused` 409 for a part-row one).

Other outcomes:

- `pending_verification` (202): `WRITE_TIMEOUT`, `WRITE_CONNECT` (the request may or may not have
  landed), `ANSWER_UNPARSEABLE`, `READ_FAILED` (the read-back failed after a write), `DOC_AMBIGUOUS`,
  `INTERNAL_ERROR`, `DEADLINE_EXCEEDED` (an operation that ran past its overall deadline; for a
  primitive it stays a 409 refusal). For an operation, resume reads AutoCount and decides.
  A create sent again with the same key looks AutoCount up first. Not found within 7 minutes of the first
  send (420 s, the same wait as an edit) = still `pending_verification` with "AutoCount is still being
  checked. Press again in a few minutes.", the key is kept and nothing is sent (whatever the body); not
  found after that = the create is sent once more. A call that itself ran longer than that waits until 60
  seconds after it ended. This holds for a time-out, a connect error, a bare `VENDOR_ERROR`, AutoCount's own
  "Timeout expired", and a refusal that answered a retry after a time-out in the same call (the first send may
  still land); the waiting answer never carries `VENDOR_REFUSED` or `VENDOR_ERROR` but `WRITE_TIMEOUT`. Any
  other refusal with a stated reason runs again at once.
  A create still marked as running 10 minutes after its start (its worker died) is looked up the same way:
  found = `done`, several = `needs_attention`, not found = sent once more, AutoCount unreadable =
  `pending_verification`.
- `vendor_error` (503): `VENDOR_REFUSED` (AutoCount refused the write, for example a replace PUT whose
  new row it rejects, or a delete of a received line; nothing was applied; its text is in `message`),
  `VENDOR_ERROR` (a bare failure; no text is passed on; inside an operation it is `pending_verification`
  because the write may have landed).
- `mismatch` (503; the write was accepted, the read-back differs): `FIELD_IGNORED`, `ROW_MISMATCH`,
  `LINK_MISMATCH`, `ROWS_DROPPED`, `ROWS_UNEXPECTED`, `LINE_NOT_DELETED`,
  `CANCEL_IGNORED`, `COLLATERAL_CHANGE`, `READBACK_MISMATCH` (plan 55 flows). Inside an operation a
  replace PUT that landed wrong is recovered from the snapshot (`recovered`, or `needs_attention` when the
  recovery fails too).
- `needs_attention` (503): `errorCode` is the code of the step that failed before the line went missing.
For a part-row operation the alert mail names the cut quantity and the remainder quantity.

Warnings (in `warnings`, on `done` or `recovered`; they do not fail the call): `LOCATION_NOT_MOVED` (the
link stands but AutoCount left the new row at its default location; use relocate), `ROW_VALUES_NOT_KEPT`
(the link stands but the new row kept AutoCount's reset unit price or empty delivery date; fix it with an
edit),
`TRANSFER_STATE_UNKNOWN` (the received quantity could not be read, so AutoCount decided),
`QT_ROW_VALUES_INHERITED`, `QT_ROW_LINK_UNCONFIRMED` (section 3.1). On `done` of an operation the
`LOCATION_NOT_MOVED` warning is the only place the failed move shows (`errorCode` stays null).

## 6. Sink addition (Sorento contract 2.12, claimed here)

Purchase order, SPO and sales order lines pushed after a write may carry `replaces_line_ref`
(`{db}:{DocKey}:{DtlKey}` of the deleted row, at most 255 characters). The code constant is
`REPLACES_LINE_REF_CONTRACT_VERSION` = 2.12 (`ContractVersion`, compared as major and minor). Sent only
when the connection advertises contract >= 2.12 (Sorento ingest forbids unknown fields); absent or below =
the field is left out. Absent = no replacement. The CRM ingest moves its line state (reservations, link
claims, notes) from the old line to the new one. Renumber if another lane lands 2.12 first.

## 7. `GET /api/v1/autocount/write-capabilities?companyCode=`

Reads the switches now; no AutoCount call. Always `200`:

```json
{ "book": "db3",
  "capabilities": [ { "op": "create_doc", "kind": "quotations", "enabled": true, "reasonCode": null },
                    { "op": "delete_line", "kind": "shipping-purchase-orders", "enabled": false, "reasonCode": "VENDOR_UNSUPPORTED" } ] }
```

`book` is the AutoCount book (database) SS writes to for this company: the `<book>` of the write
connection's `/api/<book>` URL (`db3` in the test period; a live book later). It is `null` when there is
no usable write connection (every write entry then reads `WRITE_DISABLED` or `WRITE_NOT_ALLOWED`; a book off the
write allowlist is never named). A `DocKey` is only unique inside its book: a consumer that keys documents
`{book}:{DocKey}` (e.g. `db1:12008`) must refuse an edit, add line, delete line or cancel when its book is
not this `book` (or `book` is `null`), else the `DocKey` would address an unrelated document in the book
SS writes to. Read it fresh before a write; it changes when the company's write connection changes.
A non-null `book` does not promise a write succeeds: write-time checks can still refuse it.

One entry per primitive (`create_doc`, `edit_doc`, `add_line`, `delete_line`, `cancel_doc`) for each
`kind` in `quotations`, `sales-orders`, `purchase-orders`, `shipping-purchase-orders` (the URL slugs), plus
one `split_link` on `purchase-orders` and one per operation (`link_row`, `unlink_row`, `relink_row` on
`purchase-orders`; `spo_link_row`, `spo_unlink_row`, `spo_relink_row` on `shipping-purchase-orders`).
`reasonCode` is null when enabled, else `WRITE_DISABLED` or `WRITE_NOT_ALLOWED` (no usable write
connection: every write entry is off with that reason; the pdf entries do not take it) or `VENDOR_UNSUPPORTED`. `split_link` (a part-row link on
`po-links`) is enabled when purchase-order edit and add line and the vendor's link on a new row are on.
The other operation entries are enabled only when delete line, add line and edit are all on for their kind
(the replace PUT deletes and adds in one write), and for `link_row` / `relink_row` / `unlink_row` the
vendor's whole-row link / unlink switch too: today the purchase-order operations read on and the
shipping-purchase-order operations off.

One `pdf` entry per `kind` in `iv`, `cs`, `cn`, `dn` (short codes, not the write kinds' URL slugs): enabled
only when the company's connection sets the print door address AND a default layout for that kind.
`reasonCode` is null when enabled, else `PDF_NOT_SET_UP`. The `pdf` entries never take the write-off reason
(`WRITE_DISABLED` / `WRITE_NOT_ALLOWED`) that every other entry reads when there is no usable write connection.

## 8. Correlation and tracing

Per request the CRM may send `X-Request-ID` (section 2a) and the acting-user headers (section 2a.1). SS
stores the request id on every AutoCount call it makes for the request and, since plan 63, on the write
action rows too, together with the acting user id and name. Nothing is echoed back and nothing is
required: a request with none of these headers behaves exactly as before.

## 9. Till-order Sales Orders (lane SS-AUTOCOUNT-SO-WRITE)

One AutoCount Sales Order per consumer order number (`orderRef`, e.g. an EcoHub till order number),
whatever API key sends it. Same auth, scope, `companyCode`, error body and request-id / acting-user
headers as the rest of this contract; no `Idempotency-Key` header is needed (the order number is the
key). Every write runs through the same create / cancel as sections 3.1 / 3.3, so the write book, the
write mode and the SO `create_doc` / `cancel_doc` capability apply unchanged.

`orderRef`: 1 to 30 printable characters, no spaces, else `422 TILL_REF_INVALID`. It is written into the
SO header `ref`; a body `header.ref` other than `orderRef` is `422 TILL_REF_CONFLICT`.

- `POST /till-orders` body `{companyCode, orderRef, header, lines}`; `header` / `lines` = the SO create
  fields of section 3.1, `lines` not empty.
- `POST /till-orders/{orderRef}/cancel` body `{companyCode, reason}` (`reason` optional, kept by SS only,
  never sent to AutoCount). Whole-SO cancel only.
- `GET /till-orders/{orderRef}?companyCode=`: SS's record; never calls AutoCount.

Answer (all three): `{orderRef, result, status, docKey, docNo, outcome, errorCode, operationId, message,
payloadChanged, warnings}`. `outcome` / `errorCode` are section 4 / 5's, when AutoCount was called.

| `result` | Meaning | HTTP |
|---|---|---|
| `created` | SO made now | 200 |
| `existing` | SO already made (or made and cancelled) for this `orderRef`; nothing sent. `payloadChanged: true` when the body differs from the one that made it (the SO is never changed) | 200 |
| `recovered` | an earlier attempt's outcome was unknown; the SO was found in AutoCount (same debtor, lines and `ref`) and recorded; nothing sent twice | 200 |
| `in_progress` | a write for this `orderRef` is running; retry later | 202 |
| `unknown` | AutoCount may have saved it; retry: the retry looks it up first and never writes blind. Not found within 7 minutes of the first send = `unknown` again, nothing sent; after that the retry sends it once more | 202 |
| `failed` | refused before anything was saved (`errorCode` says why); a retry with a corrected body runs fresh | section 5's status for `errorCode` |
| `needs_attention` | the look-up found more than one candidate; a person decides | 503 |
| `cancelled` | SO cancelled now | 200 |
| `already_cancelled` | SO already cancelled (by SS or in AutoCount); nothing changed | 200 |
| `not_found` | no SO was made for this `orderRef` (or it is gone from AutoCount); a cancel of an `unknown` create only looks AutoCount up and never creates one | 200 |
| `not_cancellable` | SO already delivered or invoiced (transferred onward); nothing changed | 409 |

`status` = SS's record: `pending`, `synced`, `failed`, `unknown`, `needs_attention`, `cancelled` (null when
there is none). A retry after `unknown` resends the FIRST body it sent (a changed body then shows
`payloadChanged: true`), so the look-up can settle it.
