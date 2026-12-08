# SS-EINVOICE-LINK - MyInvois e-invoice fields on billing documents

Lane EINVOICE-LINK-SS. Partner: sorento-crm EINVOICE-LINK (spec `documentation/plans/finance/SS-PATCH-einvoice-link-07dec.md`).
If this note and the CRM spec differ, the CRM spec wins.

## Goal
Every IV / CS / CN / DN record pushed to `billing_documents` carries the AutoCount e-invoice header fields,
so the CRM can show the MyInvois link (validation link) on the billing document.

## Rules
- Additive header keys only, sent only when the CRM advertises the gating contract version (billing ingest is
  `extra="forbid"`). Below it the payload is byte-identical.
- A book whose header table lacks an e-invoice column (older AutoCount) must keep syncing: the column reads as
  null. Done in SQL with the outer-reference fallback (no dynamic SQL, no TRY_ functions).
- Stored stock header queries are rewritten by a module version bump + Alembic backfill (byte-identical to the
  frozen pre-lane preset only; a customised query is left alone with one WARNING), like 0056.
