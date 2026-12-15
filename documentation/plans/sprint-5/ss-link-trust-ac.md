# SS-LINK-TRUST-AC: "already linked" = what AutoCount shows

Lane kind: fix. Owner ruling 15 Dec ("Trust"), prior ruling 10 Dec ("our source of truth should be the AutoCount").

## Root cause

Every PO link run (one-row batch, document batch, split link) decided "already linked" from SS's own past
operation results: `OperationRepository.link_ties_on_doc` loaded the batch / detail answer of every past link
operation on that PO (`repository.py` `link_ties_on_doc`, called by `operations.py` `_ss_ties`). That read grows
with the PO's history, so a busy PO got slower on every press. AutoCount itself already holds the link: a PO row
reads back with `FromSODtlKey` = the SO row it is linked to (`operations.py` `_link_of`).

## Behaviour card (the rule)

One shared function, `_standing_links(doc)`, built from the fresh PO GET only:
`{(SO row key, qty): number of PO rows whose FromSODtlKey = that SO row with that Qty}`.

A link line asking for (SO row S, qty Q) is **already linked** when that count is above zero. Each skipped line
uses up one matching row (two identical lines in one press need two standing rows). Who made the link (SS or a
person in AutoCount) does not matter. No past operation result is read.

| Op kind | Before | After |
|---|---|---|
| `link_batch` (one PO row, many SO lines) | `_tie_stands`: an SS tie from the same origin row still standing | `_standing_links` on the fresh PO -> `ROW_ALREADY_LINKED` |
| `link_doc_batch` (many PO rows) | `_doc_links_on_po`: SS ties counted by (origin row, SO row) | `_standing_links` counted by (SO row, qty) -> `ALREADY_LINKED` |
| `split_link` | SS ties pre-check, then a read | the read it already makes (find_date + GET) -> `ROW_ALREADY_LINKED` |

## Case shapes

1. **Resend of the same press** (CRM re-check after a slow answer): the first press landed, PO now has a row
   FromSODtlKey=S Qty=Q. Resend asks (S, Q) -> skipped already linked, nothing written twice.
2. **Link made by hand in AutoCount**: a person linked S to the PO for Q. SS sees FromSODtlKey=S Qty=Q -> already
   linked (before: SS ignored it and linked again).
3. **Split row**: PO row 10 pcs, link 4 to S. AutoCount shows a new row FromSODtlKey=S Qty=4 and the rest row
   Qty=6 unlinked. Asking (S, 4) again -> already linked; asking (S, 2) -> linked (a different quantity).
4. **Two links of one SO line in one press**: (S, 3) from row A and (S, 3) from row B, nothing standing yet ->
   both linked (the count starts at zero for this press). Resend of that press: two standing rows -> both skipped.
5. **Unlinked in AutoCount**: the earlier link row was removed or unlinked by hand -> no standing row -> linked.

## Edge cases

- A run that died before writing (no snapshot) frees the PO through #428's dead-claim / beat path
  (`_Abandoned`, `never_applied_clause`); no change to the write path, snapshot-less rows only.
- Over-link guard (`_line_skip`, SO outstanding qty) is unchanged and still runs for every line not skipped.

## Coverage (every op kind using ties)

- [x] `link_batch` `_batch_locked` (operations.py) - shared `_standing_links`
- [x] `link_doc_batch` `_doc_batch_locked` resend skip (operations.py) - shared `_standing_links`
- [x] `split_link` `_split_link` pre-check (operations.py) - shared `_standing_links`
- [x] `link_ties_on_doc` removed from the link path (repository.py)
