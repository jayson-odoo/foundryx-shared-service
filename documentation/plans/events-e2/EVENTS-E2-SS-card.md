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
2. **Standing.** A hub pushes `PUT /api/v1/hub-connector/events/{code}/standing` with its hub key; only the aggregate fields are kept (anything else a hub adds is dropped before storage). An older snapshot never overwrites a newer one. `GET /crm/v1/events/{company}/{code}/standing` sums bids and units across the tenant's hubs and takes the min / max winning bid. Never a bidder.
3. **Winners.** A hub posts `POST /api/v1/hub-connector/events/{code}/wins` with its hub key. Each line is checked on its own (one bad line never fails the batch; a rejection reason never echoes the value). Stored per order ref; the same state again is `unchanged`; an order ref already used by another event is rejected.
   - **Send winners** switch off: stored as HELD, nothing sent. Staff **Send now** sends chosen held or failed winners once the switch is on.
   - Switch on: sent to the CRM wins intake right away, up to 200 per call. A CRM `skipped` result = FAILED with the CRM's reason (no retry: the same state cannot help). Errors and missing results retry on a ladder (1 min to 24 h); the Scheduled Task **Winners to the CRM** runs due retries every minute.
   - `pay_where` offline or ecohub: both accepted; won, paid and lapsed are all accepted as sent by the hub (no payment provider here).

## Personal data (winner name and phone)
- Held only for winners, Fernet-encrypted at rest, decrypted only while the CRM request body is built.
- Never logged, never in the staff list, never in an error or a rejection reason, never in hub history.
- Deleted with the hub, and with the tenant's module data on uninstall.

## Safety
- Both switches OFF by default on every hub, existing hubs included (migration `0004_hc_events` adds them as `false`).
- Tests use a fake CRM and a stub hub with invented values; nothing reaches a real CRM or EcoHub.
