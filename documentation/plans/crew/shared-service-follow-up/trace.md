# SHARED-SERVICE-FOLLOW-UP: trace

Every finding re-read on main `3e1c13cf` (25 Dec 2026) before any code.

## Still true on main

| Finding | Where on `3e1c13cf` | What the code did |
|---|---|---|
| F15 | `service_frontend/lib/csv.ts:5` | Only doubled quotes. `components/platform/status-engine/status-table.tsx:57` and `services/registration-service.ts:45` built CSV by hand |
| F172 | `service_backend/modules/autocount/canonical/masters.py:286`, `sinks_sorento.py:1098` | One question to the CRM; no answer = the terms were left out and the customer was marked sent |
| F50 | `service_backend/app/models/document.py:187`, `service_backend/modules/ideation/models.py:236`, `:817`, `:881` | Links from before FOSS-27 kept their plain text beside the hash |
| F348 | `scripts/blue_green_deploy.sh:332`, `service_frontend/app/api/auth/[...nextauth]/auth-options.ts:41` | Caddy named the Cloudflare server; the sign-in server named nobody |
| F246 | `.github/workflows/deploy.yml:44`, `:405-445` | The Docker Hub repository answers an anonymous reader as not private |
| F1326 | `service_backend/modules/autocount/sinks_sorento.py:593-620`, `services/sync_service.py:212`, `services/company_service.py:1017` | A second, hand-kept copy of the gate table decided which records wait. Brand and branch were not in it, so the logging sink marked them sent. The sink choice also read "no answer" as "too old" |
| F61 | `service_frontend/components/platform/document-drive/drive-grid.tsx:251` | Three fixed columns stayed on a phone and left the name no room |
| F74 | `service_frontend/services/preferences-service.ts:16` | Asked for a user's settings with a guest's pass |
| F267 | `service_frontend/app/(protected)/platform/tenants/components/use-tenant-actions.tsx:152`, `:233` | The actions were for the row and bulk menus only |
| F305 | `service_frontend/app/(protected)/user-management/roles/components/role-form-fields.tsx:376`, `:385` | Fixed columns at every width |
| F331 | `service_backend/app/deferred_actions/service.py:467` | `str(HTTPException)` puts the number in front |
| F309 (sort lost on reload, filters not in the address) | `service_frontend/components/platform/resource-list/resource-list.tsx:188` | Only lists that asked for it wrote their state to the address |

## Already fixed on main

| Finding | Fixed by | Where |
|---|---|---|
| F434 | #476 | `service_backend/tests/test_omnichannel_webchat_outbound.py` |
| F385 | #477 | `service_backend/scripts/create_platform_operator.py` |
| F304 | #475 | `service_backend/app/import_engine/worker.py` |
| F312 | #492 (F665 there) | `service_frontend/app/(protected)/layout.tsx` |
| F316 | #470 | `.../settings/integrations/components/not-listed-servers.tsx:60`: the Server column stays in place |
| F272 | #470 | `service_backend/app/models/connection_event.py:21` and the History tab |
| F313 | #492 (F585 there) | `.../settings/integrations/components/use-connection-form.tsx:179`: the refusal stands beside its field |
| F37 | #445 | `.../autocount/pull/components/pull-view.tsx:22`: the list is asked for only with the permission |
| F309 (full text only on hover) | #492 (F957 there) | `service_frontend/components/platform/clamped-text.tsx:76`: a tap opens it |
| F309 (text box under 16px) | already on main | `service_frontend/components/ui/input.tsx:23-29`: 16px on every touch screen; smaller with a mouse only, where no phone zooms |

## Not in this repository, or carried elsewhere

| Finding | Why |
|---|---|
| F367 | Open PR #496 carries the dd/mm/yyyy dates of every list |
| F253 | The period words (`service_backend/modules/dashboards/spec.py:41`) are a contract with the CRM, which computes them. Open PR #465 changes the same lines |
| F210 | The fault is in the CRM (`branch_resolution.py:36`); this side sends `branch_code` (`canonical/documents.py:821`) |
| F211 | The preset maps the user (`service_backend/modules/autocount/presets.py:285`) and a backfill moved tasks on the standard query (`backfill.py:4076`). A task with its own query is left alone with a warning, so the Mocha task is a data change |
| F170 | The line notes switch is off by default. The limits to know are the CRM's and its proxy's (`documentation/engineering/autocount-mapping.md` section 7) |
