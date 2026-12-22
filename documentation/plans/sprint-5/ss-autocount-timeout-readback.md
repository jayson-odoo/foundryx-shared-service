# AUTOCOUNT-PO-TIMEOUT-READBACK: read the document back after a save timeout

Lane kind: fix. Size M (SS write path, money-adjacent).

## Problem

`write_back/client.py` sends every AutoCount write once and never retries (`client.py:3-5`): a timeout
raises `WriteTransportError("WRITE_TIMEOUT")` (`client.py:159-161`). The callers then finish the action as
`pending_verification` with no read (`primitives.py` `_send`, `service.py` `_put_and_verify` and the
split's second PUT). Nobody checks whether AutoCount saved, so the CRM cannot tell a saved PO from an
unsaved one (16 Dec case: an `EditPurchaseOrderbydockey` timed out; a later `LastModified` shows the outcome
was never known).

## Behaviour card

### Rules

1. Only a **transport timeout** (`WRITE_TIMEOUT`) starts this. A connect error, a vendor 4xx/5xx and a guard
   refusal keep today's behaviour exactly (no regression, W11).
2. Right after the timeout, ONE logged GET of the same document (by DocKey / DocNo, the same read the normal
   path uses) and a compare with the before-image and the body that was sent:
   - **matches the request** (the change is in AutoCount and verifies like a 2xx answer would) -> `done`,
     the call log records `SAVED_AFTER_TIMEOUT`.
   - **unchanged** (the document reads exactly as before: same `LastModified`, same rows) -> not saved:
     - whatever the write is (an edit, a row add, a row delete, a create, a cancel) -> retry the same body, up to
       `autocount_write_timeout_retries` times (default 1, 0 = never; env `AUTOCOUNT_WRITE_TIMEOUT_RETRIES`;
       `RETRY_AFTER_TIMEOUT` per resend, `NOT_SAVED_NO_RETRY` when the count is 0), then the normal path judges that answer. Owner ruling, 18 Dec: AutoCount itself
       governs whether a repeat applies.
   - **partly changed** (the document changed but does not verify as the request) -> no retry, `mismatch`
     with the message "Check in AutoCount: <DocNo>" (`PARTLY_SAVED`).
   - **cannot be read** -> `pending_verification` as today (`CHECK_UNREADABLE`).
3. The retry answered with a refusal -> read again before trusting it: changed = the first save landed while the
   retry was in flight (judged as in rule 2), unchanged = the refusal stands. An unchanged read cannot tell a lost
   write from one AutoCount is still saving; AutoCount's own rules decide a repeat.
4. A timeout on a retry -> one more read: landed -> `done`; unchanged and retries remain -> resend; else
   `pending_verification` with "Check in AutoCount: <DocNo>" (`TIMEOUT_AGAIN`).
5. Every step is a row in `ac_api_call_log`: the timed-out call (already), the GET (already, via the reader),
   one `timeout_check` row carrying the decision code, and the retry PUT (via the client).
6. The action deadline (`ACTION_DEADLINE_SECONDS`) still holds: no read and no retry after it.
7. Project registration (create / edit by ProjNo) goes through the same function (owner, 18 Dec: every AutoCount
   write). One shared function decides (`write_back/timeout_readback.py`); every document write that goes through the
   client calls it (primitives `_send`, plan-55 `_put_and_verify`, the split's second PUT).

### Real cases

1. PO edit (qty 10 -> 12 on DtlKey 501) times out, AutoCount had saved it: read shows 12 -> `done`, CRM
   sees the PO saved, no second PUT.
2. PO edit times out, AutoCount never got it: read shows the PO unchanged -> one retry PUT -> 200 -> read
   back verifies -> `done`.
3. PO link split (adds a `DtlKey 0` row) times out, read shows unchanged -> one retry like any write.
4. PO edit of two rows times out, read shows only one row changed -> `mismatch`, "Check in AutoCount: <DocNo>".
5. Retry also times out, second read unchanged -> `pending_verification`, "Check in AutoCount: <DocNo>".

### Edge cases

- Someone else edited the PO between our before-read and the timeout: the compare judges only THIS change
  (as `payloads.change_landed` / `verify_*` already do); an unrelated change with ours absent is "partly
  changed" -> check in AutoCount, never a retry over a moved document.
- Create with an auto number (`<<New>>`): cannot be found by DocNo -> `pending_verification` (unchanged).
- Create with its own number not found after the timeout -> resent, up to the setting's count.
- Simulated company: the simulated client never times out, nothing changes.
- A late save landing after our "unchanged" read: AutoCount decides the repeat; the next read judges the result.

A split link (each PUT resendable up to the setting's count, judged on its own) writes one decision
row per PUT, each judged on its own.

## Crew ruling

Q1-Q5 answered (a) = the recommendations above (crew, owner R335 option a, 16 Dec).

## Reuse ladder

Rung 4 (one shared function) on rung 2 (the existing write_back client, reader, `_unchanged`, `_verified`,
`_read_back`): no data/config rung fits a transport decision; no new table, no new endpoint.

## Transition

No screen change. The CRM receives `done` / `mismatch` / `pending_verification` exactly as today, only more
often `done` instead of `pending_verification` after a timeout. The call log page shows one new outcome label.
