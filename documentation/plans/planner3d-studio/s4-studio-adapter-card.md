# SS-STUDIO-ADAPTER-S4 - behaviour card (G1-G5)

Lane `SS-STUDIO-ADAPTER-S4`. Adds the 5 adapter rows the designer fork's slice 4 (quote) needs, on top of the
planner3d studio adapter (`modules/planner3d/routers/studio.py`, `studio_adapter/`). Status: answered (crew ruling, Q1-Q5 all (a)). G1 + G2 shipped
in PR #425; the wire of record is `documentation/planner3d/module-contract.md` section 3.10, which wins over this card.

## What exists today (read, not guessed)

- The studio adapter is on branch `sorento/studio-adapter` (PR #416, open, NOT on `main`). `main` has no `/v1/studio/*`
  route at all. This lane must stack on #416.
- `GET /v1/studio/render-providers` answers `[]` (`routers/studio.py:132`, the "empty" contract row).
- "Suggest a layout" is **frontend-only** TypeScript: `service_frontend/lib/planner3d/suggest.ts` (first-fit box packer
  over `room.ts`, a rectangle room with 4 named walls). There is no Python suggest service and no server route.
  The EDS draft is a different model (`levels[].walls/rooms/mepPoints[]`, polygon rooms).
- Studio leads come only from the CRM launch ticket (`studio_adapter/leads.py`: "nothing here calls the CRM").
  `lead_capture` stores Meta/Google leads and pushes them to the consumer by webhook; its `duplicate_of` is always
  `None` (`leadgen_service.py:354`) - SS has **no** lead similarity function. Lead codes and customers live in the CRM.
- `sync-quotation` answers `409 not_available` for everyone (`routers/studio.py`, "slice 3").
- Rate limiting: `app/services/throttle.py` `ThrottleService` + `client_ip` (SS-118: XFF honoured only from
  configured trusted proxies, walked right-to-left). The public planner already uses its own buckets
  (`planner_public.py:32-41`).
- Studio token: HS256 on a key derived from `jwt_secret`, audience `planner3d-studio`, 8 h, roles DESIGNER/ORG_ADMIN
  (`studio_adapter/auth.py`).

## Rules (proposed)

- G1 `GET /v1/studio/render-providers` (as built): the fork's full provider shape, one `planner3d` "Room picture"
  entry with `available: false` and a plain `reason`, whatever `renders_enabled` says: the render needs captures the
  studio does not send, so a live button would always fail. `POST/GET designs/{id}/renders[...]` stay 404.
- G2 `POST /v1/studio/designs/{id}/suggest-layout` `{draft, roomId?}` (as built): read-only (never saves the draft).
  Picks the room (`roomId`, else the first closed room), runs the ported suggest rules with the company's CRM
  catalogue, answers points in the `mepPoints[]` field set (`attachment` = `{kind:"wall", wallId, offset, face}` or
  `{kind:"free", position}`). `items: []` when nothing fits or every category is already in the room. `422
  validation_error` (loc `roomId`) when no closed room or an unknown `roomId`; a non-rectangular room or one over
  20 000 mm inside = `200 items: []` with a `note`.
- G3 `POST /v1/sorento/public/start` `{source?}`: no bearer. Makes one new empty design and a guest token scoped to
  it (claim `did`, `guest: true`, role DESIGNER, 24 h). Per-IP bucket via `client_ip` (never raw XFF), 429 +
  Retry-After over the limit. `/v1/auth/me` adds `guest: true` (false for CRM users), `can_view_cost_price: false`.
- Guest scope (G3/G5) = an allow-list, checked in ONE place (`auth.resolve` gets the route's permission):
  `GET /v1/auth/me`, `GET/PUT draft/PATCH/versions/price-preview/sync-quotation/quotation/suggest-layout/contact` on
  ITS design, catalogue/symbol reads the editor needs. Everything else (design list, create, other designs, `/v1/leads*`,
  cost) = 403. Another design id = 403 (not 404, per the brief).
- G4 `POST /v1/studio/designs/{id}/contact` `{name, phone?, email?}` (one of phone/email, phone normalised with the
  existing `lead_capture.mapping.normalise_phone`): 409 when the design already has a lead. See Q3 for where the lead
  is made.
- G5: `sync-quotation` and `versions` run for the guest on its one design with the same code as a CRM user.

## Examples (shapes from the adapter's test fixtures; real dev rows welcome, masked)

1. Any tenant: G1 -> `[{"id": "planner3d", "label": "Room picture", "available": false, "reason": ..., ...}]`.
2. Draft with a closed 2400 x 1800 mm room, door on one wall, catalogue holding a WC (`SRTWC286-SH`) and a basin
   (`SRTBF11847`): G2 -> 2 items, each with `productId`, `symbolId`, `ref`, `attachment` (wall form), `heightMm`,
   `facingDeg`; the exact placement is the ported rules' (see the contract 3.10 example).
3. Same draft with a WC already placed: G2 -> only the basin. Room drawn but open (walls do not meet): 422.
4. Guest starts, saves a draft, sends contact `{name, phone}` whose phone matches an existing lead: G4 -> `matched: true`,
   that lead's code; second contact on the same design -> 409.
5. Guest token calls `GET /v1/studio/designs` or another design's draft: 403.

## Edge cases

- `roomId` given but the draft has several levels: search every level. Room with no walls tagged: treat as open.
- A guest design keeps `created_by_ref = "guest:<random>"`; never shown as a person.
- Suggest output is deterministic (same draft + catalogue -> same points), ids minted by the caller (EDS).
- Expired guest token: 401 like the CRM token; the design itself stays (it may already be a lead's design).
- `source` is free text <= 64 chars, stored on the design for reporting only.

## Questions (at most 5, each with a recommendation)

1. Base branch. Options (a) stack PR 1 on `sorento/studio-adapter` (#416) and retarget to `main` after #416 merges;
   (b) PR against `main` carrying #416's diff. **Recommend (a)**: #416 is open and owned by its own lane.
2. G2 has no server suggest service to wrap; the only one is `suggest.ts` (rectangle room, box items). Options
   (a) port `suggest.ts` + the `room.ts` parts it uses to Python 1:1, with a parity test fed the same fixtures, and map
   an EDS closed room to its bounding rectangle; (b) move the call to the EDS fork (client-side), SS serves nothing;
   (c) SS answers `items: []` always (contract-valid, dead feature). **Recommend (a)** - a port of the existing rules,
   no new ones; the rectangle mapping is the only new decision (non-rectangular rooms -> 422 in v1?).
3. G4 lead: SS cannot make a CRM lead or a `leadCode`, and has no similarity function. Options (a) SS stores the
   contact on the design and pushes a `lead.requested` event to the CRM via the existing signed design.saved path;
   the CRM (which owns the similarity function) answers synchronously with `{leadId, leadCode, customer, matched}`
   over a new CRM endpoint; (b) the EDS fork calls the CRM directly; (c) store a `lead_capture` lead in SS with a
   new SS duplicate check (new rule - against the brief). **Recommend (a)**; needs the CRM endpoint name/shape.
4. G5 sync-quotation is `409 not_available` for every user today. Options (a) G5 only opens the auth scope (guest gets
   the same 409 until the quotation slice lands); (b) build sync-quotation here. **Recommend (a)**: building it is
   another lane's scope.
5. G1 provider fields: the fork's `contract-shapes.json` entry is not readable from SS. Options (a) crew pastes the
   recorded entry; (b) ship `{id, label, available}` only. **Recommend (a)** with (b) as fallback.

Also: G3 limits - recommend 5 starts per IP per hour, own bucket `studio_public_start`; guest design count per IP is
not capped further.
