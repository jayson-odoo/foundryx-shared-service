# UAC: designer studio adapter, slice 1 (lane ECOHUB-DESIGNER-FORK, slice 2 of zero-change.md)

Plan: `s1-studio-adapter.md`. Contract the adapter answers: the private EDS fork
`jayson-odoo/ecohub-designer-studio`, `sorento/ADAPTER-CONTRACT.md` (22 routes + launch + product model), response shapes
`sorento/adapter/contract-shapes.json`. Crew ruling s4 (8 Dec): the adapter lives in SS planner3d, additive migration,
dev copy only, no deploy.

Who: a CRM salesperson opens the designer studio (our EDS copy) from the CRM, places real Sorento products with their 3D
models in a room, saves the design and sees the price of the products placed.

## Launch and sign-in

- AC-1 The CRM, with its planner3d gateway key, asks `POST /api/v1/planner3d/studio/tickets` for a one-time ticket for
  one of its users (id, name, role, company code). The answer carries the ticket and its expiry (60 s). The tenant is
  the key's; the company must be a company code of that tenant, else 404.
- AC-2 `POST /planner3d/studio/v1/sorento/launch {ticket}` trades a valid ticket for a studio token once. A second use,
  an expired ticket or an unknown one answers 401 and gives no token. Only the ticket's sha256 is stored.
- AC-3 `GET /planner3d/studio/v1/auth/me` with the token answers the EDS `user` shape: the CRM user's id and name,
  role `DESIGNER` (or `ORG_ADMIN` when the ticket said so), `studio_access: true`, `can_view_cost_price: false`,
  `organization_id` = the company code.
- AC-4 A missing, malformed, expired or forged token answers 401 on every studio route. A token is not an SS user token:
  SS's own `/auth/*` and staff routes refuse it, and an SS user token is refused by the studio routes.
- AC-5 When the tenant may not sign in, planner3d is not active for it, or its company code is inactive, every studio
  route answers 403 even with a valid token.

## Products and models

- AC-6 `GET /v1/studio/products` lists the company's placeable CRM planner products (same rows as the public planner)
  in the EDS `Product` shape: `id` = product code, `category: "plumbing"`, `unit: "pcs"`, `sellPrice` = list price
  (number), `width` along the wall and `depth` out from it per `front_side`, `height`, and
  `sorentoModel: {mountMm, facingDeg}`. No `cost` field is ever sent.
- AC-7 `GET /v1/studio/products/{code}/model` answers the product's GLB bytes (`model/gltf-binary`), read server side from
  the CRM `model_url` (https only, redirects refused, 30 MB cap, glTF magic checked). A product that is not placeable
  answers 404; a CRM failure answers 503.
- AC-8 CRM unavailable: products answers 503 with a plain message, never a 500 and never an empty list.
- AC-9 `GET /v1/studio/catalog` answers the CRM planner categories as folders and no items.

## MEP (product placement)

- AC-10 `GET /v1/studio/mep/symbols` answers the plumbing standard symbols EDS draws (`wc`, `wb`, `ft`, and the others
  the EDS mock gives for discipline P) in the recorded shape, paged (`page`, `page_size`, `total_count`).
- AC-11 `GET /v1/studio/mep/symbols/{id}/products` and `GET /v1/studio/mep/products/search?q=` answer the company's
  placeable products as MEP product rows: `product_id` = code, `sku` = code, `unit_price` = list price as a 2-decimal
  string, `cost_price: null`. Search matches code or name, case-insensitive, `limit` 1-50.

## Designs

- AC-12 Create, list, get and rename designs. A design belongs to the token's tenant and company; another company's or
  tenant's design answers 404 on every design route. Names are trimmed, 1-120 characters.
- AC-13 `PUT .../draft` with `If-Match: <draftVersion>` saves the draft and answers the next `draftVersion`. A stale or
  missing `If-Match` answers 409 `version_conflict` and keeps the stored draft. A draft over 2 MB or not an object with
  a `levels` list answers 422.
- AC-14 `POST .../versions {label?}` freezes the current draft as the next version (1, 2, ...); the design's
  `versions` list and `versionCount` show it.
- AC-15 `POST .../price-preview` prices every MEP point that carries a product code: one `mep.lines` row per product
  (`quantity` = number of points, `unit_price`, `total_price`, `refs`), `plumbing_total`, `total_price`, money as
  2-decimal strings. A point whose code is not a placeable product goes to `mep.missing` and is not priced. `lines`
  (cabinet parts) stays empty.
- AC-16 `GET .../quotation` answers `exists: false` until slice 3; `POST .../sync-quotation` answers 409 with a plain
  "not available yet" message (slice 3 wires the CRM retail quotation).

## Not offered

- AC-17 `option-lists`, `factory-settings`, `material-packages`, `templates`, `render-providers`, `mep/title-blocks`,
  `/v1/leads` answer their recorded container with empty lists (`factory-settings` keeps its `limits`).
- AC-18 Any other GET under a routed EDS prefix answers `[]`; any other write answers 404.

## Rules

- AC-19 Errors use FastAPI's `{"detail": ...}` (the EDS proxy reads it): a string, or a list of `{loc, msg, type}` for
  coded errors (`version_conflict`, `validation_error`).
- AC-20 Nothing is logged that holds a ticket, a token or a draft. The migration is additive and idempotent, one head.
