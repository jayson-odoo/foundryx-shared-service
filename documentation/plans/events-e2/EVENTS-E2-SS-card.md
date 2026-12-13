# EVENTS-E2-SS - pass an event to EcoHub (Shared Service half) - behaviour card

Status: BUILT on Hub Connector (lane EVENTS-E2-SS). Shapes follow the CRM lane's connector v1 contract, which is the contract of record; this card covers only what that contract leaves to the Shared Service.

## Where it lives
Inside `modules/hub_connector`, not a separate module (reuse first):
- **The hub is the receiver.** EcoHub is a Hub Connector hub: its receiver URL, signing secret, hub keys, delivery ledger (retry ladder, Send again) and Scheduled Tasks are reused as they are.
- **Company -> tenant map = the tenant's CRM feed connection** (Settings > Integrations, `company` field). The CRM stores no tenant ids. The same connection carries the CRM install's **Signing secret** (new optional, write-only field), which checks every signal and standing read the CRM sends.

## Behaviour
1. **Signal (`POST /crm/v1/signals`).** Accepted only when a tenant whose feed connection names that company verifies the signature with its own signing secret (case-insensitive company match; the 300 s window). Deduped on the signal id per tenant. The event content is then read from the CRM (content is a pull) and one `event.changed` delivery is queued per hub whose **Send events** switch is on. A newer change replaces an older one still waiting for the same hub and event.
   - Send events off on every hub: 503 `relay_switched_off`; nothing read, nothing recorded (the same signal can come again later).
   - CRM read fails: 502 `event_read_failed`; nothing recorded.
   - Hub down: the signal still answers 200 (delivered to SS); the ledger retries. **Send again** re-reads the current event, never re-sends the old body. Switching Send events off stops a queued event.
   - **`model.ready`** (`data: {company, codes[1..200]}`, lane SS-HUB-MODEL-READY-SIGNAL): same signature, window and dedupe. SS re-reads `GET /connector/v1/products?codes=` for exactly those codes and updates the items it already holds (a new or no-longer-listed product stays with the scheduled sync); a hub customer whose view changed gets one availability delivery on the ledger. Answer 200 `{v, id, updated, queued, duplicate}`; CRM read fails: 502 `products_read_failed`, nothing recorded. No hub switch: the CRM's own "Send 3D models to EcoHub" switch gates the signal.
2. **Standing.** A hub pushes `PUT /api/v1/hub-connector/events/{code}/standing` with its hub key; only the aggregate fields are kept (anything else a hub adds is dropped before storage). An older snapshot never overwrites a newer one. `GET /crm/v1/events/{company}/{code}/standing` sums bids and units across the tenant's hubs and takes the min / max winning bid. Never a bidder.
3. **Winners.** A hub posts `POST /api/v1/hub-connector/events/{code}/wins` with its hub key. Each line is checked on its own (one bad line never fails the batch; a rejection reason never echoes the value). Stored per order ref; the same state again is `unchanged`; an order ref already used by another event is rejected.
   - **Send winners** switch off: stored as HELD, nothing sent. Staff **Send now** sends chosen winners not yet sent, once the switch is on.
   - Switch on: sent to the CRM wins intake right away, up to 200 per call. A CRM `skipped` result = FAILED with its reason code (no retry: the same state cannot help). Errors and missing results retry on a ladder (1 min to 24 h); the Scheduled Task **Winners to the CRM** runs due retries every minute.
   - `pay_where` offline or ecohub: both accepted; won, paid and lapsed are all accepted as sent by the hub (no payment provider here).

## Personal data (winner name and phone)
- Held only for winners, Fernet-encrypted at rest, decrypted only while the CRM request body is built; wiped 30 days after the win reached the CRM.
- Never logged, never in the staff list, never in an error or a rejection reason, never in hub history. The CRM's own error text is never stored (it may name the value it refused); only a code-like `skipped` reason is kept.
- Deleted with the hub, and with the tenant's module data on uninstall.

## Robustness (review round 1)
- A win send claims the row first and writes its outcome only while the claim holds: a slow send never overwrites a newer state from the hub, and two senders never post the same claimed win.
- `event.changed` deliveries carry `seq`, increasing per hub and event (an older change still in flight can arrive after a newer one).
- Signature shape and the 300 s window are checked before any database read; failed signatures are throttled per IP; candidate connections are filtered by company in SQL.
- Bodies are capped while streaming (`/crm/v1/` 16 KB, hub event pushes 1 MB); CRM answers are streamed under a 2 MB cap and one deadline per call.
- One tenant failing its CRM read never fails the signal for the others (502 only when nothing was queued).
- The standing read leaves out switched-off hubs. The S2 signature covers the request path as the app sees it: a proxy that rewrites the path breaks it.

## Safety
- Both switches OFF by default on every hub, existing hubs included (migration `0004_hc_events` adds them as `false`).
- Tests use a fake CRM and a stub hub with invented values; nothing reaches a real CRM or EcoHub.
