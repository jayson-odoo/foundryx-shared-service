# FOSS-21 / FOSS-23 / FOSS-24 hand test (Shared Service inbound hooks)

## URL
crew test copy

## Setup
1. Backend on the crew test copy. WhatsApp onboarding runs against the dev stub (no Meta app configured), so no real Meta call is made.
2. Active tenant A with a Stripe payment connection set up with a test signing secret (fake value), Feedback (Ideation) on, one feedback item with a share link, a CRM consumer connection, a Feedback embed connection and an omnichannel workspace API key.
3. Tenant B, a copy of tenant A's setup, that you will suspend in step 8 (Platform Console, Tenants, Suspend).

## Steps
1. As tenant A's Admin, open Omnichannel, Channels, Connect WhatsApp, and finish the simulated popup.
2. Send `POST /integrations/webhooks/stripe/<an id that does not exist>` with any JSON body.
3. Send `POST /integrations/webhooks/stripe/<tenant A's connection id>` with a JSON body and a wrong `Stripe-Signature` header.
4. Send step 3's request 30 more times within one minute from the same machine.
5. From the same machine, send one correctly signed Stripe test event to tenant A's connection.
6. Open tenant A's feedback share link, choose Follow, and ask for a code for a number the CRM knows. Then do the same with a number the CRM does not know.
7. For the unknown number, type any 6-digit code.
8. Suspend tenant B. Open tenant B's Feedback embed in the CRM, then call `GET /ideation/intake/products` with tenant B's API key.
9. Reactivate tenant B, then turn Feedback off for tenant B (Services, Feedback, Deactivate), and repeat step 8.
10. Open tenant A's Feedback embed, intake products call, portal and share link.
11. [mac-only] With a real Meta test app, finish Embedded Signup for a number of your own WABA, then send the same callback again with another business's phone number id in `phoneNumberId`.

## Expected
1. The channel is created.
2. 200 with body `{"status": "rejected"}`. No job is queued.
3. 200 with exactly the same body as step 2. No job is queued.
4. Steps 2 and 3 share one bucket per IP: the first 30 rejected requests in total answer as in step 3, and every one after that gets 429 with a Retry-After header.
5. 200 with body `{"status": "queued"}` (on a copy that runs tasks eagerly: `{"status": "processed", ...}`). The full bucket from step 4 does not stop it.
6. Both numbers show the same "code sent" step after about 2 seconds. Only the known number gets a WhatsApp code.
7. "That code is not right. 4 tries left." (the same as a wrong code for a known number).
8. The embed shows an error instead of the board. The API call answers 403 "This service is not enabled for the workspace." (the workspace key check refuses a suspended tenant first).
9. The embed shows an error instead of the board. The API call answers 403 "This service is not enabled for this tenant."
10. All work as before.
11. The first connect creates the channel. The second is refused with "This WhatsApp number is not reachable with the account you connected." and no channel is created.
