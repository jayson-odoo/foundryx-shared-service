# Hub Connector - integration guide

Hub Connector shows a partner platform (a **hub**, e.g. EcoHub) what each of its customer companies may see of our
stock. What a customer sees is decided in the shared service, per hub and per customer company: which locations
count, which brands are visible, and (per hub) whether price is shown. Price is OFF by default. A new customer sees
nothing until its locations and brands are picked.

## 1. Where the facts come from: the CRM connector feed

The shared service PULLS the CRM connector feed (sorento-crm #2801, contract frozen):
`GET <crm>/api/v1/external/connector/v1/{locations,brands,products,availability}?company=<code>` with `X-API-Key`.

Set it up on **Settings -> Integrations -> CRM stock feed**: CRM address, company code, connector key (the key's
user needs the explicit `integration.connector.read` grant and the company). "Test connection" reads `/locations`.

A sync runs on a schedule, every 10 minutes by default. Change it on Hub Connector -> gear -> **Scheduled tasks** ->
"Stock sync from the CRM" row -> **Change schedule** (1 to 1440 minutes, stored per company, applies at the next
minute, no redeploy). One run reads the locations, the brands, the products and `/availability` for every known
product code in chunks of 200.

- **Scheduled runs are incremental**: `/products?updated_since=<watermark>` asks only for products changed since the
  last run. The watermark is the CRM's own newest `updated_at` minus 5 minutes (the CRM's clock, so a clock
  difference between the two systems loses nothing). Availability is still read for every product, because stock
  moves without a product edit. An incremental run never removes a product.
- **Full runs** read every `/products` page (limit 200) and remove products the feed no longer lists (hubs are told to
  drop them). A run is full on the first run, after the CRM address, company or key changes, when the last full run
  is 24 hours old, and on every **Sync now** / **Run now** (a person's click is always a full run).
- A CRM that ignores `updated_since` answers with every product: the run is still correct.
- Only one run per company at a time: a second **Sync now** while one runs answers "A sync is already running."
  and the schedule skips that company until it ends.
- A feed error (bad key, missing grant, rate limit, unreachable) changes nothing (the watermark stays) and shows its
  reason; the next run tries again. Each feed request costs the CRM two
rate-limit hits, so size the CRM integration's `rate_limit_per_minute` at twice the calls per run.

## 2. Rules

- `stock.in_stock`: the SUM of `available_qty` (on hand minus reserved) over the customer's chosen locations is
  above 0.
- `incoming.has_incoming`: any not-yet-arrived line with an outstanding allocation to one of the customer's
  locations, or a line not yet allocated to any location. Yes / no only.
- A product whose brand the customer may not see is absent.
- `price` appears only while the hub's Show price switch is on (default off); otherwise the key is absent (never
  `null`).

Row (v1, nested blocks; the same row in the read API and in webhook `items`):

```json
{
  "code": "SR-1001",
  "name": "Basin mixer",
  "brand": "Brand A",
  "stock": {"in_stock": true},
  "incoming": {"has_incoming": false},
  "price": {"list_price": "120.00", "currency": "MYR"}
}
```

Reserved in v1, absent today: `stock.qty`, `incoming.next_eta`, `incoming.qty`. Each will appear only for a
customer whose matching policy switch is on (default off). Treat any key you do not know as optional and ignore it.

Versioning: the path carries the version (`/api/v1`). v1 only ever gains optional fields; a breaking change ships
on a new path (`/be/api/v2/hub-connector`) while v1 keeps working.

## 3. Hub read API

Base `https://chat.foundryx.my/be/api/v1/hub-connector` (the `/be` prefix is the public route to the API; the
bare `https://chat.foundryx.my/hub-connector` is the admin screen, not the API). A breaking change will ship under
`https://chat.foundryx.my/be/api/v2/hub-connector`. Auth `Authorization: Bearer fxh_live_...` - a key created on the hub
(Hub Connector -> hub -> Hub keys), shown once, bound to that hub. Errors: `{"error": {"code", "message"}}`;
`401 invalid_api_key`, `403 service_not_enabled` / `hub_inactive`, `404 customer_not_found` (unknown, paused, or
another hub's customer - all the same), `422 too_many_codes`, `422 invalid_request` (bad `updated_since`, with
`details`), `429 rate_limited` with `Retry-After`.

