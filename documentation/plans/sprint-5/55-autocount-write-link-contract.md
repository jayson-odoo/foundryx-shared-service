# AutoCount write-link gateway (cross-repo contract, Sorento CRM lane)

Status: DRAFT for the CRM lane, 2026-11-04. Shared-service lane AC-WRITE-LINK, branch
`crew/ac-write-link`, plan `55-autocount-write-link.md` section 6b, UAC AC-55-40..45. This file is the
contract of record for the three write routes. Auth, company identity, the flat error body and
`no-store` are the pull gateway's (`16-autocount-do-pull-snapshot-contract.md` and the contract it
inherits from); this file restates only what a write caller needs.

2026-11-10 (plan 61, `61-autocount-write-v2.md`): a whole-row link and `po-links/unlink` are done (no
longer `VENDOR_UNSUPPORTED`): each is ONE PUT that deletes the row and adds its replacement, and a
whole-row link then moves the new row to the SO row's location (sections 4.1, 4.2). `spo-links/unlink`
stays `VENDOR_UNSUPPORTED`. Bodies, statuses and `replacedLines` are unchanged.

2026-11-11 (plan 62, `62-autocount-po-link-batch.md`): new `POST /api/v1/autocount/po-links/batch` links one PO
row to 1 to 20 SO rows in ONE call (section 4.1a); `po-links/unlink` joins the freed quantity to a matching
free PO row instead of adding a new one when it can (section 4.2); the retry rule of every operation route
changed: a key whose first call provably changed nothing is released for a resend (section 4.0). Existing
bodies and statuses are unchanged.

