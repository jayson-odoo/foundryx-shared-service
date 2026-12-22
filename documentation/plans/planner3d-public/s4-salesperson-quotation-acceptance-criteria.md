# UAC: public bathroom planner, slice 4 - salesperson QR + quotation (PLANNER-3D-PUB-S4)

Status: draft for the lane. Plan: `s4-salesperson-quotation.md`. Wire contract:
`documentation/planner3d/module-contract.md` 5.5 and 7.3.

Tags: [BE] backend test, [FE] vitest, [E2E] browser pass at 375 and 1280 px, [T] manual check.

## A. Slice 3 security follow-ups (security review of #392, four lows)

- **S4-AC-01 [BE]** The stored and served scene is rebuilt on the server from a field whitelist
  (`room` widthMm/lengthMm/heightMm; `openings[]` kind/wall/centreMm/widthMm, at most one door and one
  window; `items[]` id/code/categoryCode/alongMm/depthMm/heightMm/mountMm/x/z/rotation/wall). Any other
  key, at any level, is dropped; an entry with a wrong type is dropped; `GET /designs/{id}` returns
  only the rebuilt scene.
- **S4-AC-02 [BE]** Control characters (C0, C1, DEL) and bidi / zero-width format characters in the
  customer name are removed before the name is stored and sent in `design.saved`; a name that is
  empty after that answers `422` with `fields: ["name"]`.
- **S4-AC-03 [BE]** `PUT /designs/{id}` with no `X-Planner3d-Edit-Token` (or an empty one) answers the
  same `404 not_found` without fetching the catalogue.
- **S4-AC-04 [BE]** Save again never changes `ref`: the design keeps the planner code of its first
  Save, whatever `ref` the PUT body carries (the answer's `shareUrl` and `design.saved` keep it).

## B. Salesperson QR + quotation (crew answer s1 on #393: option (a))

The salesperson page, its QR and the quotation are in the CRM (build split piece C4, ruling D7), built
by the paired CRM lane PLANNER-3D-C4. This slice changes no screen in SS.

- **S4-AC-05 [BE][T]** Contract 5.5 lists what C4 reads from `design.saved`: `designId`, `revision`,
  `company`, `plannerCode`, `shareUrl` (absolute, `/p/<company>/planner?design=<id>&ref=<plannerCode>`,
  the same on every revision) and `lines[]` (`productCode`, `quantity`, `zone`; no price, no name). A
  backend test pins those fields (`test_c4_*`).
