# 19 - AutoCount Sales Order write for till orders (behaviour card)

Lane `SS-AUTOCOUNT-SO-WRITE`. Follow-on to EcoHub Q4: till + CRM first, AutoCount SO later through
this slice. Builds on plan 13 slice 4 (writes) and AC-13-32 / AC-13-33 / AC-13-39. Backend only - no
screen changes in this slice. Example values below are made up (public repo).

## Who and why

The CRM (a later lane) calls this for every till order since go-live. One till order = one AutoCount
Sales Order, never two, however many times the CRM retries.

## Rules

1. **One SO per till order number.** The till order number (`EW...`) is the key. It is written into
   the SO header's `Ref` field (AutoCount's external-reference field) and recorded in our own ledger
   table `app_autocount.ac_so_write`, one row per (tenant, company, till order number).
2. **Idempotency is ours.** AutoCount has no request id / external id / request-status endpoint
   (plan 13 §4, AC-13-32). Create looks at the ledger first:
   - already created -> return that SO (`existing`), no AutoCount write;
   - never tried -> write it;
   - tried but the result is unknown (timeout, relay error, process killed mid-call) -> **read
     AutoCount back first** (SOs created since the first attempt, matched on `Ref`), and only write
     when it is truly absent. Found -> recorded as created (`recovered`), no second SO.
   - AutoCount refused it (business error, e.g. unknown debtor) -> the refusal is recorded verbatim and
     released; the next call tries again once the cause is fixed.
3. **Every AutoCount call is logged** (Developer Logs, source `autocount`), masked, tagged with the till
   order number. Credentials never appear in a log, an error or an API response.
4. **Writes only where switched on.** A company carries `so_write_enabled` (default OFF). With it OFF
   every create/cancel is refused with "Sales Order writing is switched off for this company" and no
   AutoCount call is made. It is switched on for the hapi db3 test company only; live books (Sorento,
   Mocha) stay OFF until the owner's own go.
5. **Cancel by till order number.**
   - no ledger row, or the SO is not in AutoCount -> no-op, result `not_found`;
   - already cancelled (in our ledger or in AutoCount) -> no-op, result `already_cancelled`;
   - SO already delivered or invoiced (any line transferred) -> refused, result `not_cancellable`,
     reason "already delivered or invoiced", nothing changed;
   - otherwise `CancelSalesOrder` is called and the ledger records reason, time and result `cancelled`.
6. **Retry rule** (owner 11 Nov): a refusal releases, only a confirmed success locks, an unknown outcome
   is looked up before retrying.

## Examples (made-up data)

| # | Call | Ledger before | AutoCount | Result |
|---|---|---|---|---|
| 1 | create `EW-000101`, debtor `300-X001`, 2 lines (item `A1` qty 2 @ 10.00 tax `SV-8`; item `B2` qty 1 @ 25.50 no tax) | none | creates `SO-000501` with `Ref=EW-000101` | `created`, `SO-000501` |
| 2 | create `EW-000101` again (CRM retry) | created `SO-000501` | no call | `existing`, `SO-000501` |
| 3 | create `EW-000102`; the HTTP call times out but AutoCount did commit `SO-000502` | none -> unknown | 1st: timeout. 2nd call: read-back finds `Ref=EW-000102` | 1st `unknown` (retryable); 2nd `recovered`, `SO-000502`, no new SO |
| 4 | create `EW-000103`, debtor `300-NOPE` | none | `Status: Fail`, "Debtor not found" | `failed`, message verbatim; retry after fixing the debtor creates it |
| 5 | cancel `EW-000101` reason "customer refund" | created | not transferred -> `CancelSalesOrder` | `cancelled` |
| 6 | cancel `EW-000101` again | cancelled | no call | `already_cancelled` |
| 7 | cancel `EW-009999` | none | no call | `not_found` |

## Edge cases

- **Two creates at the same moment** for one till order: the ledger row's unique key lets exactly one
  in; the other sees it in flight and returns `in_progress` (retry later), never a second SO.
- **Process killed after AutoCount committed but before our ledger saved** (kill test): the row stays
  "in flight"; once its lease (5 min) expires the next create reads back by `Ref` and records it
  (example 3). No duplicate.
- **Price/lines changed after create** (second create, same till number, different lines): returns the
  existing SO, unchanged, with `payloadChanged: true`. No update is pushed (see Q3).
- **Partial cancel** (one line refunded): not supported here - cancel is whole-SO only (see Q2).
- **Delivered or invoiced SO**: never cancelled (rule 5).
- **Cancel while the create outcome is unknown**: read back first; found -> cancel it; absent -> `not_found`.
- **Read-back cannot confirm** (AutoCount down, or the look-up window returns a full page): outcome
  stays `unknown`, nothing written, retry later. We never write blind.
- **Till number longer than AutoCount's `Ref` field**: refused before any call (see Q1).

## Questions (each with a recommendation)

1. **Which header field carries the till number?** (a) `Ref` (b) a UDF. **Rec (a) `Ref`** - present on
   every SO, no per-company UDF setup. Assumed max length 30; longer refused up front.
2. **Partial cancel?** (a) whole-SO cancel only now, partial = later `UpdateSalesOrder` slice
   (b) build partial now. **Rec (a)** - the brief asks create + cancel; partial edits live books' lines.
3. **Price/lines change after create?** (a) return existing + `payloadChanged` flag, CRM decides
   (b) auto-update the SO. **Rec (a)** - no automatic change to ERP data (owner design principle 10).
4. **Where does the cancel reason go?** (a) our ledger only (b) also the SO's `Note`/`Remark4`.
   **Rec (a)** - the vendor cancel call takes no reason; writing it needs an extra update call.
5. **Switch per company or per tenant?** (a) per AutoCount company (b) per tenant. **Rec (a)** - one
   tenant has both live books and the db3 test company; only db3 is switched on.
