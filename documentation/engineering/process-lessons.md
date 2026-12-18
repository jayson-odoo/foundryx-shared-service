# Process lessons and methodology detail (E2E rig, branching, worktrees, agent teams)

> Moved verbatim from `CLAUDE.md` on 2026-09-05 (slim-index restructure). The rules here still bind; `PRINCIPLES.md` governs on conflict. Update THIS file when the engine changes.

### Sprint-3 F4-foundations process lessons (08→11, learned the hard way)
- **Stale `next-server` port ownership is the #1 time sink.** A sibling worktree's `next start` (or a prior one) holding :3001 serves OLD chunks → the page 400s on chunk hashes / renders an old build / "ChunkLoadError". Never `pkill` by process name; stop your own copy with `scripts/test-copy.sh down <name>` (AGENTS.md "Five entries", entry 2), then check ownership with `lsof -p $(lsof -ti :PORT) | grep cwd`. After a frontend change, `down` then `up` the copy; the copy's `next dev` serves the new code. `next.config` has `output: standalone` so `next start` warns (harmless, still serves).
- **`uvicorn` WITHOUT `--reload` won't pick up new ROUTES/code after edits** - restart it. DB/migration/perm changes ARE seen live (queried fresh). After adding a migration, `scripts/test-copy.sh up <name>` migrates its own clone before live-testing; never run a migration against the live Postgres.
- **A browser "CORS / No Access-Control-Allow-Origin" on ONE endpoint while siblings work = a server 500 on that route** (a 500 thrown before CORS headers attach), NOT a CORS config problem - check the uvicorn log (bit us when a table/route was missing).
- **Alembic revision-id collision**: some migration files use `revision: str = "..."` so a bare `^revision = ` grep misses them - check ALL existing ids (a chosen id already belonged to `tenant_branding`). Collision → "present more than once" + a false "cycle detected".
- **A new core permission doesn't reach existing tenants' Admin roles automatically** - `tenant_admin_grant` is computed at provision/seed. A tenant provisioned before the perm shows "no access" until re-granted (`admin.permissions = tenant_admin_grant(db, tenant_id)`). Worth a migration sweep when adding a core perm.
- **Lint gates the prod build**: no statement-position ternaries (`a ? b() : c()` → `if/else`), no unused imports; **spreading a `Set` needs `Array.from`** (downlevelIteration). `npx eslint <files>` before `npm run build`.
- **Foolproof-UI (reinforced):** a workflow node's bold label is its **editable name**, the type is separate - a node named "Record created" was actually `entity.field_changed`. The card now shows the real type in the subtitle when a custom name diverges, so a name can't masquerade. Apply this "state what it IS" rule to any node/card with an editable name.
- **Live-verification via an agent-driven browser** (historically the retired browser MCP; since 2026-09-04 the `agent-browser` CLI, headless): drive a real session (set inputs via the value-setter + `requestSubmit`), navigate, assert DOM - invaluable for catching the stale-build + perm-grant issues that unit tests miss.

## Development methodology (mandatory order)

This is a strict, governed process - follow it for every feature. Source: the user's `/init` directive + `documentation/development_process/`.

1. **Design first in Figma.** Define design-system variables and components in Figma before coding. Build UI strictly from Figma components.
2. **Component-library discipline.** Reuse components wherever possible. If a new component or variant is needed, build it in the shared component library first, then consume it on the target page - never one-off inline.
3. **Grill → UAC → plan.** Every piece of work starts with a **`grill-me`** session: the user wants to be grilled on the design - frontend AND backend - before any code is written. The grilling resolves the full decision tree.
   - **UAC FIRST, then the plan (MANDATORY).** Once the grill settles the design, **write the User Acceptance Criteria file BEFORE the plan**: `documentation/plans/sprint-<N>/<NN>-<feature>-acceptance-criteria.md`. It is the independently-verifiable Given/When/Then list (per-AC id, grouped by slice, tagged `[BE]`/`[FE]`/`[E2E]`/`[T]`) the feature must satisfy - the **contract**. **THEN** write the plan (`<NN>-<feature>.md`) as the design that *fulfils* the UAC. The Test Execution Report (step 7) is keyed back to the UAC ids (PASS/FAIL/DEFERRED per id). **No plan ships without its UAC file**; a slice is "done" only when its UAC ids pass. Reference format: any existing `*-acceptance-criteria.md` (e.g. `sprint-4/03-...-acceptance-criteria.md`).
   - **Plans live in `documentation/plans/sprint-<N>/`**, numbered + clearly named (e.g. `01-login-page.md`). One plan + one UAC file per feature.
   - **Backlogs live in `documentation/backlogs/backlog.md`** - a single register table (`ID · Title · Source plan link · Priority · Status`). When a plan defers something (hardening, follow-ups, migrations), log it here with a link back to the source plan so it isn't forgotten.
