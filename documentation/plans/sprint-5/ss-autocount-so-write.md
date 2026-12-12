# SS-AUTOCOUNT-SO-WRITE - AutoCount Sales Order write for till orders (behaviour card)

Lane `SS-AUTOCOUNT-SO-WRITE`. Follow-on to EcoHub Q4: till + CRM first, AutoCount SO later through
this slice. Builds on plan 13 slice 4 (writes, AC-13-32 / AC-13-33 / AC-13-39) and the existing write
gateway (plans 55 / 57 / 62, `documentation/engineering/autocount-write-back.md`). Backend only, no
screen changes. Example values below are made up (public repo).

Answers (crew, owner 8 Dec "all q follow your rec"): Q1 (a), Q2 (a), Q3 (a), Q4 (a). Scope change
agreed: the till-order layer is built ON the existing write_back path (its db3 guard, per-company write
mode, call log), no parallel stack.

## Who and why

The CRM (a later lane) calls this for every till order since go-live. One till order = one AutoCount
Sales Order, never two, however many times or with whichever API key the CRM retries.

## Design (thin layer, `modules/autocount/write_back/till_orders.py`)

Every AutoCount write goes through the gateway's own `OperationService.run_primitive` +
`PrimitiveService.create_doc` / `cancel_doc`, so these apply unchanged: the db3-only write guard
(`write_back/guard.py`), the company write mode and simulate mode, the vendor capability switches
(SO `create_doc` / `cancel_doc`), the in-flight action row committed before the call, the never-retried
vendor call, the unknown-outcome look-up (`_create_resend` / `find_created_doc`) and the AutoCount call
log (`ac_api_call_log`). The layer adds:

- ledger `app_autocount.ac_till_order` (migration 0065, additive): one row per (tenant, company,
  order number) with the SO (`doc_key`, `doc_no`, `doc_date`), the body last sent, and the cancel;
- one idempotency key per order number (`till-order:<ref>`, cancel `till-order-cancel:<ref>`) under a
  fixed ledger key id `till-orders`, so the guard holds across API keys (non-NULL on purpose: Postgres
  treats NULLs as distinct in the operation ledger's unique index);
- the order number written into the SO header `Ref`, and the unknown-outcome look-up also requires that
  `Ref` (`operations.MATCH_REF`, only when the caller sets it, so plan 62 behaviour is unchanged).

Routes (`/api/v1/autocount`, `X-API-Key` with scope `write_back`, `companyCode` in the body or query;
no `Idempotency-Key` header needed, the order number is the key):

| Route | Body | Answer |
|---|---|---|
| `POST /till-orders` | `{companyCode, orderRef, header, lines}` (header / lines = the SO create fields of contract 57; `header.ref` left out or equal to `orderRef`) | `{orderRef, result, status, docKey, docNo, outcome, errorCode, operationId, message, payloadChanged, warnings}` |
| `POST /till-orders/{orderRef}/cancel` | `{companyCode, reason}` | same shape |
| `GET /till-orders/{orderRef}?companyCode=` | none | the ledger row, never calls AutoCount |

HTTP status: `created` / `existing` / `recovered` / `cancelled` / `already_cancelled` / `not_found` 200;
`in_progress` / `unknown` 202 (retry later); `not_cancellable` 409; `needs_attention` 502; `failed` =
the gateway's own mapping (field refusals 422, write switched off / book not allowed 403, other refusals
409, vendor errors 502). A bad `orderRef` is 422 `TILL_REF_INVALID`; a `header.ref` other than the
order number is 422 `TILL_REF_CONFLICT`.

## Rules

1. **One SO per till order number.** The till order number (`EW...`) is the key, written into the SO
   header `Ref` and kept in `ac_till_order`.
