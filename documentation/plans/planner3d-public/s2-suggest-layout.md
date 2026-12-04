# Plan: public bathroom planner, slice 2 - Suggest a layout (PLANNER-3D-PUB-S2)

UAC: `s2-suggest-layout-acceptance-criteria.md`. Builds on slice 1 (`s1-public-planner.md`, #387).
Own code only: a plain first-fit box packer on top of slice 1's room rules; no AI, no server call,
nothing from any third-party designer.

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | "Suggest a layout" is the Products step's one filled main button, at the top of the side rail | flow v2 puts it after door and window, before swap; one main button per step |
| D2 | Pure function `suggestLayout` in `lib/planner3d/suggest.ts`, reusing `itemFromProduct`, `againstWall`, `fits`, `boxOf`, `wallLength` from `lib/planner3d/room.ts` | reuse the tested room rules; no second placement engine |
| D3 | At most one product per catalogue category; categories come from the catalogue (no category names in code) | configurable, not hard-coded; each tenant's catalogue differs |
| D4 | Within a category: catalogue order, first that fits | respects the company's own product order; deterministic |
| D5 | Floor items first, largest footprint first (first-fit decreasing), backs to walls only | classic box-packer order; big items get a wall before small ones; keeps the middle free |
| D6 | Wall-mounted items after floor items: above the narrowest floor item at least as wide on the same wall, else the first free wall spot | a mirror lands above a basin cabinet without naming either |
| D7 | Additive: items already in the room are kept; categories already present are skipped | never move or remove the user's own choices (ask before changing data) |
| D8 | The whole suggestion is one history step | one Undo takes it back |
| D9 | Left-out categories named in one short refusal-style notice | say why, one line, no overload |

## Packing walk

For each candidate category (not yet in the room) the packer takes the category's first product as its
size key. Floor categories are sorted by footprint (along x depth) descending, ties by category order;
wall-mounted categories follow in category order. For each category it tries the products in catalogue
order: a floor product walks every wall (north, west, east, south) from the wall's start in 50 mm steps
and takes the first spot where `fits` holds; a mounted product first tries the centre of the narrowest floor item
that is at least as wide (only that width; a wider item is never tried), then the same wall walk
keeping off every floor item, then the plain wall walk. The first fitting
product is placed; else the category is reported as left out.

## Files

Frontend only: `lib/planner3d/suggest.ts` (+ test), `components/planner3d-public/planner-app.tsx`
(button + notice), `planner-app.test.tsx`. No backend change: the catalogue already carries every size
the packer needs (`modules/planner3d/services/catalogue_service.py` whitelist).

## Later slices (not here)

Save + lead + share link, salesperson QR + quotation, render after save.
