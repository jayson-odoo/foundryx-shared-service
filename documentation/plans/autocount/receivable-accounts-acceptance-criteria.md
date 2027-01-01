# UAC: SS-RECEIVABLE-FEED - whole-account receivable feed (`receivable_accounts`) and the statement read door

The CRM's Debtor statement page fills from one record per AutoCount customer account. The CRM holds the contract of
record (`CONTRACT-receivable-accounts-feed.md`, `SS-PATCH-debtor-statement-22dec.md`); if this file and it differ, the CRM
wins. Read only on AutoCount. No new screen. All figures and codes here are made up.

## Gate and door
- AC-RA-01 Pushed to `POST /api/v1/external/ingest/receivable_accounts` as `{companyCode, records}`, only to a CRM that answers
  2.27 or later AND lists `receivable_accounts`. Otherwise nothing is sent and every row stays waiting (`CONTRACT_GATE`).
- AC-RA-02 At most 50 accounts and about 5,000 lines in one push; a heavier single account goes alone.
- AC-RA-03 No deletions door: an account is resent, never deleted.

## Record
- AC-RA-10 `source_ref` is `{database}:debtor:{AutoKey}`: a renamed code updates the same account.
- AC-RA-11 Six types: invoice, debit note, refund (plus), credit note, receipt, contra (minus). Each from its own table and amount.
- AC-RA-12 Cancelled and draft documents are left out, and so is every match with such a document on either side.
- AC-RA-13 A cash sale invoice is left out; a match to it stays. A blank or null source type stays.
- AC-RA-14 Discounts are kept, beside the amount, never added to it.
- AC-RA-15 An older document (before 1 July 2024) is sent when it was still open the day before, or has a match with a side since then. Its
  amount is what was open that day.
- AC-RA-16 `opening_balance` is summed by AutoCount from the ledger, apart from the documents listed, so the CRM's check compares two ways.
- AC-RA-17 A match is sent when a side is dated since the start, or a side's document is gone (null date).
- AC-RA-18 `target_number` and `target_salesperson_code` are the paid document's own, never the customer's.
- AC-RA-19 Every cheque number and every returned cheque of a receipt, in a fixed order.
- AC-RA-20 Money is text with two decimals; lists are always sent.
- AC-RA-21 The post code is the last address line, in the feed and the read door alike, unless a line already has it.

## When
- AC-RA-30 First load: every account with a document since the start or an opening balance other than zero.
- AC-RA-31 Any change on an account resends it, a match made or removed included, although no document date moves. Checked every run.
- AC-RA-32 An account with nothing left, or deleted in AutoCount, is sent once more, empty, opening balance zero.
- AC-RA-33 An account that failed here or at the CRM goes again in the next run. One bad account never stops the others.
- AC-RA-34 A finished run ends with one `receivable_syncs` record, also when nothing changed. A run cut short, or with anything failed or
  still waiting, does not send it.

## Read door (`POST /api/v1/autocount/debtor-statements/read`)
- AC-RA-40 Same key, company list and rate limit as the snapshot routes, checked before any SQL.
- AC-RA-41 The same reads as the feed, up to the statement date; receipts have no upper day; no date limit on matches.
- AC-RA-42 `companyCode` is that of the book read. An unknown code answers `found: false`.
- AC-RA-43 Over 20,000 rows: 413 `ROW_LIMIT`, no partial list. Bad request: 422 `VALIDATION`. Source down: `SOURCE_UNREACHABLE`; over 20 s:
  `SOURCE_TIMEOUT` (both leave as 503, `app/edge_status.py`).
- AC-RA-44 No log line and no error holds a code, a name, a number, an amount or SQL.

## Live, by crew (this lane has no AutoCount access)
- AC-RA-50 The columns below exist in the live books.
- AC-RA-51 Every account's opening balance adds up in a CRM dev copy (no `errors.opening_balance`).
- AC-RA-52 Five accounts match AutoCount's own statement to the cent.
