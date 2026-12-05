# Plan: public bathroom planner, slice 1 (PLANNER-3D-PUBLIC-S1)

UAC: `s1-public-planner-acceptance-criteria.md`. Contract: `documentation/planner3d/module-contract.md`
section 7. Own code only: built on three.js and our own proof/dealer-shop RoomScene ideas; nothing
from any third-party designer.

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Page at `/p/[company]/planner` (contract 7.1), steps Room size, Door and window, Products | approved flow v2; one thing per step |
| D2 | Per-tenant switch `p3_settings.public_planner_enabled`, default OFF, on the existing Settings form | brief: behind a per-tenant switch that is OFF |
| D3 | Company registry `p3_company` (code as spelt, unique lookup form, display name, active) with the contract's operator API; the operator and Companies screens are a later slice | contract 7.1 / 8; slice 1 needs the lookup |
| D4 | Public products route returns only placeable products (approved model + three sizes), whitelisted fields, reading up to 3 C1 pages of 200 | brief: no grey boxes; C1 has no model filter yet (asked as a C1 follow-up) |
| D5 | Catalogue connection: provider `planner_catalogue`, type `catalogue`, tenant-own only, url_guard on every call, 8 s timeout | contract 7.2 |
| D6 | Development with no connection: built-in sample catalogue with neutral sample GLBs (`/planner3d-samples/*.glb`) | brief: sandbox uses seeded products |
| D7 | List price shown when C1 gives one (C1 resolves it for an anonymous viewer); null/0 shows "-" | contract 7.2 passes `list_price` to the public page |
| D8 | Design kept in localStorage per company code; no server write, no personal data | slice 1 has no save |
| D9 | Own throttle scope `planner3d_public`, every request counts, per IP | contract 7.3 |
| D10 | Placement rules in a pure, tested lib (`lib/planner3d/room.ts`): quarter turns, 3D AABB overlap, door clear zone, wall snap, mount on walls, undo history | IKEA-simple, never overlap or leave the room |
| D11 | three.js scene loaded client-only (dynamic import), adaptive detail (pixel ratio, then shadows) | steady frame rate on a mid phone |

## Model fit

Footprint along the wall = `length_mm` unless `front_side` is `width`; depth = the other side. The GLB
(Y up, metres, origin at the base centre) is scaled per axis to that box, turned by `facing_deg`, and
lifted by `mounting_height_mm`. A model that fails to load keeps a plain outline box of the same size
(never shown in the rail; a product without a model is not offered).

## Files

Backend `service_backend/modules/planner3d/`: `models.py` (P3Company, settings column), alembic 0007,
`services/company_service.py`, `services/catalogue_service.py` (+ sample catalogue), `catalogue_provider.py`,
`routers/planner_public.py`, `routers/operator.py`, throttle scope in core `app/services/throttle.py`.
Frontend: `app/(public)/p/[company]/planner/`, `components/planner3d-public/`, `lib/planner3d/`,
`services/planner-public-service.{ts,mock.ts,real.ts}`, `hooks/use-planner-public.ts`.

## Later slices (not here)

Suggest a layout, Save + lead + share link, salesperson QR + quotation, render after save, the operator
and Companies screens.
