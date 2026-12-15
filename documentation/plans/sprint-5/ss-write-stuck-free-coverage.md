# SS-WRITE-STUCK-FREE - coverage by op kind

Crew copy target: `state/files/SS-WRITE-STUCK-FREE/coverage.md`. Tests: `service_backend/tests/test_autocount_write_stuck_free.py` (named below).

The rule (one, in `write_back/repository.py`): a **never-applied** operation = a snapshot-gated row op
(`SNAPSHOT_GATED_OPS`, drift-tested against `operations.OPS` + the composites) with no snapshot, no step and
no write action. It is **dead** when parked `pending_verification`, or `in_progress` and not moved for
`DEAD_CLAIM_SECONDS` (240 s). Dead = settled `recovered` / `OPERATION_NOT_APPLIED` by every claim path
(`run`, same-key resend, `resume`, `run_primitive` on the same document), by the 60 s beat tick
`autocount.settle_never_applied` and by the standalone-action busy check (settle first). `has_in_progress`
stays strict (callers settle first, so a slow live run is never written over); `has_recent_pending`,
`row_needs_attention` / `pending_po_row_links` ignore never-applied ops. A live run keeps its row young: every
logged AutoCount call heartbeats the operation's `updated_at` (`call_log._heartbeat`, SKIP LOCKED, never
blocks), so the dead-run rule only catches a run that stopped calling AutoCount. A late run never overwrites a
settled row (`_finish` guard). A same-key resend with another body stays `IDEMPOTENCY_CONFLICT`; the API-start
sweep keeps its old contract and count (the beat settles within a minute).

Why it is safe: every row op stores its snapshot through `OperationRepository.store_snapshot`, a conditional
UPDATE that only matches while the row is still `in_progress`, BEFORE its first AutoCount write. A run that
lost its row stops there (`_Abandoned`) and sends nothing: `test_a_run_that_lost_its_row_never_writes`.

| Op kind | Covered | Evidence |
|---|---|---|
| link_row | yes | `test_every_row_op_kind_is_dead_claimed_on_its_document[link_row]`, `test_row_needs_attention_ignores_a_never_applied_parked_link` |
| unlink_row | yes | `test_dead_claim_new_press_frees_the_po_after_the_dead_limit_not_600s`, `test_same_key_resend_after_the_dead_limit_runs_fresh`, `test_a_run_that_lost_its_row_never_writes`, `[unlink_row]` |
| relink_row | yes | `[relink_row]`, `test_unlink_after_a_never_applied_parked_link_is_not_refused` (parked relink) |
| po_move_row | yes | `[po_move_row]` |
| split_link | yes | `[split_link]`, sweep test (`acted`: a split with a write action is NOT settled) |
| link_batch | yes | `[link_batch]`, sweep test (`parked`), `test_link_batch_reads_the_ss_ties_once`, `test_standalone_actions_busy_check_settles_a_dead_never_applied_op_first` |
| link_doc_batch | yes | `[link_doc_batch]`, sweep test (`snap`: with a snapshot it is NOT settled) |
| spo_move_row | yes | `[spo_move_row]` |
| spo_link_row / spo_unlink_row / spo_relink_row | yes | `[spo_link_row]`, `[spo_unlink_row]`, `[spo_relink_row]` |
| resume | yes | `test_resume_of_a_dead_in_progress_row_is_recovered_not_in_progress` |
| primitives create / edit / add / delete / cancel (`run_primitive`) | n/a for the dead-run rule: why | their write is NOT gated by a conditional snapshot store (a non-create primitive without a frame has no snapshot at all and writes), so "no snapshot" proves nothing; they keep the 600 s window + the same-key look-up (STRANDED-OPS-B). `test_a_primitive_operation_is_never_dead_claimed` pins that they are never settled. They DO gain: a dead row op on the same document no longer blocks them (`run_primitive` settles it first), and their busy replay carries `retryAfterSeconds` (`test_primitive_replay_in_progress_carries_retry_after`). |
| standalone actions (plan 55 flows, `service.py`) | yes (busy check) | they hold no operation row; the flow settles a dead never-applied op of the document first (`_settle_dead_operations`, before its action row exists, commits only when it settled), then `_check_no_operation` uses the strict `has_in_progress`: `test_standalone_actions_busy_check_settles_a_dead_never_applied_op_first` |
| project registration | n/a for the dead-run rule: why | not snapshot-gated (writes with `{"projNo"}` snapshot from the start), never matches the rule (`test_a_primitive_operation_is_never_dead_claimed` includes `create_doc:PROJ` / `edit_doc:PROJ`); its 409 busy answer carries `retryAfterSeconds` (`test_project_registration_busy_answer_carries_retry_after`) |

Other items:

| Item | Evidence |
|---|---|
| 2. beat sweep (idempotent, logs counts) | `test_beat_sweep_settles_never_applied_ops_only_and_is_idempotent`, `test_beat_schedule_runs_the_settle_sweep`, `test_beat_task_calls_the_sweep`, `test_settled_parked_op_same_key_resend_runs_fresh`, `test_api_start_sweep_count_is_unchanged_and_the_beat_settles_the_dead_row` |
| 3. row_needs_attention ignores never-applied | `test_row_needs_attention_ignores_a_never_applied_parked_link`, `test_unlink_after_a_never_applied_parked_link_is_not_refused`, `test_a_young_never_applied_parked_op_no_longer_makes_the_po_busy` |
| 4. retryAfterSeconds | `test_in_progress_answer_carries_retry_after`, `test_gateway_busy_answers_always_carry_retry_after`, `test_project_registration_busy_answer_carries_retry_after`, `test_primitive_replay_in_progress_carries_retry_after` |
| 5. light `_ss_ties` | `test_ss_ties_never_loads_stored_documents`, `test_link_batch_reads_the_ss_ties_once`, `test_link_batch_peak_memory_does_not_grow_with_link_op_history` (tracemalloc peak of one link_batch: 2.1 MB with no history, 0.4 MB with 80 past done batches each storing a 332-row PO in snapshot, steps and answer; kill test: the old full-row read peaks at 70 MB on the same seed and fails it). Measured (SQLite in-memory, 200 past done batches with a ~50 KB stored PO each, one 40-line batch): before 5476 ms and 944 MB of JSON parsed; after 21 ms, one query reading only `batch` / `detail` |
| 1. kill-proof / live-run safety | `test_a_run_that_lost_its_row_never_writes`, call-log heartbeat tests (a live run stays young, a done row is untouched), `_finish` never overwrites a settled row, request path cannot settle outside its tenant (ValueError) |
| Existing tests whose expectation moved (intended) | `test_link_restore_b::test_ac_65_31_resume_expires_a_stale_in_progress_op_of_the_po_and_runs_as_normal`: the stuck no-snapshot `unlink_row` is now settled `recovered` / `OPERATION_NOT_APPLIED` instead of parked `pending_verification` for ever (the incident's bug). Nothing else changed expectation. |
| iv. memory limit (crew s4: memcg OOM proven) | `docker-compose.yml` backend_blue + backend_green `mem_limit` 2g -> 4g, so the next deploy keeps crew's live `docker update` |
| Dead-run limit 240 s, not 120 s (review) | a live run's longest silent stretch is one call: up to 90 s for the server turn behind a sync page plus its 90 s timeout. `test_dead_limit_covers_the_longest_silent_stretch_of_a_live_run`, `test_a_call_start_is_a_heartbeat_too` |
| 6. prod rows | `documentation/plans/sprint-5/ss-write-stuck-free-prod-settle.sql` (read, then settle as a dry run ending ROLLBACK) |
