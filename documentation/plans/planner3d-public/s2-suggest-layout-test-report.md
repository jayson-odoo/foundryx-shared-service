# Test report: public bathroom planner, slice 2 - Suggest a layout (PLANNER-3D-PUB-S2)

Head: `335eac81`. Vitest: `npx vitest run lib/planner3d components/planner3d-public` -> 71 passed.
Browser pass: production build of this head (`rm -rf .next && npm run build`, `next start -p 3001`),
Playwright at 1280 x 800 and 375 x 812, real clicks from the room-size step. The two public catalogue
routes were answered with the backend's development sample catalogue (same rows as
`catalogue_service.py SAMPLE_PRODUCTS`); this slice has no backend change, slice 1 verified those routes live.

| AC | Result | Evidence |
|---|---|---|
| S2-AC-01 | PASS | one filled button "Suggest a layout" above the search; 48 px tall at both widths |
| S2-AC-02 | PASS | `planner-app.test.tsx` "offers no Suggest a layout without products" |
| S2-AC-03 | PASS | `suggest.test.ts` "places at most one product per category"; browser: 6 kinds, one each |
| S2-AC-04 | PASS | `suggest.test.ts` "tries a category in catalogue order" |
| S2-AC-05 | PASS | `suggest.test.ts` "packs floor items largest footprint first" (bathtub first, north wall) |
| S2-AC-06 | PASS (fixed at 335eac81) | crew-pass found the mirror falling through to the shower tray in 6x6 (door south, window north); now only the narrowest wide-enough host is tried, then a free wall spot. `suggest.test.ts` "never moves the mirror on to a wider floor item" (red before the fix, green after); crew re-pass found the host-less mirror over the bathtub, fixed: it now keeps off every floor item when a wall spot allows ("keeps a mirror that has no host off every other floor item", red then green) |
| S2-AC-07 | PASS | `expectValid` on every `suggest.test.ts` result; door test |
| S2-AC-08 | PASS | `suggest.test.ts` "keeps items already in the room" |
| S2-AC-09 | PASS | `suggest.test.ts` "is deterministic" |
| S2-AC-10 | PASS | browser: "In your room" lists 6 items with prices, total shown, at 1280 and 375 |
| S2-AC-11 | PASS | browser + vitest: one Undo empties the room list |
| S2-AC-12 | PASS | vitest: Small room -> "No space for: Showers"; tiny room returns the same design |
| S2-AC-13 | PASS | unchanged slice-1 storage path (`saveDesign` on every committed design); no network call added |
| S2-AC-14 | PASS | browser: sideways scroll 0 px at both widths; button 48 px |
| S2-AC-15 | PASS | `suggest.test.ts` 6 x 6 m under 100 ms |
