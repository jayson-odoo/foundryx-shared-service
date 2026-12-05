# SS-AR-KNOCKOFFS - AutoCount knock-off feed (`ar_knockoffs`, contract beside 2.10)

Lane MOCHA-INC-S2-KNOCKOFF-SS, size L. UAC: `ss-ar-knockoffs-acceptance-criteria.md`. CRM plan of record: sorento-crm
`documentation/plans/sales/PLAN-incentive-scheme-rules-05dec.md` (Rule 3 step A, Build slices / Slice 2), owner rulings
5 Dec 09:40 (on the engine, no customisation) and 19:08 (Q2: paid by the close day from AutoCount payment dates, a CN
settlement is paid, part-paid only once full, a payment dated before its invoice counts).

The CRM derives ONE column, `billing_documents.paid_on`, from what this feed sends. The shared service only reads
AutoCount and sends the facts; it decides nothing about "paid".

## Decisions

- **D1 One more AR-style document entity, on the 2.10 pattern.** `ar_knockoffs` is a regular `sql_db` document task
  (preset in `presets.py`, mapping profile, canonical model, `SorentoSink` door), a sibling of `ar_outstanding`.
  No new engine, table, migration or screen. Read-only `SELECT`s only.
- **D2 One record per knocked-off document, keyed by its billing ref.** Header = every non-cancelled `ARInvoice`
  and `ARDN` row that matches exactly one billing document by `DocNo` + `DebtorCode`, one-to-one both ways (the 2.10
  `_ar_match` / `_ar_side_hits` helpers, reused); an `ARInvoice` that also matches a cash sale is left out (CRM
  contract 2.17: IV and DN only). The key column `DocRef` is `IV:88213` / `DN:..`; `flat_source_ref` turns it into
  the 2.6 ref `{database}:{IV|DN}:{DocKey}` (validated type, numeric key),
  so the staged row, the row hash and the wire share one string. A string key is why the fingerprint fast window does
  not apply (`_fast_window_applies` wants `DocKey`): the full sweep runs on its interval, exactly like the AR snapshot.
- **D3 The lines are the paying documents.** `ARPaymentKnockOff` -> `ARPayment` (`kind = payment`) and
  `ARCNKnockOff` -> `ARCN` (`kind = credit_note`), knock-off type `RI` onto `ARInvoice`, `RD` onto `ARDN`
  (REF section 4). Grouped per paying document: `doc_no`, `date` = the paying document's own `DocDate` (owner Q2: the
  payment's or the credit note's date), `amount` = SUM of its knock-off rows onto this document (payment rows
  `Amount + DiscountAmt`, credit note rows `Amount`, NULL = 0; a non-positive sum is dropped). A cancelled or draft
  (`DocStatus` `D`) paying document is left out (crew live-schema data s2). The line query resolves the header's `DocRef` back to its one AR row by parsing `:doc_key`
  (seekable on the billing table's DocKey, never a whole-table pass per document).
- **D4 `gross_total` = the AR row's `NetTotal`**, the gross amount AutoCount knocks off against (CRM plan: "so tax never makes
  a paid invoice look part-paid"). Document currency, like the knock-off amounts.
- **D5 Change detection.** Knock-off tables carry no `LastModified` (REF). Watermark `LastModified` = the later of the AR
  row's and its paying documents' latest `LastModified` (a new or edited payment re-sends). The fingerprint sweep
  (`KoCount`, `KoAmount`, `KoModified`, `NetTotal`) catches a deleted payment, which moves no `LastModified`. A NULL
  `LastModified` reads as the 2.10 floor date.
- **D6 Backfill = the first run.** `doc_date_column = DocDate` (the AR document's date), `from_date = 2026-01-01`
  (the earliest open target window, CRM contract 2.17; operator-editable). The
  task's first run pages the whole history through the regular paged run; re-running is safe.
- **D7 Gate `ContractVersion(2, 17)` + `ar_knockoffs` advertised** (the CRM is at 2.16 on main, 5 Dec). In
  `PUSH_REFUSES_LOGGING_FALLBACK` (a row marked pushed by the fallback would never be offered again). One constant if
  the CRM lane picks another number. No deletions door (`NO_DELETION_ENTITY_TYPES`): a document whose last knock-off
  vanished re-sends `knockoffs: []`, which clears Paid on.
- **D8 Scheduling like the AR snapshot.** Hourly incremental + daily reconcile; never the seconds-cadence docs queue
  (`AR_SNAPSHOT_ENTITY_TYPES` replaces the four `!= ENTITY_AR_OUTSTANDING` checks). Pushed after every billing
  document (`sweep_order_key` 2, after the notes' 1).
- **D10 Outstanding + Cancelled (crew ruling s4).** Fully paid = AutoCount `Outstanding` 0, not the knock-off sum
  (63 live-book documents settle outside the knock-off tables). Every record carries `outstanding` (the AR row's
  own, required, NULL = named error) and `cancelled`; a cancelled AR document is sent, flagged. Both feed the
  fingerprint. Names agreed: CRM contract 2.17 revision 2 (sorento-crm #3259), which
  no longer reads `gross_total` (still sent; unknown keys are dropped).
- **D9 Wire = the CRM contract record** `{source_ref, as_of, gross_total, outstanding, cancelled, knockoffs: [{kind, doc_no, date, amount}]}`
  (sorento-crm `CONTRACT-ar-knockoffs-feed.md`, PR #3259); `doc_no` stays a staging display field, never sent.

## Open (crew verifies read-only on the live book, ruling s1 (a))
Columns, `KnockOffDocType` values (`RI` / `RD`), cancelled payments (no knock-off rows) and duplicates (none) were
confirmed by the crew data (s2). Still to check on the live book: that `Amount + DiscountAmt` reproduces AutoCount's own
outstanding on a document with a non-zero `DiscountAmt` (live book s3: none exist; the rule is kept, ruling s4),
the preset's timing (s3: 23.2 s for 16915 rows from 2026-01-01, accepted), and whether a foreign-currency payment's
knock-off `Amount` is in the invoice's currency (review should-fix 3; the CRM now reads `outstanding`, so this no
longer decides `paid_on`).

## Tests (red first)
`tests/test_autocount_ar_knockoffs.py`: gate (2.16 shut, 2.17 open, entity advertised), registration in every catalogue,
identity (`IV:88213` -> `{db}:IV:88213`, bad type / non-numeric key / no database = named errors), preset SQL shape
(read-only, tables, `RI`/`RD`, cancelled cuts, paying `DocDate`, grouping, `:doc_key` parse, fingerprint aliased `DocKey`),
mapping a fake row to the exact wire (AC-3.F1 / F4 shapes), empty list, `as_of` round trip, sink door, auto-push refusal.
