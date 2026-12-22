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

- Partial resend (review finding): re-sending ONLY the not-sent line of two identical lines (same SO row, same
  qty, different PO rows) finds the first one standing and skips it. Crew ruling s1 (option a). Callers re-send
  the whole request (the CRM fallback does); documented in `documentation/engineering/autocount-write-back.md`.
- A whole-row `link_row` never used the ties rule and keeps its own guard: its resend finds its row gone.
- AutoCount rounding a Qty to fewer places than asked would not match (same as the old rule).

## Dead run frees the PO (goal 2, confirmed, not shortened)

- A run that failed before its snapshot is parked `pending_verification` with no snapshot / step / action
  (`repository.py` `never_applied_clause`) and is freed at once; a silent `in_progress` one after
  `DEAD_CLAIM_SECONDS` = 240 s (`repository.py:46`), the longest silent stretch of a live run (one AutoCount
  call: 90 s gate + 90 s timeout) plus a minute.
- Every new press settles dead rows on its PO before it claims (`operations.py:561`, also `:542`, `:597`), and the
  beat sweep does it system-wide (`app/workflow_engine/worker.py:822`). Only snapshot-less rows are touched, and a
  late live run stops at its conditional snapshot store, so there is no double write.
- Not shortened: below 240 s a slow but live run would be settled and re-run by the CRM fallback for nothing.
  This lane also removes the history read from the pre-snapshot phase, so that phase is shorter now.
- Over-link guard (`_line_skip`, SO outstanding qty) is unchanged and still runs for every line not skipped.

## Coverage (every op kind that used ties)

- [x] `link_batch` `_batch_locked`: `operations.py:1957-1961` -> `payloads.standing_links` / `take_standing_link`
- [x] `link_doc_batch` `_doc_batch_locked` resend skip: `operations.py:2534`, `:2549-2552` -> same function
- [x] `split_link` `_split_link`: `operations.py:2834-2836` sets `refuse_standing_link`; judged in
      `service.py:767-770` (`_build`) on the link's own fresh PO read -> same function, no extra GET
- [x] removed: `OperationRepository.link_ties_on_doc` (repository.py), `_ss_ties` / `_tie_stands` /
      `_doc_links_on_po` / `_ties_memo` (operations.py)
- [x] the shared rule: `payloads.py:1422` `standing_links`, `payloads.py:1442` `take_standing_link`
- [-] `link_row` whole row: never used ties; unchanged (its resend finds its row gone)

## Proof

- Red-first: `tests/test_autocount_link_trust_ac.py`, 9 of 12 red on main 718bcadd.
- Kill tests (each mutation turns tests red): never already linked (8 red), no use-up (2), qty ignored (2),
  split not wired (2).
- 300-row PO with 100 past link ops (each 300 lines), one `link_doc_batch` of 3 lines, in-sandbox fake vendor:

  | | main 718bcadd | this branch |
  |---|---|---|
  | time (untraced) | 272 ms | 195 ms |
  | time (tracemalloc on) | 1.41-1.50 s | 1.11-1.14 s |
  | memory peak | 15.9 MB | 6.1 MB |
  | past-results reads | 1 (grows with history) | 0 |

- db3 (test AutoCount): runner suites `batch` and `bulk` (B04 / B06 / B11 / F02 updated to quantities no earlier
  case linked) via crew; never live AutoCount.
