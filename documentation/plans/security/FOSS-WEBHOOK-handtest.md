# FOSS-21 / FOSS-23 / FOSS-24 hand test (Shared Service inbound hooks)

## URL
crew test copy

## Setup
1. Backend on the crew test copy. WhatsApp onboarding runs against the dev stub (no Meta app configured), so no real Meta call is made.
2. Active tenant A with a Stripe payment connection set up with a test signing secret (fake value), Feedback (Ideation) on, one feedback item with a share link, a CRM consumer connection, a Feedback embed connection and an omnichannel workspace API key.
3. Tenant B, a copy of tenant A's setup, that you will suspend in step 9 (Platform Console, Tenants, Suspend).

## Steps
1. As tenant A's Admin, open Omnichannel, Channels, Connect WhatsApp, and finish the simulated popup.
2. [mac-only] With a real Meta test app, finish Embedded Signup for a number of your own WABA, then send the same callback again with another business's phone number id in `phoneNumberId`.
3. Send `POST /integrations/webhooks/stripe/<an id that does not exist>` with any JSON body.
4. Send `POST /integrations/webhooks/stripe/<tenant A's connection id>` with a JSON body and a wrong `Stripe-Signature` header.
5. Send step 4's request 31 times within one minute from one machine.
6. From the same machine, send one correctly signed Stripe test event to tenant A's connection.
7. Open tenant A's feedback share link, choose Follow, and ask for a code for a number the CRM knows. Then do the same with a number the CRM does not know.
8. For the unknown number, type any 6-digit code.
9. Suspend tenant B. Open tenant B's Feedback embed in the CRM, then call `GET /ideation/intake/products` with tenant B's API key.
10. Reactivate tenant B, then turn Feedback off for tenant B (Services, Feedback, Deactivate), and repeat step 9.
11. Open tenant A's Feedback embed, intake products call, portal and share link.

## Expected
1. The channel is created.
2. The first connect creates the channel. The second is refused with "This WhatsApp number is not reachable with the account you connected." and no channel is created.
3. 200 with body `{"status": "rejected"}`. No job is queued.
4. 200 with exactly the same body as step 3. No job is queued.
5. The first 30 answer as in step 4. From the 31st on: 429 with a Retry-After header.
6. 200 with body `{"status": "queued"}`. The bucket from step 5 does not stop it.
7. Both numbers show the same "code sent" step after about 2 seconds. Only the known number gets a WhatsApp code.
8. "That code is not right. 4 tries left." (the same as a wrong code for a known number).
9. The embed shows an error instead of the board. The API call answers 403 "This service is not enabled for this tenant."
10. Same as step 9.
11. All work as before.
