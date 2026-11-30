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
another hub's customer - all the same), `422 too_many_codes`, `429 rate_limited` with `Retry-After`.

`GET /products?customer=<customer code>&codes=<comma list, max 200>&limit=1..200&offset=0`
-> `{"data": [ROW, ...], "total": N, "limit": 100, "offset": 0}`, ordered by product name.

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
