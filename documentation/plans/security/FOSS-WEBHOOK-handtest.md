# FOSS-21 / FOSS-23 / FOSS-24 hand test (Shared Service inbound hooks)

## URL
crew test copy

## Setup
1. Backend on the crew test copy with a fake payment connection (Stripe test keys only) for an active tenant.
2. Ideation module active for that tenant, with a feedback embed and a share link that has phone check on.
3. A second tenant that is suspended (or has Ideation deactivated) with the same setup.
4. WhatsApp onboarding runs against the dev stub (no Meta app configured), so no real Meta call is made.

## Steps
1. Connect a WhatsApp channel from Omnichannel > Channels > Connect, using the simulated popup.
2. [mac-only] With a real Meta test app, finish Embedded Signup for a number of your own WABA.
3. Send `POST /webhooks/payments/stripe/<unknown id>` with any body.
4. Send `POST /webhooks/payments/stripe/<real connection id>` with a body and a wrong `Stripe-Signature` header.
5. Send step 4's request 40 times in one minute from one machine.
6. On the feedback share link, ask for a phone code with a registered number, then with an unknown number.
7. Open the suspended tenant's feedback embed and intake form.
8. Open the active tenant's feedback embed, intake form and portal.

## Expected
1. The channel is created (dev stub reaches the number).
2. The channel is created for your own number; a number outside your WABA is refused with "This WhatsApp number is not reachable with the account you connected."
3. 200 with `{"status": "rejected"}`; nothing is queued.
4. 200 with exactly the same body as step 3; nothing is queued.
5. After the limit, 429 with a Retry-After header.
6. Both answers are the same message and status.
7. Both are refused as unavailable.
8. All three work as before.
