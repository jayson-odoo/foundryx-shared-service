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
  (IV or CS) and `ARDN` row that matches exactly one billing document by `DocNo` + `DebtorCode`, one-to-one both ways
  (the 2.10 `_ar_match` / `_ar_side_hits` helpers, reused). The key column `DocRef` is `IV:88213` / `CS:..` /
  `DN:..`; `flat_source_ref` turns it into the 2.6 ref `{database}:{IV|CS|DN}:{DocKey}` (validated type, numeric key),
  so the staged row, the row hash and the wire share one string. A string key is why the fingerprint fast window does
  not apply (`_fast_window_applies` wants `DocKey`): the full sweep runs on its interval, exactly like the AR snapshot.
- **D3 The lines are the paying documents.** `ARPaymentKnockOff` -> `ARPayment` (`kind = payment`) and
  `ARCNKnockOff` -> `ARCN` (`kind = credit_note`), knock-off type `RI` onto `ARInvoice`, `RD` onto `ARDN`
  (REF section 4). Grouped per paying document: `doc_no`, `date` = the paying document's own `DocDate` (owner Q2: the
  payment's or the credit note's date), `amount` = SUM of its knock-off rows onto this document. A cancelled paying
  document is left out. The line query resolves the header's `DocRef` back to its one AR row by parsing `:doc_key`
  (seekable on the billing table's DocKey, never a whole-table pass per document).
- **D4 `total` = the AR row's `NetTotal`**, the gross amount AutoCount knocks off against (CRM plan: "so tax never makes
  a paid invoice look part-paid"). Document currency, like the knock-off amounts.
- **D5 Change detection.** Knock-off tables carry no `LastModified` (REF). Watermark `LastModified` = the later of the AR
  row's and its paying documents' latest `LastModified` (a new or edited payment re-sends). The fingerprint sweep
  (`KoCount`, `KoAmount`, `KoModified`, `Total`) catches a deleted payment, which moves no `LastModified`. A NULL
  `LastModified` reads as the 2.10 floor date.
- **D6 Backfill = the first run.** `doc_date_column = DocDate` (the AR document's date), `from_date = 2023-01-01`
  (the billing presets' floor, so every billing document the CRM holds can get a Paid on; operator-editable). The
  task's first run pages the whole history through the regular paged run; re-running is safe.
- **D7 Gate `ContractVersion(2, 17)` + `ar_knockoffs` advertised** (the CRM is at 2.16 on main, 5 Dec). In
  `PUSH_REFUSES_LOGGING_FALLBACK` (a row marked pushed by the fallback would never be offered again). One constant if
  the CRM lane picks another number. No deletions door (`NO_DELETION_ENTITY_TYPES`): a document whose last knock-off
  vanished re-sends `knockoffs: []`, which clears Paid on.
- **D8 Scheduling like the AR snapshot.** Hourly incremental + daily reconcile; never the seconds-cadence docs queue
  (`AR_SNAPSHOT_ENTITY_TYPES` replaces the four `!= ENTITY_AR_OUTSTANDING` checks).

## Open (needs the live book, crew data request on the PR)
REF marks the knock-off columns third-party sourced ([C-3p]); the preset text is operator-editable per task. To confirm:
columns of `ARPayment` / `ARPaymentKnockOff` / `ARCNKnockOff`, `KnockOffDocType` values, whether a cancelled payment keeps
its knock-off rows. db3 has no SQL route and hapi exposes no knock-off endpoint (crew-ask on the PR).

## Tests (red first)
`tests/test_autocount_ar_knockoffs.py`: gate (2.16 shut, 2.17 open, entity advertised), registration in every catalogue,
identity (`IV:88213` -> `{db}:IV:88213`, bad type / non-numeric key / no database = named errors), preset SQL shape
(read-only, tables, `RI`/`RD`, cancelled cuts, paying `DocDate`, grouping, `:doc_key` parse, fingerprint aliased `DocKey`),
mapping a fake row to the exact wire (AC-3.F1 / F4 shapes), empty list, `as_of` round trip, sink door, auto-push refusal.