`GET /products?customer=<customer code>&codes=<comma list, max 200>&limit=1..200&offset=0`
-> `{"data": [ROW, ...], "total": N, "limit": 100, "offset": 0}`, ordered by product name.

### 3.1 Only what changed: `updated_since`

The pull alternative to the webhook (both are always available; use either or both).

`GET /products?customer=<code>&updated_since=<ISO 8601 date-time with Z or an offset>&limit=1..200`

```json
{
  "data": [
    {"code": "SR-1001", "name": "Basin mixer", "brand": "Brand A",
     "stock": {"in_stock": true}, "incoming": {"has_incoming": true},
     "updated_at": "2026-12-02T01:50:00.000003Z"}
  ],
  "total": 1, "limit": 200, "offset": 0,
  "removed": ["SR-1007"],
  "as_of": "2026-12-02T01:50:00.000003Z",
  "full_resync_required": false,
  "next_updated_since": null
}
```

- Without `updated_since` the response is exactly as above (no new fields). With it, the list is this customer's
  CHANGES after that instant, ordered by `updated_at`, then `code`.
- `updated_at` (UTC, microseconds) = the last time anything this customer can see of the product changed: in stock
  yes/no for their locations, incoming yes/no, name, brand, and price while Show price is on. It is unique per
  customer, so it is a safe cursor. A location/brand policy change or the Show price switch moves `updated_at` on
  every row whose view changed (price: every row); there is no separate flag for it.
- `removed`: products this customer could see before and can no longer see (brand unticked, left the catalogue,
  location/brand policy change): drop them. Removals are kept for as long as the customer stays on the hub (at
  least 30 days), so a cursor from before a brand was unticked still learns those codes left (codes only, and only
  codes this customer could see before).
- `as_of`: server time of this answer. Store it and send it as the next `updated_since` (no clock skew: every later
  change gets a later `updated_at` than an `as_of` already handed out).
- `next_updated_since`: set when more changes remain; send it as `updated_since` for the next page. Page this way
  (not with `offset`): a product that changes while you page moves to the end instead of shifting the pages.
- `full_resync_required: true`: your `updated_since` is older than this customer's change history (first pull, or
  the customer was removed and added again). `data` is then the customer's COMPLETE list: replace everything you
  hold for this customer, then keep paging with `next_updated_since`. First pull: `updated_since=1970-01-01T00:00:00Z`.
- `codes`, `limit`, rate limits and errors are the same as the plain list. A time without a zone (`2026-12-02T09:50:00`)
  or a non-date is `422 invalid_request`.

Client loop:

```
since = stored as_of, or "1970-01-01T00:00:00Z"
repeat:
  page = GET /products?customer=C&updated_since=since&limit=200
  if page.full_resync_required: clear what you hold for C
  upsert page.data; delete page.removed
  since = page.next_updated_since or page.as_of
until page.next_updated_since is null
store since
```

## 4. Hub webhook

`POST <receiver URL>` (public https only; re-checked before every attempt). Headers:

- `X-Hub-Connector-Event: availability.updated`
- `X-Hub-Connector-Delivery: <delivery id>`
- `X-Hub-Connector-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, t + "." + raw body)>`

Verify with the hub's signing secret (shown once at create / rotate); reject a `t` more than 5 minutes old.

```json
{
  "id": "<uuid>",
  "type": "availability.updated",
  "occurredAt": "2026-11-26T10:00:00Z",
  "data": {
    "hub": {"code": "ecohub"},
    "customer": {"code": "C-001", "name": "Customer company"},
    "sequence": 7,
    "full": false,
    "items": [
      {"code": "SR-1001", "name": "Basin mixer", "brand": "Brand A",
       "stock": {"in_stock": true}, "incoming": {"has_incoming": true}}
    ],
    "removed": ["SR-1007"]
  }
}
```

- One webhook per customer whose view changed. `sequence` increases per customer; ignore one older than the last
  you applied. Deliveries to one customer are sent oldest first.
- `full: true` is the customer's COMPLETE view (new customer, policy change, Show price switch, Resync, Send again):
  replace everything you hold for that customer. `full: false` lists only changed items.
- `removed`: items this customer may no longer see, or that left the feed: drop them.
- Answer any 2xx within 10 seconds. Anything else is retried after 1 min, 5 min, 30 min, 2 h, 6 h and 24 h, then
  marked failed and the customer's full view is queued once. "Send again" on the Deliveries tab sends the current
  full view.
