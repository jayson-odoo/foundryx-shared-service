# Plan: designer studio adapter, slice 1 (lane ECOHUB-DESIGNER-FORK)

UAC: `s1-studio-adapter-acceptance-criteria.md`. Source: crew `state/files/ecohub-designer-reuse/zero-change.md`
sections 2 and 5; crew ruling s4 (8 Dec): adapter in SS, additive migration, dev copy, PR with the usual SS rules.

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Code in `modules/planner3d/studio_adapter/` (a sub-package of planner3d), router `studio` at `/planner3d/studio` (public, own auth). EDS `STUDIO_BACKEND_URL` = `https://<ss>/planner3d/studio` | CRM catalogue, company codes, gateway keys and the design pattern are all in planner3d; cross-module imports are forbidden (BL-SS-210) |
| D2 | Tickets: the CRM asks SS for a ticket with its existing planner3d gateway key (`POST /api/v1/planner3d/studio/tickets`), SS stores only the sha256, 60 s, one use. No signing key is shared with the CRM or the EDS copy | reuses the CRM's existing SS key; a stolen ticket is useless after one use or 60 s |
| D3 | Studio token = HS256 JWT with a key derived from `jwt_secret` and the label `planner3d-studio`, `aud` `planner3d-studio`, 8 h. Claims: tenant, company code, CRM user id, name, role. Re-checked per request: tenant may sign in, module active, company active | a different key means an SS user token and a studio token can never stand in for each other (AC-4) |
| D4 | Products = `catalogue_service.products` (the public planner's placeable rows), mapped to EDS `Product`; `id` = CRM product code | one catalogue read path; codes are stable and plain |
| D5 | Model bytes: SS reads `model_url` server side through the URL guard and answers the bytes; nothing cached | the browser never needs R2 CORS or the presigned link; the EDS JSON proxy cannot carry bytes (fork route `/studio/sorento/models/product/{id}`) |
| D6 | Designs: new tables `p3_studio_design` and `p3_studio_design_version` (migration `0010_planner3d_studio`, after head `0009_planner3d_renders`). Draft stored as sent (JSON, 2 MB cap); only `levels[].mepPoints[].productId` is read, for pricing | EDS owns the draft shape (`lib/types.ts` DesignFile) |
| D7 | Scope = tenant + company code: every salesperson of the company sees the company's designs (as EDS's org scope) | EDS lists designs per organisation |
| D8 | Symbol list = EDS's plumbing standard symbols, recorded from the EDS mock into `studio_adapter/standard_symbols.json`. Every symbol offers every placeable product (search narrows it) | slice 1 has 3 real products; a category-to-symbol map is slice 3 data, not code |
| D9 | Price preview prices MEP points only, from the CRM list price; quotation sync is slice 3 (409 now) | ruling D7 of PLANNER-3D-PUB-S4 keeps quotations in the CRM |
| D10 | Errors answered as `{"detail": ...}` by the adapter router itself (no ApiError envelope) | the EDS proxy reads FastAPI `detail` (`lib/studio-backend-proxy.ts` fromFastApiDetail) |

## Files

Backend: `modules/planner3d/studio_adapter/{__init__,auth,products,designs,pricing,symbols}.py`,
`standard_symbols.json`, `modules/planner3d/routers/studio.py`, `routers/gateway.py` (tickets route),
`models.py` (3 tables: ticket, design, design version), `alembic/versions/0010_planner3d_studio.py`, `manifest.json`
(router `studio`). Tests: `tests/test_planner3d_studio_adapter.py`. Docs: `documentation/planner3d/module-contract.md`
(gateway tickets route), this plan and its UAC.

## Order

1. Red tests from the UAC (AC-1 to AC-20).
2. Models + migration, auth (tickets, token), products + model bytes, designs, pricing, empty routes.
3. Live check on the dev copy: SS on the local Postgres with a dev `planner_catalogue` connection to the CRM dev copy
   (`sorento_prod_0712`), EDS fork with `STUDIO_BACKEND_URL` pointed at SS, the 3 real products
   (SRTWC286-SH, SRTWCX8840-P-SH, SRTBF11847) placed in a design, screenshots for the crew ask.

## Not in this slice

CRM "Open designer" button and the ticket call (CRM lane), design save/quote events into the CRM lead and retail
quotation (slice 3), hosting (slice 3), leads list (phase 2).
