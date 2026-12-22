# SS-PLANNER3D-CLAUDE-WORKER - behaviour card (size M)

Goal: the claude-procedural 3D engine runs inside Shared Service production as a
background job. No Mac, nobody has to "arm" a run. Jobs say `engine=claude`,
spend is capped per job and per month, and the Anthropic key lives in SS
encrypted settings. The Mac/GPU pull worker stays as an optional engine.

## Today (read from code)

- Engine: `planner3d_worker/engines/claude_procedural.py` (Claude writes a
  trimesh/manifold3d script, the script runs, the GLB is measured + rendered,
  renders go back for refine turns, 2-3 candidates). Runs only on a Mac:
  the script sandbox is macOS `sandbox-exec` (`planner3d_worker/claude/sandbox.py:180`
  `available()` is darwin-only, fail closed).
- Key: Mac keychain (`claude_procedural.py:126`). Spend: a JSONL ledger file on
  the Mac (`claude/ledger.py`), one global cap from a routing JSON (`routing.py`).
- SS side: every job is created with `engine="gpu"`
  (`modules/planner3d/services/gateway_service.py:226`; staff submit leaves it
  NULL, events default it to "gpu", `events_service.py:175`). A worker claims by
  kind only (`repositories/job_repository.py:144`), so whichever worker asks
  first takes the job - which is why the Mac's Claude runs show `gpu`.

## Behaviour

### Which engine a job gets
- New setting **Model engine** (Planner 3D settings): `Claude` or `GPU worker`.
  New tenants default to Claude; tenants that already have 3D Planner at deploy
  get `GPU worker` (owner 1 Dec: never sacrifice function) until an admin switches
  them after setting the Anthropic connection. Each new model job is stamped with the setting's engine at
  submit (staff form and gateway). Render / convert jobs stay `gpu` (Claude only
  makes models).
- The pull worker (Mac) only claims `gpu` model jobs (plus render / convert). An old
  worker sends no engine = `gpu`; a worker that asks for `claude` jobs gets 409
  `engine_in_shared_service` (Claude jobs only run in SS, under the caps).
- `GET /planner3d/jobs`, the job detail, the gateway job and the webhook event
  all show the job's real engine: `claude` or `gpu`.

### How a Claude job runs (no Mac)
1. Celery beat tick `planner3d.claude_due` (every 30 s) claims the oldest queued
   `engine=claude` model job through the SAME claim function the Mac uses
   (worker name `ss-claude`), so leases, heartbeats, requeue on a lost lease and
   cancel all behave exactly as today.
2. It runs on its own Celery queue `planner3d` (one job at a time,
   `worker_planner3d -c 1`), never on `jobs` / `workflow` (a 10-50 minute model
   run must not block AutoCount or workflow ticks).
3. The engine loop is the existing one, moved into the SS backend (one shared
   copy; the Mac worker imports the same code). Claude calls happen in the
   worker; **the model-written script never runs in the worker.** It is sent to
   a separate `planner3d_runner` container: non-root, read-only, no
   capabilities, internal network only (no internet), and holds NO secrets (no
   database URL, Fernet key or Anthropic key). Inside, each script still gets the
   existing AST check, an empty environment, rlimits and a wall/memory kill.
4. Candidates are stored with the same `put_output` + `finish` path the Mac uses,
   so `model.candidates_ready` fires exactly as today.

### States (unchanged set)
`queued -> running -> succeeded | failed | cancelled`. Cancel while running
stops the run at the next step (no further Claude calls are paid for).

### Spend control
- **Per-job cap** (default US$2.00; today a model costs about US$0.40). The loop
  checks before every Claude call; a run that already has 2 good candidates
  stops and succeeds, otherwise it fails.
- **Monthly cap** (default US$50.00, calendar month UTC, counted by the month a job
  started running). Checked when a job is claimed and before every Claude call.
  Over cap = the job is not started (or stops) and fails cleanly. A requeued job
  keeps the spend of its earlier attempt.
- Usage stored per job: input/output/cache tokens, US$ cost, model, versions
  tried. Shown as the job's cost (feeds the Jobs page cost column, ss#372).
- The monthly total is the sum of the stored per-job cost (no file ledger).

### Admin settings (Planner 3D > Settings, `planner3d.settings.manage`)
| Setting | Default |
|---|---|
| Model engine | Claude |
| Anthropic connection | (picker of the tenant's Anthropic connections; key itself is in Integrations, Fernet-encrypted, never shown) |
| Spend cap per job (US$) | 2.00 |
| Monthly spend cap (US$) | 50.00 |
| Spent this month | read-only |

### Failure messages (job `error.code` / message)
| Code | Message |
|---|---|
| `no_api_key` | No Anthropic connection is set for Planner 3D. / The Anthropic key was refused. |
| `monthly_cap` | The monthly spend cap of US$50.00 is reached. |
| `job_cap` | This job reached its spend cap of US$2.00. |
| `runner_unavailable` | The 3D script runner is not reachable. Try again later. |
| `generation_failed` | Only N of M versions produced a model. |
| `timeout` | The model took too long to build. Try again. |

All failures keep the job retryable by resubmitting; nothing is charged after
the failure point.

## Tests (red first, no real spend)
Fake Anthropic client (records calls, returns canned scripts) + fake runner.
Backend pytest: engine stamping, claim filtering by engine, beat tick claims and
finishes, candidates_ready queued, per-job cap, monthly cap at claim + mid-run,
no key, runner down, cancel mid-run, cost stored, old Mac worker never claims
a Claude job. One real x1 run on a dev copy with the eval key, ledgered.

## Rulings
Q1 runner container, Q2 per-tenant engine setting (default Claude), Q3 per-tenant key
(tenant Anthropic connection) + caps, Q4 the existing eval key for now (editable in
Settings > Integrations, never env), Q5 US$2 / US$50 calendar month UTC.

## Questions (crew-ask, one per comment)
1. Script sandbox on Linux: separate runner container (recommended) vs rlimits
   inside the worker.
2. Engine choice: tenant setting default Claude (recommended) vs per job.
3. Cap scope: per tenant with the tenant's own Anthropic connection
   (recommended) vs one platform-wide cap/key.
4. Which account's key for prod (owner must answer; never the personal one).
5. Defaults: per-job US$2.00, monthly US$50.00 calendar month UTC.
