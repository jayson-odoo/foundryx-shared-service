# CLAUDE.md

> **Read `PRINCIPLES.md` FIRST.** It is the slim, always-true contract: methodology order, design mandates, layering, Definition-of-Done gate, code-review hard-fail rules. **It governs on conflict.** This file is the INDEX: what the repo is, how to run it, the standing conventions, and one pointer per engine into `documentation/engineering/` where the detailed rules live. Read an engine doc on demand when your plan names it. `AGENTS.md` is the real file; `CLAUDE.md` is a symlink to it.

## What this is (shared-service fork)

**Foundryx Shared Service Platform** - a central, multi-tenant **service host** forked from Foundryx EMS. The platform provides the shared spine (auth, RBAC, tenants, users, the App-Store "Services" catalog, and the core engines: status, rule, template, workflow, form, import, terminology, document, numbering) and each installable **Service** (module) plugs into it. Services today: `omnichannel` (WhatsApp-as-a-service, respond.io-style public gateway + consumer webhooks) and `autocount` (AutoCount ERP -> Sorento CRM ESB: API or direct-DB source, mapping engine, Sorento sink). The EMS domain (events / CRM / finance / profiles) is **stripped** - `documentation/engineering/ems-module-historical.md` is reference only, but every engineering rule it illustrates still applies.

Two independently-runnable apps + governing docs:
- `service_frontend/` - Next.js 15 (App Router), React 19, Tailwind 4, Metronic v9.2.7 demo1.
- `service_backend/` - FastAPI + SQLAlchemy + Pydantic v2; owns auth and all domain data. Modules under `service_backend/modules/<name>/`.
- `documentation/development_process/` - governance + orchestration guides; `documentation/plans/sprint-<N>/` - UAC + plan per feature; `documentation/backlogs/backlog.md` - the single deferred-work register; `documentation/engineering/` - the per-engine reference (moved out of this file 2026-09-05).

## Commands

### Backend (`service_backend/`, port 8001)
```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python -m scripts.bootstrap_db                 # role+db -> alembic upgrade head -> seed (canonical; use for ANY schema change)
python -m scripts.init_db                      # quick create_all + seed (NEVER adds a column to an existing table)
uvicorn app.main:app --reload --port 8001      # docs at :8001/docs
python -m pytest -q                            # pytest + httpx; conftest = in-memory sqlite, seeded ONCE per WORKER PROCESS then byte-copied per test (template-DB pattern); migrations INVISIBLE to it. Bare `pytest` stays serial (~3s/file); full suite = `python -m pytest -q -n auto --dist loadfile` (parallel, ~3 min on 10 cores) - xdist is opt-in, not baked into addopts.
```
- **DB = Postgres everywhere** (native, no Docker): `DATABASE_URL=postgresql://foundryx:foundryx@localhost:5432/foundryx_service`. Module schemas (`app_<name>`) need Postgres. Core migrations = `alembic/` (`alembic revision --autogenerate -m ...` then `upgrade head`); module migrations = `modules/<name>/alembic/` (Postgres-only orchestrator `run_module_migrations`).
- Port 8001 is deliberate (8000 = sorento_crm). Redis native (`REDIS_URL`), Celery with `CELERY_TASK_ALWAYS_EAGER=true` in local `.env` (tasks inline, no worker). Local `.env` MUST carry `FERNET_KEY` (unset = ephemeral key = stored credentials undecryptable after restart).
- Demo logins are **dev opt-in only**: set `SEED_DEMO_USERS=1` in local `.env` (honored only for a non-prod `ENVIRONMENT` such as development/test) to seed `demo@example.com` at `localhost:3001` (tenant `default`) and operator `platform@example.com` at `platform.localhost:3001`. Passwords come from `SEED_DEMO_PASSWORD` / `SEED_PLATFORM_ADMIN_PASSWORD`, else random ones printed once to the console; the repo holds no seed passwords. Prod boots create no users and existing accounts are never modified.
- Backend python from the repo root = the absolute `service_backend/.venv/bin/python` (`source activate` silently no-ops from the root).

