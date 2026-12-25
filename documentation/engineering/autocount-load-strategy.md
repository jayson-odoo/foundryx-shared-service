# AutoCount load strategy (per-server gate, safety stop, pacing, office hours)

Plan + owner answers: `documentation/plans/sprint-5/autocount-load-strategy.md` (section 3). UAC: `...-acceptance-criteria.md`.
Goal: our sync is never the reason AutoCount is slow.

## One request at a time per server (`modules/autocount/http_source/server_gate.py`)
- A Redis turn per AutoCount **server** (`server_key`: scheme + lower-cased host without trailing dot / default port, IDNA), held for ONE request and handed back after it, so jobs interleave page by page. Every read and write goes through it: `HttpApiClient.get` (task walks, lookups, previews, doc feeds, document finder) and `write_back` client + reader (`send_as_person`).
- Priority: `PRIORITY_USER` (writes, document finder, previews, write-back reads) raises a per-tenant "a person is waiting" marker; scheduled pages of that tenant do not take the turn while it is set. A person waits at most for the page in flight (within the tenant) and is never refused (goes ahead after `MAX_WAIT_SECONDS_USER`).
- A scheduled page with no turn in `MAX_WAIT_SECONDS_SYNC` (300 s, under the 15-min orphan sweep) fails its run once: `HttpSourceError(code="server_busy")` / doc feed `VENDOR_STOPPED`. Never retried.
- Turn TTL = 3x the request timeout + 10 s (`hold_ttl_ms`): a crashed holder frees the server, a slow trickling page keeps it.
- **Tenant isolation (security review):** the turn is per server, but the urgent marker and the safety stop are per tenant + server (`_keys(base_url, tenant_id)`). Every client must carry its `tenant_id` (`HttpApiClient(tenant_id=)`, write-back via `call_log.context.tenant_id`); a client without one only affects the `-` scope.
- Redis unreachable = go ahead (today's behaviour) with a rate-limited warning. Tests: conftest `autocount_server_gate_off` switches the gate off; `tests/test_autocount_load_strategy.py` turns it on with fakeredis.

## Safety stop
- `stopAfterFailures` (3) failed requests in a row (timeout, transport error, 5xx/524; a 4xx is not a server failure) set `stopped_until = now + stopMinutes` (10). Scheduled calls are refused before AND after waiting for the turn (`HttpTransportError.stopped_until` -> `server_stopped` / `VENDOR_STOPPED`, no retry ladder). After it runs out exactly one caller sets `probe` (NX) and makes the test call; good = clear, bad = stop again. A person's call is never refused and its good answer clears the stop.

## Pacing (`http_source/gentle.py`)
- `AdaptivePause`: floor = `pagePauseSeconds`; a page slower than `slowPageSeconds` (30, 0 = off) doubles the next pause (min 5 s, max 90 s), a page faster than half of it halves it back to the floor. Applied between main-walk pages (`source.py _walk_path_serial`) and between document-feed day reads (`DocFeedVendor.pace`). Latency is measured after the turn is taken (`HttpApiClient.last_latency_seconds`).
- `stockPageSize` (3000, 50-3000) is used only by the stock balance MAIN walk; lookups and every other entity keep `pageSize` (max 1000).
- **Per task / per feed pause (owner s6):** an open-REST task's `source_config.pagePauseSeconds` and a document feed's `window_config.pagePauseSeconds` (0-90, `gentle.clean_page_pause`) replace the connection's "Pause between pages" as the floor (`gentle.with_own_pause`); absent / blank = the connection's. A task save that omits the key keeps the stored one. The task wire carries `pageRunHint` from that task's own last good run (`page_pause_hint.task_page_run_hint`). FE: the shared `PagePauseField` on the task Source tab (open REST) and in the feed dialog.
- **Max concurrent pages (s7):** with "One request at a time per server" on, the walk is always one page at a time (`source.py` forces `_page_concurrency = 1`, so the pause applies); the connection form says "Runs at 1 while One request at a time per server is Yes." under the field (`provider.field_hints`). Off = the field applies again.

## Office hours from Sorento CRM (`modules/autocount/office_hours.py`)
- Reads the CRM's `GET /api/v1/external/work-calendar` (`timezone`, `working_hours_start/_end` "09:00 A.M.", `working_day_ranges[{start_weekday,end_weekday}]`) and `GET .../work-calendar/is-working-day` (`is_working_day`) with the Sorento connection's `X-API-Key` (`SorentoSink.fetch_work_calendar`, SSRF-guarded). Cache 1 h per (tenant, connection, base URL, key hash); a failed read 5 min; bounded.
- `scheduler._sweep_one`, open-REST tasks only, incremental only: outside office hours the stock balance runs at most hourly (never past the next office-hours start); other open-REST lists are parked to the next start. A due reconcile is never held. No calendar / unreadable = every hour is office hours. At most `SWEEP_MAX_READS` CRM reads (3 s timeout) per scheduler tick.
- The reason / hours show under the Sorento connection's base URL (`SorentoProvider.field_hints`, FE hint kind `text`).

## Settings (AutoCount open-REST connection, `provider.py`)
`stockPageSize`, `oneRequestAtATime` (yes/no), `slowPageSeconds`, `stopAfterFailures`, `stopMinutes` - config_json keys with defaults when absent (no backfill).

## What still waits, and a "Re-push all" (`repush_progress.py`)
- `StagedRecordRepository.count_pending_for_entity` counts with the filter of `list_pending_for_entity` (`_pending_for_entity`), so the number on the task page is always what the next runs send. Change the filter there, never in one of the two.
- `ac_watermark.cursor_json["repush"]` = `{startedAt, readAt, doneAt, refused}`, beside `pass`. `repush_progress.state_of` is the one place that decides reading / sending / done. A place that writes `cursor_json` as a whole goes through `repush_progress.carry`, or the record is lost.
- `readAt` is set by a finished full read that began after the press, `doneAt` once by the run that sent the last record. A run says which press it saw by value (`token`), never by comparing clocks.
- An open API read saves its row hashes AFTER its records are staged (`FetchResult.hashes`). Saved before, a run killed in between leaves records that look delivered and are never sent.
- Before a run writes its place in the read (or those hashes) it checks that the re-push is still the one it began under (`sync._same_repush`): a run declared dead may still be reading when Re-push is pressed again.
- A re-push whose full read was lost (failed or killed) is read again by an ordinary tick (`scheduler._sweep_one`), never twice in a row and not after two failed within the hour (`FULL_READ_TRIES`).
- Every write that builds on the stored `cursor_json` comes after `WatermarkRepository.lock` in the same transaction; a page's hashes and its position are one commit, with no call log or job log in between (those commit). `test_a_run_writes_its_position_only_while_it_holds_the_row` checks it.
- A hash says "stored", so whoever deletes stored rows gives the hash back: the delete guard drops new refs and stamps known ones (`invalidate_refs`). A filter or line-cap error keeps the pages before it, as any other read error does.
- A run of an active task that is paused meanwhile ends `done`, never `needs_review`: rows behind a review are not counted and never go by themselves.
- The push asks the same question (`auto_push(still_ours=...)`) before its first request and, under the lock, before it marks an answer. Lock order everywhere: watermark row, then hashes, staged rows or the task's config row. Every answer ends with a commit, also one that marks nothing, so the lock is never held while a request is in the air.
- After its read and before it stores anything a run asks once more: a run that was declared dead must not put its older rows over newer ones.
- A switch to pull ends the re-push (`repush_progress.forget`). A run still going then stops: `_same_repush` is also False for a pull task, so it neither puts the cleared hashes back nor pushes.
- A run that began as a draft completes no re-push; `EtlService._restart_repush` starts an unfinished one over at activation.
- `done` needs its written time; until then the state is `sending`, also at 0.
- Refused records do not wait and are not sent again by themselves; `refused` is counted at the end, and again by later runs while it is not zero, so it falls when they get through. Pace, portion and request size are not touched by any of this.
- The page reads the task again every 30 s while something waits (`use-autocount-etl.ts`).

## What a database task stores again (SHARED-SERVICE-2)
- **No change column:** every run reads the whole table, but stores only what is new, changed, not yet accepted or already waiting (`FetchResult.changed_refs`, the same rule as open REST). Until a changed record is stored its row hash is a stamp of the run (`changed_stamp`); `RowHashRepository.confirm` then replaces only stamps that still stand. So a killed worker loses no record, and a reset made during the run (re-push, new key columns, new push target) stays a reset. A record that does not map, is refused or is discarded gets no "seen" hash and goes again with the next run. A key with a time or bytes is written differently in the hash table and on the stored record, so those records are stored on every run.
- **New push target or company code:** resets the row hashes of open REST tasks and of database tasks without a change column (`AcEntityConfig.reads_whole_table`), so the new target gets every record.
- **A press asks again for what the CRM refused** (`StagedRecordRepository.ask_refused_again`, called by a `manual` run of an active task): the newest version of each refused record is offered again; an older version never is. A refused delete is only closed: its row hash still stands, so the next full read stages it again if the record is still missing; until then a re-push still counts it as refused (`REFUSED_DELETE_CLOSED`). Automatic runs never repeat a refusal.
- **Run now / Sync now during an open full read** goes on with that read (`sync._full_read_is_open`): the run is a `reconcile`, as when the scheduler goes on with it. Never start a manual pass over it. When it fails it counts as a failed run for the failure alert, as the scheduler's part of that read does.
