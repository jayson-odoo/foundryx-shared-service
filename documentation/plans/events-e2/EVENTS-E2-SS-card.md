# EVENTS-E2-SS - pass an event to EcoHub (Shared Service half) - behaviour card

Status: DRAFT (building to the CRM lane's v1 contract file once it is pushed; until then red tests against the shapes below).
Source: sorento-crm PLAN-b2b-ecom-01dec.md section 3 (D3, D7, D8) + 4, NOTE-ecohub-asks-02dec.md. Where this card and the plan differ, the plan wins.

## What the Shared Service does (the "SS pair" bullet only)
1. **Relay the `event.changed` signal** - CRM POSTs a signed `{v, company, code}` signal; SS verifies the signature, maps company -> tenant, records it, and relays it to EcoHub.
2. **Company -> tenant mapping** in SS admin - an explicit link a person sets (never matched by name).
3. **Standing read** - `GET /crm/v1/events/{company}/{code}/standing` - per item: current top bids / units taken, NO bidder identity.
4. **Forward OrderSink wins** - EcoHub wins (order ref, product code, qty, price, winner name + phone, status Won/Paid/Lapsed) are forwarded to the CRM wins intake, idempotent on order ref.

## Safety
- Every outbound send (to EcoHub and to CRM) sits behind a per-link switch that is OFF by default. OFF = recorded, not sent.
- Tests use a fake receiver (httpx MockTransport); nothing reaches a real EcoHub or CRM.
- Winner name + phone are personal data: phone stored encrypted (Fernet, `app/secrets.py`), never logged, only winners are held.
- Keyed by company code + event code, never CRM ids. Contract version `v1` in every body.

## Open (asked on the PR)
- Exact field names of the v1 contract (CRM lane file).