### Frontend (`service_frontend/`, port 3001)
```bash
npm install --force        # React 19 peer deps
npm run dev                # :3001 (3000 is taken)
npm run build && npm start # prod build only; live checks use a test copy (Five entries, entry 2), never this dev server
npm run lint && npm test   # eslint; vitest (RTL)
npm run format             # prettier --write .
```
- Playwright is retired (user ruling 2026-09-04, plan 23 D15): no `e2e/` specs, config or dependency. Browser verification = recorded `agent-browser` CLI runs against the live stack.
- `.env.local`: `NEXT_PUBLIC_BACKEND_API_URL=http://localhost:8001`, `BACKEND_API_URL=http://localhost:8001`, `NEXTAUTH_URL=http://localhost:3001` (defaults point at 8000 = wrong backend). `NEXT_PUBLIC_*` are baked at BUILD time.
- Real auth only (no mock mode). Vitest config `vitest.config.mts`.

CI runs pytest + vitest on every PR and gates the deploy on them (`.github/workflows/deploy.yml`, see `DEPLOY.md` "CI"); the builder runs the targeted globs locally before the commit.

## Five entries (the same five in every repo, in this order)

1. **Gate.** The seven check runs of `.github/workflows/deploy.yml`, by name, pinned in `scripts/deploy_ci_green_guard.sh`: Single alembic head per module (fast gate); Lint conventions (no emdash, brand spelling); Validate backend (import + pytest collect); Validate frontend (next build); Test backend (pytest); Test frontend (lint + vitest); Test planner3d worker (pytest). A pull request merges at green on these seven.
2. **Test copy.** `scripts/test-copy.sh up|down|env <name>`: `up` starts a backend, one Celery worker on the workflow, jobs and jobs_docs queues (non-eager, as production) and a frontend; `up` claims the first free slot (1-12) for the name in the registry; the slot gives backend 8100+slot, frontend 3100+slot, Redis db = slot, and database `foundryx_service_t<slot>` cloned from `TEMPLATE_DB`. `COPY_DATABASE_BASE`, `TEMPLATE_DB` and `FERNET_KEY` come from Infinitary Secrets at run time (`infinitary-secrets-axi`; the captain is asked when a live run needs them), never a file in the repo. A live run uses a throwaway `FERNET_KEY` and a `TEMPLATE_DB` with no live Sorento connections. Postgres and Redis must be the crew's own (localhost:15432 and localhost:16379, overridable by `CREW_TEST_PG_URL` / `CREW_TEST_REDIS_URL` or `/srv/crew-test/crew-test.env`); `service_backend/scripts/crew_test_guard.py` refuses anything not on this machine or on 5432 / 6379, and `bootstrap_db` applies it when `CREW_TEST_GUARD=1` (the copy sets it). `down <name> --drop-db` also drops the clone. `env <name>` prints the copy's settings with the password masked.
3. **Browser check.** Only where a screen changes: `agent-browser` (headless) against a test copy, real clicks from the sidebar at 375px and 1280px. A change that changes no screen has no browser check.
4. **Deploy.** After merge, dispatch `deploy.yml` on `main` (Actions, Run workflow, or the API). Inputs: `skip_tests` (only when this exact sha already has all seven gate checks green) and `force_sha` (deploy the dispatched sha even when it is not main's head). Done when `GET /be/health` returns `git_sha` equal to the deployed sha.
5. **Rollback.** Dispatch `deploy.yml` on the older ref with `force_sha` ticked, then read `/be/health` as above. A rollback never downgrades a schema automatically; see `DEPLOY.md` "Rollback".

AutoCount: live books are read with SELECT only. Test writes go to db3 only (`AUTOCOUNT_WRITE_ALLOWED_BOOKS=db3`); a test copy never writes to a live book.

## Architecture in one screen (details: `documentation/engineering/`)

- **Multi-tenant SaaS, shared DB + `tenant_id` row scoping.** Tenant = subdomain slug (`acme.localhost:3001`; bare host = `default`). **Every repository query is tenant-scoped; the tenant comes from the JWT, never from client input. Every stored user/role/record/connection id is resolved WITH `tenant_id` at use time** (the polymorphic-target_id rule - a real cross-tenant leak taught it, twice). Platform tenant (`slug platform`, `is_platform`) hosts operators; `require_platform_permission` = permission AND platform membership. -> `auth-tenancy-rbac.md`
- **FastAPI owns auth; NextAuth is only the session carrier.** `POST /auth/login {email,password,tenantSlug?}` -> JWT (`tenant_id` + `roles[]`, NOT permissions). `get_current_user` re-resolves the user per request and re-checks tenant lifecycle. Backend 401 = token invalid (api-client signs out); permission problems are 403 - keep it that way. -> `auth-tenancy-rbac.md`
- **RBAC: flat `<resource>.<action>` keys from per-module `permissions.csv`** (add a permission = add a CSV row), grants per role, `require_permission("key")` resolved fresh per request, no superuser bypass. Frontend `useCan()` / `<RequirePermission>` = UX only. **A new permission does not reach existing tenants' Admin role** - ship a grant sweep. Module keys must not collide with core keys (`sync_permissions` is delete-by-module on a GLOBAL unique key). -> `auth-tenancy-rbac.md`
- **Layering (enforced).** Backend: Router (HTTP + Pydantic only) -> Service -> Repository (pure SQLAlchemy). Frontend: UI component -> custom hook -> `services/<x>-service.{ts,mock.ts,real.ts}` -> `lib/api-client` -> FastAPI; components never fetch. Wire = camelCase (`Field(validation_alias="snake")` + `from_attributes`); datetime-bearing schemas inherit `ApiModel` (Z-suffixed). -> `frontend-and-design-system.md`
- **Resource shell = every list/form** (`components/platform/{resource-list,resource-form,...}`, config-driven; Users is the reference implementation). Every dropdown = `SearchSelect`/`MultiSelect`; truncation = `ClampedText`; status = `StatusBadge`; one action registry per entity. Card view, N-way segments, typed-confirm dialogs, dirty-guard AlertDialog are shell features - extend the shell, never hand-roll. -> `frontend-and-design-system.md`
- **Datetime: UTC everywhere.** `UTCDateTime` columns only, aware-UTC in memory (`datetime.now(timezone.utc)`), `lib/datetime.ts` + `useDatetime()` on the frontend (never `new Date(iso)` on a backend timestamp). -> `datetime-timezone.md`
- **Design system:** Foundryx tokens (`css/foundryx-tokens.css`, primary orange `#FF5A00`), Poppins + Inter, Metronic utilities only - **no `<style>` tags, no raw CSS**. Tenant branding is white-label: tenant-facing UI never says "Foundryx". -> `frontend-and-design-system.md`, `tenant-branding.md`
- **Integrations & storage are connection-driven** (`connections` table, Fernet `credentials_json`, provider registry `app/integrations/`; email = outbox always; storage keys `conn:<id>:<raw>`; `background_jobs` for any new async job). -> `integrations-email.md`, `storage-and-background-jobs.md`
- **Module platform:** manifest-driven loader, per-tenant install lifecycle, per-module schema + Alembic, capability registry for cross-module calls, `active_modules` filter on every catalog. Modules never alter core `public` tables. -> `module-platform-and-app-store.md`

## Engine index (`documentation/engineering/<file>`)

| Engine / area | File | One-line contract |
|---|---|---|
| Status & state machine | `status-engine.md` | ONE executor `status_machine.transition`; behaviour = boolean trait flags, never `category`; two-tier defaults; scoped graphs; every status change goes through it |
| Rule engine | `rule-engine.md` | JSON condition trees evaluated in memory, fail closed; whitelisted fact sources; `JSON(none_as_null=True)` always |
| Template engine | `template-engine.md` | Block-document email templates; own `{{ }}` micro-renderer (NEVER Jinja/eval on tenant content); MJML via `mrml`; two-tier |
| Workflow engine | `workflow-engine.md` | Triggers -> actions DAG, Celery/eager executor, flat run-context, CRUD event bus (after-commit drain on a FRESH session), loop guard; dispatch must never break the triggering request |
| Form engine | `form-engine.md` | Builder + renderer + server validator; hidden fields dropped never 422; scoped status graphs; sniff-gated uploads; field-type checklist |
| Import engine | `import-engine.md` | Per-entity `ImporterDef`, two-phase Test -> Import, set-based, id-only matching, export/import symmetry |
| Terminology | `terminology-engine.md` | Per-tenant display labels over immutable keys; one cached endpoint, not the JWT |
| Tenant branding | `tenant-branding.md` | Curated token diff + assets; sniff-first uploads; asset route served with CSP sandbox |
| Account security | `account-security.md` | Dual-confirmation email change; one commit per ceremony step |
| Integrations & email | `integrations-email.md` | Provider contract, outbox dispatcher, connection wizard/shell |
| Storage & jobs | `storage-and-background-jobs.md` | Connection-driven storage, key registry, A->B migration, centralized `background_jobs`, migration lessons |
| Auth / tenancy / RBAC | `auth-tenancy-rbac.md` | Login contract, throttle, forgot-password, impersonation invariants |
| Frontend + design | `frontend-and-design-system.md` | Resource shell contract, canvas-editor interaction principles, foolproof-UI, responsive |
| Design language (plan 23, LIVE) | `docs/reference/design-language.md` (repo root `docs/`) | Canonical motion/material/z-scale/type tokens, `lib/motion.ts` spring API, primitives roster (`DataGrid`, `PageHeader`, `DeferredActionButton`, ...), D1-D16 + T5-T8 rulings that feed the hard-fail list; read before ANY UI file change |
| Module packages | `module-packages.md` | Server stays in the shared service; screens ship as npm packages under `packages/` (release files, `<package>-v<version>`); generated client types guarded by a drift check in Test frontend; host forwards with its own key + permission check; "Install in a host"; the lead capture screens live in `packages/lead-capture/src` and the dashboard imports them |
| Module platform / App Store | `module-platform-and-app-store.md` | Manifest, loader, lifecycle, capabilities, soft refs, per-module Alembic |
| BR build hand-off | `ideation-build-handoff.md` | Send to build = one GitHub crew-intake issue per BR (idempotent, marker br-id), write-back key appends Trace only, merged/released -> delivered via the engine |
| Omnichannel Service | `omnichannel-service.md` | WhatsApp BSP, WABA tabs, public gateway (guide IS the contract), signed media URLs, AI workflow nodes |
| AutoCount Service | `documentation/plans/sprint-4/22-autocount-db-etl.md`, `sprint-5/01-*`, `sprint-5/02-*` | ERP -> Sorento ESB: `ac_company` (API or `sql_database` source), entity tasks, mapping engine + formula builder, `SorentoSink` (`X-API-Key`, `companyCode`), Sorento addendum = the cross-repo contract |
| AutoCount mapping | `autocount-mapping.md` | ONE preset resolver for seed AND "Reset to preset" (header scope only, never touches `source_config`, two honest disabled reasons); master formula variables = `effective_result_columns`; Save never auto-enables a row |
| AutoCount doc feeds | `autocount-doc-feeds.md` | DO / GRN HTTP source (branches are the regular `branch` HTTP entity, section 0): feed row + modes, cursor (yesterday+today MYT, 31-day cap, dry run never advances), D9 re-send, 45-day sweep guard, backfill by `source_ref` identity + SS3 stop conditions; CRM contract section 13 is the contract of record; `delivery_orders` + `goods_receive_notes` pull snapshots on the public gateway, one generic doc-feed builder (plan 16, contract `sprint-5/16-autocount-do-pull-snapshot-contract.md` sections 1-8); section 13 = billing documents + AR outstanding (plan 32, canonical wire, contract versions compare as `ContractVersion` ints) |
| AutoCount load strategy | `autocount-load-strategy.md` | One AutoCount request in flight per server (Redis turn per request, a person's call first, urgent marker + safety stop per tenant), safety stop after N failures with one test call, adaptive pause between pages / feed days, stock page 3000, office hours read from the Sorento CRM work calendar slow open-REST tasks outside them |
| AutoCount failure alerts | `autocount-integration-alerts.md` | 60 s sweep evaluator over run history (never a run-exit hook); failed = FAILED or a Sorento push error, budget cut-short is clean; one open `ac_task_incident` per integration; alert + 4 h reminder + recovered, claimed by guarded UPDATE, 4 h mail budget per integration; recipients = same-tenant `autocount.companies.manage` + strict "Also email"; `resumed_at` never rewrites `activated_at` |
| AutoCount write-back | `autocount-write-back.md` | Writes outside the test book only from the production deploy (`AUTOCOUNT_WRITE_ALLOWED_BOOKS` + code ceiling); optional AutoCount API key on the connection (sent only when set, reads behind a flag, never logged); every call in `ac_api_call_log` with the CRM's acting user + request id; AutoCount > Calls view; contracts 55 / 57 |
| EMS (historical) | `ems-module-historical.md` | Reference only |
| Process lessons | `process-lessons.md` | E2E rig/isolation/residue, wrong-build, port ownership, worktrees, alembic gotchas, agent-team lessons |

## Standing conventions (the ones that bite; PRINCIPLES.md has the mandates)

- **Foolproof-UI:** no instructional/hint copy on screen; only offer options that will work; warn on missing prerequisites; never auto-derive an ambiguous action. Editable names must not masquerade as types.
- **Responsive:** every surface verified at ~375px AND ~1280px before "done".
- **Every dropdown searchable** (`SearchSelect`/`MultiSelect`); long catalogs collapse + search; side panels scroll internally; floating menus clamp to the viewport.
- **The backend never answers 502 or 504:** `app/edge_status.py` sends them as 503 with the same body, because Cloudflare replaces an origin 502 or 504 with its own page. A route may raise 502; its test and its contract read 503 (`tests/test_edge_status.py`).
- **Contracts are part of the diff:** a wire change to a public gateway (`Rio*`, `api_v1.py`, canonical sink payloads) without the matching guide/addendum change is an automatic review finding. Never justify a breaking change with "only external clients consume it".
- **Tenant-editable keys are a code contract:** never hardcode-lookup a status key a tenant can rename; lock system rows or resolve by flags.
- **New column/engine on an existing entity needs a BACKFILL**, not seed-if-absent. `create_all` never ALTERs; deploy with `bootstrap_db`. A new module table does not appear on a legacy `create_all` local DB by itself.
- **Migrations:** revision id <= 32 chars, single head, check ALL existing ids (some files use `revision: str =`), data migrations on a frozen `sa.table`, never commit Alembic's own connection mid-run, verify on live Postgres (the suite cannot see migrations).
- **JSON columns `JSON(none_as_null=True)`;** SQLAlchemy misses in-place JSON mutation - reassign a fresh dict.
- **Anti-SSTI house line:** substitution-only renderers and hand-written parsers; never eval/Jinja on tenant-authored content. Tenant-authored storage keys are sanitised (`..`, absolute, `~`, NUL).
- **Uploads are sniff-first** (magic bytes gate AND stored type), capped reads, served with CSP sandbox + nosniff; presigned URLs never immutable-cached.
- **Dropdown/action menus:** `onSelect` must `preventDefault` AND `setOpen(false)`.
- **contentEditable** never paired with React-managed children; the sync effect is the single writer.
- **No em/en dashes anywhere** (CI lint: `git grep -I -n $'\xe2\x80\x94'`). Brand spelling "Foundryx".
- **Lint gates the prod build:** no statement-position ternaries, no unused imports, `Array.from` for Set spreads.

## Development methodology (summary; full order + gates in `PRINCIPLES.md`, detail in `process-lessons.md`)

Grill -> **UAC first** (`<NN>-<feature>-acceptance-criteria.md`) -> plan (`<NN>-<feature>.md`) -> frontend-first against a `PHASE 1 MOCK` -> backend test-FIRST (the failing test first, then the builder's code) -> `agent-browser` evidence run with real clicks at 375px AND 1280px + AC-keyed test report -> checks green on the pull request -> merge at green -> deploy by workflow dispatch (Five entries above). Branch per feature `sprint-<N>/<feature>`. Run `/feature` (`.claude/skills/feature/SKILL.md`) - it drives the order and names the executor per step.

### Code-review hard-fail rules
DB queries / raw SQL in a router; a component calling fetch/axios; `any`; raw CSS / `<style>`; a module altering core `public` tables; a "done" slice still bound to a mock; a new column/engine with no backfill; hardcoded lookup of a tenant-editable key; a new permission with no grant path for existing tenants; em/en dashes.

### Definition of Done
(1) mock swapped to real and live-verified with real data; (2) backfill for existing rows/tenants; (3) no hardcoded editable key; (4) permission grant sweep; (5) verified from the user's perspective with real clicks at 375px AND 1280px on a test copy with its own frontend and backend ports (Five entries, entry 3). Tests passing is not user-verifiable.

### Branching, worktrees, concurrent plans
- Park a branch with a `wip(...)` commit before switching plans; finish it from a git worktree at `.claude/worktrees/<name>`: symlink backend `.env`/`.venv` + frontend `.env.local` in; **`node_modules` is installed per worktree, NEVER symlinked** (a coder's `rm -rf node_modules/` through the symlink wiped the main install); its own test copy (Five entries, entry 2), so it gets its own slot's ports.
- **The user codes concurrently in the main checkout:** `git status` immediately before any merge/rebase/checkout; ask before touching in-flight user edits.
- Servers track the checked-out code: after a branch switch restart/rebuild the moved side. One Postgres serves every worktree: never reseed from a stale branch while another branch's feature is under test.
- Port ownership is the #1 time sink: `lsof -p $(lsof -ti :PORT) | grep cwd` shows who holds a port. Stop your own copy with `scripts/test-copy.sh down <name>`; never `pkill` by process name, which stops every other crewmate's copy.

### Subagent crew (one builder per task)
Seats in `.claude/agents/` (`coder`, `tester`, `reviewer`, `security-reviewer`, `planner`, `guide-writer`, `triage`) are optional and only for hand-run sessions; Infinitary's crewmates do not spawn them. One builder per task builds, tests and checks its own screen; Careful review is Infinitary's review step after the commit. Write the failing test first for new behaviour. Models: Sonnet 5.5 for small changes, Opus 5.5 for large and Careful work; never Fable; xhigh/max only when the owner asks by name. Browser verification = `agent-browser` CLI, headless, on a test copy (Five entries, entry 3), for changed screens only. **Never run the built-in `/code-review` skill**: it forks on the main session's model and fans out 20+ same-model verifiers.

### Agents-team orchestration (what works)
One builder audits against the UAC (per-AC gap matrix), builds, and writes the AC-keyed PASS/FAIL/DEFERRED report from the user's perspective (real clicks, real data, a test copy). Careful review follows the commit.

## Agent skills and routing

- Issue tracker: GitHub Issues for `jayson-odoo/foundryx-shared-service` (`docs/agents/issue-tracker.md`); triage labels `docs/agents/triage-labels.md`; domain docs `CONTEXT.md` + `documentation/adr/` (`docs/agents/domain.md`).
- UI build: `ui-ux-pro-max` (after the Resource shell); UI review: `web-design-guidelines`; tokens: `tailwind-design-system` (brand source of truth stays `css/foundryx-tokens.css`); React/Next: `vercel-react-best-practices`, `vercel-composition-patterns`, `next-best-practices`. Idle for this stack: `better-auth-best-practices`, React Native skills; `supabase-postgres-best-practices` = generic Postgres advice only.
- Cross-model review: `.claude/skills/codex-review/SKILL.md`. Session continuity: `/handoff` then `/resume-handoff`.

## Maintaining this file

Keep this file an INDEX: what every session needs on every task. Engine detail goes into `documentation/engineering/<topic>.md` (update it in the same change as the code); a new engine = one new doc + one row in the index above. Do not repeat what the codebase shows; point at the authoritative file or command. Prefer rewriting or pruning over appending. No em/en dashes.
