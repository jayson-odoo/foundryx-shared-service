# UAC: public bathroom planner, slice 2 - Suggest a layout (PLANNER-3D-PUB-S2)

Status: contract for the lane. Plan: `s2-suggest-layout.md`. Flow: the owner-approved click-through v2
(20/11/2026): room size, door and window, "Suggest a layout" (box packer, no AI), swap products.
Builds on slice 1 (`s1-public-planner-acceptance-criteria.md`, merged in #387).

Tags: [FE] vitest, [E2E] browser pass at 375 and 1280 px, [T] manual check.

## A. The button

- **S2-AC-01 [FE][E2E]** On the Products step, "Suggest a layout" is the step's one filled main button,
  above the product search. It is there on 375 px and on 1280 px without sideways scroll.
- **S2-AC-02 [FE]** The button is offered only when the catalogue has at least one product; with no
  products the step shows the existing "No products yet" and no button.

## B. What it places

- **S2-AC-03 [FE]** One tap fills the room with at most one product of each catalogue category, using the
  real catalogue sizes (length, width, height, front side, mounting height). Nothing is hard-coded per
  category: the categories and their products come from the catalogue.
- **S2-AC-04 [FE]** Within a category the products are tried in catalogue order; the first one that fits
  is placed. A category with no product that fits is left out.
- **S2-AC-05 [FE]** Floor items are packed largest footprint first, each with its back to a wall, facing
  the room; a suggested item never stands free in the middle of the floor.
- **S2-AC-06 [FE]** A wall-mounted item (mounting height above 0) hangs above the narrowest floor item on
  a wall that is at least as wide as it (a mirror above a basin cabinet); it is never moved on to a wider
  floor item when the narrowest one's spot is blocked (e.g. by a window). Without that spot it goes to the first
  free wall spot with no floor item under it, and only when the walls have none, to the first free wall spot.
- **S2-AC-07 [FE]** Every suggested item obeys the slice-1 rules: inside the room, no overlap (3D box), clear
  of the door swing and the window.
- **S2-AC-08 [FE]** Items already in the room are kept exactly where they are; a category already in the
  room is not added again. Nothing is removed or moved.
- **S2-AC-09 [FE]** The same room, openings and catalogue always give the same layout (no randomness).

## C. After the tap

- **S2-AC-10 [FE][E2E]** The suggested items appear in the 3D view and in the "In your room" list with
  their prices at once; each can then be moved, turned, swapped or removed as in slice 1.
- **S2-AC-11 [FE][E2E]** One Undo takes the whole suggestion back out (one history step).
- **S2-AC-12 [FE]** Categories left out are named in one short notice ("No space for: <category names>");
  when nothing at all could be added the notice says "No free space for a layout" and the design is
  unchanged; when every kind is already in the room it says "Your room already has one of each". No notice
  when everything was placed.
- **S2-AC-13 [FE]** The suggestion is kept in this browser like any other change (reload keeps it); nothing
  is sent to the server.

## D. Quality

- **S2-AC-14 [E2E]** 375 px and 1280 px: no sideways scroll, 44 px touch target, plain words, no codes.
- **S2-AC-15 [FE]** A full suggestion for the sample catalogue in a 6 x 6 m room finishes well under 100 ms
  (no frozen page).