2. **Idempotency is ours** (AutoCount has none, plan 13 section 4, AC-13-32). Create reads the ledger
   first:
   - SO already made (or made and cancelled) -> that SO (`existing`), no AutoCount call;
   - never tried -> write it (`created`);
   - tried, outcome unknown (timeout, relay error, process killed mid-call) -> the SAME body is resent
     under the same key, so the gateway reads AutoCount back (SOs created around the first attempt,
     same debtor, same lines, same `Ref`) and only writes when it is truly absent. Found -> `recovered`,
     no second SO;
   - SS refused it (e.g. missing field) or AutoCount refused it with an error proven to save nothing
     (the gateway's `PRE_SAVE_REFUSALS`, e.g. unknown debtor) -> `failed`, message verbatim; the key is
     released and the next call (with the corrected body) tries again. Any other AutoCount error may
     have landed and stays `unknown` (looked up next time).
3. **Every AutoCount call is logged** in `ac_api_call_log` with the request id and acting user, masked.
   Credentials never appear in a log, an error or an answer.
4. **Writes only where switched on.** The gateway's own switches: outside the production deploy only
   the test book `db3` is writable (code ceiling `TEST_BOOKS`), the company needs a write connection,
   and the SO `create_doc` / `cancel_doc` capability. A live book (Sorento, Mocha) is refused with no
   AutoCount call until the owner's own go.
5. **Cancel by till order number.**
   - no ledger row, or the create was refused -> no-op, `not_found`;
   - already cancelled (ledger or AutoCount "void") -> no-op, `already_cancelled`;
   - create outcome unknown -> look AutoCount up first (look-up only: a cancel never POSTs a create);
     found -> cancel it, not found -> `not_found` (the order can still be created later, once);
   - SO delivered or invoiced (transferred onward) -> `not_cancellable`, "already delivered or invoiced",
     nothing changed;
   - otherwise AutoCount's cancel is called; the ledger records reason, time and `cancelled`.
6. **Retry rule** (owner 11 Nov): a refusal releases, only a confirmed success locks, an unknown outcome
   is looked up before retrying.

## Examples (made-up data)

| # | Call | Ledger before | AutoCount | Result |
|---|---|---|---|---|
| 1 | create `EW-000101`, debtor `300-X001`, 2 lines | none | creates `SO-000501` with `Ref=EW-000101` | `created`, `SO-000501` |
| 2 | create `EW-000101` again (CRM retry, any API key) | synced `SO-000501` | no call | `existing`, `SO-000501` |
| 3 | create `EW-000102`; the answer is lost but AutoCount did save `SO-000502` | none -> unknown | 1st: 5xx. 2nd: look-up finds `Ref=EW-000102` | 1st `unknown` (202); 2nd `recovered`, `SO-000502`, no new SO |
| 4 | create `EW-000103`, debtor `300-NOPE` | none | refused "Debtor not found" | `failed`; retry after fixing the debtor creates it |
| 5 | cancel `EW-000101` reason "customer refund" | synced | not transferred -> cancel | `cancelled` |
| 6 | cancel `EW-000101` again | cancelled | no call | `already_cancelled` |
| 7 | cancel `EW-009999` | none | no call | `not_found` |

## Edge cases

- **Two creates at the same moment**: the operation ledger's unique key lets exactly one in; the other
  answers `in_progress` (202), never a second SO.
- **Process killed after AutoCount saved but before anything was recorded** (kill test): the operation
  stays `in_progress`; inside the busy window (10 min) a retry answers `in_progress`; after it the
  operation is expired to `pending_verification` and the retry looks AutoCount up by `Ref` and records
  the SO (`recovered`). No duplicate.
- **Price / lines changed after create**: returns the existing SO unchanged with `payloadChanged: true`
  (Q3). If the first outcome was still unknown, the FIRST body is resent so the look-up can settle it.
- **A look-alike SO** (same debtor and lines, typed by a person, other `Ref`) is never taken as ours.
- **Partial cancel** (one line refunded): not supported, whole-SO cancel only (Q2).
- **Look-up cannot decide** (two candidates): `needs_attention`, locked for a person, nothing written.
- **Till number longer than 30 or with spaces**: refused up front (Q1).

## Questions (answered: all follow the recommendation)

1. **Which header field carries the till number?** (a) `Ref` (b) a UDF. **(a) `Ref`**, max 30, longer
   refused up front.
2. **Partial cancel?** (a) whole-SO cancel only now (b) build partial now. **(a)**.
3. **Price / lines change after create?** (a) return existing + `payloadChanged`, CRM decides
   (b) auto-update the SO. **(a)**, no automatic change to ERP data.
4. **Where does the cancel reason go?** (a) our ledger only (b) also the SO. **(a)**.
5. **Switch per company or per tenant?** Superseded by the scope change: the gateway's own switches
   (db3 ceiling + per-company write connection + capability flags) apply.

## Tests

`service_backend/tests/test_autocount_till_orders.py` (34): create, double create, changed payload,
another API key, refusal released, lost answer recovered by `Ref`, look-alike not ours, timeout / fail
posts once more, kill mid-call, pre-save vs may-have-landed refusals, cancel then no-op,
cancel after an unknown create never POSTs, generic route ignores a caller's `matchRef`, cancel unknown, cancel of a failed create,
not cancellable, already void, cancel after a lost answer, create after cancel, read, bad ref, ref
conflict, empty lines, scope, live book refused, call log.

## db3 run

Not runnable from the cloud sandbox (no route to hapi db3, no credentials). A `[mac-only]` hand test on
db3 posts its evidence (db3 doc numbers only) as a crew-note.
