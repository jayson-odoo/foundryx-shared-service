# UAC: designer from a CRM lead (lane ECOHUB-DESIGNER-FORK, slice 3)

Rulings: crew s10 Q2 (a), s12 (1)(2). Plan: `s3-lead-designer.md`. Builds on `s1-studio-adapter*.md`.

## Ticket with a lead (SS)

- AC-1 `POST /api/v1/planner3d/studio/tickets` accepts an optional `lead: {id, code, customer}` (strings; id 1-64,
  code up to 64, customer up to 200). Bad shape: 422 `{"detail": ...}`. Without `lead` the ticket works as in s1.
- AC-2 Redeeming a ticket that carries a lead answers `designId` next to `access_token`: the design of that lead in
  that company (the newest one), created empty and named "<code> <customer>" the first time. Same lead again: the same
  design. Another company's design for the same lead id is never returned.

## Leads in the studio (SS)

- AC-3 `GET /v1/leads/{id}` answers the EcoHub lead shape EDS maps (`lib/ecohub-leads.ts` `toStudioLead`):
  `{id, lead_ref, client: {full_name}, status: "open"}` for a lead seen on a ticket of the user's company; otherwise 404.
- AC-4 `GET /v1/leads?q=` answers `{"leads": [...]}`: the company's ticket leads matching q on code or customer
  (case-insensitive), newest first, at most 20.
- AC-5 A design opened from a lead shows that lead: `GET /v1/studio/designs/{id}` has `leadId`/`leadName` set.

## Design saved -> the CRM lead (SS)

- AC-6 `POST /v1/studio/designs/{id}/versions` on a design with a lead queues one `design.saved` delivery per receiver
  subscribed to it (`services/events_service.add_event_deliveries`), with data
  `{designId, revision (= version number), company, savedAt, leadId, lines}`; `lines` from `studio_adapter/lines.py`.
  No person, no consent, no share URL. A design without a lead queues nothing (public intake = slice 4).
- AC-7 The delivery is signed and retried exactly like the public planner's (`X-Planner3d-Signature`, same receiver
  secret); nothing of the body or the secret is logged.

## CRM (sorento_crm, separate PR)

- AC-8 `design.saved` with `data.leadId`: the lead must exist in the event's company and be a retail lead, else 422
  `planner_lead_unknown` (no new lead made). On the first event that lead gets `planner_design_id`, revision and lines;
  a later higher revision updates lines and revision, equal or lower answers `stale` (as `_refresh_design`). Person and
  consent are not required on this path. Without `leadId` nothing changes.
- AC-9 Retail lead page: gear action "Open designer" (when the designer is set up) asks SS for a ticket with the lead and
  opens `<studio url>/studio/sorento/launch?ticket=...` in a new tab. Not set up: the action is hidden. SS down: a
  plain message, nothing else changes.
- AC-10 The C6 quotation is made from the lead as today (`sales/retail.py:288-300`): the lead's lines are the design's.

## EDS fork

- AC-11 Launch with `designId` redirects to `/studio/designs/<id>`; without it to `/studio/` (as now).

## Rules

- No deploy, no SS PR edits (crew). Commits `ECOHUB-DESIGNER-FORK: ...` (SS), `<type>(sorento): ...` (fork).
- Red test first, then the fix, each committed. No em dashes.
