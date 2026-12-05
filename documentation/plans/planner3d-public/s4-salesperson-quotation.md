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

| D6 | No SS screen in this slice; the salesperson page, QR and quotation are CRM piece C4 (lane PLANNER-3D-C4) | crew answer s1 on #393: option (a); ruling D7 keeps quotations in the CRM |
| D7 | Contract v1.1 writes down what C4 reads from `design.saved` and a test pins it; no new field | SS already sends the share link with `ref` and the lines with codes and quantities |

## Files

Backend: `modules/planner3d/services/design_service.py`, `tests/test_planner3d_designs_s4.py`,
`tests/test_planner3d_designs.py` (fixture scene now the page's shape). Docs: `documentation/planner3d/module-contract.md`
(v1.1), this plan and its UAC.