2026-11-15 (plan 64, `64-autocount-po-link-at-so-location-acceptance-criteria.md`): `po-links` answers a new
top-level `detail` object on `done`: the PO row the link landed on, as read back, so `detail.Location` is where
AutoCount holds the linked row (the SO row's location once the move landed). `ROW_RECEIVED` now carries a plain
`message`. Additive: no other field, status or route changes (section 4.5).

2026-11-16 (plan 65, `65-autocount-link-restore.md`): the new linked row is now restored to the SO row's values,
including the SO ROW delivery date, a discount (only a percentage) and a note (sections 4.1, 4.1a). For the batch
link, a whole-row link and a relink, a restore that does not land ends `needs_attention` with `RESTORE_NOT_LANDED`
and is resumable (section 4.0a); the single part-row link keeps `done` + `LOCATION_NOT_MOVED`. New refusals
`ROW_NEEDS_ATTENTION` and skip `FOC_ON_ROW`; the AutoCount Remark mirror is not a mismatch (section 5).

2026-11-17 (plan 66): `po-links/unlink` takes an optional `poolLocation`; with it the freed quantity returns to
the pool (merged into a free pool row of the same item and unit, else the row is moved there) and the answer
carries `detail` (section 4.2). Without it nothing changes.

2026-11-20 (plan 71): `po-links/unlink` takes an optional `returnToDtlKey`; when that PO row can take it, the freed
quantity goes back into it in ONE PUT (section 4.2 "Return to the source row"), else the unlink runs as before and
`warnings` says why. Without it nothing changes.

2026-11-17 (plan 65 part B): unlink and relink refuse `FOC_ON_ROW` for a row with a free quantity; Resume clears a
stale `in_progress` run on the same PO first (section 4.0a). A resend under the key of any `recovered`
operation runs fresh (the key is released), not only `OPERATION_NOT_APPLIED`.

2026-11-24 (plan 73, `73-po-link-keep-further-desc.md`): every PO / SPO write (link, batch link, unlink, relink,
relocate, edit, add line, delete line, restore) is now read-modify-write from the AutoCount DB: the header fields
and every existing line field, including `FurtherDescription`, are sent back as stored. The S/O note goes into
`FurtherDescription` of the new linked row, after the source line's text. New refusal `AUTOCOUNT_DB_UNREAD`
(`refused`, 409, nothing sent to AutoCount, retry-safe, key released) with the plain `message` "The purchase order could not be read from AutoCount, so the change was not made. Try again." when the
DB read fails. A split link whose restore cannot read the DB ends `mismatch` `ROW_VALUES_NOT_KEPT` (resumable).
Additive: no other field, status or route changes.

2026-11-19 (plan 69, `69-autocount-bulk-link-fast.md`): new `POST /api/v1/autocount/po-links/doc-batch` links
EVERY listed row of ONE PO document in one call, with one result per line (section 4.1b); SS sends one link
write per 40 new rows, never a size refusal. `po-links/batch` loses its 20-entry cap (a 2000-entry body guard
only). An AutoCount error answer to a link or restore write is now followed by one read of the PO: when the
read shows the write landed the operation carries on (`done`), when it shows nothing changed the answer is the
same `vendor_error` / `VENDOR_REFUSED` as before (key released), when the read fails it is
`pending_verification` (never refused). Every operation answer gains `requestedAt`, `linkedAt`, `finishedAt`
(section 4.5). Additive: no existing field, status or route changes.

2026-11-19 (plan 70, `70-autocount-link-location-acceptance-criteria.md`, owner ruling 19 Nov): the CRM may
name where the linked PO row lands. Optional `location` (an AutoCount Location code, e.g. `BRW-BB`) on
`po-links`, `po-links/relink` and `po-links/relocate`, and on EACH entry of `links[]` on `po-links/batch` and
`po-links/doc-batch`. When sent, the row lands at that location instead of the SO row's (the CRM sends the
Order Inquiry row's location, e.g. the donor location of an order back). Absent, null or blank = today's
behaviour (the SO row's location) and today's idempotency hash. Every code a request names is checked against
AutoCount's Location master with ONE logged `GET /location` before anything is written: an unknown code is
refused `422 LOCATION_UNKNOWN` (nothing written, key released; on a batch only that line is skipped with that
code); a failed read refuses `READ_FAILED` (nothing written, key released). The code is written in AutoCount's
own spelling (matched trimmed and case-insensitively). A location that could not be put on the row after the
link is still the existing `LOCATION_NOT_MOVED` / `RESTORE_NOT_LANDED` answer. `poolLocation` on unlink is
unchanged; unlink ignores `location`.

## 1. What it is

Four routes on the existing public gateway (`/api/v1/autocount/*`) that change the link between a
purchase order row and a sales order row in the customer's AutoCount book:

| Route | Does |
|---|---|
| `POST /api/v1/autocount/po-links` | Link a quantity of one PO row to one SO row (in place, or by splitting the PO row) |
| `POST /api/v1/autocount/po-links/batch` | Link one PO row to several SO rows in one call; a bad line is skipped and named, the rest are linked (section 4.1a) |
| `POST /api/v1/autocount/po-links/doc-batch` | Link every listed row of ONE PO document, each to its SO rows, in one call; one result per line (section 4.1b) |
| `POST /api/v1/autocount/po-links/unlink` | Clear the SO link of one PO row |
| `POST /api/v1/autocount/spo-links/unlink` | Clear the PO link of one shipping purchase order (SPO) row |

There is no combined relink route. To move a link: unlink, then link, as two calls.

**Writes currently reach only the AutoCount test book.** A company whose write connection is not
the test book, or has no write connection at all, answers `403 WRITE_DISABLED` or
`403 WRITE_NOT_ALLOWED` (section 5). No live book is written until the shared-service side opens
one; the CRM must treat these two codes as "feature not available for this company", not as a
fault.

## 2. Auth

`X-API-Key: <key>`, exactly as the pull routes. The key must carry the **`write_back` scope**.

- A key without it answers `403 SCOPE_REQUIRED` before anything else runs; no AutoCount call is made.
  All existing keys are `["pull"]`; a pull key never writes.
- A key gets the scope when it is issued: the operator key-issue call
  (`POST /autocount/pull/keys`, bearer session, not the gateway) takes
  `"scopes": ["pull", "write_back"]` (allowed values `pull`, `write_back`; absent = `["pull"]`).
  Issuing a key with `write_back` needs the issuing user to hold `autocount.companies.manage` on top
  of `autocount.pull.manage`; without it the issue call answers `403`. The scope cannot be added
  to an existing key: issue a new one and revoke the old.
- The read routes (`POST /snapshots`, `GET /snapshots/{id}`, `GET /snapshots/{id}/rows`) need the
  **`pull` scope** the same way: a key without it answers `403 SCOPE_REQUIRED` before any other answer.
  A `write_back`-only key does not read. A key can carry both.
- Unknown, malformed or revoked key: `401 INVALID_API_KEY`. Module not enabled or tenant suspended:
  `403 SERVICE_NOT_ENABLED`. Throttled: `429 TOO_MANY_REQUESTS` with `Retry-After`.

## 3. Company resolution

Every body carries `companyCode` (string, required; trimmed, case-insensitive, within the key's
tenant). Missing or blank: `422 INVALID_REQUEST`. Resolution is the pull gateway's:

| Status | code | Meaning |
|---|---|---|
| 404 | `UNKNOWN_COMPANY` | No company with that code for this key |
| 409 | `AMBIGUOUS_COMPANY` | More than one company in the tenant shares that code |
| 403 | `COMPANY_NOT_ALLOWED` | The company is not in this key's allowed set |

Every document key is read and written only through the resolved company; a key from another
company or tenant is never reachable.

## 4. Requests and responses

All bodies are JSON objects, camelCase. Body over the size cap: `413 PAYLOAD_TOO_LARGE`. Not a JSON
object, or a field of the wrong type: `422 INVALID_REQUEST` (flat error, section 6).

### 4.0 Idempotency and retry (plan 62, every operation route and every document primitive)

`Idempotency-Key` is REQUIRED on `po-links/batch` (missing: `422 IDEMPOTENCY_KEY_REQUIRED`; over 128 or unprintable characters: `422 IDEMPOTENCY_KEY_INVALID`) and as stated by plan 57
on the other operation routes. The key names one intended change; the stored first outcome decides what a
resend does:

| Stored outcome of the first call | A resend with the same key |
|---|---|
| `refused` (any code), or `vendor_error` with `errorCode` `VENDOR_REFUSED` (AutoCount itself said no) | Nothing reached AutoCount, so the key is released: the resend runs fresh, with the same or a corrected body |
| `recovered`, any `errorCode` (the PO is back as it was: a resume found the write never landed, or a failed write was undone; plan 65 B3) | The key is released, like the first row: the resend runs fresh |
| `pending_verification` and the same body | Reconciles: the server re-reads the document. If the first call landed, it is finished and answered (`done`); if it provably never landed, the key is released and the resend runs fresh. Never a second write |
| a split link (`po-links`, part of a row) that is `pending_verification` or `needs_attention`, same body (PO-LINK-STUCK-RECONCILE-B) | Re-verified like a Resume (section 4.0a): `done` when the tied row stands, `refused` `OPERATION_NOT_APPLIED` when nothing of it is in AutoCount (key released; the NEXT resend runs fresh), else `needs_attention`. The resend itself never writes the link again |
| `vendor_error` `VENDOR_TIMEOUT`, or `needs_attention` `VENDOR_TIMEOUT`, same body (PO-LINK-STUCK-RECONCILE-B) | AutoCount's own SQL timeout: unknown. The resend reads the PO: landed = `done`; nothing yet and the save may still be running (under 7 minutes since the write) = `vendor_error` `VENDOR_TIMEOUT` again, keep the key and look again; nothing after that = `refused` `OPERATION_NOT_APPLIED` (key released); unreadable = `needs_attention` `VENDOR_TIMEOUT`. Never a second write from a look-up |
| `refused` `SUPERSEDED` (an operator closed it, section 4.0a) | The stored answer is replayed under the same key, nothing is written. A new press uses a new key |
| `done` | Locked: the stored answer is replayed (same `operationId`), nothing is written again |
| `mismatch`, `needs_attention`, or any other `vendor_error` (no `VENDOR_REFUSED`; the write may have landed) | Locked: the stored answer is replayed |
| any stored outcome, but a DIFFERENT body or route | `409 IDEMPOTENCY_CONFLICT` (`outcome` `refused`) unless the stored outcome released the key (first two rows) |
| first call still running | `409 OPERATION_IN_PROGRESS` |

A call that ended `pending_verification` is still never blind-resent with a NEW key.

`POST /write-operations/{id}/resume` only exists for the link, unlink, relink and batch operations. On a document
primitive (a create) it answers `409 OPERATION_NOT_RESUMABLE` and changes nothing; resend the create with the same key instead.

### 4.0a Resume of a link that ended `RESTORE_NOT_LANDED` or `needs_attention` (plan 65)

`POST /write-operations/{id}/resume` on a batch link, `link_row` or `relink_row` operation never re-sends the
link write. For a batch link it re-checks the stored link write and reads the current PO: the kept row at its
expected quantity (or gone when the links took all of it) and one new row per link, nothing else linked to those
SO rows; if the stored link write still reads back as a mismatch, or the PO is not in that shape, it stays
`needs_attention` and nothing is sent. For a `link_row` or `relink_row` whose link write landed it reads the
current PO and the SO row (an operation stored before plan 65 re-reads the SO). It then sends ONE restore write on
the new rows only and verifies it; the operation ends `done`.

The single part-row link (split) is resumable since PO-LINK-STUCK-RECONCILE-B. Resume re-verifies it against
AutoCount now, never re-sending the link write: the tied row stands as the split made it (its SO row, item, unit
and quantity; the cut row at its rest; nothing else moved; judged by the same comparator as the batch link) ->
`done` with `document` (and ONE restore write first, only when the tied row's location, unit price or delivery
date is not as asked; a value AutoCount already set, e.g. the delivery date and note taken from the SO line, needs
none); nothing of it in AutoCount -> `refused` `OPERATION_NOT_APPLIED` (key released: the hold can go), but only
once the write had time to finish saving (about 7 minutes; before that it stays as it was); anything else ->
`needs_attention` with a plain `message`, nothing sent.

`POST /write-operations/{id}/close-superseded` (body `{companyCode}`, scope `write_back`; PO-LINK-STUCK-RECONCILE-B):
an operator closes a parked operation (`pending_verification`, `needs_attention`, or a `VENDOR_TIMEOUT`
`vendor_error`) after fixing the document by hand. It becomes a final `refused` / `SUPERSEDED` (HTTP 200), nothing is
sent to AutoCount, and the CRM's next look-up with the same key gets that answer back. While the operation's write
may still be saving (under about 7 minutes since it was sent) it is not closed: the answer is the operation as it
stands, with a "not confirmed yet" message; close again later. A final or running operation is answered as it stands
(unchanged). Unknown id: `404 UNKNOWN_OPERATION`.
Before it claims the operation, Resume clears a stale run on the same PO: an operation left `in_progress` for longer
than the busy window (600 s, a request that died mid-way) becomes `pending_verification`, so it no longer holds the
PO; a Resume of that stale operation itself is then answered like any `pending_verification` one. An operation
`in_progress` inside the window is still respected (`DOC_BUSY` / `OPERATION_IN_PROGRESS`). (Plan 65 part B.)

A batch link that ended `SPO_NOT_FOLLOWED` (plan 71 slice 2) is resumed the same way, and Resume may then send
the shipping purchase order write that did not land, never the link write. For each shipping purchase order row
still to follow it reads that shipping purchase order fresh. The new row already on the new PO row: confirmed,
nothing sent. The old row still exactly as it was planned (every field the write sends again, so an edit made in
AutoCount meanwhile is never undone), nothing received on it, no earlier write of it that may still be landing
(an unknown outcome is given 420 s first), no other SS write on that shipping purchase order, and room on the
new PO row: ONE write (the old row removed, a new row of the same quantity tied to the new PO row). Anything else
stays `needs_attention` / `SPO_NOT_FOLLOWED` and nothing is sent: a person checks the shipping purchase order
(the alert names it). Until it is resumed, a new `po-links/batch` on the same PO row, and any `spo-links` link,
move or relink of another shipping purchase order row onto the new PO row a row is still to follow onto, are
refused `ROW_NEEDS_ATTENTION`, nothing written. A new PO row nothing is to follow onto stays free.

Creating a document (`POST /documents/{kind}`) follows the same table with one difference, because a failed
create may still have saved the document. A create AutoCount refused before saving (credit limit, unknown item,
unknown debtor) or SS refused is released at once. Any other failure or an unfinished create is not re-run
blindly: SS first looks the document up in AutoCount (by `docNo` when the body names one, otherwise among the
documents created within ten minutes before or after the first attempt, for the same debtor or creditor, with the same
lines; the ten minutes allow for AutoCount's server clock being off ours). A document that another completed create
of the same company already owns (created within that window) is never taken. One match:
the call is `done` with that document and the key is locked. No match: the key is released and the create runs
once. More than one match: `needs_attention` (`CREATE_AMBIGUOUS`), locked, nothing is created.

### 4.1 `POST /api/v1/autocount/po-links`

```json
{ "companyCode": "SRT",
  "poDocKey": 12008, "poDtlKey": 12009,
  "soDocKey": 11988, "soDtlKey": 11990,
  "qty": 1,
  "expectedLastModified": "2026-11-03T09:14:22" }
```

| Field | Type | Rule |
|---|---|---|
| `companyCode` | string | required |
| `poDocKey`, `poDtlKey` | integer | the PO document and the PO row (AutoCount `DocKey`, `DtlKey`). Every key field is an integer from 1 to 9223372036854775807; anything else is `422 INVALID_REQUEST` |
| `soDocKey`, `soDtlKey` | integer | the SO document and the SO row to link to |
| `qty` | number | quantity to link; above zero and at most 1,000,000,000, with at most 8 decimal places (a value the server would have to round is refused `QTY_INVALID`, never rewritten), at most the PO row qty, at most the SO row outstanding. Sent as a JSON number; the server reads it as an exact decimal, never a binary float, so `3.3` stays `3.3`. Send decimals as plain numbers, not strings |
| `expectedLastModified` | string, optional | the `LastModified` of the PO as the CRM last read it; when given and the PO has changed since, the call is refused `DOC_STALE` |
| `location` | string, optional (plan 70) | the AutoCount Location code the linked row lands at (at most 64 characters; not text or longer: `422 INVALID_REQUEST`). Absent, null or blank: the SO row's location. Unknown in AutoCount: refused `422 LOCATION_UNKNOWN`, nothing written |

`qty` must be BELOW the PO row qty: the PO row keeps `rowQty - qty` unlinked and a NEW PO row (new
`DtlKey`) carries the linked `qty` (two writes, section 5). A `qty` equal to the PO row qty (a whole
row) is never linked in place (AutoCount does not change the link of an existing row): one PUT deletes
the row and adds a new linked row with the same values (a new `DtlKey`, listed in `replacedLines` when
the operation layer answers), then a second write restores the new row (AutoCount forces HQ, sets the unit
price to 0 and clears the delivery date and the discount on a new linked row; db3 10-16 Nov, plans 61 and 65).
The restore values are the same for every link (whole row, split, batch, relink): location = the caller's
`location` when sent (plan 70), else the SO row's location; unit price = the old PO row's; delivery date = the SO ROW's delivery date (none when the SO row has
none, never the PO row's); discount only when it is a percentage, else blank; and a further-description
note `**<customer>/<ref> S/O: <number> DD: <dd/mm/yyyy>` (customer and ref from the SO, `/<ref>` left out when
the ref is blank, `<number>` the SO number without its leading `SO`, ` DD: ...` left out when the SO row has
no date). The note is written as AutoCount RTF and cannot be read back through the AutoCount API, so it is
not part of the read-back check. The caller sends none of these values.

A whole-row link of a PO row that carries a free quantity (FOC) is refused `FOC_ON_ROW`: AutoCount's API
cannot move the free quantity to the new row (a batch line that would take the whole of such a row is
skipped with that code, section 4.1a). Link a smaller quantity instead.

### 4.1a `POST /api/v1/autocount/po-links/batch`

Links one PO row to several SO rows (plan 62). Header `Idempotency-Key` required (section 4.0).

```json
{ "companyCode": "SRT", "poDocKey": 12008, "poDtlKey": 12017, "docDate": "2026-11-02",
  "expectedLastModified": "2026-11-03T09:14:22",
  "links": [ { "soDocKey": 11988, "soDtlKey": 11989, "qty": 4, "soDocDate": "2026-10-30" },
             { "soDocKey": 12101, "soDtlKey": 12102, "qty": 3 } ] }
```

| Field | Type | Rule |
|---|---|---|
| `companyCode`, `poDocKey`, `poDtlKey`, `expectedLastModified` | | as section 4.1 |
| `docDate` | string, optional | `YYYY-MM-DD`; the PO's document date, a hint for the read |
| `links` | array, required | 1 to 2000 entries (plan 69: a body guard only), each an object. Not an array, empty, over 2000, an entry not an object, an SO row (`soDtlKey`) listed twice, or a `qty` that is not a JSON number: `422 INVALID_REQUEST` (nothing is stored, the key stays free) |
| `links[].soDocKey`, `links[].soDtlKey` | integer | as `soDocKey`, `soDtlKey` in section 4.1 (a missing or non-integer key: `422 INVALID_REQUEST`) |
| `links[].qty` | number | a JSON number (anything else: `422 INVALID_REQUEST`); a number that is zero, negative, above 1,000,000,000 or has more than 8 decimal places skips that line (`QTY_INVALID`) |
| `links[].soDocDate` | string, optional | `YYYY-MM-DD`; the SO's date, a hint for the read |
| `links[].location` | string, optional (plan 70) | this link's own location, as `location` in section 4.1 (one PO row to several SO rows may need two locations). Absent: that SO row's location. Unknown in AutoCount: that line is skipped `LOCATION_UNKNOWN` |

**One bad line never fails the batch** (owner rule, 12 Nov 2026). The checks that concern the PO row refuse the
whole request and nothing is written: `ROW_ALREADY_LINKED`, `ROW_ON_SPO`, `ROW_HAS_OTHER_TRANSFER`, `ROW_RECEIVED`,
`DOC_CANCELLED` (the PO), `ROW_NOT_FOUND` (the PO row), `DOC_STALE`, `DOC_BUSY`, `VENDOR_UNSUPPORTED`, and with the
plan 71 `spo_move` switch on `ROW_NEEDS_ATTENTION` (an earlier link on this PO row still has a shipping purchase
order row to carry along). Every other
check is made line by line, in request order, and a line that fails is skipped: it is not sent, the other lines are
linked. The reasons are `ROW_NOT_FOUND` (the SO row), `ITEM_MISMATCH`, `UOM_MISMATCH`, `DOC_CANCELLED` (its sales
order), `QTY_ABOVE_OUTSTANDING`, `QTY_INVALID`, `LOCATION_UNKNOWN` (plan 70: its `location` is not in AutoCount), `FOC_ON_ROW` (the line would take the whole of a PO row that has a free quantity, which
AutoCount's API cannot move), and `QTY_ABOVE_FREE` (the running total of the lines linked so
far plus this one would pass the PO row quantity; a later, smaller line that still fits is linked). The answer
names every skipped line in `skipped`: `[{ "soDocKey": 11988, "soDtlKey": 11989, "code": "QTY_ABOVE_OUTSTANDING" }]`,
`[]` when none. `skipped` is on every answer of this route that reads the body (done, refused, vendor_error, pending, the replay and the request-shape 422s, which carry `links: []`, `skipped: []`, `freeLine: null`). Errors raised before the body is read (401, 403, `IDEMPOTENCY_KEY_REQUIRED`, `IDEMPOTENCY_KEY_INVALID`) are the gateway's flat error and carry none of the three. A reconcile that settles as needs_attention or recovered answers `skipped: []`. When every line is
skipped nothing is written and the answer is `refused` with `errorCode` `ALL_LINKS_SKIPPED` (HTTP 409) and all the
lines in `skipped`; the key is released, so a corrected resend under the same key runs. AutoCount itself refusing
the write (`vendor_error`, `VENDOR_REFUSED`) is still the whole request: nothing is linked, `skipped` lists only
the lines skipped before the write, and the key is released.

**Two writes.** The first write is ONE edit of the PO: the PO row is kept with the quantity
that is left (or removed when the links take all of it) and one new linked row is added per linked line (it is sent
with the SO ROW's delivery date, never the PO's date; PO-LINK-STUCK-RECONCILE-B, the same for the split). AutoCount
accepts or rejects that edit as a whole, so either every valid line is linked or none is. Each new row arrives at
the default location (HQ), unit price 0, no delivery date and no discount; a second write (always sent: the
note cannot be read back) restores all the new rows in one edit with the values of section 4.1 (the SO row's
location, the old PO row's unit price, the SO ROW's delivery date, a percentage discount, the note). If that
second write does not land (AutoCount error, read-back differs, or the time budget ran out), the answer is
`needs_attention` with `errorCode` `RESTORE_NOT_LANDED`: the links stand and the operation is resumable
(section 4.0a). It is no longer `done` with a warning. The same holds for a whole-row link and a relink. The
single part-row link on `po-links` (split) keeps `done` with `LOCATION_NOT_MOVED` / `ROW_VALUES_NOT_KEPT`
(section 5). Use `po-links/relocate` for a row left at the default location.

Plan 71 slice 2 (behind the `spo_move` switch, off until the db3 probe): a `po-links/batch` that splits a PO row
a shipping purchase order row sits on is no longer refused when one of those rows has the same quantity as a
link: after the link, the same operation moves that shipping purchase order row onto the new PO row and names it
in `spoLines: [{spoDocKey, fromSpoDtlKey, spoDtlKey, fromPoDtlKey, toPoDtlKey, qty}]` (always present, empty
when nothing moved). If that move does not land the answer is `needs_attention` with `errorCode`
`SPO_NOT_FOLLOWED`: the links stand, the shipping purchase order row still sits on the kept PO row, and the
operation is resumable (section 4.0a). Still `ROW_ON_SPO`, nothing written: no shipping purchase order row of a
link's quantity; the links take the whole PO row; the kept PO row cannot hold the shipping purchase order rows
that stay (a move onto it whose outcome is still unknown counts as staying); a shipping purchase order row with
goods received. A shipping purchase order that another SS write holds: `DOC_BUSY`. An earlier link on the same
PO row whose shipping purchase order row has not followed yet: `ROW_NEEDS_ATTENTION` (resume it first).

AutoCount's API rewrites the PO's Remark2, Remark3 and Remark4 to the value of Remark1 on every write (db3,
16 Nov). The gateway accepts that: no warning is raised and a Remark2..4 that reads back equal to Remark1 is
not a mismatch. Any other change to the PO is still `READBACK_MISMATCH`.

Answer (HTTP 200, `outcome` `done`):

```json
{ "operationId": "5b0c...", "actionId": null, "outcome": "done", "errorCode": null, "message": "",
  "warnings": [], "docKey": 12008, "docNo": "202602-S0007", "replacedLines": [],
  "links": [ { "soDocKey": 11988, "soDtlKey": 11989, "qty": "4", "poDtlKey": 12031 },
             { "soDocKey": 12101, "soDtlKey": 12102, "qty": "3", "poDtlKey": 12032 } ],
  "skipped": [],
  "freeLine": { "poDtlKey": 12017, "qty": "3" },
  "document": { "...": "the PO as read back" } }
```

`links[]` has one entry per linked line (a skipped line has none): the `poDtlKey` of the new PO row that carries that link. `qty`
there, and in `freeLine`, is a decimal STRING. `freeLine` is the PO row that stays with the unlinked
remainder (`poDtlKey` is the original `poDtlKey`), or `null` when the links took the whole row. The other
fields are those of section 4.5, with `actionId` null on this route. Other outcomes (`pending_verification`
202, `mismatch` 502, `vendor_error` 502, `refused`) carry the same body without `links` content
(`links` `[]`, `freeLine` null). A `pending_verification` is reconciled by resending with the same key and
the same body (section 4.0).

### 4.1b `POST /api/v1/autocount/po-links/doc-batch`

Links every listed row of ONE PO document, each to its SO rows (plan 69). Send ONE call per PO document per
press. Header `Idempotency-Key` required (section 4.0): one key per call.

```json
{ "companyCode": "SRT", "poDocKey": 12008, "docDate": "2026-11-02", "expectedLastModified": null,
  "links": [ { "poDtlKey": 12017, "soDocKey": 11988, "soDtlKey": 11989, "qty": 4, "soDocDate": "2026-10-30" },
             { "poDtlKey": 12017, "soDocKey": 12101, "soDtlKey": 12102, "qty": 3 },
             { "poDtlKey": 12019, "soDocKey": 11988, "soDtlKey": 11990, "qty": 1 } ] }
```

| Field | Type | Rule |
|---|---|---|
| `companyCode`, `poDocKey`, `docDate`, `expectedLastModified` | | as section 4.1a |
| `links` | array, required | 1 to 2000 entries, any number of PO rows. Not an array, empty, over 2000, an entry not an object, or the same `poDtlKey` + `soDtlKey` pair twice: `422 INVALID_REQUEST` (nothing stored, key free) |
| `links[].poDtlKey` | integer | the PO row this line takes its quantity from |
| `links[].soDocKey`, `soDtlKey`, `qty`, `soDocDate`, `location` | | as section 4.1a (plan 70: a line naming an unknown `location` is `skipped` `LOCATION_UNKNOWN`) |

**Any size, never refused for size.** SS sends one link write per chunk of up to 40 new rows (whole PO rows
where they fit; a PO row with more lines spans chunks), each preceded by a fresh read of the PO, and one restore
write per chunk (section 4.1a "Two writes"). A 10-line press on one PO is 2 writes, a 50-line press 4. Two
lines from different PO rows to the same SO row with the same quantity go in separate chunks (their new rows
read back alike, and each must get its own row's restore values).

**Every line answers its own result**, in request order, in `lines[]`:

| `result` | Meaning | What the CRM does |
|---|---|---|
| `linked` | In AutoCount; `newPoDtlKey` is the new PO row that carries the link | show it linked |
| `skipped` | Not sent: `code` says why (the section 4.1a line reasons; `ALREADY_LINKED` = an earlier call through SS already linked this PO row to this SO row and that linked row still stands, so a resend of the whole list never links a line twice; plus the PO-row reasons `ROW_ALREADY_LINKED`, `ROW_ON_SPO`, `ROW_HAS_OTHER_TRANSFER`, `ROW_RECEIVED`, `ROW_NOT_FOUND`, which here skip that row's lines only) | show the plain reason; the user fixes it and presses again |
| `failed` | AutoCount refused its chunk (`code` `VENDOR_REFUSED`, AutoCount's text in `message`), or it was never sent because an earlier chunk stopped (`NOT_SENT`), or Resume proved it never landed (`OPERATION_NOT_APPLIED`) | show the reason and "Try again" (a new call with a new key, those lines only) |
| `checking` | Its chunk's outcome is not known yet (operation `pending_verification` or `needs_attention`) | poll `GET /write-operations/{operationId}` / resume (section 4.0a) |

Outcome of the whole call: `done` (200) when at least one line is linked and nothing is in doubt, even if
other lines are `skipped` / `failed` (then `warnings` carries `SOME_LINES_NOT_LINKED`: read `lines`); `refused` `ALL_LINKS_SKIPPED` (409) when every line was skipped (nothing
sent); `vendor_error` `VENDOR_REFUSED` (502) when AutoCount refused the FIRST chunk and nothing landed (key
released); `pending_verification` (202) / `needs_attention` when a chunk is in doubt (its lines `checking`,
later chunks `NOT_SENT`). The PO document itself being cancelled, stale (`expectedLastModified`) or busy refuses
the whole call (`DOC_CANCELLED`, `DOC_STALE`, `DOC_BUSY`).

Answer (HTTP 200, `outcome` `done`):

```json
{ "operationId": "9e2f...", "actionId": null, "outcome": "done", "errorCode": null, "message": "",
  "warnings": [], "docKey": 12008, "docNo": "202602-S0007", "replacedLines": [],
  "requestedAt": "2026-11-19T03:02:01.120Z", "linkedAt": "2026-11-19T03:02:05.410Z",
  "finishedAt": "2026-11-19T03:02:08.930Z",
  "lines": [ { "index": 0, "poDtlKey": 12017, "soDocKey": 11988, "soDtlKey": 11989, "qty": "4",
               "result": "linked", "code": null, "message": "", "newPoDtlKey": 12031 },
             { "index": 1, "poDtlKey": 12017, "soDocKey": 12101, "soDtlKey": 12102, "qty": "3",
               "result": "linked", "code": null, "message": "", "newPoDtlKey": 12032 },
             { "index": 2, "poDtlKey": 12019, "soDocKey": 11988, "soDtlKey": 11990, "qty": "1",
               "result": "skipped", "code": "ROW_ON_SPO", "message": "...", "newPoDtlKey": null } ],
  "freeLines": [ { "poDtlKey": 12017, "qty": "3" } ],
  "document": { "...": "the PO as read back" } }
```

`index` is the line's position in the request `links`. `qty` is a decimal STRING. `freeLines` lists each linked
PO row that keeps an unlinked remainder (a row whose lines took all of it is absent). `GET
/write-operations/{operationId}` returns the same `lines` / `freeLines`.

### 4.2 `POST /api/v1/autocount/po-links/unlink`

```json
{ "companyCode": "SRT", "poDocKey": 12008, "poDtlKey": 12017, "expectedLastModified": null }
```

`poDocKey`, `poDtlKey` integer, required; `expectedLastModified` optional as above. One PUT deletes the
linked row and adds a normal row with the same item, qty, unit price, UOM, location and delivery date
(a new `DtlKey`, in `replacedLines`): AutoCount never clears a link in place. A row that an unresolved
(`needs_attention` or `pending_verification`) link operation covers is refused `ROW_NEEDS_ATTENTION`, nothing
written; resume that operation instead (section 4.0a). Other rows of the PO stay writable.

**Merge into a free row (plan 62).** When the PO has another row that is free (not linked, nothing received,
no SPO row pointing at it, not transferred from another document) and equals the unlinked row in item,
unit of measure, location, unit price and delivery date, the PUT deletes the linked row and raises that free
row's quantity by the freed quantity instead of adding a new row; the first such row in row order is used.
No location move follows. The answer then has `replacedLines` `[{"oldDtlKey": <the unlinked row>,
"newDtlKey": <the free row that took the quantity>}]`: `newDtlKey` is the EXISTING free row's `DtlKey`, not a
new one. With no matching free row, or a free row with a known received quantity above zero, the behaviour above
applies unchanged (a new row). A received quantity AutoCount does not expose (unknown) does not stop the merge. No request field and no new answer field: read `replacedLines`.

**Return to the pool (plan 66, optional `poolLocation`).** Send `"poolLocation": "BRW"` (string, the exact
AutoCount Location code of the pool the line's project location draws stock from; the CRM's
`warehouses.pool_warehouse_id`). Absent, `null` or blank = everything above, unchanged (no `detail` in the
answer either). Not a string, or longer than 64 characters = `422 INVALID_REQUEST`, nothing sent. The code is matched exactly: `BRW` never
matches `BRW-BB`. It is part of the idempotency body (a resend under the same key with another pool is
`IDEMPOTENCY_CONFLICT`). With it:
- **Merge into a pool row:** the first free row at `poolLocation` with the same item and unit of measure (unit
  price and delivery date are NOT compared; owner 17 Nov) takes the freed quantity in ONE PUT. That row keeps its
  own unit price and delivery date; only its quantity goes up, so the PO total changes by freed qty x (pool row
  price - unlinked row price), and a discount on the unlinked row is not carried over (owner ruling, 17 Nov). Not linked, nothing received, no SPO row pointing
  at it, not covered by an unresolved link operation, as above. The same-location merge above does not apply.
- **No such pool row:** the new unlinked row (the replace above) is moved to `poolLocation` (same quantity, unit
  price and delivery date as the unlinked row). A move that does not land is still `done`, with
  `LOCATION_NOT_MOVED` in `warnings` (show "Unlinked, but the Location could not be changed to <pool>").
- **Partly received row:** the received part stays where it is; the new row with the rest goes to `poolLocation`.
- The answer carries `detail`: the PO row (vendor field names) that now holds the freed quantity, i.e. the pool
  row merged into or the moved row; its `DtlKey` is `replacedLines[0].newDtlKey`. Partly received: `replacedLines`
  is `[]` (the received row stays) and `detail` is the only place the new row's key appears.
  `detail` is `null` on any outcome other than `done`. Show "Unlinked. Qty returned to <detail.Location>.".
- A Resume (`/write-operations/{id}/resume`) answer carries no `detail`; read `document` there.
- `po-links/relink` ignores it (a relink frees nothing). "Change to another PO" = unlink (with `poolLocation`),
  then link.

```json
{ "companyCode": "SRT", "poDocKey": 12008, "poDtlKey": 12017, "poolLocation": "BRW" }
```

**Return to the source row (plan 71, optional `returnToDtlKey`).** Send `"returnToDtlKey": 12009` (integer, the
`DtlKey` of the PO row the quantity was linked FROM, e.g. the HQ row). Absent or `null` = everything above,
unchanged. Not a positive integer = `422 INVALID_REQUEST`, nothing sent. It is part of the idempotency body. The
row is used when it is on the same PO, has the same item and unit of measure, is not tied to an SO row (and is not
the row being unlinked), has no SPO row pointing at it, is not covered by an unresolved link operation, and is not
fully received (a partly received row still takes it). Then:
- ONE PUT: the unlinked row is deleted and the source row's quantity goes up by its quantity. The source row keeps
  its own Location, unit price and delivery date; `poolLocation` and the same-location merge are not used.
- `replacedLines` = `[]`; `detail` = the source row (its new Qty); `returnedTo` =
  `{"fromDtlKey": <unlinked>, "toDtlKey": <returnToDtlKey>, "qty": <the unlinked qty>, "location": <detail.Location>}`.
  Show "Unlinked. Qty returned to <returnedTo.location>.".
- Read-back is exact: the unlinked row is gone; the source row's Qty = its Qty before + the unlinked Qty (decimal
  exact); its Location, DeliveryDate, unit price and link (`FromSODtlKey` 0/null) equal ITS OWN values before the
  write (never the tied row's or the request's); every other row is unchanged. Anything else is `needs_attention`
  (nothing re-sent; retry semantics as sorento-crm#2603). The note (`FurtherDescription`) is never returned by an
  AutoCount read and is not sent by the merge, so it is not compared.
- When the row cannot be used (not found or not open, by the rule above; or the unlinked row itself is partly
  received, so the received part must stay), the unlink runs exactly as without the field (pool, or same location),
  is still `done`, carries `"warnings": ["RETURN_SOURCE_NOT_OPEN"]` and has no `returnedTo`.
  `detail` is then the row that holds the quantity (pool row merged into, or the moved row). `po-links/relink`
  ignores the field.

```json
{ "companyCode": "SRT", "poDocKey": 12008, "poDtlKey": 12017, "poolLocation": "BRW", "returnToDtlKey": 12009 }
```

### 4.3 `POST /api/v1/autocount/spo-links/unlink`

```json
{ "companyCode": "SRT", "spoDocKey": 46179001, "spoDtlKey": 46179075 }
```

`spoDocKey`, `spoDtlKey` integer, required (an SPO is a PO document marked as shipping); `expectedLastModified`
optional. Would clear the SPO row's link to its PO row; switched off (`409 VENDOR_UNSUPPORTED`, nothing
sent): no SPO write is proven on the test book.

### 4.4 `POST /api/v1/autocount/po-links/relocate`

```json
{ "companyCode": "SRT", "poDocKey": 12008, "poDtlKey": 12050, "expectedLastModified": "2026-11-05T09:00:03",
  "location": "BRW-BB" }
```

`poDocKey`, `poDtlKey` integer, required; `expectedLastModified` optional. Moves one LINKED PO row to
the location of the SO row it is linked to (the server takes it from its synced copy of the SO), or, plan 70,
to the optional `location` when sent (as section 4.1: unknown = `422 LOCATION_UNKNOWN`, nothing written). Use
`location` to repair a row linked before plan 70 that should sit at its Order Inquiry row's location. Refused `ROW_NOT_LINKED` when the row has no link and
`ROW_ALREADY_AT_LOCATION` when it is already there. Same auth, company resolution, stale, busy and
write guards as a link. Use it when a link ended `LOCATION_NOT_MOVED`.

### 4.5 Response (all four routes)

Plan 57 (`57-autocount-write-qtso-contract.md`) rewired `po-links`, `po-links/unlink` and `spo-links/unlink`: an optional `Idempotency-Key`, `soDocDate` on `po-links`, and extra body fields (`operationId`, `message`, `warnings`, `docKey`, `docNo`, `replacedLines`) when an operation answers.
Plan 61 adds the optional `X-Request-ID` header on these routes (57 contract section 2a): stored on SS's
log of every AutoCount call made for the request, else the `Idempotency-Key` is used; ignored when invalid.
Plan 63 adds the optional `X-Acting-User-Id` and `X-Acting-User-Name` headers on these routes: format and
rules in 57 contract sections 2a.1 and 8. Absent or invalid = stored empty, never a refusal.

```json
{ "actionId": "c1a0...", "outcome": "done", "errorCode": null, "document": { "...": "..." } }
```

| Field | Type | Meaning |
|---|---|---|
| `actionId` | string or null | The id of the audit record for this call; quote it to support. Null only when the company could not be resolved to a write action |
| `outcome` | string | One of section 5 |
| `errorCode` | string or null | Null on a clean `done`; `LOCATION_NOT_MOVED` on a `done` of a single part-row link whose location move did not land (section 5); `RESTORE_NOT_LANDED` on `needs_attention`; else a code from section 5 |
| `requestedAt`, `linkedAt`, `finishedAt` | string or null | Plan 69, every operation answer and `GET /write-operations/{id}`, ISO-8601 UTC with `Z` (ms): when the call reached SS / when its first AutoCount write was confirmed landed (null when nothing landed) / when the answer was settled. Show press time (the CRM's own) next to `linkedAt` |
| `document` | object or null | On `done` only: the whole document as AutoCount reads back after the write (PO, or SPO), in the vendor's field names (`DocKey`, `DocNo`, `LastModified`, `Details[]` with `DtlKey`, `ItemCode`, `Location`, `UOM`, `Qty`, `FromSODtlKey`, `FromDocDtlKey`, ...). Null otherwise |

| `detail` | object or null | `po-links` only (plan 64): on `done`, the PO row the link landed on, as read back, in the vendor's field names (`DtlKey`, `Location`, `Qty`, `FromSODtlKey`, ...). Whole row: the new row named in `replacedLines`; split, or a partly received row cut to its received quantity: the new linked row. `detail.Location` is where AutoCount holds the row: the SO row's location when the restore landed; on a split link with `LOCATION_NOT_MOVED` in `warnings` it is the location the row really sits at. Null on every other outcome, including `needs_attention` `RESTORE_NOT_LANDED`. No other route carries the key |

`po-links` `done` (whole row, PO row at BR1, SO row at BRW-AM):

```json
{ "actionId": null, "outcome": "done", "errorCode": null, "operationId": "5b0c...", "message": "",
  "warnings": [], "docKey": 12008, "docNo": "202602-S0007",
  "replacedLines": [{ "oldDtlKey": 12009, "newDtlKey": 12031 }],
  "detail": { "DtlKey": 12031, "ItemCode": "SRTKS7090", "Qty": 1.0, "Location": "BRW-AM", "FromSODtlKey": 11990, "...": "..." },
  "document": { "...": "the PO as read back" } }
```

`po-links` refused, goods received on the row (nothing sent, the key is released):

```json
409 { "actionId": null, "outcome": "refused", "errorCode": "ROW_RECEIVED", "operationId": "7a1d...",
      "message": "Goods have already been received on this purchase order line at BR1, so the change was not made. Handle the received goods in AutoCount, then try again.",
      "warnings": [], "docKey": 12008, "docNo": null, "replacedLines": [], "detail": null, "document": null }
```

The same JSON is returned for every outcome, with only the HTTP status differing. Responses are
`Cache-Control: no-store`.

## 5. Outcome, status and error codes

| outcome | HTTP | errorCode | Meaning |
|---|---|---|---|
| `done` | 200 | null, or `LOCATION_NOT_MOVED` | Written and verified: every sent row read back as sent and every other row unchanged. `LOCATION_NOT_MOVED` only on the single part-row link. The header money and tax fields and stamps AutoCount recomputes on a save (totals, tax, `TaxEntityID`, `LastModified`) are not judged. Plan 73: `warnings` may carry `STORED_FIELDS_CHANGED` when, after a landed PO / SPO write, a stored field the change did not intend (a header field, or a kept line's Further Description) reads back different; the outcome stays `done`  Plan 73: the new linked line of a split (the original keeps a rest) carries only the S/O note in its Further Description; a whole link carries the original's note plus the S/O note |
| `needs_attention` | 502 | `RESTORE_NOT_LANDED` | Batch link, whole-row link or relink: the links stand but the restore of the new rows (location, unit price, delivery date, discount, note) did not land. Resumable (section 4.0a) |
| `needs_attention` | 502 | `SPO_NOT_FOLLOWED` | Batch link (plan 71 slice 2, `spo_move` switch on): the links stand but a shipping purchase order row did not move onto its new PO row; it still sits on the kept PO row. `spoLines` names the rows that did move. Resumable (section 4.0a) |
| `pending_verification` | 202 | `WRITE_TIMEOUT`, `WRITE_CONNECT`, `DOC_NOT_FOUND`, `DOC_AMBIGUOUS`, `READ_FAILED`, `INTERNAL_ERROR`, `DEADLINE_EXCEEDED` | The write may or may not have happened; the server could not confirm it |
| `refused` | 403 | `WRITE_DISABLED` | This company has no write connection, or the company or its write connection is inactive |
| `refused` | 403 | `WRITE_NOT_ALLOWED` | The company's write target is not an allowed book |
| `refused` | 422 | `LOCATION_UNKNOWN` | Plan 70: a `location` the request names is not in AutoCount's Location master; nothing written, key released. `message` is a plain reason to show as is ("Location X does not exist in AutoCount, so nothing was changed. ...") |
| `refused` | 409 | `AUTOCOUNT_DB_UNREAD` | Plan 73: only when a line notes database is set for the company and it cannot be read (a company with none set writes as before); nothing sent to AutoCount, retry-safe. `message` is plain text to show as is: "The purchase order could not be read from AutoCount, so the change was not made. Try again." |
| `refused` | 409 | any code below | Refused before anything was written |
| `mismatch` | 502 | `READBACK_MISMATCH` | AutoCount accepted the write but the document read back differently from what was sent |
| `mismatch` | 502 | `ROW_VALUES_NOT_KEPT` | Split link: the link landed, but the new row's unit price or delivery date could not be put back to the PO row's values (section 5) |
| `vendor_error` | 502 | `VENDOR_ERROR` | AutoCount answered the write with an error; nothing is assumed written |
| `vendor_error` | 502 | `VENDOR_REFUSED` | AutoCount refused the write by its own rules; nothing was written and the key is released (section 4.0) |
| `vendor_error` | 502 | `VENDOR_TIMEOUT` | AutoCount's SQL command timed out ("Timeout expired", "The wait operation timed out"). The write may still be saved: unknown, the key is kept; a same-key look-up or Resume reads the PO and decides (section 4.0). A lock wait ("Lock request time out period exceeded") rolls back and stays `VENDOR_REFUSED` |
| `needs_attention` | 502 | `VENDOR_TIMEOUT` | AutoCount timed out and the PO could not be read back: a person checks; Resume reads again |
| `refused` | 409 | `ROW_ALREADY_LINKED` | Split link or batch line: SS already tied this quantity of this PO row to this SO row and that tied row still stands (a Change whose unlink did not free it, or a resend); nothing written |
| `refused` | 200 (close) / replay | `SUPERSEDED` | Closed by an operator (`close-superseded`); nothing was written by the close |

`refused` 409 codes (nothing was changed in AutoCount):

| errorCode | Meaning | CRM action |
|---|---|---|
| `AUTOCOUNT_DB_UNREAD` | Plan 73: a company with a line notes database set reads the document from it first (read-modify-write) and could not | Retry later; the message is plain text to show |
| `DOC_BUSY` | Another write on the same document is in flight, or ended `pending_verification` less than 10 minutes ago | Wait and retry; after 10 minutes an unfinished action no longer blocks |
| `DOC_UNKNOWN` | The document is not in the synced copy, so its date is unknown | Run or wait for the doc sync, then retry |
| `DOC_STALE` | `expectedLastModified` no longer matches: the document changed in AutoCount | Refresh the document, re-check the row, retry with the new `LastModified` |
| `DOC_NOT_FOUND` / `DOC_AMBIGUOUS` / `READ_FAILED` | (when raised before the write) the document could not be read exactly once | Retry later; if it persists, report with `actionId` |
| `VENDOR_UNSUPPORTED` | AutoCount does not apply this edit yet: SPO row unlink (and any switch a deployment turns off). Refused before anything is sent | Show 'not supported by AutoCount yet' |
| `ROW_HAS_OTHER_TRANSFER` | Unlink or link: the PO row was transferred from another document type (not an SO) | Nothing to do here; handle it in AutoCount |
| `SO_LOCATION_AMBIGUOUS` | Relocate: two equally recent synced copies of the SO disagree on the row's location | Re-run the doc sync, then retry |
| `ROW_ALREADY_AT_LOCATION` | Relocate: the row is already at its SO row's location | Nothing to do |
| `DOC_KIND_MISMATCH` | A PO key sent to the SPO route, or an SPO key sent to a PO route | Use the right route |
| `DOC_CANCELLED` | The PO, SPO or SO is cancelled | Show it as cancelled; no action |
| `ROW_NOT_FOUND` | No row with that `DtlKey` on the document | Refresh and re-pick |
| `ROW_ALREADY_LINKED` | The PO row already links to an SO row | Unlink first, then link |
| `ROW_NOT_LINKED` | The row to unlink has no link | Treat as already unlinked; refresh |
| `ROW_ON_SPO` | An active SPO row points at this PO row | Unlink the SPO row first (`/spo-links/unlink`), then retry |
| `ITEM_MISMATCH` | PO row and SO row have different items | Do not offer this pair |
| `UOM_MISMATCH` | Different units of measure | Do not offer this pair |
| `QTY_INVALID` | `qty` is zero or negative, above 1,000,000,000, or has more than 8 decimal places (checked before AutoCount is read) | Fix the input |
| `QTY_ABOVE_FREE` | `qty` is above the PO row qty | Lower `qty` |
| `ROW_RECEIVED` | The PO row has goods received against it (the whole row, or any receipt when the partial-receipt split is off). A PARTLY received row is not refused: it is cut to the received quantity at its own location and the open remainder is linked and moved (owner ruling Q2). `message` is a plain reason to show as is (plan 64; on every route that can refuse `ROW_RECEIVED`) | Show `message` and "Try again" |
| `IDEMPOTENCY_CONFLICT` | The `Idempotency-Key` was used for a different body or route and its first call did not release it | Use a new key for a new change |
| `OPERATION_IN_PROGRESS` | The first call under this key is still running | Wait, then resend the same call |
| `QTY_ABOVE_OUTSTANDING` | `qty` is above what is still unlinked on the SO row | Lower `qty`, or unlink another PO row first |
| `ROW_NEEDS_ATTENTION` | Unlink, relink or delete line on a PO row that an unresolved link operation covers (its source row, or a new row linked to one of its SO rows); plan 71: a batch link on a PO row whose earlier batch link still has a shipping purchase order row to carry along, or another shipping purchase order row linked, moved or relinked onto the new PO row that row is still to follow onto; nothing written | Resume that operation (`POST /write-operations/{id}/resume`); hide the action on this code |
| `FOC_ON_ROW` | A write that would remove a PO row that has a free quantity (AutoCount's API cannot write it on another row): a link taking the whole row (`po-links`: refused; `po-links/batch`: the line is skipped and named in `skipped`), and an unlink or relink of such a row (`po-links/unlink`, `po-links/relink`: refused). Nothing written | Link a smaller quantity, or handle the row in AutoCount |
| `ALL_LINKS_SKIPPED` | `po-links/batch`: every line failed its own check, so nothing was linked; `skipped` names each line and its code | Fix the lines and resend (same key is fine) |

**Split link is two writes.** (A single part-row link on `po-links`; the batch, whole-row link and relink end
`needs_attention` `RESTORE_NOT_LANDED` instead, section 4.1a.) Linking a quantity below the PO row edits the
row down and adds a new linked row. AutoCount stores that new row at its default location (HQ) with unit
price 0, no delivery date and no discount, whatever the first write sent (db3, 4 to 16 Nov). The server
then sends a second write on the new row only, with the restore values of section 4.1 (the SO row's
location, the old PO row's unit price, the SO ROW's delivery date, a percentage discount, the note), and
reads the document back. The call answers `done` once the link and those values are verified. If only the
location did not land, it still answers `done` (200) with `errorCode` `LOCATION_NOT_MOVED`: the link
stands, the row sits at the default location, and the CRM should offer "Move location" (the relocate
route above). If the unit price, delivery date or discount did not land or could not be verified (second write
failed, skipped at the deadline, ignored, or written but not read back before the deadline), it answers `mismatch` (502) with `errorCode` `ROW_VALUES_NOT_KEPT`: the link
stands but the new row is mispriced; show "needs review" and fix the row in AutoCount. The second
write is read back and, when a timeout left it unsaved, resent up to `autocount_write_timeout_retries` times
(see `ss-autocount-timeout-readback.md`).

`DEADLINE_EXCEEDED`: an action has an overall time budget (under 5 minutes). Past it before any write was
sent the call is refused `409 DEADLINE_EXCEEDED` (nothing changed); past it after a write was sent it
answers `202 pending_verification` with the same code, and no further call is made. `done` may
carry `errorCode` `LOCATION_NOT_MOVED` (section above).

`INTERNAL_ERROR` (202) means an unexpected server fault after the action started: the write may or
may not have happened, so treat it like any other `pending_verification` and check the document.

Note `DOC_NOT_FOUND`, `DOC_AMBIGUOUS` and `READ_FAILED` appear in both places by design: before
the write they come back as `refused` 409; after the write (the verification read) as
`pending_verification` 202.

### What the CRM shows and does per outcome

- **`done`**: show success; replace the stored document with `document`; the shared-service side
  has already staged it and pushed it once, so no extra pull is needed.
- **`pending_verification`**: show "link status unconfirmed". **Do not retry the link and do not
  send it again.** Wait, re-read the PO (a fresh pull, or the next doc sync) and decide from what
  AutoCount now holds. A repeat could double-link or split a second row.
- **`mismatch`**: show an error and "needs review"; do not retry. Re-read the document; the
  support team uses `actionId`.
- **`vendor_error`**: show the failure; nothing was assumed written, a retry is safe after the
  user re-checks the inputs.
- **`refused` 409**: show the plain reason from the table and the CRM action; nothing changed.
- **`refused` 403** (`WRITE_DISABLED`, `WRITE_NOT_ALLOWED`): hide or disable the link action for
  that company.

## 6. Errors outside the outcome body

Auth, scope, company and parse failures use the pull gateway's flat body, no `outcome`:

```json
{ "code": "SCOPE_REQUIRED", "message": "This key is not allowed to write.",
  "companyCode": "SRT", "entity": null }
```

| Status | code | Meaning |
|---|---|---|
| 401 | `INVALID_API_KEY` | Missing, malformed, unknown or revoked key |
| 403 | `SCOPE_REQUIRED` | Key lacks `write_back` (write routes) or `pull` (read routes) |
| 403 | `SERVICE_NOT_ENABLED` | Module not enabled for the tenant |
| 403 | `COMPANY_NOT_ALLOWED` | Section 3 |
| 404 | `UNKNOWN_COMPANY` | Section 3 |
| 409 | `AMBIGUOUS_COMPANY` | Section 3 |
| 413 | `PAYLOAD_TOO_LARGE` | Body over the cap |
| 422 | `INVALID_REQUEST` | Missing `companyCode`, not a JSON object, a key not an integer in 1..9223372036854775807, `qty` not a number |
| 429 | `TOO_MANY_REQUESTS` | `Retry-After` seconds |
| 500 | (internal error body) | Unexpected failure; no write is assumed |

Tell the two 403 shapes apart by the body: a flat body has `code`; a write refusal has `outcome`.

## 7. Rules for the caller

- **One action per document at a time.** The server refuses a second write on a document while one
  is open (`DOC_BUSY`). The CRM should serialise its own calls per PO (and per SPO) and wait for each
  answer before the next. Linking two rows of one PO means two sequential calls.
- **Quantities are exact decimals.** Send `qty` as a JSON number with as many places as the item
  needs; do not round or convert through a float on your side.
- **Send `expectedLastModified`** whenever the CRM shows a document the user has been looking at,
  so an edit made in AutoCount in the meantime is caught (`DOC_STALE`) instead of overwritten.
- **Resend rule** (section 4.0): reuse the same `Idempotency-Key` to resend after a `refused` or
  `VENDOR_REFUSED` answer (the key is free again) and to reconcile a `pending_verification`; use a new key
  only for a deliberately new change.
- **Linking one PO row to many SO rows** = one `po-links/batch` call, not N sequential `po-links` calls.
- **Relink** = `po-links/relink` (plan 57 contract): one replace PUT, then the move. Plan 70: takes the
  same optional `location` as `po-links`.
- **Where the linked row lands** (plan 70): the CRM decides. Send `location` (per link on the batch routes)
  for a row linked from an Order Inquiry row; leave it out for today's SO row location.
- **Rows on a shipping PO:** a PO row that an SPO row points at cannot be linked or unlinked until
  that SPO row is unlinked (`ROW_ON_SPO`).

## 8. Examples (test book, real document numbers)

PO `202602-S0007` (DocKey 12008) has row 12009 (item `SRTKS7090`, qty 1) and row 12017 (item
`SRTKT38SS`, qty 10). SO `SO389293` (DocKey 11988) has row 11990 (item `SRTKS7090`, qty 10) and
row 11989 (item `SRTKT38SS`).

Link the whole 12009 row to SO row 11990 (qty equals the row qty):

```json
POST /api/v1/autocount/po-links
{ "companyCode": "SRT", "poDocKey": 12008, "poDtlKey": 12009,
  "soDocKey": 11988, "soDtlKey": 11990, "qty": 1 }
```
```json
200 { "actionId": "c1a0...", "outcome": "done", "errorCode": null, "document": { "...": "row 12009 gone, a new linked row" } }
```

Link 4 of the 10 on row 12017 (split): row 12017 keeps 6 unlinked, a new row carries 4 linked to 11989.

```json
POST /api/v1/autocount/po-links
{ "companyCode": "SRT", "poDocKey": 12008, "poDtlKey": 12017,
  "soDocKey": 11988, "soDtlKey": 11989, "qty": 4 }
```

Wrong pair (row 12017 is `SRTKT38SS`, SO row 11990 is `SRTKS7090`):

```json
409 { "actionId": "9b2e...", "outcome": "refused", "errorCode": "ITEM_MISMATCH", "document": null }
```

Stale edit:

```json
409 { "actionId": "4d7c...", "outcome": "refused", "errorCode": "DOC_STALE", "document": null }
```

Unconfirmed write (timeout after sending):

```json
202 { "actionId": "7f31...", "outcome": "pending_verification", "errorCode": "WRITE_TIMEOUT", "document": null }
```

Row still on a shipping PO:

```json
409 { "actionId": "e08a...", "outcome": "refused", "errorCode": "ROW_ON_SPO", "document": null }
```

Pull-only key:

```json
403 { "code": "SCOPE_REQUIRED", "message": "This key is not allowed to write.", "companyCode": "SRT", "entity": null }
```
