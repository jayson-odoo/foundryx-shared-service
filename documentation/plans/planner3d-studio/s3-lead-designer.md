# Plan: designer from a CRM lead (lane ECOHUB-DESIGNER-FORK, slice 3)

UAC: `s3-lead-designer-acceptance-criteria.md`. Owner ruling 8 Dec ~15:5x via crew s11/s12: lead-page button + design
attaches to that lead (this slice); public designer + Next intake through the EXISTING planner path (slice 4);
similar-lead matching waits for the owner's match rule (own slice).

## Facts it rests on (CRM origin/main)

- design.saved is handled by `planner_event_service.py:402-451`; it always makes a new lead keyed on
  `planner_design_id` (unique, `models/projects.py:941`) and requires person + consent (`:337-369`). It cannot name an
  existing lead today, so the CRM gets one small change (D4).
- The retail lead page has no designer action (`RetailLeadDetail.tsx:124-153`, gear menu `retail/actions.tsx:58-79`).
- The CRM already calls SS with `planner_ss_url` + `planner_ss_api_key` (`planner_ss_client.py:28-89`).

## Decisions

- D1 Lead rides on the ticket. The CRM is the only party that knows the lead; the ticket is already signed by the
  gateway key and one-time, so the lead id cannot be forged by the browser. Stored on `p3_studio_ticket`
  (`lead_json`, additive migration 0011).
- D2 One design per (company, lead): launch with a lead opens the newest design of that lead or creates it, and the
  fork redirects straight to it. Staff can still make more designs from the studio home.
- D3 Leads the studio knows = leads seen on tickets of the company (`p3_studio_lead`: company, lead id, code,
  customer, last seen). No CRM read API is added; `/v1/leads` serves these, so the EDS lead control works.
- D4 CRM change, smallest: `design.saved` accepts optional `data.leadId`; that path checks company + retail lead,
  then sets the design fields on that lead like `_refresh_design` (`:372-399`). No person/consent on that path, since
  staff work on an existing customer's lead. Separate sorento_crm PR under sorento rules.
- D5 Events reuse `events_service.add_event_deliveries` + receivers (the public planner's signed, retried path), so
  the CRM URL and secret already registered for the planner receive the studio's events too. Sent on "Save version"
  only (a deliberate step), not on every autosave.
- D6 revision = the design version number, so the CRM's stale check (equal or lower answers `stale`) holds.

## Steps (each: red test, then code)

1. SS: migration 0011 (`lead_json` on ticket, `p3_studio_lead`), ticket accepts `lead` (AC-1).
2. SS: redeem answers `designId` for a lead ticket (AC-2, AC-5); `/v1/leads`, `/v1/leads/{id}` (AC-3, AC-4).
3. SS: Save version queues `design.saved` (AC-6, AC-7).
4. Fork: launch redirect to the design (AC-11).
5. CRM: `design.saved` leadId path (AC-8); "Open designer" action + backend ticket call (AC-9).
6. Live run: CRM test copy or scratch runner per crew; screenshots; crew-ask at end of slice.