4. **Frontend-first.** UI/UX is the top priority. Build and fine-tune the frontend **before** the backend, using a **mock service behind the service layer** (UI → hook → service → mock) so all states (loading/error/success) are tunable with no backend running. Iterate until the UI/UX is satisfactory.
5. **Backend second.** Only once the frontend is satisfactory, wire the real backend: implement/refactor endpoints (Service-Repository), then swap the mock service for the real `api-client` call. Behaviour swap should be a one-line change at the service boundary.
6. **TDD.** Red-green-refactor, both layers. Frontend component/validation tests (Vitest + React Testing Library) in the frontend phase; backend tests (pytest + httpx) in the backend phase. Tests precede implementation.
7. **Browser verification (former E2E runner retired - user ruling 2026-09-04, plan 23 D15; specs, config and dependency deleted. The lessons below were learned on the retired E2E suite and still apply to agent-browser evidence runs).** `[E2E]` = one recorded `agent-browser` CLI run per user flow, at 375px AND 1280px, evidence under `documentation/plans/sprint-<N>/<NN>-evidence/<slice>/`; it must **simulate real user clicks** (navigate by clicking through the UI) - never shortcut by navigating directly to a page URL, because real users don't know URLs. Run against the mock in the frontend phase, then re-run against the live backend. The QA step produces a Markdown Test Execution Report (User Story / Scenario / Precondition / Steps / Expected / Actual / Remarks) per `AI_Agent_Orchestration_Guide.md` §6.
   - **Spec isolation:** the suite runs `fullyParallel` - a spec that MUTATES shared tenant state (e.g. uninstalling a module on the `default` tenant) breaks concurrent specs mid-run. Such specs must provision a **dedicated tenant** first (operator-API setup is fine; the flow under test stays real clicks). Learned in plan 08: the app-store lifecycle spec on the default tenant intermittently broke a parallel omnichannel spec.
   - **Known env failure:** with real `NEXT_PUBLIC_META_APP_ID`/`NEXT_PUBLIC_META_ES_CONFIG_ID` set in `.env.local`, `omnichannel.spec.ts › connects a channel via Embedded Signup` fails by design (the wizard launches the real Meta SDK; the spec drives the simulated popup). Not a regression - passes with the Meta env unset.
   - **E2E residue accumulates** (learned plan 09): provisioned `e2e-*` tenants are never purged (BL-035) and eventually crowd seeded rows off the tenants list's page 1, breaking `tenants.spec.ts`; a fixed-name entity left by an interrupted run (e.g. `E2E Temp Role`) breaks its spec's next run on the unique-name check. Rules: timestamp every E2E-created name (never a fixed literal), and when the suite fails oddly, suspect residue before code - clean `e2e-%` tenants + leftover `E2E *` rows from the local DB.
   - **Wrong-build gotcha (learned plan 05):** with concurrent worktrees (`.claude/worktrees/*`), whichever process grabbed port 3001 first serves it - an `npm start` from THIS dir silently no-ops if a sibling worktree's server already holds the port, so E2E runs the WRONG branch's build and fails inexplicably (e.g. a menu item missing). Confirm ownership: `lsof -p $(lsof -ti :3001 | head -1) | grep cwd`. After any menu/route/config change, `down` then `up` the test copy before the browser check; each copy has its own frontend port, so a sibling's server cannot serve your build.
   - **Mailbox-asserting E2E rig (learned plan 10):** specs that must READ delivered mail (reset links) need the maildir-handler smtpd, not the plain debug one: `python -m aiosmtpd -n -l localhost:1025 -c aiosmtpd.handlers.Mailbox /tmp/foundryx-e2e-mailbox` - pre-create `tmp/new/cur` subdirs (the handler doesn't) or every send 500s with FileNotFoundError, and check WHO owns :1025 first (a leftover plain `aiosmtpd` from an earlier session binds the port, swallows mail, stores nothing - the same port-owner discipline as 3001/8001). Wiring this into the retired E2E runner global-setup = BL-061. Quoted-printable bodies: strip soft breaks (`=\r?\n`) + decode `=3D` before regexing tokens out of the mail.
8. **Checks.** The seven gate checks must pass on the pull request before merge to `main`; no separate review approval is required for ordinary changes.
9. **Branching.** Each piece of development starts on a new branch named `sprint-<N>/<feature>` (e.g. `sprint-1/login-page`); merge to `main` at green. (`git init` before starting branch-based work if the repo isn't yet versioned.)
   - **Concurrent plans:** park a branch with a `wip(...)` commit before switching to another plan's branch; finish/review/merge the parked branch from a **git worktree** (`.claude/worktrees/<name>`, symlink the backend `.env`/`.venv` + frontend `.env.local` in (gitignored); give the worktree its OWN `npm install --force` - NEVER symlink `node_modules`: a coder agent's `rm -rf node_modules/` follows the symlink and wipes the MAIN checkout's install, killing its dev server (learned 2026-09-04)) so the main checkout stays on the active plan.
   - **Servers track the checked-out code:** uvicorn `--reload` and the served Next build run whatever branch their directory has checked out. After any branch switch (or when working split across a worktree), restart/rebuild the side that moved - a frontend built from branch A against a backend on branch B fails with confusing 404s ("Not Found" alert on new pages was exactly this in plan 08). When a page 404s or perms vanish unexpectedly, check WHICH tree owns the port: `lsof -p $(lsof -ti :3001) | grep cwd`.
   - **One Postgres serves every worktree/branch** (learned plan 09): `init_db`/`bootstrap_db` run from a branch whose permission CSVs lack another branch's rows will DELETE those rows (`sync_permissions` is delete-by-module) - mid-session this silently 403s the other branch's features. Don't reseed from a stale branch while another branch's feature is under test; reseed from the branch you're serving.
   - **After a core migration merges, live-verify on a test copy, whose `up` migrates its own clone** (AGENTS.md "Five entries", entry 2); never migrate or reseed a Postgres that other worktrees share. Earlier, the shared local DB sat behind main: on 2026-09-07 the shared Postgres sat four core revisions behind main and every connection PATCH on every post-#56 backend 500'd with `UndefinedColumn: background_jobs.heartbeat_at`, which looked like a feature bug until the stamp was checked.
   - **The user codes concurrently in the main checkout** (learned plan 10/sprint-2-01): uncommitted user edits appear mid-session and twice blocked a checkout/rebase. ALWAYS `git status` immediately before any branch operation (merge/rebase/checkout) - never assume the tree you saw earlier is still clean. In-flight user wip: ask before touching; `stash → rebase/merge → stash pop` with explicit consent is the proven recovery. Also: a parked branch's wip commit may be AMENDED or superseded by the user between your turns - re-read `git log` before building on it.

### Code-review hard-fail rules
The reviewer rejects: DB queries / raw SQL inside a router; a React component calling axios/fetch instead of going through a custom hook; `any` types (every component exports explicit TS interfaces); raw CSS / injected `<style>` tags; a module altering core DB tables.
Also reject (learned sprint-4/05): a "done" slice still serving a frontend mock with no real backend swap; a new entity column/engine adoption with no backfill for rows/tenants that already exist; code that hardcode-looks-up a tenant-editable key; a new permission with no grant path for existing tenants.

## Definition of Done + recurring-gap gate (learned the hard way - sprint-4/05 Cluster D)

As the codebase grows the early design principles (frontend-first, reuse, foolproof-UI) get lost and slices ship "done" while real user-facing gaps remain. A slice is NOT done until this gate passes - the reviewer checks it, and every builder brief must carry it:

1. **Mock swapped to real.** A frontend-first phase-1 mock (an in-memory `*-service` like `event-billing-service.ts`) is DEBT, not done. The slice is incomplete until the real backend is wired AND verified showing real data. Tag every mock loudly (`PHASE 1 MOCK`) + log a backlog item; never let a mock reach a "verify from the user's perspective" QA pass. (Cost us a whole cluster of fake Aisha/Marcus ticket rows.)
2. **New column/engine on an EXISTING entity needs a BACKFILL migration**, not just seed-if-absent. Adding the status engine to `tickets` left old rows `status_id=NULL` (transition-from-None 500) and existing tenant graphs un-seeded. `update_tenant` seed-if-absent does NOT repair rows/graphs that already exist - ship a backfill (legacy enum → status_id; repair existing tenant graphs).
3. **Tenant-editable KEYS are a code contract.** Code that looks a status up by key (`"issued"`, `"transferred"`) breaks the instant a tenant renames it. Either lock keys from tenant editing (system rows) or never hardcode-lookup an editable key. (A tenant forked the ticket graph to Draft/Confirmed → every scan/transfer 409'd.)
4. **A new core/module permission does NOT reach existing tenants' Admin** - the grant is computed at provision/seed. Adding a perm needs a grant sweep (migration or `tenant_admin_grant` re-run) for existing tenants, else the feature silently 403s / the action is invisible. (Recurring - the Nominate action was hidden until re-granted.)
5. **Verify end-to-end with REAL data from the user's perspective**, at 375px AND 1280px, on a test copy started by `up` (its own frontend and backend ports, AGENTS.md "Five entries" entry 2). Tests passing ≠ user-verifiable: conftest uses `create_all`, so a broken Alembic migration (e.g. a revision id > 32 chars vs `alembic_version.version_num VARCHAR(32)`) passes the suite yet breaks every real deploy.

### Agents-team orchestration (hand-run history - sprint-4/05)
The rules below describe the old hand-run subagent team (coder → tester → reviewer). Infinitary tasks use one builder per task (AGENTS.md "Subagent crew"); these rules now apply to the builder's brief and checks.
Building a slice with a subagent team held quality far better than solo as the codebase grew. Make it repeatable:
- **Every brief MUST embed the Definition-of-Done gate above + the hard-fail rules** - a subagent starts with zero project memory, so the brief is its only guardrail. Don't assume it knows frontend-first/reuse/foolproof-UI; state them.
- **Audit before building.** An Explore agent producing a per-AC gap matrix (backend exists? frontend exists/mock/missing?) before any coder runs prevents building blind and surfaces the mock/backfill/perm gaps early.
- **Sequential coders on a shared branch** (not parallel same-tree) when tasks touch overlapping files - parallel edits to one working tree race. Use worktree isolation only when tasks are file-disjoint AND each worktree has its own node_modules/.venv.
- **The builder verifies from the USER's perspective** (real clicks, real data, a test copy) and writes an AC-id-keyed PASS/FAIL/DEFERRED report - not just green pytest. The reviewer re-checks the recurring-gap gate, not only correctness.
- **A deploy drain is not a run boundary.** Blue/green stops the old colour after 30s; any worker job longer than that (a 4-minute PO sync, 2026-09-07) dies mid-run with its `running` status intact and its task skipped by every later tick. A long job must heartbeat at every checkpoint and a sweep (startup + scheduler) must release the orphan; a human running SQL is the failure mode, not the fix (`storage-and-background-jobs.md`, job liveness bullet).

## AutoCount Service reference tables + gotchas (plan 22, sprint-5/01..08)

`modules/autocount/` (ERP -> Sorento ESB): a task's `AcEntityConfig.source_impl` decides
which extraction engine reads it. `autocount_http` (sprint-5/08, AC-08-40) is the newest and
the ONLY open-(no-auth)-connection path; the earlier two stay the SQL/legacy-vendor-API
options.

### Source-impl table

| `source_impl` | Reads | Registered in | Notes |
|---|---|---|---|
| `sql_db` | Direct read-only SQL, any dialect | `sql_source/source.py` (`register_sql_db_source`) | plan 22; the paged watermark loop lives in `sync.py`'s `_run_paged_sql_db` |
| `autocount_http` | AutoCount's own open (no-auth) REST API, one page at a time | `http_source/source.py` (`register_http_source`) | sprint-5/08; only the six entities in `presets.HTTP_ENTITY_TYPES` (product, customer, warehouse, product_category, brand, unit_of_measure) |
| `autocount_read` | Legacy session-authenticated vendor HTTP wrapper | `sources.py` (`_autocount_read_factory`) | plans 13-16; still the path for SO/PO/SPO document tasks against a BASIC-auth connection |

### `autocount_http` preset table (`presets.HTTP_PRESETS`)

| Entity | Path | Key field(s) | Watermark | `distinctOf` |
|---|---|---|---|---|
| product | `/itembypage` | `ItemCode` | `LastModified` | - |
| customer | `/debtorbypage` | `AccNo` | `LastModified` | - |
| warehouse | `/location` | `Location` | none | - |
| product_category | `/ItemGroup` | `ItemGroup` | none | - |
| brand | `/ItemBrand` | `ItemBrand` | none | - |
| unit_of_measure | `/itembypage` | `value` (synthetic) | none | `BaseUOM`, `SalesUOM`, `PurchaseUOM` |

### Run-mode table (shared by `sql_db` and `autocount_http`)

| Mode | Trigger | Behaviour |
|---|---|---|
| `manual` | operator clicks Run Now / Preview | one pass against the watermark (a full extract only when the task has no watermark field) |
| `incremental` | sweep, due `next_incremental_at` | same read as `manual`, scheduled |
| `reconcile` | sweep, due `next_reconcile_at`, or an operator repush | full extract, hash-diffs every row against `ac_row_hash`, stages missing refs as deletes (20% / 50-row safety guard) |

### Gotcha: `pageSize` above ~1000 silently clamps, trust the ECHOED paging fields

`autocount_http`'s page walk REQUESTS `pageSize=1000` (`http_source/source.py:
DEFAULT_PAGE_SIZE`), but the live wrapper (`autocount-wrapper.example`) has been observed CLAMPING a
larger request (5000 tried live) down to roughly 200 with no error status at all - it just
echoes the CLAMPED `PageSize`/`TotalPages`/`Page` back in the response body. The walk loop
must therefore trust the ECHOED values on every page, never the value it requested, and must
never assume the population fits in one page just because the requested `pageSize` implied it
would.

### Gotcha: a registration inside a module install hook is API-process-only

`register_http_source()` (`http_source/source.py`) was called only from `bootstrap.py`'s
`install()`, which runs in the API process (`load_modules`) at boot and never on the Celery
worker - every `autocount_http` task and every pull-gateway snapshot build failed for real on
the worker with `No AutoCount source implementation registered for 'autocount_http'`
(2026-09-21 prod incident), invisible to eager dev/test which always runs inline in the API
process. `sql_db` never had this problem because `sync.py` calls `register_sql_db_source()` at
its OWN module level, and the worker's task file (`app/workflow_engine/worker.py`) explicitly
imports `modules.autocount.sync` - fixed by making `http_source/source.py` register itself the
same way, at import time, not only inside the callable the install hook invokes. General rule:
anything the Celery worker needs to run a task (a job handler, a source-impl factory, a
provider) must register on the worker's OWN import chain - `app/workflow_engine/worker.py`'s
bottom-of-file imports, or a function called from one of them - never only from a module's
`install()`/`register_engine_entities()` hook, which a worker process only reaches via
`_ensure_module_nodes()`/`boot_module_hooks()`, itself called only by the workflow-run tasks
(`run_workflow_task`, `wake_serialized_task`, the omnichannel wait/broadcast sweeps) - NOT by
`app/jobs/worker.py`'s `jobs.run` task, which dispatches straight off `app.jobs.registry`
with no module-boot call of its own. Pin the invariant with a subprocess test
(`tests/test_worker_module_boot.py`) that imports only `app.workflow_engine.worker` in a fresh
`sqlite://` process and asserts the registry is fully populated - an in-process test can pass
for the wrong reason once an earlier fixture/test in the same process has already registered
things the real path never would.

**Follow-up, same PR (#80 part 2, 2026-09-21):** `app/jobs/worker.py`'s `jobs.run` task
(`run_job_task`) is exactly the case named above - it never called
`_ensure_module_nodes()`/`boot_module_hooks()` at all, relying entirely on
`app/workflow_engine/worker.py`'s bottom-of-file explicit imports. `storage_migration`/
`sql_db`/`autocount_http`/the meetings handlers dodge this because each registers at its OWN
module's import time and that module is explicitly imported there - but omnichannel's four job
handlers (contacts export, broadcast send, report export, respond.io migration) register only
inside `register_engine_entities()`, reachable exclusively through `boot_module_hooks()`.
Before sprint-5/11 S1 (PR #76) this was still a RACE, because `jobs.run` shared the same
`workflow` Celery process as `workflows.run_workflow`/`wake_serialized_task` - either task
running first warmed `_ensure_module_nodes()` as a side effect. Once PR #76 routed `jobs.run`
onto its OWN dedicated `worker_jobs` process (consumes ONLY the `jobs` queue), the race became
a certainty: no workflow-run task ever executes there, so those four job types were
PERMANENTLY unknown - `UnknownJobType` on every single dispatch. Fixed structurally, not with a
fifth hand-listed import: `run_job_task` now calls `_ensure_module_nodes()` itself
(failure-isolated, log-and-continue - `boot_module_hooks()` already isolates per module) before
touching `app.jobs.registry`, so a sixth module's job handler registers automatically too. The
drift test asserts against an INDEPENDENTLY DERIVED expected set (a static grep of
`register_job_handler(` call sites across the source tree, not a hardcoded list) and calls
`run_job_task` directly (not a hand-call to the boot helper) - a first draft of this test called
the helper itself and passed regardless of whether the fix was in `run_job_task`, the exact
"test passes for the wrong reason" trap this same file already warns about for `http_source`.

### AutoCount human-invoked pull (plan 10, sprint-5/10) - what each stage owns

The pull path is a SNAPSHOT builder, not the push path's staged-diff machinery - no
`ac_staged_record`, no `ac_row_hash`, no watermark advance, ever (D6). Four stages, in order:

- **Delivery mode** - `delivery_mode` on the EXISTING `ac_entity_config` task row (`push`
  default), activated per (company, entity) pair. A `pull` task never runs on the 60 s sweep; a
  build is always operator- or consumer-triggered (D1/D2). `stock_balance` is pull-only today,
  gated by contract version (D4) - the Push option is hidden, not removed, and opens with no code
  change once Sorento serves contract 2.5 (BL-SS-207).
- **Lookups / enrich** - a GENERAL, operator-configurable ordered list on ANY HTTP task (D3, R9),
  not a product-only block: N endpoints, N join pairs, operator-named aliases, multi-hop by
  evaluation order. Values MERGE onto the source row before de-dup/hash/mapping, so an alias reads
  as an ordinary column everywhere downstream. Preview matched/missed counts are a 50-row SAMPLE
  of BOTH the main page and the lookup page (BL-SS-222) - never the population; the S2 editor must
  label them as samples, not totals. A formula naming an alias fails to PARSE (not just returns
  null) on a row that missed the lookup, because the miss leaves the alias key absent from
  `known_variables` (BL-SS-221).
- **Combine/reduce** - a general, operator-configurable step on ANY HTTP task (D5, R11): computed
  columns, require rules, group-by with measures and carried columns, per-measure rounding,
  ordered drop rules - bounded (one per task, no joins, no nested grouping) and expressed entirely
  in the EXISTING formula engine, never a hand-rolled reducer. Each formula stage gets its OWN
  variable scope (D32) - a forward reference or a post-group name used pre-group is a save-time
  422, not a runtime surprise. `combine: null` on the wire CLEARS the stored block; an omitted key
  KEEPS it; a cleared combine is never auto-reseeded from the preset (D29). The ONLY place a
  require/drop formula's return-type is checked against REAL sample data is `preview_http`
  (BL-SS-226) - a real task Save has no stored sample to check against.

### The 2026-09-20/21 worker-starvation incident, and the rule it teaches (plan 11 S1)

`foundryx_ss_worker_workflow` ran `celery -A app.workflow_engine.worker worker -Q workflow`
with no `-c` on a 1-vCPU host, so there was exactly ONE `ForkPoolWorker` on the whole
`workflow` queue - and `jobs.run` (the generic `background_jobs` dispatch task; in this case
an AutoCount supplier sync) shared that ONE process with every 60s beat tick in the platform
(`workflows.run_due`, `autocount.etl_sweep`, `status.reevaluate_time_based`, ...). A `jobs.run`
for that sync started 2026-09-20T17:15:33Z and never returned. Every beat tick after it was
published, received by the worker's `MainProcess`, and never executed for 8+ hours - **the
diagnose signature is "received by MainProcess, never executed"**, not a missing/failed
publish; check `celery events`/logs for a task that shows as received with no matching
"succeeded"/"failed" line, not a broker-connectivity symptom. Beat itself was healthy the
whole time (it kept publishing on schedule) - a beat-side heartbeat would have reported
everything fine, which is why the liveness signal has to be stamped by the CONSUMING worker,
per queue, not by beat.

Three compounding gaps, all present at once: (1) no `task_time_limit`/`task_soft_time_limit`
anywhere on the app, so a hung task holds its slot forever; (2) no
`worker_prefetch_multiplier` set (Celery default 4), so the blocked child could hold several
beat messages in its prefetch buffer at once; (3) `create_engine` passed no `connect_args`, so
worker Postgres sessions had no `statement_timeout`/`lock_timeout`/
`idle_in_transaction_session_timeout` - the vendor HTTP client and the Sorento sink both carry
their own timeouts, so whatever hung was something with none (a Postgres lock wait or a raw
driver socket). And the reason the symptom lasted 8 hours instead of 15 minutes: the ONLY
caller of the orphan sweep outside app startup was the AutoCount scheduler's own beat tick -
itself queued behind the very job it exists to recover from.

**The rule this incident teaches (D16): a sweep - or any recovery/liveness mechanism - must
never share a queue with the jobs it recovers from.** Concretely (sprint-5/11 S1,
`app/workflow_engine/worker.py`): `jobs.run` now routes onto a dedicated `jobs` queue with its
own compose worker (`worker_jobs`, lossless rollout - `worker_workflow` keeps the task
registered so an already-queued message still runs); `worker_prefetch_multiplier=1` on the
shared app; every task is time-limited (tick family: soft 300s/hard 330s app defaults;
`jobs.run`: its own generous settings-driven bound, `background_job_soft_time_limit_seconds`,
default 7200s, sized above the longest legitimate build); a wedged `jobs.run` fails
cooperatively on `celery.exceptions.SoftTimeLimitExceeded` (`app/jobs/service.py::run_job`,
caught BEFORE the generic `except Exception` so it gets its own sentence and closes module
bookkeeping via the shared `close_module_bookkeeping` helper, never the generic "Job crashed"
text); the orphan sweep gets its OWN 5-minute beat tick (`jobs.sweep_orphaned`) explicitly
routed onto `workflow`, decoupled from the AutoCount scheduler entirely; worker Postgres
sessions get settings-driven timeouts via `app/database.py::worker_connect_args()`, wired ONLY
into the worker compose services, never the API; and `ops.ping` stamps a per-queue Redis
liveness key every 60s, read by the operator route `GET /platform/ops/queues` - a wedged
worker is now visible within minutes, not discovered by hand hours later.

**The other half of the same incident class (2026-09-21), and the rule S2 teaches: a RUNNING
sweep does not cover a message that never arrives at all.** A `sales_order` `autocount_sync`
job was created `pending` right as a deploy restarted the `worker_jobs` process - the Celery
message itself was lost, so the job could never become `running` and therefore never trip
`fail_orphaned_running_jobs` (RUNNING-only by design). Every scheduler tick afterwards wrote a
`skipped` run ("A run for this task was still in progress") because the AutoCount overlap
guard's own liveness check only judged a RUNNING in-flight job; a PENDING one of any age read
as "a backlogged queue", exactly the assumption this incident breaks. The job sat for 8+ hours
until the owner reset it by hand in SQL (job -> `failed`, `ac_sync_run` -> FAILED/Interrupted).
Owner ruling R6 (D12/D13): undispatched pending jobs are FAILED, never re-dispatched - a
re-enqueue could race the original lost message if it is somehow delivered late, and two
workers executing the same job would double-push; failing costs one minute; the next tick
finds nothing in flight and enqueues a fresh job. `JobService.fail_undispatched_pending_jobs`
(sprint-5/11 S2, `app/jobs/service.py`) fails every job with `status == pending` AND
`started_at IS NULL` AND `created_at` older than
`background_job_undispatched_after_minutes` (default 60, floor 15 - higher than the
RUNNING-orphan floor of 5, because a busy queue can legitimately sit PENDING far longer than a
heartbeat gap) with its own `UNDISPATCHED_ERROR` sentence (never the RUNNING sweep's
`ORPHANED_ERROR` - a lost message and a dead worker are different incidents), and - UNLIKE the
RUNNING sweep - is NOT restricted to `heartbeats=True` types, because a job that never started
never had a chance to declare liveness at all. It closes module bookkeeping through the same
`close_module_bookkeeping` helper S1 extracted, so an open `ac_sync_run` row closes identically
regardless of which sweep caught the job. `jobs.sweep_orphaned` (the S1 beat tick, still on
`workflow`, still every 5 minutes) now runs BOTH sweeps in one invocation, so every job type
recovers without a scheduler in front of it; the AutoCount scheduler's own overlap guard gets a
sibling branch next to its RUNNING-orphan branch, sweeping exactly the stale PENDING in-flight
job by `job_id` and proceeding with the tick, one-for-one with the RUNNING case. A fresh
PENDING job (genuinely queued, not lost) is left untouched either way.
- **Snapshot store + gateway** - a pull run writes ONE immutable snapshot row + its pages, kept
  for the newest 3 per (company, entity) with a 24 h TTL (module constants today, BL-SS-231). The
  public gateway (`/api/v1/autocount`, D8/D9, `X-API-Key`) and the session-authed operator routes
  (`/autocount/pull`) both project the SAME `snapshot_header`/`gateway_snapshot_header` but with
  DIFFERENT field names by design (`id`/`entityType`/`companyId` vs `snapshotId`/`entity`/
  `companyCode`, BL-SS-228) - never assume the two schemas should converge. Every gateway response
  carries `Cache-Control: no-store`; `page` is REJECTED past `1000000`, never clamped (only
  `pageSize` clamps). See `documentation/plans/sprint-5/10-autocount-pull-review.md` Appendix A6
  for the full, code-verified error-code ladder (six codes were added by the S4 security round and
  went undocumented in the contract table for a full sprint - re-grep `code="` on every gateway
  file whenever that appendix is touched, don't trust the table alone).

### Agent-process lessons (plan 10 S6 docs pass, 2026-09-20)

- **A tester agent must never edit application code, even as a throwaway scratch check** - a
  scratch edit left uncommitted in a shared worktree is indistinguishable from a real change to
  the next agent reading `git status`, and a shared Postgres means a "just checking" code path can
  have side effects.
- **`git stash` is forbidden in a shared worktree** (repeated house rule, worth restating because
  plan 10's lane hosted coder, tester AND reviewer sessions across the same checkout at different
  times) - the stash stack is process-global; a bare `git stash`/`pop` can swallow or apply another
  session's work. Use a tagged WIP commit instead.
- **A coder should diff their OWN pathspec before committing**, not `git add -A` - a shared
  worktree accumulates other agents' in-flight edits (evidence dirs, scratch files) that a broad
  add would sweep into an unrelated commit.
- **`pytest tests/test_s10_` (bare prefix, no glob) collects ZERO tests** - pytest treats a bare
  string as a path, not a name filter; the working forms are `pytest tests/ -k test_s10_` or a
  real glob the shell expands (`pytest tests/test_s10_*.py`).
- **`test_autocount*.py` does NOT match `test_s10_*.py`** - this plan's ~90 S1-S6 test files are
  ALL named `test_s10_<slice>_<topic>.py`, a disjoint prefix from the module's ~45 pre-existing
  `test_autocount_*.py` files. A "run the autocount suite" command using only the old glob silently
  skips every plan-10 test with no error.
- **A dirty working tree is not evidence of anything** - `git status --short` showing modified
  files proves edits exist, not that they are correct, tested, or even related to the task at
  hand; always re-run the specific test/build that proves the claim, never cite tree dirtiness as
  a substitute.

### Backend test-suite speed: template-DB + pytest-xdist (sprint-5, test/suite-speed-xdist-template-db)

- **Why the suite was slow.** `tests/conftest.py`'s `session_factory` (mirrored by
  `ideation_session_factory` and `meetings_session_factory`) was FUNCTION-scoped: every single test
  built a brand-new in-memory SQLite engine, ATTACHed the module schema dbs (`omni`, `ideation`,
  `meetings`), ran `create_all` across four metadata bases, and executed seven seeders (statuses,
  tenant transitions, default tenant, platform tenant, permissions, platform admin, platform
  templates) plus a real `bootstrap_modules` + `AppStoreService(...).install(...)` module-wiring
  pass. Measured at ~0.6-0.7s of pure fixture SETUP per test (test body itself: 0.01-0.06s) -
  across ~5,300 tests that is the whole ~1 hour.
- **The template-DB pattern.** Split each `*_session_factory` fixture in two: a SESSION-scoped
  `_..._template` fixture builds the seeded database exactly ONCE PER WORKER PROCESS (identical
  code path, same seeders, same module install - under xdist that is 3 fixtures x N worker
  processes, not once for the whole run), then captures it as raw bytes via
  `sqlite3.Connection.serialize()`
  - one blob per database (`main` plus every ATTACHed schema db). The public, function-scoped
  fixture (same name/signature every test already used - no test file changed) creates a fresh
  engine, ATTACHes the same schema names, then instant-copies the template in with
  `sqlite3.Connection.deserialize()`. Measured: the same 50-test subset
  (`test_autocount_pipeline.py`, serial) went from 19.43s to 1.38s wall (`--durations=0` showed
  per-test setup drop from ~0.64s to effectively 0 after the one-time template build).
- **`Connection.backup()` cannot do this** - the stdlib's Python binding always writes into the
  TARGET connection's `"main"` database; there is no destination-name parameter, so it can copy a
  template's `main` into a fresh `main` but can never fill a fresh connection's ATTACHed `omni`/
  `meetings` database from a template's `omni`/`meetings`. `serialize()`/`deserialize()` both accept
  an explicit `name=` on EITHER side (Python 3.11+), which is the only way to reproduce a
  multi-ATTACHed-db SQLite connection by copy instead of by re-running DDL + seed SQL.
  Process-global side effects that live OUTSIDE the DB (the webchat preflight session-factory
  pointer + its origin cache, `modules.omnichannel.services.webchat_visitor_service`) stayed
  per-test, unchanged, on the function-scoped fixture - only the DB-building work moved to the
  session-scoped template.
- **pytest-xdist caveat: `--dist loadfile`, not `--dist load`.** Several conftest fixtures rely on
  PROCESS-global mutable state shared across a test FILE's own fixtures (module registries like
  `ERRORED_MODULES`, the webchat preflight pointer, autouse `httpx.Client.send` monkeypatches
  scoped by filename regex) - `loadfile` keeps every test in one file on the same worker process,
  so a file's tests interact with shared state exactly like they did pre-xdist. Each xdist worker IS
  a separate OS process, so cross-FILE global-state leakage that would matter under `load` (which
  can split one file's tests across workers) is a non-issue either way once state is scoped
  per-process; `loadfile` is the conservative choice made without auditing every file for
  cross-file assumptions. **`loadfile` does NOT protect against process-global state that leaks
  across files landing on the SAME worker** - it only guarantees one file's own tests share a
  process, not that two different files sharing that worker are isolated from each other.
- **Review-round finding: a hardcoded `finally: settings.<field> = None` restore (instead of
  `monkeypatch.setattr`) is an xdist-only landmine, not a DB leak.** `pytest.ini`'s `addopts`
  used to bake `-n`/`--dist` in; when it did, `test_omnichannel_channels_messenger.py`'s
  `finally: settings.meta_app_secret = None` (restoring to a value the conftest default never
  uses - the default is `""`) would poison any OTHER test on the same worker that calls
  `Settings.model_validate({**settings.model_dump(), ...})` (`test_autocount_line_fingerprint_
  sweep.py`), since `meta_app_secret: str` rejects `None` at validation. The two files pass in
  isolation and even under `-n auto --dist loadfile` most of the time (worker assignment is not
  deterministic) - the tell is a failure that comes and goes between otherwise-identical runs.
  Diagnose by reproducing serially with both files forced onto one process in the suspected
  leaking order: `pytest -n 0 <leaking_file> <victim_file>`; `-n auto --dist loadfile` alone will
  NOT reliably reproduce it (worker/file assignment varies run to run). The fix is always
  `monkeypatch.setattr(settings, "<field>", <value>)` (auto-restored per test, per-test isolated
  even when two tests share a worker) - never a manual mutate-then-restore on a shared singleton.
- **`-p no:xdist` also strips xdist's OWN CLI options** (`-n`, `--dist`) - if a command line passes
  both, `pytest -p no:xdist -n auto --dist loadfile` errors with "unrecognized arguments: -n
  --dist". Use `-n 0` instead (xdist plugin stays registered, just spawns zero worker processes =
  runs serially in the main process) to prove a change is green without parallelism.
- **Review-round ruling: xdist is opt-in, not baked into `pytest.ini`'s `addopts`.** A bare
  `pytest` / `pytest tests/test_x.py::test_y` must stay serial and cheap on the shared machine (no
  worker-pool spin-up for a single test) - `addopts` carries only `-m "not live"`. Full-suite runs
  ask for parallelism explicitly: `python -m pytest -q -n auto --dist loadfile` (~3 min on 10
  cores). CI's `test-backend` job (PR #75) passes `-n auto --dist loadfile` explicitly in its
  workflow command; it does NOT get it for free from `addopts` anymore.
- **The one pre-existing `test_omnichannel_channels_webchat.py` failure this PR was briefed to
  expect** (`test_loader_route_serves_js_with_headers_and_substitutions`, sensitive to
  `FRONTEND_URL`) did not reproduce here - the lane's symlinked `.env` already carried
  `FRONTEND_URL=http://localhost:3001`. Full suite (5,233 tests total): 5232 passed, 1 skipped, 0
  failed under xdist (`-n auto --dist loadfile`, 10 workers, 158s / 2m38s wall) AND serially (`-n
  0`, template-DB win alone, no parallelism, 703s / 11m43s wall - vs the ~1h this PR was briefed
  against, the template-DB half of the fix already accounts for most of the win; xdist's `-n auto`
  then divides that further by the core count).
- **A worker OOM looks like a hang (PR #253, 2026-11-17).** FastAPI classifies dependency
  callables through `functools.lru_cache(maxsize=4096)` caches keyed by the callable; every test's
  fresh `get_db` override closure pinned its sessionmaker -> engine -> whole in-memory DB, so each
  xdist worker plateaued at ~4.5 GB. On a 16 GB, 4-core runner the kernel killed a worker ("node
  down: Not properly terminated") and xdist then waited forever until the 30 min job timeout.
  `tests/conftest.py` now clears those caches after every test (`_clear_fastapi_callable_caches`, landed by both PR #253 and SS-CI-TIMEOUT #263;
  guarded by `tests/test_conftest_memory.py`). If a suite run stalls at the end, check `dmesg` for
  `oom-kill` and the log for `node down` before blaming a test, and fix the memory rather than only raising the timeout.

### Preview-as-a-job lessons (sprint-5/11 S4, `preview_job.py`/`preview_job_service.py`)

- **A FastAPI `Depends(get_http_transport)` override is invisible to a plain function call.**
  Eager mode (`CELERY_TASK_ALWAYS_EAGER=true`) runs the job handler INLINE in the same request
  the router resolved a test-stub transport for via `Depends()` - but the generic
  `JobService.enqueue()` -> `run_job(db, job_id)` dispatch calls the registered handler with
  exactly `(db, job)`, no room for a transport kwarg. `PreviewJobService._run()` only takes the
  bespoke "claim + call the handler directly with `transport=`" path when a transport is
  ACTUALLY present (i.e., under a test override); every real call (transport always `None`)
  still goes through the ordinary `enqueue()`/`run_job()` contract, so production behaviour and
  its exception isolation are untouched.
- **A grouped `Decimal` measure crashes a raw JSON column, not a Pydantic response.** The OLD
  synchronous `preview_http` route returned a Pydantic `HttpPreviewResponse` whose own JSON
  encoder wire-serialises a `Decimal` as a string; storing the SAME rows straight into
  `background_jobs.result_json` (a plain `json.dumps` under the hood) raises
  `TypeError: Object of type Decimal is not JSON serializable` the first time a combine-carrying
  preview grouped a numeric measure. Fix: build the actual `HttpPreviewResponse`/`EtlTaskResponse`
  models inside the handler and store `.model_dump(mode="json")`, never a hand-rolled dict of the
  same fields.
- **A module-column claim (`AcEntityConfig.preview_job_id`) is ONE per TASK, not one per scope.**
  A `sample` Test and a `full` Run-preview share the SAME claim column, so re-attaching on
  `task.previewJobId` can hand either FE hook a job that belongs to the OTHER scope. Each hook
  must check the polled job's own top-level `scope` field before treating a terminal state as
  its own success/failure - otherwise a Test button silently shows a fabricated error for a
  Run-preview job it never started (and vice versa).
- **Eager mode makes a preview job's `queued`/`running` states genuinely unobservable in local
  dev** - the POST does not return until the handler has already finished, so a live-verify pass
  against `CELERY_TASK_ALWAYS_EAGER=true` can only ever screenshot the terminal (`done`/`failed`)
  state, never the progress strip or a cancel-mid-walk. The `[E2E]` progress/cancel screenshots
  need a real Celery worker (`CELERY_TASK_ALWAYS_EAGER=false`), deferred to this plan's own S7
  live-replay slice - the RED tests cover the mechanics directly (setting the job row's status
  mid-test) instead.
