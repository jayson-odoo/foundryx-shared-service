# UAC: AR-DOCS-FEED-SS - AutoCount receivable documents feed (`ar_documents`, contract 2.26)

One feed of every receivable document and what each payment paid. Read only on AutoCount. No screen here. The CRM
holds the contract of record; if this file and it differ, the CRM wins. Everything not stated is the `ar_knockoffs`
feed's (`../sprint-5/ss-ar-knockoffs-acceptance-criteria.md`). Figures and codes invented.

## Door and gate
- AC-AD-01 [BE] Pushed to `POST /api/v1/external/ingest/ar_documents` as `{companyCode, records}`. No read door, no
  deletions door: a cancelled document is resent.
- AC-AD-02 [BE] Pushed only when the CRM answers 2.26 or later AND lists `ar_documents`. At 2.25, or an unknown version,
  nothing is sent and every row stays STAGED with `CONTRACT_GATE` (the logging fallback is refused).
- AC-AD-03 [BE] Order of one tick: billing documents, then `ar_documents`. Inside the feed: receipts and refunds first.

## Record
- AC-AD-10 [BE] Exactly `{source_ref, kind, doc_no, doc_date, debtor_code, description, cancelled, debit, credit,
  unapplied, source_modified_at, as_of, payments[], matches[]}`; every key every time.
- AC-AD-11 [BE] One record per invoice, debit note, credit note, receipt, refund and contra. Any other kind fails the record.
- AC-AD-12 [BE] An invoice, cash sale, debit note or credit note carries the ref its billing push uses.
- AC-AD-13 [BE] A cancelled document is sent with `cancelled: true`, never left out.
- AC-AD-14 [BE] `payments[]` (receipt and refund only): one per payment line; a returned cheque keeps its line with
  `returned: true` and its date.
- AC-AD-15 [BE] `matches[]` is the whole list each time; `cash` and `discount` are two figures, never added.
- AC-AD-16 [BE] `target_agent_code` is the salesperson ON the paid document, also when the customer's default differs.
- AC-AD-17 [BE] A debit note paid by a receipt is a match like an invoice.
- AC-AD-18 [BE] An opening balance goes out as its receivable row, under its own number (`RI` / `RC` ref). AutoCount marks
  none, so nothing detects one, and an account may have several.

## Named failures (that record only, the rest of the batch goes)
- AC-AD-20 [BE] A match with a discount other than 0.
- AC-AD-21 [BE] Some payment lines returned and the receipt's amount is not the sum of the lines not returned.
- AC-AD-22 [BE] Cash matched above the receipt's money by more than 0.01.
- AC-AD-23 [BE] A receipt match with cash below 0; a description over 2,000 characters.

- AC-AD-24 [BE] A match on a document in another currency; a match whose paid document AutoCount does not hold.

## Scope and change
- AC-AD-30 [BE] Everything from 1 July 2024 by document date, plus older documents still open on that day; nothing else older.
- AC-AD-31 [BE] A new match alone resends the document; so does a match removed; so does a returned mark.
- AC-AD-32 [BE] The sync result names the count of cash sales in the period (their payment is in no receivable table); a
  cancelled one is not counted.
- AC-AD-33 [BE] Every query is one SELECT, and runs per connected book.
