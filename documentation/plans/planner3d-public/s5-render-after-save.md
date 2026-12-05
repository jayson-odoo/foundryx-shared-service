# Plan: public bathroom planner, slice 5 - render after Save (PLANNER-3D-PUB-S5)

UAC: `s5-render-after-save-acceptance-criteria.md`. Builds on slices 1 (#387), 2 (#391), 3 (#392), 4 (#393).
Contract v1.2: `documentation/planner3d/module-contract.md` 3.4, 4, 5.6, 6.3, 7.3. Flow v2 frames 6a / 6b
(crew answer s1 on #395).

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Render only after Save: a render names a saved design and draws its current revision from the captures stored at that Save | owner ruling; contract 3.4 |
| D2 | Captures ride the Save as multipart (`payload` + `capture:<view>:<role>`), checked with the body before any budget or catalogue call; JSON Save keeps working (no render for that revision) | contract 7.3; an old cached page must still save |
| D3 | New table `p3_design_capture` (scalar `storage_key`, manifest `storage_locations`); only the newest revision's captures are kept, old blobs deleted after the commit | storage drift test; a render job copies its inputs, so old captures are not needed |
| D4 | A public render is an ordinary `render` job (S1 pipeline) linked by `design_id` / `design_revision` / `view`; the products in view are kept on the job at submit | one job record; a later Save again cannot change a delivered list |
| D5 | CPU stub (contract 6.3) when no worker is configured: in process, through the same claim / outputs / finish handler, so SS's own `product_diff` runs on it | the AI never changes a product, also on the stub |
| D6 | `rendersEnabled` = worker configured OR staff-only `stubRendersOnPublicPage` | crew ruling 20/11: a customer never sees a stub render |
| D7 | `before.png` = SS's copy of the scene capture, stored as an output when the job succeeds | rides the same signed links as the render (contract 3.1 / 5.6) |
| D8 | Own throttle scope `planner3d_render` (5 / IP / hour), counted before the token check; per-design and per-tenant-day budgets from `p3_settings` | contract 7.3 / 4 |
| D9 | Page: frames 6a / 6b inside the Save success state; no "Sample picture" label, no products heading; the mock's closing "Save design" is left out (already saved) | crew answer s1 on #395 |
| D11 | The green ticks sit on the existing priced list (shown only with Render); no second product list | crew ruling s2 on #395 |
| D10 | No paid call anywhere in SS for this slice: the real render engine is the pull worker (contract 6), the stub costs 0 | brief: paid runs need the owner's OK |

## Files

Backend `modules/planner3d/`: `models.py`, `manifest.json`, `alembic/versions/0009_planner3d_renders.py`,
`schemas.py`, `services/{capture_service,render_service,stub_render}.py` (new),
`services/{design_service,job_service,gateway_service,events_service,settings_service,company_service}.py`,
`repositories/job_repository.py`, `routers/planner_public.py`; core throttle scope `app/models/auth_throttle.py`,
`app/services/throttle.py`, `app/config.py`. Tests `tests/test_planner3d_renders_s5.py`.

Frontend: `components/planner3d-public/` (scene capture, Save success state), `services/planner-public-service*`,
`hooks/use-planner-render.ts`, `lib/planner3d/`, `types/planner3d-public.ts`, the 3D Planner Settings form.

## Not here

Gateway `POST /renders` for the CRM (contract 3.4 last line), prompt / plan upload (slice 6), payment (slice 7).
