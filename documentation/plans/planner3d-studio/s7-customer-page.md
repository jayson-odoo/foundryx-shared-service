# Studio slice 7: the customer page (DESIGNER-3D-FINISH S6)

A customer opens a public link, designs a bathroom, and leaves a name and phone. Sales gets a lead with that design.
Behind "Public designer page" (off by default). Today's public planner page stays as it is.

## What exists (read 22 Dec)
- Studio: guest start, one design per guest, 24 h token, contact form (`sorento/simple/contact-form.tsx`), no consent tick.
- SS: `POST /v1/studio/designs/{id}/contact` does not exist (404).
- CRM: the `design.saved` event with a person makes one lead per design, links the one active customer whose phone,
  else email, matches, stores the consent and finds the owner from the salesperson code
  (`planner_event_service.py` `_design_saved`). It needs a mobile number and a consent.

## Rules (crew s14, 22 Dec: 1 to 9 approved)
1. The contact step sends the SAME event as today's public planner. No new CRM route.
2. One guest design = one new lead. A matching phone links the customer; it never opens or changes an existing lead: a
   visitor who types someone else's phone must not reach that person's lead.
3. Name, phone and the consent tick are required, email is optional, as on today's planner. The sentence comes from SS
   (`consent_sentence`), and SS stores the text and the time.
4. The answer to the guest is always the same thank-you. No lead number, customer or "already known".
5. A second send of the details on the same design changes nothing and gives the same thank-you.
6. A guest who saves again updates the lead's lines, until a salesperson opens the design. After that the guest can look
   but not change it: they see the design as it was at that moment and only their own versions (crew s16).
7. "Open designer" on that lead opens the customer's design. The CRM ticket carries the lead's design id; SS links it only
   when it is a guest design of the same company, with details sent and no lead yet.
8. A guest never makes a quotation. The salesperson presses Send (slice 6).
9. The link carries the company and, if wanted, the salesperson code: `/studio/sorento/public?company=<code>&ref=<code>`.
10. A visitor who comes back in the same browser gets the same design, for 30 days after the last visit (crew s40). After a
    salesperson opened it they can only look (rule 6). A name or phone is never shown.

## Before the switch goes on (BL-SS-384)
- Built (crew s15): a daily scheduled task removes guest designs with no details sent, 30 days after the last change or visit; listed on Scheduled
  tasks with last run, last error and Run now (platform operator only). A design with details sent, or linked to a lead, is never touched. Tests
  for both sides, and a dry run that prints only the count.
- A daily cap on guest starts per workspace: "Public designs per day" in 3D Planner settings, 200 by default.
- "Public designs per hour, per connection", 30 by default (crew s49): a showroom's devices share one connection.
- A real column marks a guest design instead of the `guest:` prefix, with a backfill.
- Limits per visitor. Every guest call reaches SS from the studio server's own address, so ALL visitors shared one bucket
  of 5 starts an hour. The studio now signs the visitor's address with the cookie secret SS derives (`visitor.py`); later
  calls count per guest, because the base's own proxy file must stay unedited. The host's proxy names the visitor in
  `X-Studio-Client` on every request, so the deploy with that change comes before the switch.

## Built (branch `crew/designer-3d-s6-customer`, fork `crew/designer-3d-s6-contact`)
- Guest column with backfill, daily start cap, salesperson code (migration 0014, contract v1.7), limits per visitor; the contact step and the
  hand-over to the salesperson (`studio_adapter/contact.py`); the form with the consent tick and the link's `company` and
  `ref` in the fork.
- The view a visitor keeps after the hand-over (`designs.hand_over`), the fixed lead, the daily clean-up
  (`studio_adapter/guest_cleanup.py`). Details that no CRM receiver would get answer 503, never the thank-you.
- CRM branch `crew/designer-3d-s6-lead-design`: "Open designer" sends the design the lead holds. Its test has not run yet.

## Examples
| The visitor | Sales sees |
|---|---|
| new phone, 3 products | a new lead with 3 lines, no customer linked |
| phone of one existing customer | a new lead linked to that customer; their other leads unchanged |
| no consent tick | nothing; the form asks for the tick |
| sends details, adds a product, saves | the same lead, 4 lines |
| never sends details | nothing; the design is removed after 30 days |

Reuse ladder: rung 2, existing module (guest session, `design.saved` event, CRM lead intake).
