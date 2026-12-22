# Plan: public bathroom planner, slice 3 - Save, lead with consent, share link (PLANNER-3D-PUB-S3)

UAC: `s3-save-lead-share-acceptance-criteria.md`. Builds on slices 1 (#387) and 2 (#391). Own code only.

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | One filled button per step state: Suggest a layout while the room is empty, "Save design" once it holds a product | one main button per step; flow v2 wording (crew answer s1) |
| D2 | "Save your design" is a centred dialog (Name, Mobile, Email, one consent tick), success state ("Your design link" + priced list) in the same dialog | quick decision; the next step lives inside the popup |
| D3 | `p3_design` table; person Fernet-encrypted JSON; consent stored with the sentence shown; token hash only | contract 5.5, 7.3, 9 |
| D4 | Catalogue check reuses `catalogue_service.placeable_rows` (the rows the page can show) | one catalogue function; a code the page cannot place cannot be saved |
| D5 | `design.saved` goes through the existing `events_service` delivery (dispatch, retries, encryption) | no second sender |
| D6 | Save throttle = new scope `planner3d_save` (10 / IP / hour); daily budget = designs saved today per tenant vs `p3_settings.public_daily_saves` (200) | contract 7.3 |
| D7 | Captures (PNG views) optional until the render slice; S3 sends JSON | render after Save is a later slice; contract v1.0 notes it |
| D8 | Edit token held by the page; Save again updates only for the same person on the same page (review rounds 1 and 2: a shared showroom tablet must never let one visitor overwrite another's lead). Person details never in browser storage; share link opens a read-only copy that saves as new | contract 7.3 |
| D9 | Prices never stored; the priced list is the existing RoomList, priced live from the catalogue | SS keeps no price (D7 ruling) |

## Files

Backend `modules/planner3d/`: `models.py` (P3Design, settings column), `alembic/versions/0008_planner3d_designs.py`,
`services/design_service.py`, `services/events_service.py` (design.saved), `routers/planner_public.py`,
core `app/services/throttle.py` + `app/models/auth_throttle.py` + `app/config.py` (save scope).
Frontend: `components/planner3d-public/send-dialog.tsx`, `planner-app.tsx`, `lib/planner3d/storage.ts`,
`services/planner-public-service.*`, `types/planner3d-public.ts`, `types/planner3d.ts`.

## Later slices (not here)

Salesperson QR + quotation, render after Save (captures), the Companies screen with per-company consent text.
