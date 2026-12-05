# UAC: SS-AR-KNOCKOFFS - AutoCount knock-off feed (`ar_knockoffs`)

Plan: `ss-ar-knockoffs.md`. CRM plan of record: sorento-crm `documentation/plans/sales/PLAN-incentive-scheme-rules-05dec.md`
(Build slices, Slice 2), CRM UAC AC-3.F1..F4 (the CRM half). Figures and codes invented.

## Contract (C)
- AC-KO-C1 [T] The contract section `ar_knockoffs` sits beside 2.10 in `32-autocount-billing-feed-contract.md` (section 14a)
  and in `documentation/engineering/autocount-doc-feeds.md` section 13: door, gate, record shape, rules.
- AC-KO-C2 [BE] The entity pushes only when the CRM advertises `ar_knockoffs` in `entities` AND contract >= 2.17
  (`ContractVersion(2, 17)`); a 2.16 CRM, or 2.17 without the entity, gets nothing (logging fallback refused, rows stay
  STAGED with `CONTRACT_GATE`).
- AC-KO-C3 [BE] The push goes to `POST /api/v1/external/ingest/ar_knockoffs` with `{companyCode, records}` (no `book`).
  There is no deletions door: the entity is in `NO_DELETION_ENTITY_TYPES`.

## Record (R)
- AC-KO-R1 [BE] One record per AR invoice or AR debit note that matches exactly one billing document by `DocNo` +
  `DebtorCode` (one-to-one both ways, the 2.10 rule; an AR invoice that also matches a cash sale is left out).
  Its `source_ref` is that billing document's own 2.6 ref `{database}:{IV|DN}:{DocKey}`; cash sales never
  carry knock-offs.
- AC-KO-R2 [BE] The record is exactly `{source_ref, as_of, gross_total, outstanding, cancelled, knockoffs[]}`
  (CRM contract 2.17 + crew ruling s4); `outstanding` is the AR document's own `Outstanding` (a NULL is a named
  error, never paid) and `cancelled` its `Cancelled = 'T'`;
  `gross_total` is the AR document's `NetTotal` (the gross total AutoCount knocks off against); `as_of` is the read time in MYT (`+08:00`), stamped at mapping time,
  never a SQL column; every key is sent every time; money is a JSON number.
- AC-KO-R3 [BE] `knockoffs[]` holds one row per paying document: `{kind, doc_no, date, amount}`; `kind` is `payment`
  (`ARPaymentKnockOff` + `ARPayment`) or `credit_note` (`ARCNKnockOff` + `ARCN`); `date` is the PAYING document's own
  `DocDate` (the date of the payment or the credit note); `amount` is the sum of that paying document's
  knock-off rows onto this document (payment rows `Amount + DiscountAmt`, a NULL counted as 0; credit note rows
  `Amount`); a non-positive sum is left out.
- AC-KO-R4 [BE] Example: invoice RM 2,000 with a payment RM 1,200 on 10/03 and a credit note RM 800 on 15/04 sends
  `gross_total: 2000` and both rows; with only the payment it sends one row; with none it sends `knockoffs: []`.
- AC-KO-R5 [BE] A cancelled or draft (`DocStatus` `D`) paying document's knock-offs are left out; a cancelled AR
  document is sent with `cancelled: true` (crew ruling s4).
- AC-KO-R7 [BE] A document settled outside the knock-off tables (Outstanding 0, knock-offs below `gross_total`)
  sends `outstanding: 0` with the knock-offs it has.
- AC-KO-R6 [BE] A knock-off row whose type is anything other than `RI` (invoice) / `RD` (debit note) never attaches to a
  document.

## Change and backfill (S)
- AC-KO-S1 [BE] Sent on change: the watermark is the later of the AR document's `LastModified` and its paying documents'
  latest `LastModified`, so a new payment re-sends the document.
- AC-KO-S2 [BE] A fingerprint sweep (knock-off count, sum, latest paying `LastModified`, total, outstanding,
  cancelled) re-sends a document whose
  knock-offs changed without any `LastModified` moving (a deleted payment), so a reversed payment re-sends the shorter list.
- AC-KO-S3 [BE] Every document from the `from_date` floor (2026-01-01, the earliest open target window, operator-editable)
  is in scope; the first run of a task is the one-off history backfill through the regular paged run, oldest first;
  re-running is safe (same refs, `as_of` stale guard on the CRM).
- AC-KO-S4 [BE] Never writes to AutoCount: every query is a SELECT (the `sql_db` read-only path).
- AC-KO-S5 [BE] Runs like the AR outstanding snapshot: hourly incremental + the daily reconcile, never on the
  seconds-cadence docs queue.
- AC-KO-S6 [BE] Pushed after the billing documents: `sweep_order_key` puts `ar_knockoffs` after every billing
  entity (the CRM skips a knock-off whose document it does not hold yet).

## Registration (G)
- AC-KO-G1 [BE] `ar_knockoffs` is a document entity registered in every catalogue the AR snapshot is (ETL entity list,
  mapping profile, canonical model, preset, prerequisites, contract banner, push-refuses-fallback).
- AC-KO-G2 [FE] The task list shows it as "AR knock-offs"; the frontend entity lists match the backend (parity test).
- AC-KO-G3 [BE] No existing task, row or company changes (new entity only; nothing to backfill).
