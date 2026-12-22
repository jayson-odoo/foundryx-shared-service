# SS-WRITE-STUCK-FREE - a dead write run never holds a row

Lane: SS-WRITE-STUCK-FREE (incident INC-LINK-SLOW-1215). Size M, no UI, no migration.

## Problem

An AutoCount write run that died after its first PO GET (no error, so `_guarded` never settled it) left its
`ac_write_operation` row `in_progress` with no snapshot. That row held the PO through the one-in-progress
unique index for the whole busy window (600 s). A newer press then flipped it to `pending_verification`,
where it stayed for ever: `has_recent_pending` kept the PO busy for the rest of the window, and
`row_needs_attention` refused unlink / relink of that PO row. Separately, `_ss_ties` re-read every past done
link operation of the PO in full (stored PO document + snapshot) once per link line of a batch.

## Rule (one, shared)

`write_back/repository.py`:

- `SNAPSHOT_GATED_OPS`: every row op whose first AutoCount write comes after the conditional
  `store_snapshot` (only while still `in_progress`). Drift-tested against `operations.OPS` + composites.
- `never_applied_clause()`: gated op, no snapshot, no step, no write action under it.
- `dead_never_applied_clause(now)`: never-applied and parked `pending_verification`, or `in_progress` not
  moved for `DEAD_CLAIM_SECONDS = 240` (the longest silent stretch of a live run is one call: up to 90 s for the server turn plus its 90 s timeout; the brief asked about 120 s, raised after review so a live run is never settled).
- `settle_dead_never_applied(...)`: conditional UPDATE to `recovered` / `OPERATION_NOT_APPLIED`.
- `has_recent_pending`, `pending_po_row_links` (so `row_needs_attention` and the pending-qty guard) exclude
  never-applied ops. `has_in_progress` stays strict: its callers settle first.

Applied by `operations.settle_never_applied_ops(db, **scope)` in every claim path (`run` per document and per
same key + same body, `resume`, `run_primitive` per document, the standalone-action busy check) and a new 60 s
beat tick `autocount.settle_never_applied` (every tenant, `system=True`, idempotent, logs counts). A request
path must pass its tenant (ValueError otherwise). The API-start sweep keeps its contract and count.

Liveness: every logged AutoCount call of an operation bumps its `updated_at` (`call_log._heartbeat`, SKIP
LOCKED), so a slow but live run is never taken for dead; `_finish` never overwrites a row settled meanwhile.

Safety: a run still alive past 240 s without any AutoCount call whose row was settled stops at its conditional snapshot store and sends
nothing (`test_a_run_that_lost_its_row_never_writes`). Primitives / creates / project registrations are not
snapshot-gated, so the dead-run rule never touches them (pinned by a test).

## Busy answers

`OPERATION_IN_PROGRESS` answers carry `retryAfterSeconds` (time until the holder is done or dead, 1..30);
every busy refusal (`OPERATION_IN_PROGRESS`, `DOC_BUSY`) on the write and project-registration gateways
carries one (default 15). Additive field.

## `_ss_ties`

`OperationRepository.link_ties_on_doc` reads only `result_json['batch']` / `result_json['detail']` (plus
op / dtl_key) and the result is memoised per run (`_ties_memo`, cleared by `_guarded`). The PO is held for
the whole run, so the memo cannot go stale.

## Prod

The 2 known rows: `ss-write-stuck-free-prod-settle.sql` (read + dry-run settle), crew runs it with the
owner. After deploy the beat tick settles such rows by itself.

Coverage per op kind: `ss-write-stuck-free-coverage.md`.

Transition: none needed. A stuck PO row frees itself after 4 minutes instead of 10 (or never); the retry
hint is a new optional field. Nothing a user does changes.
