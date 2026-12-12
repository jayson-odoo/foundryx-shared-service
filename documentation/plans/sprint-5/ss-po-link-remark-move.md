# PO-LINK-REMARK-SS - remark-only Link PO copies the whole PO row (`po-links/move`)

Lane PO-LINK-REMARK-SS (part 1 of 2; the CRM part is PO-LINK-REMARK-CRM). Lane kind: fix.

## Why
Owner, 8 Dec (prod): "Link PO (remark only)" on a received PO creates a row with no Description and no
S/O note. The CRM move (`_plan_move`, CRM `po_link_reserve.py`) lowers the row (`po_lower`) and adds a
bare row through the generic add-line door (`POST documents/purchase-orders/{doc}/lines`,
`routers/write_v1.py` add line, `LINE_FIELDS`), which never reads the source row and cannot carry a note.
A whole-row move is a Location PATCH that never writes the note. The direct link copies the row
(`operations.py` `_line_of`) and writes the note (`payloads.with_link_note`).

Owner ruling 8 Dec: the remark-only link must copy EVERY field of the base PO line like a direct link;
only the From SO link stays unset; the note goes in Further Description.
Crew decisions: delivery date = the SO line's, like the direct link (none when the SO line has none; amended 8 Dec, was the base PO row's own date); a whole-row move also writes the note.

## Rule (the operation)
`POST /api/v1/autocount/po-links/move` (operation layer, `Idempotency-Key` required, `X-API-Key`
with `write_back`), body:
`{ companyCode, poDocKey, poDtlKey, soDocKey, soDtlKey, qty, location, docDate?, soDocDate?, expectedLastModified? }`
- `soDocKey/soDtlKey` name the sales order row the note is about. The SO is read for the note text only
  (`payloads.so_link_values`); nothing is linked to it and its qty is not checked.
- `location` = the Location code the moved quantity goes to (required, exact code).
- take = `qty`. open = row Qty minus received.
1. take == row Qty and nothing received = whole row: ONE replace PUT (`primitives.replace_line`, the row
   "D" + its copy). The copy carries the new Location and FD = source FD + note. `replacedLines` [[old, new]].
2. otherwise (part of an open row, or a partly received row): cut the row to Qty - take (`edit_doc`),
   then add the copy with Qty = take (`add_line`). `replacedLines` [].
3. The copy (both cases) = every field of the source row as read (`ROW_KEYS` minus DtlKey, plus
   `YourPONo`): Description, Desc2, ProjNo, UOM, UserUOM, UnitPrice, TaxCode, Discount (the direct
   link's `link_discount` rule on a part), DeliveryDate = the SO line's, like the direct link, `FullTransferOption/List`
   normal-row values; `FromDocType/FromDocNo/FromDocDtlKey` blank; Location = `location`;
   FurtherDescription = source FD + the S/O note (`payloads.append_note`, the plan 73 D4 order).
4. After the write, the existing move step (`_link_move` with no SO link = `_move`) puts Location / price
   / date back if the read-back differs (warnings `LOCATION_NOT_MOVED` / `ROW_VALUES_NOT_KEPT`, never a
   failure), as for every other operation.
5. Refusals (nothing sent): `QTY_INVALID` (422), `ROW_NOT_FOUND`, `DOC_CANCELLED`, `ROW_ALREADY_LINKED`
   (the CRM moves only unlinked rows), `ROW_ON_SPO`, `QTY_ABOVE_OPEN` (take above open; new code, plain
   message), `NO_CHANGE` (the row is already at `location` and take == row Qty), `FOC_ON_ROW` (whole row
   carrying FOC, the existing rule), `ITEM_MISMATCH` (SO row item differs), plus the common ones
   (`DOC_CHANGED`, `AUTOCOUNT_DB_UNREAD`, vendor codes).
6. Answer: the `po-links` operation answer (`operationId`, `outcome`, `docKey`, `docNo`, `replacedLines`,
   `warnings`, `message`) plus `detail` = the new PO row as read back (`DtlKey`, `Location`, `Qty`).
   Resume / get / close-superseded work as for every operation.
7. Direct link behaviour is unchanged (no direct-link test changes).

## UDF columns (crew decision 8 Dec: out of scope, follow-up item)
db3 probe 8 Dec: hapi PO rows carry no `UDF_*` key (41 keys), so the source row's UDFs are not readable
through hapi; the write builder sends only `LINE_KEYS` (`payloads.py:820`). Copying UDFs needs a PODTL
read from the AutoCount DB and proof that hapi writes `UDF_*`; there is no db3 SQL connection to prove it.
Crew decision (a), 8 Dec: ship this rule now; UDF copy is a follow-up item (PODTL UDF read + proof hapi PUT accepts `UDF_*` before any build). The PR body states the gap.

## Acceptance
- AC-1 [T] part move on an open row: cut PUT sets the row Qty to Qty - take; the added row carries every
  source ROW_KEYS value (Description, Desc2, ProjNo, UOM, UserUOM, UnitPrice, TaxCode) and DeliveryDate =
  the SO line's + YourPONo, no From*, Location = `location`, FD = source FD + note.
- AC-2 [T] partly received row: same as AC-1 (cut to Qty - take, take <= open).
- AC-3 [T] whole row: one replace PUT [old "D", copy] with the note in FD; `replacedLines` [[old, new]].
- AC-4 [T] refusals of section 5, nothing sent; take above open = `QTY_ABOVE_OPEN`.
- AC-5 [T] route: body validation, `Idempotency-Key` required, same key = same answer, call logged.
- AC-6 [T] existing direct-link tests unchanged and green.
- AC-7 [db3] through hapi on db3 only: a remark-only move on a received-shaped row and a direct link
  split on the same PO; GET shows the moved row's Description, TaxCode, FD note equal to the direct
  link's split row; from-SO blank on the moved row.
- AC-8 [doc] contract `57-autocount-write-qtso-contract.md` section 3.4 + change log carry the route.
