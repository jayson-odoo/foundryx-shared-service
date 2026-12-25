# Leads and Send again in the lead capture package: plan

Asked by the CRM lane LEADGEN-IN-SORENTO-PLAN on 25 Dec. A later slice of lane SS-LEAD-GOOGLE-FORMS: **not in #462 or #464**, and started after both are merged. Criteria: `lead-delivery-list-acceptance-criteria.md`. No code exists yet.

## What it adds

1. A screen in `@foundryx/lead-capture`: the list of leads with their delivery state, one lead with its attempts, and Send again for a person with `access.manage`.
2. The key-door routes that read this, under `/api/v1/lead-capture`.

## What is already there and is reused

| Need | Exists today |
| --- | --- |
| List with search, source filter, sort, pages and worst delivery state | `services/staff_list_service.py`, `list_leads` |
| One lead with every attempt | `services/staff_list_service.py`, `lead_detail` |
| Send again on the key door | `POST /deliveries/{id}/redeliver`, `routers/gateway.py`; refuses a cleaned lead |
| State names and colours | `packages/lead-capture/src/sources/source-status.ts` |
| The screens | this app's `lead-capture/leads` pages: moved into the package and mounted from there, as #463 did for the others |
| The host's calls | `createKeyAdapter`, `packages/lead-capture/src/key-adapter.ts` |

Reuse ladder: rung 2, the existing module and package. New code is two thin routes over the two functions above, and optional adapter members. No second list query and no new table.

## Decisions

- **`GET /leads` is not changed.** It is the pull route with a cursor, and the host contract says never to forward it for this package. The screen gets its own read routes.
- **Additive.** New adapter members are optional and the new screen is a new export. The version is the next free minor after the one #464 publishes.
- **The host's server checks the right.** `access` only hides buttons. The redeliver route accepts any valid key of the company, so the host must check its own manage right before it forwards. The two reads need view. The host contract's allowlist gets all three routes.
- **Personal data.** The list and the lead show names, emails and phones to a host for the first time through this package. Answers stay encrypted at rest, only the rows of the page are decrypted, and a security review is part of the slice.
- **Docs in the same PR:** the consumer guide, the host contract, the package README and its changelog.

## Open points, to answer before the first test

1. **The wire shape.** The request names "contract v2, E1 DeliveryStatus". That text is not in this repo; crew asked the CRM lane to post it on #464. Route names, field names and state values are fixed from it, not from this plan. Today's values are `PENDING`, `SUCCESS`, `FAILED`, or null for no receiver.
2. **Which leads.** Answered by crew on 25 Dec: every lead, with its delivery state. A lead that was never delivered is never deleted (owner, 23 Dec), so it stays visible here.
3. **Send again on a delivered lead.** The server allows it today, and the receiver gets the same lead twice. The plan keeps that.
4. **More than one receiver.** Send again acts on one delivery. From the list, the plan sends again the lead's failed deliveries, or its newest one when none failed.
5. **A delivery still sending.** The server restarts it today. The screen does not offer it. Whether the route should refuse it is a change for existing callers, so it is not planned.

## Order

1. Answers to the open points; the contract text goes into the host contract.
2. `test(red)`: server and package tests, seen failing.
3. Routes, then the move of the screens, then the adapter members and the export.
4. Gate, review, security review, browser pass on a plain host page.

## Transition

Nothing to migrate. A host on 0.1.0 changes nothing. A host that wants the screen updates the package, forwards the new routes and mounts the screen.
