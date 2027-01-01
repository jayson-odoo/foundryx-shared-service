# AutoCount document feeds: Delivery Orders and Goods Receive Notes

Scope: the `autocount` module's HTTP-source feeds that push vendor documents (open REST API,
`hapi` books) to the Sorento CRM. Plan and decisions: `documentation/plans/sprint-5/14-*`
(D1..D22). **Contract of record: section 13 of the CRM's
`documentation/plans/autocount/PLAN-autocount-cross-repo-contract.md`** (Sorento repo). A wire
change here without the matching change there is a review finding. Engine-wide rules (layering,
tenancy, Resource shell) are in `AGENTS.md`.

Code: `service_backend/modules/autocount/doc_feed/` (`runner.py`, `vendor.py`, `scheduler.py`,
`jobs.py`, `constants.py`), `services/doc_feed_service.py`, `routers/doc_feeds.py` (mounted at
`/autocount/doc-feeds`, existing keys `autocount.companies.read|manage`, `autocount.sync.read|run`,
no new permission), models `AcDocFeed*` and module migration `0023_autocount_doc_feed`;
`service_frontend/app/(protected)/autocount/companies/components/doc-feed*`.

## 0. Branches are NOT a feed (plan 14 section 11, D23-D28)

`branches` started life as a third doc feed and became the regular HTTP master entity **`branch`**
(owner ruling after the hand test: "it is a master data though with pagination, it is just like
product"). It is wired exactly like `brand` (plan 08) and paged like `product`: an Add-entity task
on an open (`http`) company, `HTTP_PRESETS["branch"]` (path `/branchbypage`, key fields `AccNo` +
`BranchCode`, mapping rows `AccNo -> acc_no` and `BranchCode -> code` required, `BranchName -> name`),
sync modes, first-run window, Runs and health all from the ETL framework. Facts a maintainer needs:

- **Wire (D24):** `CanonicalBranch.sink_payload()` is the **raw vendor row** with the mapped
  `AccNo` / `BranchCode` / `BranchName` written over it (the CRM stores the row and reads only those
  three); no canonical keys reach the wire. The raw row rides in `source_record`, filled by the
  mapping engine (`EntityProfile.raw_record_field`), never a mapping target.
- **Identity (D25):** `source_ref` = `{book}:BR:{AccNo}:{BranchCode}` verbatim, the CRM's own
  derivation (the ETL matches verdicts by the string it sent). `book` comes from the task
  connection's base URL (`http_source/book.py`, `derive_book` / `identity_scope`); every other
  entity keeps `{database_name}:{key}`.
- **Sink (D26):** `_ENTITY_PATH["branch"] = "branches"`, `CONTRACT_GATED_ENTITIES["branch"] = (2.7,
  "branches")`, one row in `CompanyService._CONTRACT_GATE_REQUIRED_VERSIONS` (the generic
  `contractGate` banner, never a brand-style method). `sink_for_company` passes `book` (from the
  company's own HTTP source connection) for a branch only, so the ingest body carries the
  top-level `book` the CRM requires; other entities' bodies are unchanged.
- **No deletions (D27):** `NO_DELETION_ENTITY_TYPES = {branch}`. The full-extract reconcile stages
  no delete for a vanished branch, counts it as the run summary key `vanished` ("known but absent from this full extract": recounted on every full run, not a running total), the delete guard
  has nothing to guard, and `sync_service` never calls `delete_batch` for it (the CRM has no
  branches deletions door and DOs reference branches).
- **Removed from the doc feed (D28):** the branches feed key, its vendor door, the branch-pull
  runner and run kind, the daily branch schedule, the backfill's branch step and its column
  (edited out of the unmerged migration `0023`; a dev DB that already ran it keeps a stray
  nullable column, harmless), the matching field on the backfill wire, and the third feeds row. A
  `branches` feed path answers 404.

## 1. Feeds and modes

One `ac_doc_feed` row per (tenant, company, feed); a never-configured feed reads `off`.

| Feed | Vendor doors | Kinds |
|---|---|---|
| `delivery_orders`, `goods_receive_notes` | `.../<doc>byLastModified` (poll), `.../<doc>bydocdate` (sweep, backfill) | poll, sweep, backfill |

Modes: `off` | `dry_run` | `push`. A feed carries its own open (no-auth) `autocount` connection;
the **book** is the last path segment of that connection's base URL
(`^[A-Za-z0-9_-]{1,20}$`). Turning a feed on (dry run or push) is refused unless the company's
Sorento sink is ready and the CRM contract is **>= 2.7 and lists the entity** (probed at config
time AND at the start of every run, fail closed). Explicit `connectionId: null` clears the
connection; an omitted key keeps it.

## 2. Cursor rule (poll)

Per (book, entity) the cursor is the first MYT day still to re-read. A tick reads
`min(cursor, today - pollLookbackDays) .. today` (MYT is fixed UTC+8, no DST; lookback default 1 =
yesterday), from the `byLastModified` door or, when the feed's `pollBasis` is `doc_date`, the
`bydocdate` door (DOC-FEED-WINDOW, §4a), capped at **31 days per tick**
(catch-up). The whole window is read BEFORE anything is pushed; any day failing = nothing pushed
and nothing advanced. One copy per DocKey (greatest `LastModified`), pushed oldest first. The
cursor advances **only on a fully successful live tick**; a dry run never advances it, never
writes the ledger and never writes issue rows. A record with no integer DocKey is `skippedNoKey`, never sent.

**Only changed documents are sent (SS-ACCOUNT-NO s10, s13).** The poll keeps a document back
through the SAME filter as the re-check (`runner.needs_push_filter`, section 4): its
`content_digest` equals the ledger's last delivered digest, or (re-check only) an open issue
already holds this exact content. So an edit (header, line, cancel, re-open, a deleted line), a
ledger row with no digest yet, no ledger row, or a push that never got a verdict (sink error) is
sent; an unchanged document is not. s13 rules:
- The poll (`resend_open_issues=True`) sends every document it read that has an open issue of
  ANY kind (`retryable` or `failed`: needs review, number held by another document, database
  error), because the CRM answers some temporary faults as final. Its delivery closes the row (not
  counted as `resent`; a dry run counts it as sent too). The nightly re-check keeps contract
  section 3: a `failed` document waits for a change. In both, an open issue is checked before the
  ledger digest, so a document whose row holds an older copy than the one the ledger matches is
  sent once (its delivery closes the row).
- No digest holds back what the CRM did not really store. A vanished ledger row (the sweep
  cancelled it in the CRM) is ignored by `push_state_for`, so the same content read again is sent.
  An answer warning `history_live_kept` or `customer_unresolved` (`records.NOT_STORED_WARNINGS`)
  saves `not_stored_marker(digest)`, never the digest: the same content goes again at most once
  per `NOT_STORED_RESEND_HOURS` (20) from the poll or the re-check, until the CRM answers without
  the warning (then the real digest is saved) or the document changes (sent at once). Bound: the
  poll reads a document while its `LastModified` is inside `pollLookbackDays` (default yesterday
  and today), the re-check while its `DocDate` is inside `recheckDays` (default 45), so one
  not-stored document is sent about once a day for at most `recheckDays` + 1 days. A
  `stale_ignored` answer with such a warning saves the marker the same way and stamps `pushed_at`;
  any `stale_ignored` answer clears `vanished_at` (the CRM holds the document).

The digest is over the record the sink posts (`RawVendorRecord` sends the vendor record verbatim;
a registration's wire is a pure function of it). A dry run applies the same filter. Poll summary:
`read` (documents read), `sent` (pushed, D9 re-sends included), `notChanged` (kept back), then
the CRM verdict counts. Backfill never filters.

## 3. Verdicts, ledger, issues, D9 re-send

Verdicts match by `source_ref` (`{book}:DO|GRN:{DocKey}`).
`created | updated | unchanged` are delivered (**global sink change: `unchanged` counts as
delivered for every entity**); `unchanged` + warning `stale_ignored` never overwrites the ledger.
The ledger (what the CRM holds) is written only from delivered live verdicts. `retryable` and
unknown verdicts become a `retryable` issue row that keeps the **stored vendor record**
(capped at 64 KB; an over-cap document is stored without its record and is a `failed` row with a
named error, since it cannot be re-sent); each live poll re-sends retryable rows the fresh read
did not supersede (D9). `failed` is never re-sent and is cleared by a later delivery.

## 4. Re-check (content re-push + deletion sweep)

Daily per document feed (run kind `sweep`, shown as **Re-check**): read every day of the
`recheckDays` doc-date window (default **45**; all days must read). **Content step first
(DOC-FEED-WINDOW):** every document whose `content_digest` (sha256 of the canonical JSON of the
whole record, header + `Details`, `records.content_digest`) differs from the ledger's - or whose
ledger row has no digest yet, or has no ledger row - is pushed through the normal ingest path
(same verdict/ledger/issue rules as the poll; summary `rechecked` = documents read, `changed` =
documents pushed). A delivered verdict stores the record's digest on the ledger (poll and backfill
do the same), so after the first re-check only real edits re-push. This catches a line edit that
did not bump the header `LastModified` (unverified AutoCount behaviour, BL-SS-036): the CRM's
stale guard is strict `incoming < stored`, so an equal `LastModified` with changed lines answers
`updated`. A document whose open issue row already holds this exact content is skipped (`failed`
is never re-sent until it changes; `retryable` is the poll's D9 re-send). A `stale_ignored`
verdict records the digest without touching the rest of the ledger row (the CRM has seen it).
Keyless records count as `skippedNoKey`. A content-push sink error fails the run before any
deletion; a `DELETE_GUARD` refusal still FAILS the run, but the content pushes before it are
committed and their counters kept. The deletions endpoint's own `failed`/`total` are stored as
`deleteFailed`/`deleteTotal` (never added into the content step's `failed`). **Then deletions:**
union the DocKeys, and every ledger row in the window with no vendor copy is a candidate. A
candidate count over **max(50, 20% of the window's ledger rows)** refuses the sweep
(`DELETE_GUARD`). Otherwise the candidates go to the CRM deletions endpoint; a `deactivated` /
`not_found` verdict stamps `vanished_at`.

## 4a. Read window settings (DOC-FEED-WINDOW)

`ac_doc_feed.window_config` (JSON, module Alembic 0027; NULL = the defaults, i.e. the
pre-window behaviour): `pollBasis` `last_modified` (default) | `doc_date`; `pollLookbackDays`
0..30 (default 1); `recheckDays` 1..180 (default 45). Validated before any write
(`doc_feed/window.py validate_doc_feed_window`, per-field 422); omitted on a PUT = kept; a window
change never re-arms the schedule. Edited in the Configure dialog inside the same cadence cards
(Poll card: Read by + Look back; Re-check card: Window). Load: `recheckDays` vendor GETs per
re-check run, `pollLookbackDays + 1` per poll tick while the cursor is current (catch-up after an
outage still reads up to 31 days); never a write to AutoCount. Lookback 0 is safe: the cursor is
the previous tick's MYT day, so the first tick after midnight still re-reads the day before.
**DocDate basis trade-off:** the poll only sees documents dated inside its window - an edit to an
older document, or a document dated in the future, is picked up by the Re-check (or not at all
beyond `recheckDays`).

## 5. Backfill

A durable `ac_doc_feed_backfill` record: day by day, sequential, resumable, at most one OPEN
(`running|stopping|stopped`) per feed (partial unique index; a lost Start race is a 409
`BACKFILL_OPEN`). The day loop reads `bydocdate` per day and pushes it. Range floor `2000-01-01` (every feed)
(`BACKFILL_FROM_DEFAULT`, `doc_feed/constants.py`; a `fromDay` below it is a 422; moved from
2023-01-01 by SLOW-MOVING-BACKFILL); `toDay` <= MYT today, and a run stops at its `toDay` (a
gap-only range, e.g. floor to the day before the CRM's existing history, never re-pushes later
years). Live needs the feed in `push`; Start is refused (422) on an `off` feed even for a dry
run. **Run-once guard:** a live range starting on or before the floor 409s
`BACKFILL_ALREADY_DONE` once `full_backfill_done_at` is set AND the requested `fromDay` is not
earlier than the earliest `fromDay` a completed live backfill of that feed ran from (dry runs and
discarded rows never count; a stamp with no such row refuses, as before). So a feed backfilled
from the old 2023 floor accepts one run from 2019 and refuses a second one. A later live range is
always allowed.

**Backfill pushes are marked (DO-BACKFILL-SS, SLOW-MOVING-BACKFILL S0.4).** Every ingest POST a
`delivery_orders` or `goods_receive_notes` backfill run makes carries `"backfill": true` in the
envelope, after `companyCode`/`book`/`records`. A dry-run backfill sends it too, alongside
`?dry_run=true`. The CRM uses the flag for its quiet ingest mode, which skips the cancel relink,
the GRN receipt hook / waiting-line attach and the embeddings for old documents. **Release
order:** the CRM must accept the flag on `goods_receive_notes` before this SS build ships (an
older CRM 422s it on every entity but `delivery_orders`). Only `run_backfill` sets it
(`write_batch(backfill=True)`, `doc_feed/runner.py`). The poll,
the sweep's re-check push and every sync push leave the key out entirely, so their body is
unchanged. Pinned by `tests/test_doc_feed_backfill_flag.py`.

**Delivery accounting is by identity.** A chunk whose transient retries ran out is reported to
`on_chunk(error)` and is NOT credited while later chunks are; credited `source_ref`s are
tracked across 429 waits so a credited chunk is never re-sent and a failed one is never
dropped. A day with an uncredited failed chunk ends as a `SINK_ERROR` stop (the day is not
marked done). 429s wait up to 10 times per day, heartbeating the job and checking the orphan
fence before every sleep.

**Stop conditions** (backfill ends `stopped`, resumable, with a named `error_code`): operator
Stop (`stopping` -> `stopped` at the next day boundary); `JOB_ORPHANED`; `FEED_GONE`;
`FEED_OFF`; `FEED_NOT_PUSH` (live backfill, feed left push); `TENANT_INACTIVE` (tenant
suspended/archived or the module no longer active, the same predicate the beat uses); a vendor
day that cannot be read; a sink error. These are re-checked at the top of every day, because a
suspended tenant 403s every route and nobody can press Stop. Resume 409s `BACKFILL_JOB_LIVE`
while the previous job is still live and re-checks the Push rule. The orphan hook flips only
`running|stopping` backfills to `stopped` (never a `done` one) and closes any open run row by
`job_id` for both job types.

**Chained segments (SS-BACKFILL-CHUNKED).** One backfill is many jobs. A job reads days for at
most `AUTOCOUNT_DOC_FEED_BACKFILL_SEGMENT_SECONDS` (default 1800, far under `jobs.run`'s 7200 s
soft limit), saves `next_day`, writes its segment's run row, then creates the next
`autocount_doc_feed_backfill` job, points `backfill.job_id` at it in one commit, finishes itself
and enqueues the next (`doc_feed/jobs.py`). The row stays `running` and `days_done` keeps
counting across jobs; between segments the shared `jobs` slots serve other AutoCount jobs. A job
that is no longer `backfill.job_id` (a stale queued segment) reads nothing. A soft time limit or
crash ANYWHERE in the loop (vendor call, sink write, day pause) ends the row `stopped` with
`TIME_LIMIT` / `CRASHED` and the day it was on still unread. **Reaper:**
`reap_stale_backfills` (on every doc-feed beat tick, and before Stop / Resume / Discard) moves a
`running|stopping` row to `stopped` (`JOB_ENDED`) when its job is missing or ended, and fails a
running job with no heartbeat for 15 minutes through core's orphan sweep; a pending (queued)
segment is left alone. Stop on a row whose next segment is still queued aborts that job and stops
at once. **Dry run first** (registrations): finished, non-discarded dry runs that together cover
every day of the live range satisfy the gate (pieces count; one gap day refuses).

**Auto-resume after a worker loss (SS-BACKFILL-AUTO-RESUME).** A deploy recreates the jobs worker
with no grace, so the reading segment is killed and never re-run. A row stopped with a
worker-loss code (`ORPHANED` from the orphan hook, `JOB_ENDED` from the reaper, `JOB_ORPHANED`
from the runner fence; `BACKFILL_WORKER_LOSS_CODES`, `models.py`) is resumed by the doc-feed beat
(`auto_resume_lost_backfills`, `doc_feed/scheduler.py`, run BEFORE the reaper so a row written off
on one tick resumes on the next) through Resume's own path, from its saved `next_day`, for active
tenants/modules only and only while Resume's feed rules hold (feed not Off; a live backfill needs
Push). Cap: at most `BACKFILL_AUTO_RESUME_MAX` (5) automatic resumes in a row with no saved day
between; the count lives in `summary_json["autoResume"]`, which the runner drops on every saved
day, and a person's Resume clears it. At the cap the row stays `stopped` with `AUTO_RESUME_LIMIT`
and a plain message. Each automatic resume (and the cap) writes one `ABORTED` backfill run row
(`AUTO_RESUMED` / `AUTO_RESUME_LIMIT`) as the feed's history; the feed row's **Last run** skips
those rows (`DocFeedRunRepository.latest_for_feed`, crew ruling b) and keeps the last poll or
segment. A person's Stop is `USER_STOPPED` and is never auto-resumed: Stop writes it (also on a
row its own reap just wrote off), and the orphan hook, the reaper (SQL `CASE` on `stopping`) and
the runner fence keep it when a stopping row's job dies. `TIME_LIMIT`, `CRASHED`, sink, vendor
and CRM stops stay stopped. Races: the beat claims a row with a guarded `AUTO_RESUMING` write
(a claim left behind by a dead beat is taken over after 10 minutes), and Resume itself is one
guarded `stopped -> running` write on the job id it judged (`start_resume`), so a person and the
beat never both start a segment; a written-off worker never stops the run that resumed its row.
Pinned by `tests/test_s14_doc_feed_backfill_auto_resume.py`.

## 6. Failure text

A sink failure is stored on `run.error` / `backfill.error` through
`describe_consumer_failure(exc, sink=...)` (status + captured body, URL removed, API key
redacted, capped), never `str(exc)`.

A run row carries a summary dict from creation; a failed run keeps the counters of the steps that committed before the failure; the frontend still tolerates a null summary for legacy rows.

## 7. Scheduler and jobs

A 60 s beat tick claims due feeds with a guarded UPDATE (two beats never both enqueue) and
enqueues the SAME `autocount_doc_feed_run` job "Run now" uses; a busy feed is skipped, not
re-armed.

**Per-feed schedule (sprint-5/19).** `ac_doc_feed.schedule_config` (JSON, module Alembic 0026)
holds the cadence in the Entities task-schedule shape: `incrementalMinutes` = the poll (floor
1 minute, the with-watermark floor, since the poll reads `byLastModified`), `reconcileMode`
`interval` (`reconcileHours` >= 1) | `dailyAt` (`reconcileAt` `HH:MM`, UTC) = the deletion sweep.
NULL = poll every 60 minutes, sweep every 24 hours (the pre-19 hard-coded cadence).
`doc_feed/schedule.py` reuses `etl_service.validate_schedule` and `EtlService.next_run_times`.
The beat re-arms the claimed half from the feed's schedule. A PUT that carries `schedule` is
validated before any write; on an armed feed only the CHANGED half re-arms from now (editing the
poll never delays a sweep). An `off` feed stores it unarmed; arming from off sets
`next_poll_at = now` and `next_sweep_at` from the stored rule. Edited in the Configure dialog
with the same cadence cards as the Entities Schedule tab (`ScheduleCadenceCards`). The predicate is `active_tenant_service_join`
(`modules/autocount/scheduler.py`). Job types `autocount_doc_feed_run` and
`autocount_doc_feed_backfill` both heartbeat; the worker must import `modules.autocount.sync`
(which imports the handlers) or every doc-feed job stays Pending.

## 8. Wire (frontend contract)

A `DocFeedItem` carries `schedule` (`{incrementalMinutes, reconcileMode, reconcileHours,
reconcileAt}`, always resolved, never null) and `nextPollAt` / `nextSweepAt`. The PUT body is
`{connectionId?, mode, schedule?}`; omitting `schedule` keeps the stored one.

Lists answer the house envelope `{data, total, page}` and take `page`, `page_size` (the same as
`companies.py`). A `DocFeedIssue` row carries `id` (`<feed>:<book>:<docKey>`), `book`, `docKey`,
`docNo`, `docDate`, `sourceModifiedAt`, `kind`, `errors`, `warnings`, `attempts`, `firstAt`,
`lastAt`. A 422 is `{detail: {fieldErrors: {field: message}}, message}`; a 409 is
`{detail: {code, message}}`.

## 9. Sink changes (global, not feed-scoped)

`SorentoSink` gained: `book` (sent as a body key when set, absent otherwise, so every older
caller is byte-identical), `dry_run` on `write_batch` (`?dry_run=true` on every chunk),
`delete_doc_keys`, `errors` on `WriteResult`, and `unchanged` in the delivered set.

## 10. Migration and indexes

`0023_autocount_doc_feed` creates five new tables (no backfill needed: rows appear on first
configure). The models declare the migration's own index names explicitly (never
`index=True`, which auto-names `ix_app_autocount_...` and would double up on a create_all-first
host).

## 11. Delivery-orders pull snapshot (plan 16, BL-SS-286)

The CRM's "Pull from AutoCount" on Delivery Orders is NOT a run-now of this feed: it is a
third `entity` (`delivery_orders`) on the public pull gateway (`/api/v1/autocount/snapshots`,
plan 10 Appendix A), built by the same `autocount_pull_snapshot` job, stored in the same
`ac_pull_snapshot` / `ac_pull_snapshot_row` tables, pruned / expired / audited the same way.
**Contract of record: `documentation/plans/sprint-5/16-autocount-do-pull-snapshot-contract.md`.**
Facts a maintainer needs:

- **Scope:** flat `fromDay` / `toDay` / `docNo` on the build body (MYT doc-date days, 31-day
  cap, floor 2000-01-01 (`BACKFILL_FROM_DEFAULT`), `toDay` <= MYT today; `docNo` alone = the 31 days ending today, filter
  only, the vendor has no by-DocNo door). Stored in `metadata_json` from creation and echoed on
  every response for this entity.
- **Source:** this feed's own `ac_doc_feed` row for `delivery_orders` (its connection and book)
  and the `bydocdate` door via `DocFeedVendor`, one GET per day. `doc_feed/runner.py`'s
  `resolve_vendor` is the shared vendor-side resolution (`_resolve` = `resolve_vendor` + the
  sink / contract-gate half). The feed's `mode` never gates a pull; the pull never touches the
  cursor, ledger, issue rows or the sink.
- **Rows:** the raw vendor DO dict verbatim (D18), one per `DocKey` (greatest `LastModified`),
  ordered `DocDate` asc / `DocKey` asc, `source_ref` column `{book}:DO:{DocKey}`; `book` on the
  header. No `EMPTY_EXTRACT` guard (a scoped range may be empty); any failed day =
  `SOURCE_PAGE_FAILED`, nothing partial; over 10,000 documents = `ROW_LIMIT`.
- **Lifecycle:** same-scope re-attach; a different scope while one is building = 409
  `BUILD_IN_FLIGHT`; the 60 s cooldown applies to the same scope only. The DO build body is
  `doc_feed/snapshot.py`, dispatched from `sync._run_pull_snapshot`.

### 11.1 Goods-received-notes pull snapshot (GRN mirror, lane GRN-PULL-SS)

`goods_receive_notes` is a fourth gateway `entity` built by the SAME code. The snapshot path is
generic over the doc feed: `pull_gateway_service.DOC_FEED_SNAPSHOT_ENTITIES` +
`is_doc_feed_entity`, `parse_doc_scope`, and `doc_feed/snapshot.build_doc_feed_snapshot`, which
reads `feed_row.feed`. Do not add a second builder. The differences from DO: the gate is the
company's `goods_receive_notes` feed row, the door is `/goodsreceivenotebydocdate`, and
`source_ref` is `{book}:GRN:{DocKey}`. **Operator reads** (`/autocount/pull/snapshots*`, session
auth) of a GRN snapshot also need `autocount.sync.read`
(`pull_service.SNAPSHOT_ENTITY_READ_PERMISSION`). Without it, the list hides GRN snapshots and
the header and rows read as an unknown id. Supplier and cost data never widens to
`autocount.pull.read` alone, the same rule as the doc finder's GRN type. The gateway itself is
key + company scoped, like DO, with no per-entity filter, so issuing a key
(`POST /autocount/pull/keys`) also needs every permission in `SNAPSHOT_ENTITY_READ_PERMISSION`
(today `autocount.sync.read`): a key never reads more than its issuer can
(`routers/pull.py` `PULL_KEY_ISSUE_PERMISSIONS`; test `tests/test_s10_s4_pull_key_routes.py`). Contract: section 8 of the plan 16 contract.

## 12. Linked documents on the doc-feed wire (AC-CANCEL-PULL, CRM contract 2.8)

Cancel SO (`XS`), Cancel PO (`XP`), Consignment (`Consignment`) and Consignment Return
(`ConsignmentReturn`) are pulled by the regular `sql_db` ETL tasks (presets in `presets.py`,
`DOCUMENT_PRESETS`), not by this feed. They are delivered on THIS feed's wire shape, because CRM
#1623 ingests them through the same door shape as DO/GRN. Plan and AC:
`documentation/plans/sprint-5/30-autocount-cancel-consignment-pull-acceptance-criteria.md`.

- **Paths and gate:** `cancel_sales_orders`, `cancel_purchase_orders`, `consignments`,
  `consignment_returns`. Each needs contract >= 2.8 with its own name in `entities`
  (`CONTRACT_GATED_ENTITIES`). Below that gate `auto_push` and `approve()` refuse with
  `CONTRACT_GATE`, and rows stay STAGED. This holds for every row of `CONTRACT_GATED_ENTITIES`: there is
  no second list to keep (F1326, brand and branch were missing from it). A CRM that does not answer its
  version is not "too old": the rows stay STAGED too, and the run says that Sorento did not answer.
- **Body:** `{companyCode, book, records}`. `book` is the book of the company's own `delivery_orders`
  feed row, else its `goods_receive_notes` row (`http_source.book.linked_document_book`). It fails
  closed when the company has none.
- **Record:** the SQL header row under its AutoCount column names, with lines under `Details`
  (`CanonicalLinkedDocument.sink_payload`):
  - the ESB's join and fingerprint columns are stripped;
  - decimals are JSON numbers;
  - datetimes are naive MYT `YYYY-MM-DDTHH:MM:SS.fff`;
  - `Note` is capped at 4000 chars.

  The typed canonical fields are the mapping layer only.
- **Identity:** `source_ref` = `{book}:{XS|XP|CSGN|CSGR}:{DocKey}`, the CRM's own derivation, which
  verdicts are matched by. `SqlDbSource.source_ref` uses the same `identity_scope`, so row hashes and
  delete intents agree.
- **Deletions:** a reconcile delete intent goes to `SorentoSink.delete_doc_keys`
  (`{doc_date_from, doc_date_to, doc_keys}`), one chunk at a time, with each chunk's verdicts
  committed before the next is sent.
  - **Window:** the task's `fromDate` (parsed; an invalid value falls back to `2023-01-01`) to MYT
    today.
  - **Owner ruling:** a deleted cancel document must lower the CRM's cancelled qty.
  - **Only refs under the sink's CURRENT `{book}:{CODE}:` prefix are sent.** The body names a book
    and bare DocKeys, so a ref pushed under an older book would delete the CRM's live document with
    the same DocKey in the new book. Such a ref, or one with no integer DocKey, is quarantined with
    a named reason.
- **Raw values:** `SqlDbSource._record_safe` keeps vendor values for these four
  (`vendor_json_value`). Every other document still goes through `json_safe`, whose
  decimal-to-string conversion must never reach this wire.
- **One identity scope everywhere:** every `MappingEngine` construction (paged run, non-paged run,
  preview, simulate) and `SqlDbSource.source_ref` take `identity_scope(...)`. A new construction
  site that passes `company.database_name` makes every verdict miss.
- **Prerequisite:** a company with no doc-feed book shows `delivery_orders` as a blocker on its
  document prerequisite card. A push then fails closed after the contract gate (below 2.8 the
  answer is `CONTRACT_GATE`).

### 12.1 Consignment `TransferedQty` (AC-CONSIGN-PULL, CRM contract 2.9, sorento-crm#1654)

- **What is added.** The `consignment` preset adds `d.TransferedQty AS TransferedQty` to its lines (the quantity
  already transferred out of the consignment). It also adds a `TransferedSum` aggregate to the header `OUTER APPLY`
  and to the fingerprint sweep, because a transfer may not bump the header `LastModified`.
  - `TransferedSum` is ESB-internal (`LINKED_HEADER_INTERNAL_COLUMNS`) and never sent.
  - The mapping layer gains the optional line field `qty_transferred` (`CanonicalConsignmentLine`).
- **Additive and contract-gated.** `CanonicalLinkedDocument.CONTRACT_GATED_LINE_COLUMNS` (consignment:
  `{"TransferedQty": 2.9}`) keeps the column in `Details` only when the consumer's LIVE advertised `/contract`
  version reaches it.
  - The advertised version is `SorentoSink.advertised_contract_version`, set by `sink_for_company` from the probe
    its gate already makes.
  - An unknown or older contract sends the unchanged 2.8 shape. Any other linked document never carries the column.
- **Existing tasks.** `backfill_consignment_transferred_qty` runs in module Alembic `0030_autocount_consign_xfer`,
  and in `update_tenant` gated `< 0.16.0`.
  - Trigger: a task whose stored header is still the #122 text. Every stored query that is still a #122 text is
    rewritten, and `TransferedSum` joins `result_columns`.
  - `TransferedQty` joins `line_result_columns`, and the `qty_transferred` line row is created enabled, only when the
    stored `lineQuery` is now the preset text. A customised line query beside a preset header gets no
    `TransferedQty` and a disabled row, and no warning.
  - A customised header query is left alone with a WARNING (its row is created disabled).
  - Every consignment re-stages once after deploy, by design.

## 13. Billing documents + AR outstanding (plan 32, CRM #1770, contracts 2.6 and 2.10)

Like section 12 these are regular `sql_db` ETL tasks (presets in `presets.py`), not doc feeds. Unlike
section 12 their wire is a **canonical snake_case record**, not the doc-feed shape. Contract copy:
`documentation/plans/sprint-5/32-autocount-billing-feed-contract.md`; plan and UAC: `sprint-5/32-*`.
The CRM's own section 12 and section 14 stay the contract of record. A wire change here without the
matching CRM change is a review finding.

- **Entities and doors.** `invoice` (IV/IVDTL), `cash_sale` (CS/CSDTL), `credit_note` (CN/CNDTL) and
  `debit_note` (DN/DNDTL) all post to `ingest/billing_documents`. The entity name IS the CRM
  `document_type`. `ar_outstanding` posts to `ingest/ar_outstanding`. Neither body carries `book`.
- **E-invoice keys (EINVOICE-LINK-SS, contract 2.21).** `einvoice_link`, `einvoice_uuid`,
  `einvoice_status`, `einvoice_validated_at` on the header, sent only to a CRM advertising >= 2.21 and
  only for the columns the book's header table has (absent = the CRM keeps, null = clears). Read
  null-safe with an `EInvoiceColumns` presence list, so a book without e-invoice keeps syncing. The
  link is a bearer link: never logged. Details: contract copy section 12.
- **Gates.** `billing_documents` needs contract >= 2.6 and `billing_documents` advertised;
  `ar_outstanding` needs >= `ContractVersion(2, 10)` and `ar_outstanding` advertised. A shut
  gate refuses the push, as for every gated entity.
  - **Contract versions compare as `(major, minor)` integers** (`ContractVersion`, BL-SS-289): the
    float literal `2.10` is 2.1. A new two-digit-minor threshold must be built as
    `ContractVersion(2, 10)`.
  - The float wire fields still show 2.10 as `2.1` in the contract-gate banner (BL-SS-307,
    display only).
- **Identity.**
  - Billing header: `{database}:{IV|CS|CN|DN}:{DocKey}`. The ref is filed under the company's database
    name, not the doc-feed book. Billing line: `{header ref}:{DtlKey}`.
  - AR: `{database}:debtor:{Debtor.AutoKey}`. An AR item's ref is the billing document's own ref,
    never prefixed.
  - The `flat_source_ref` branches serve both, so row hashes, delete intents and staged records
    agree.
- **Wire rules** (`CanonicalBillingDocument.sink_payload`):
  - Every listed key is sent every time, null when empty. A push names the whole document, so the
    order family's omit-when-empty rule does not apply.
  - Decimals are JSON numbers.
  - `source_modified_at` is AutoCount's MYT wall time with `+08:00`. The `datetime` transform keeps
    the wall time and labels it UTC; the CRM reads a naive value as UTC.
  - `against_doc_no` is the first non-blank entry of `OurInvoiceNo`. `against_source_ref` is always
    null (the CRM matches by number).
  - Status is `posted` or `cancelled` (`status_values_for`, which the mapping save gate applies too).
- **Line links** (`MappingEngine._mint_plan32_line_refs`). Each preset joins the source line table
  (`SODTL`, `DODTL`, `IVDTL`) only on its own `FromDocType` and reads the owning header's DocKey. The link
  inputs are `link_*_doc_key` and `from_doc_line_key`, and they never go on the wire.
  - **`SO`**: `{database}:{SO DocKey}:{DtlKey}`.
  - **`DO`**: `{book}:DO:{DO DocKey}:{DtlKey}`, DocKey from the `DODTL` join (plan 35, crew ruling 27 Oct:
    the grant exists; the 25 Oct DO-feed-ledger lookup is gone, module 0033 puts the join back on stored
    IV/CS line queries).
    - The book comes from the company's Delivery Orders feed (`billing_link_book`). It is passed as
      `MappingEngine(link_book=)` at every construction site.
    - A DO line that `DODTL` resolves but whose company has no book is a named mapping error, never an
      unlinked push (owner ruling 20 Oct: exact links only).
    - 2025-26 IV lines carry only `FromDocNo` (`FromDocDtlKey` 100% NULL, scout 27 Oct): they go out with
      type + number (the DO header link) and no line ref. A key `DODTL` cannot resolve also sends no ref.
      Never a line guessed from the DO number.
    - An invoice or cash-sale task on a company whose Delivery Orders feed has no book shows
      `delivery_orders` on the document prerequisite card (`has_delivery_order_book`). The
      GRN feed's book does not count.
  - **`IV`** (CN lines): `{database}:IV:{IV DocKey}:{DtlKey}`.
  - Anything else, a NULL key, or an unresolved line sends type + number and no ref.
- **Line cut and fingerprint.**
  - The cut is `(d.SubTotal <> 0 OR d.Qty IS NOT NULL)`. Charge lines with no `ItemCode` are kept;
    pure text lines are dropped. The same cut applies in the header `OUTER APPLY`, the line query and
    the sweep.
  - The fingerprint columns are `LineFp*`, never `LineCount`, because the LineCount guard keys on that
    name.
  - IVDTL and CSDTL also sum `TransferedQty`. `DNDTL` has no `FromDoc*` columns, so the DN preset
    has no `LineFpLinked` and no `FromDoc*` line fields (debit notes have no source document).
- **Package lines** (SS-PACKAGE-LINES). A package is a PARENT line (`ParentDtlKey` 0) plus CHILD lines
  pointing at it, and the first child repeats the parent's amount. The shared service never drops either:
  the line query selects the columns listed per detail table in `presets.BILLING_PACKAGE_COLUMNS` (only
  `IVDTL.ParentDtlKey` is confirmed; an unknown column fails the whole query), and the engine mints
  `parent_line_ref` = `{header ref}:{ParentDtlKey}` from the `parent_dtl_key` input. `line_type` (raw
  `DtlType`) and `parent_line_ref` go on the wire only when the CRM advertises 2.13
  (`advertises_package_lines`). The CRM's `invoiced_sales.counted_line()` decides what counts. `Seq` is
  not a safe key (M2601-1517). Module 0.22.0 / Alembic 0041 (`backfill_billing_package_lines`) moves stored
  invoice line queries onto the new text. Widening to another table or column = one config entry plus a
  backfill for stored queries; until then an operator can add it to one task's query on the Mapping tab.
- **Posting account** (SS-ACCOUNT-NO). Every IV/CS/CN/DN line query selects the line's own
  `d.AccNo AS AccNo` (mapped `AccNo -> account_no`, string, not required). `account_no` goes on the wire
  only when the CRM advertises 2.18 (`advertises_account_no`). Not in the header fingerprint. Module
  0.27.0 / Alembic 0055 (`backfill_billing_account_no`) moves stored line queries that are byte-identical
  to the frozen pre-lane text; a customised query is left alone with one WARNING. The package-lines and
  account-no passes share `_backfill_billing_line_columns`.
- **Drafts and `DocStatus`** (REF check 6.2, scout 27 Oct). `D` = draft: every IV/CS/CN/DN preset carries
  `filterFormula` `DocStatus != "D"`. `E` (5 IV in 2025, one with an AR row) is kept pending the
  owner (BL-SS-311). `CS` has no `DocStatus` column: its header selects `NULL AS DocStatus`, which
  the filter keeps.
- **AR as a debtor-keyed document.** The header is one row per debtor that has any AR row, open or
  not, so a paid-off debtor re-pushes `0` / `[]`. The lines are its open AR items that match exactly
  one billing document by `DocNo` + `DebtorCode`; an item with no single match counts in the total
  only.
  - The match is one-to-one both ways (`ArHits = 1`). Two AR rows on one document would mint a
    duplicate ref and reject the debtor's whole snapshot.
  - A NULL `KnockOffAmt` counts as 0, and a NULL `LastModified` counts as the floor date.
  - Every preset's fingerprint query aliases its key column `DocKey`
    (`SqlDbSource.fetch_fingerprints` reads that exact name).
  - The watermark and date column are the debtor's latest AR `LastModified`. The fingerprint sweep
    catches a knock-off that bumps no `LastModified`.
  - `as_of` is stamped at mapping time (the model default) and is never a SQL column, which would
    re-push every debtor on every run.
  - `ar_outstanding` is in `NO_DELETION_ENTITY_TYPES`: a vanished debtor is counted as `vanished`,
    never deleted.
  - Cancelled rows (`COALESCE(Cancelled, 'F') = 'T'`) are out of the total and the lines on all three
    AR tables (ARDN / ARCN carry `Cancelled`, scout 27 Oct).
  - The remaining REF section 6 confirmations are listed in BL-SS-305.
- **Deletions.** A billing delete intent goes through the ordinary `delete_batch`, with body
  `{companyCode, source_refs}` sent to `ingest/billing_documents/deletions`.
- **Push order.** The beat sweep enqueues credit and debit notes after every other due task
  (`scheduler.sweep_order_key`). This is best effort: jobs run independently, and the CRM fills a
  note's link when its invoice lands later.
- **Not in this lane** (owner, after 25 Oct): the S4 backfill. The SELECT grant (incl. `DODTL`), the REF
  section 6 checks and the draft `filterFormula` landed in plan 35 (`sprint-5/35-autocount-billing-preset-fix.md`).
- **AR knock-offs (`ar_knockoffs`, contract 2.17, lane SS-AR-KNOCKOFFS).** Contract summary: plan 32
  section 14a; CRM copy of record `CONTRACT-ar-knockoffs-feed.md`. One record per `ARInvoice` / `ARDN`
  row matched one-to-one to its billing document (the AR match above, plus `CsHits = 0` for an invoice).
  - The key is the string `DocRef` (`IV:{DocKey}` / `DN:{DocKey}` of the matched billing document), so
    the record's `source_ref` equals the billing 2.6 ref. A document task has exactly one key column; the
    line query re-parses `:doc_key` (`LEFT` + `TRY_CAST(SUBSTRING(...))`) to seek the billing `DocKey`.
    Because the key is not named `DocKey` the fast fingerprint window does not apply; the full sweep runs
    on its interval, like the AR snapshot. The fingerprint query still aliases the key `DocKey`.
  - Lines are paying documents summed per (AR document, paying document): `payment` amount
    `COALESCE(Amount, 0) + COALESCE(DiscountAmt, 0)`, `credit_note` amount `COALESCE(Amount, 0)`, date =
    the paying document's `DocDate`, `HAVING SUM > 0`. Only `KnockOffDocType` `RI` / `RD`. Cancelled and
    draft paying documents are cut.
  - Crew ruling s4: the record also carries the AR row's own `Outstanding` and `Cancelled` (fully paid =
    Outstanding 0; some documents settle outside the knock-off tables). A cancelled AR document is sent,
    flagged. Both are in the fingerprint, so a contra settlement that bumps no `LastModified` still re-sends.
    The fingerprint counts raw knock-off rows on purpose, not the grouped lines.
  - `AR_SNAPSHOT_ENTITY_TYPES` (`ar_outstanding`, `ar_knockoffs`, `ar_documents`, `receivable_accounts`, the GL two) is the one list every "not an edit
    stream" check reads: hourly default cadence, no seconds cadence, not on the docs queue, not a fast
    document. `ar_knockoffs` is in `NO_DELETION_ENTITY_TYPES`, and
    `sweep_order_key` puts it after the credit and debit notes (2).
  - `from_date` 2026-01-01 (the earliest open target window). The first run of the task is the one-off
    history backfill through the regular paged run.
- **AR documents (`ar_documents`, contract 2.26, lane AR-DOCS-FEED-SS).** Contract summary: plan 32 section 14d;
  AC list `plans/autocount/ar-documents-acceptance-criteria.md`. One record per receivable document (invoice, debit
  note, credit note, receipt, refund, contra) with its payment lines and the WHOLE list of matches it makes.
  - The key is the string `DocRef`: the billing document's ref when the book still holds that document, else the
    receivable key (`RI` / `RD` / `RC`); `OR`, `RF`, `CT` for the rest. AutoCount marks no opening balance, so none is
    detected: it goes out as its receivable row. An account can have several rows with no billing document.
  - The line query returns two kinds of row, `payment` and `match`; the canonical record splits them. Figures are
    AutoCount's ringgit columns, never recomputed: a receipt's unapplied is the STORED `LocalUnappliedAmount` (it is not
    always the amount less its matches and refunds). A match has no ringgit column, so one on a document in another
    currency is refused by name.
  - `ScopeDate` is the date floor column: a document from before 1 July 2024 gets the floor when it is open now, was
    matched on or after that day, or was cancelled since. Moving `fromDate` later on a task drops the older documents not sent yet;
    those already sent keep being resent when they change.
    An older document leaves that scope the moment it closes, so the fingerprint query has NO date floor: the sweep
    acts only on documents already sent, re-reads the closed one by key with its lines, and sends that last change. The daily reconcile
    does the same for one that closed before its first fingerprint was stored (`_stage_closed_ar_documents`). An
    older closed document that opens again without a new `LastModified` waits for the daily reconcile.
  - The fingerprint covers amounts, unapplied, cancelled, the matches (count, cash, discount, key sums, first and last
    date, sums weighted by match key so two matches trading places show, latest change of the paid documents) and the
    payment lines (count, sum, returned count, keys and date).
  - Named failures refuse that record only: a discount, a partly returned payment that does not add up, matches above
    the receipt's money, a paid document AutoCount does not hold.
  - Each run counts the book's cash sales not cancelled since the task's `fromDate` (`DocumentPreset.left_out_query`)
    and names the count in the sync result (`cashSales`) and the job log; that money is in no receivable table. A count
    that cannot be read is `cashSalesError`, never the run's error (it would raise an integration alert).
- **Receivable accounts (`receivable_accounts`, contract 2.27, lane SS-RECEIVABLE-FEED).** Contract summary: plan 32 section
  14e; AC list and mapping `plans/autocount/receivable-accounts*.md`. One record per customer account for the Debtor
  statement: its documents, the matches they make, its cheques, its opening balance.
  - One SQL text (`presets.receivable_lines_query`) serves the feed (one account by key) and the read door
    `POST /api/v1/autocount/debtor-statements/read` (`services/debtor_statement_service.py`, codes bound, 20 s, 20,000 rows).
  - The line query reads the WHOLE history. `CanonicalReceivableAccount` works out what each older document had open and
    drops what was closed; `OpeningBalance` is summed in the header query from the ledger. The CRM's add-up check
    therefore compares two calculations: never derive one from the other.
  - The fingerprint is counts, sums, key-weighted sums and `LastModified` sums of everything on the account. The whole
    book is fingerprinted on EVERY incremental run, not hourly: a new match moves no document date.
  - A failed account's row hash is `failed` (`FAILED_ROW_HASH`), whoever refused it: the sweep reads it again, and it holds back
    the end record.
  - An account emptied or deleted in AutoCount is sent once more with nothing on it (`_stage_closed_ar_documents`,
    `_stage_gone_receivable_accounts`).
  - `SyncService.finish_receivable_run` posts `receivable_syncs` after a complete run with nothing failed or waiting.
    That is the page's "Updated" time, so it must stand still otherwise.
  - Stored lean: `raw_json` has no lines and `diff_json` has line counts only.
- **GL journal lines (`gl_journal_lines`, contract 2.19, lane SS-GL-JOURNALS).** Contract summary: plan 32
  section 14b; CRM copy of record `CONTRACT-gl-journal-lines-feed.md`. Fetch only: raw `GLDTL` `JE` lines on
  the accounts named by the `account_prefixes` row (default 500 / 510), one record per month; the CRM decides what counts.
  - The key is the string `Period` (`YYYY-MM`); `flat_source_ref` mints `{db}:JE:{YYYY-MM}` and refuses
    anything that is not a month. The line query reads the month back from `:doc_key` as a seekable
    `TransDate` window. The months come from every `GLDTL` posting (no source type or account filter), so an
    emptied month still re-sends `lines: []`.
  - 5000-line cap per month (`GL_JOURNAL_MAX_LINES`, lane SS-GL-JOURNALS-FEED, plan 80): over it the month is a
    named mapping error on its own; `_read_lines` reads a GL month bounded (`fetchmany(5001)` then `close()`) and
    returns before the run-failing per-document line cap. Resend runbook (four months, both books): plan 80
    section 2.
  - Account prefixes (lane SS-GL-JOURNALS-FEED B, plan 81, module 0.30.0 / Alembic 0058): the header row
    `account_prefixes` (formula `"500,510"`, required, not on the wire) is comma-split and stripped, and the
    record keeps only lines whose `account_no` starts with one; blank or missing is a named error, never
    "send everything". The 5000 cap counts KEPT lines; a month over `GL_JOURNAL_MAX_RAW_LINES` (50000) raw
    lines is refused by name (`_read_lines` bounds at 50001). Prefixes are never put into SQL.
  - The line query's month bounds are `CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END`,
    so a NULL `:doc_key` (Test line query, Source-tab Save) returns no rows instead of SQL Server error 241. Never use
    `TRY_CONVERT`, `TRY_CAST`, `TRY_PARSE`, `FORMAT` or `IIF` in an AutoCount query: they raise error 195 on a database below
    compatibility level 110 (module 0.32.0 / Alembic 0060; 0059 shipped `TRY_CONVERT` and broke prod).
  - A/R credit / debit notes (lane SS-GL-FEED-520, plan 82, module 0.35.0 / Alembic 0063): the queries read
    `GLDTL` `SourceType` `JE`, `RC` (`ARCN`) and `RD` (`ARDN`), each header joined on its own source type
    (`journal_no` = its `DocNo`; the watermark is the latest of the three headers' `LastModified`). The line
    field `source_type` (not on the wire) picks the row: `RC` / `RD` lines keep only the `note_account_prefixes`
    accounts (default `"520"`, Discount Allowed), never their 500 / 510 rows (the Sales CN / DN returns the CRM
    already counts from the documents); every other line keeps `account_prefixes`. A note line with that row
    blank or missing is a named error. Once the note row exists, a line with no `source_type` is a named error
    (never read as JE). The JE default `account_prefixes` is `"500,510,520"` since 0.35.0 (AutoCount Net Sales
    sums 500 + 510 + 520 incl. journals); 0063 widens a stock `"500,510"` row.
  - Debtor and salesperson (lane SALES-CN-AGENT-8DEC, plan 83, module 0.37.0 / Alembic 0066, contract 2.21): the line
    query returns one row per (GL line, salesperson) with `DebtorCode`, `AgentCode`, `KoAmount`, `KoTotal`. `RD` = the
    note's own `SalesAgent`; `RC` = the salespeople of its `ARCNKnockOff` rows (`RI` -> `ARInvoice` -> `IV` / `CS`
    `SalesAgent` by `ARInvoice.SourceType`, `RD` -> `ARDN.SalesAgent`), else the debtor's `SalesAgent`; `JE` none.
    `CanonicalGlJournalLines` folds the rows of one line: two or more salespeople split the GL amount by knock-off
    share, cent-exact with the remainder on the largest share, refs `{ref}:{n}`. Sent only to a CRM advertising >= 2.21
    (below it the split folds back, wire unchanged). The fingerprint carries the month's `RC` knock-off count, sum and
    key sum so a new knock-off re-sends the month.
  - Line refs are NOT prefixed by the record ref: `EntityProfile.line_ref_marker` (`JE`) makes the mapped
    `{SourceKey}:{GLDtlKey}` into `{db}:JE:{SourceKey}:{GLDtlKey}` (contract 2.19).
  - In `AR_SNAPSHOT_ENTITY_TYPES` (hourly, no seconds cadence, not on the docs queue) and
    `NO_DELETION_ENTITY_TYPES`. No prerequisites and no sweep order (a journal names no other record).
- **GL accounts (`gl_accounts`, contract 2.20, lane GL-ACCOUNTS-SS).** Contract summary: plan 32 section 14c;
  plan 79; CRM copy of record `CONTRACT-gl-accounts-feed.md`. One record per book = the whole `GLMast` chart.
  - The key `Book` is the constant `GL`; `flat_source_ref` mints `{db}:GL` and refuses any other key. The line
    query binds `:doc_key` (`WHERE :doc_key = 'GL'`) because the SQL source requires the bind.
  - GLMast has no `LastModified`: the watermark is the 2000-01-01 floor, and the header's `LineCount` +
    `CHECKSUM_AGG(CHECKSUM(AccNo, ParentAccNo, Description, AccType))` move its row hash on any add / edit /
    delete; the fingerprint sweep reads the same aggregates. `source_modified_at` = the read time (mapping).
  - An account's line ref `{db}:GL:{AccNo}` (`line_ref_marker` `GL`) is staging identity only and is NOT on the
    wire; a duplicate `account_no` after trim is a named mapping error.
  - Same sets as the journal lines: `AR_SNAPSHOT_ENTITY_TYPES`,
    `NO_DELETION_ENTITY_TYPES`; no prerequisites. The GL journal 500 / 510 filter does not read it (yet).
