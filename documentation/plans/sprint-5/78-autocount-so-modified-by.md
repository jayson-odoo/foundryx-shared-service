# 78 - AutoCount SO `modified_by` (Stock Debt "Changed by")

Lane SS-SO-MODIFIED-BY (Shared Service half of CRM STOCK-DEBT-CHANGED-BY-CS).

## Goal

The SO feed sends `modified_by` = AutoCount `SO.LastModifiedUserID`, else
`SO.CreatedUserID`, else null, so the CRM Stock Debt "Changed by" shows
"<AutoCount user id> (AutoCount)" instead of "Sync".

## Change (additive)

1. SO header preset query selects `h.LastModifiedUserID` and `h.CreatedUserID`.
2. `modified_by` on `CanonicalSalesOrder`: first non-blank of the two (trimmed), else null.
3. Sent only when the CRM advertises the contract version that accepts it
   (CRM ingest is `extra="forbid"`).
4. Existing tasks: stored stock header queries are rewritten (byte-identical
   rule), customised ones left alone with one warning.

## Acceptance

* AC-78-01 [T] SO preset header query selects both user-id columns.
* AC-78-02 [T] mapping emits `modified_by` from LastModifiedUserID; falls back
  to CreatedUserID; null when both blank.
* AC-78-03 [T] below the gate the SO payload is byte-identical to today; at or
  above it the payload carries `modified_by`.
* AC-78-04 [T] backfill rewrites a stock stored header query, is idempotent,
  leaves a customised query alone.
