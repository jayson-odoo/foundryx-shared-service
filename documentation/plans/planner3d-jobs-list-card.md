# Behaviour card: SS-PLANNER3D-JOBS-LIST (3D Planner > Jobs, list + detail)

Lane SS-PLANNER3D-JOBS-LIST. Size M. Read-only. Case: a model job submitted through the gateway key
(Claude engine, succeeded, 3 candidates) is not visible anywhere in the SS admin today: the module only has
Keys and Receivers screens (`service_frontend/config/menu.config.tsx:428-436`), and the staff
`GET /planner3d/jobs` (`service_backend/modules/planner3d/routers/staff.py:121-128`) has no screen,
no paging and no sort.

## Who sees it

| Person | Where | Rows |
|---|---|---|
| Tenant user holding `planner3d.jobs.read` (granted to the tenant Admin on install, `permissions/permissions.csv:2`) | Services > 3D Planner > **Jobs** (next to Keys, Receivers) | Own tenant only (backend filters by the JWT tenant; another tenant's job id answers 404) |
| Platform operator holding `tenants.read` on the platform tenant | Platform > **3D Planner jobs** | All tenants, with a **Tenant** column + Tenant filter |

The platform tenant can never install a module (App Store 409), so the operator view is its own
platform-gated route (`require_platform_permission("tenants.read")`), not the module-gated one.

## List (standard Resource list, one toolbar row: Search, Filters, Export, Columns; no Create)

Newest first by default; every column sorts on the server; column choice/order is kept per user.

| Column | Source | Empty |
|---|---|---|
| Created | `p3_job.created_at` (dd/mm/yyyy, h:mm am/pm) | - |
| Tenant (operator view only) | tenant name | - |
| Kind | `kind`: Model / Render / Convert | - |
| Status | `status`: Queued / Running / Succeeded / Failed / Cancelled (status pill) | - |
| Engine | `engine` (e.g. claude-procedural, triposr) | "-" |
| Product | `params.productCode` | "-" |
| Submitted by | API key **name** (gateway jobs, `api_key_id`) or user name (staff jobs) | "-" |
| Duration | `finished_at - started_at` (e.g. 4m 12s) | "-" until finished |
| Attempts | `attempts` | 0 |
| Cost | see question 2 | "-" when not reported |
| Candidates | count of output `.glb` files on a model job | "-" for render/convert |
| Error | `error_code: error_message`, one line, full text on hover | "-" |

Filters: Status, Kind, Engine (multi-select), Created (date range). Search: product code or job id.

## Detail (row click; read-only, prev/next follows the filtered list)

Header: job kind + status pill. Tabs:
- **Overview**: Created / Started / Finished (timeline), Duration, Attempts, Engine, Product, Dimensions
  (mm), Submitted by, Cost, Compute time, Worker, Error (code + message).
- **Files**: input photos (thumbnails through the authed staff file route) and the candidate `.glb`
  list (name, size, approved mark). Open / Download fetches a **fresh signed link** (1 hour,
  `services/signed_files.py:36`) at click time. There is no 3D viewer component in the frontend yet, so
  no inline 3D preview in this slice.

No retry / cancel in this slice. What it would take: cancel already exists (`POST /jobs/{id}/cancel`,
`staff.py:166`) and only needs a row/form action with `planner3d.jobs.manage`; retry needs a new
service call that re-queues a failed job (reset status/attempts/error, void outputs, keep inputs) or
clones it with `source_job_id`, plus the gateway idempotency rules for API-submitted jobs.

Never shown: the API key itself (only its name), storage keys, signed-link secrets, the job's
`request_hash` / `idempotency_ref`.

## Cases from the real shape (masked)

1. Gateway model job, Claude engine, succeeded with 3 candidates: row shows Model / Succeeded /
   claude-procedural / product code / key name / duration / attempts 1 / cost / 3 / "-".
2. Gateway model job failed (`claude_failed: ...`): Error column carries the code + message; detail shows it
   in full; Candidates "-" .. 0.
3. Staff-submitted model job still queued: Submitted by = user name, Duration "-", Started/Finished "-".
4. Tenant B admin opens tenant A's job URL: "not found" page, never the job.
5. Operator opens Platform > 3D Planner jobs: sees both tenants' jobs with the Tenant column; filters to one tenant.

## Questions (each with a recommendation)

1. **Operator view in this slice?** (a) yes, Platform > 3D Planner jobs, all tenants + Tenant column,
   gated `tenants.read`; (b) tenant view only, operator signs into the tenant. Recommendation: (a),
   the brief asks for it and the read is a single cross-tenant query behind the platform double lock.
2. **Cost column.** SS stores no cost today: the gateway's `usage.paidCost` is always null
   (`gateway_service.py:341`). The Claude engine writes the US$ cost of each kept candidate into its
   `candidate-N.json` report (`planner3d_worker/engines/claude_procedural.py:345`). (a) Store a job cost
   = sum of the candidate reports' `usd` when the worker uploads them (new nullable `cost_usd` column)
   and backfill existing jobs from their stored reports; spend on discarded tries is not included until the
   worker reports a total at finish (follow-up); (b) show only compute time (`gpu_seconds`).
   Recommendation: (a), labelled "Cost (US$)", "-" when an engine reports none, never 0.
3. **Detail as a page or a lightbox?** (a) full page with tabs + prev/next pager (Resource form, like
   every other record); (b) lightbox over the list. Recommendation: (a), the standing rule asks for
   prev/next following the filtered order and the address bar to carry the record.
