# UAC: public bathroom planner, slice 1 (PLANNER-3D-PUBLIC-S1)

Status: contract for the lane. Plan: `s1-public-planner.md`. Flow: the owner-approved click-through v2
(20/11/2026), homeowner steps Room and Products; render, save, lead and share are later slices.
Wire contract: `documentation/planner3d/module-contract.md` section 7 (v0.9 amendment in this lane).

Tags: [BE] backend test, [FE] vitest, [E2E] browser pass at 375 and 1280 px, [T] manual check.

## A. Reaching the page

- **AC-01 [BE][E2E]** Given a tenant with the planner3d module ACTIVE, the public planner switch ON and an
  active company code, when anyone opens `/p/<code>/planner` with no sign-in, the page loads. `?ref=` is
  accepted and ignored in this slice.
- **AC-02 [BE]** Unknown code, inactive company, switch OFF (the default), module not ACTIVE, or tenant
  suspended: every public route answers the identical `404 not_found` envelope; the page shows the same
  not-found state for all of them.
- **AC-03 [BE]** The switch is OFF for every tenant until staff turn it on (`p3_settings` has no row or
  `publicPlannerEnabled=false`); staff turn it on in 3D Planner > Settings (`planner3d.settings.manage`).
- **AC-04 [BE]** Every public route is rate limited per IP in its own throttle scope; over the limit
  answers `429 rate_limited` with `Retry-After`.

## B. Room

- **AC-05 [FE][E2E]** Step 1 offers room-size tiles (small, medium, large) and a "Type it" choice with
  width and length in metres; the chosen size draws at once. A typed value can be cleared and retyped;
  sizes outside 1.0 to 6.0 m are flagged next to the field and Next stays off.
- **AC-06 [FE][E2E]** Step 2 shows the room from above; the user picks Door or Window and taps a wall to
  place it there. Tapping again moves it. Door 800 mm wide, window 600 mm wide, both kept inside the wall.
- **AC-07 [FE][E2E]** Step 3 shows the room in 3D: drag to look around, pinch or wheel to zoom; the camera
  never goes under the floor; a wall between the camera and the room fades so the room stays visible.

## C. Products

- **AC-08 [BE]** `GET /public/planner3d/<code>/catalogue/products` returns only products that have an
  approved 3D model (`model_url`) and all three sizes; nothing else from the CRM row is passed beyond
  the whitelisted fields (no internal ids, no cost or invoice price).
- **AC-09 [FE][E2E]** A rail lists the products by category (category chips, only categories that have
  a product), with photo or name, and a search by name and code. No grey boxes: a product without a
  model is never offered.
- **AC-10 [FE][E2E]** Tap a product: it is placed in a free spot at its real size (length, width, height
  from the catalogue; the model is scaled to that box), back to a wall, facing into the room. If no
  spot is free, nothing is placed and the user sees "No free space for this item".
- **AC-11 [FE][E2E]** A placed item can be dragged on the floor; near a wall it snaps back to the wall
  and turns to face the room. A wall-mounted item (mounting height above 0) slides along the walls.
  Turn, Swap (choose another product of the same category, same place) and Remove act on the selected item.
- **AC-12 [FE]** Items never overlap each other (3D box check, so a mirror above a basin is fine), never
  block the door, and never leave the room; a drag that would do so stops at the last valid place.
- **AC-13 [FE][E2E]** A running list shows what is in the room (name, quantity). The list price shows
  when the catalogue gives one, "-" otherwise; the total counts only priced items.
- **AC-14 [FE][E2E]** Undo reverses the last change (size, door/window, place, move, turn, swap, remove).
- **AC-15 [FE]** The design is kept in this browser only (reload keeps it); nothing is written to the
  server and no personal data is asked for.

## D. Quality

- **AC-16 [E2E]** 375 px and 1280 px: no sideways scroll, big touch targets (44 px), one main button per
  step, plain words, no ids or codes in place of names.
- **AC-17 [FE]** The 3D view lowers detail (pixel ratio, then shadows) when the frame rate stays low.
- **AC-18 [BE]** No catalogue connection: products/categories answer `503 catalogue_unavailable`; the page
  shows the error with Try again. Only the tenant's own connection is used (never the platform's).
- **AC-19 [BE]** Development only: with no connection, a seeded sample catalogue with neutral sample
  models answers, so the sandbox page works; never in production.
- **AC-20 [BE]** `GET /config` returns only the company display name (falling back to the tenant's), logo
  and brand colour; it never returns the company code, tenant id or slug as a field.
