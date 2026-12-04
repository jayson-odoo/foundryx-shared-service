# Plan: public bathroom planner, slice 4 - salesperson QR + quotation (PLANNER-3D-PUB-S4)

UAC: `s4-salesperson-quotation-acceptance-criteria.md`. Builds on slices 1 (#387), 2 (#391), 3 (#392).

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | First commits close the four lows of the slice 3 security review, each red test first | lane brief |
| D2 | Scene whitelist mirrors the page's own reader (`service_frontend/lib/planner3d/storage.ts` `readDesign`) field for field | one shape, owned by the page (contract 7.3) |
| D3 | Name cleaning strips Unicode categories Cc and Cf (controls, bidi marks, zero-width) | the name reaches the CRM in `design.saved` |
| D4 | The token check moves ahead of the catalogue call on PUT; the row check stays after it | a tokenless PUT costs nothing; the slow CRM call still runs before the row lock |
| D5 | `ref` is set on the first Save only | the planner code decides the lead owner in the CRM (5.5) |

## Section B

Pending the crew-ask on the PR.
