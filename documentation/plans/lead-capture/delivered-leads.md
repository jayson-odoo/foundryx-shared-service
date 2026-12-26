# Delivered leads: plan

Fulfils `delivered-leads-acceptance-criteria.md`.

## Where it is stored today (no migration)

- A captured lead: `LcLead`, `app_lead_capture.lc_lead` (`service_backend/modules/lead_capture/models.py`), written by `leadgen_service.py`.
- Its delivery, one row per receiver: `LcDelivery`, `lc_delivery` (state, attempt count, last time, last code, last error, next time). The row keeps the attempt count and the last attempt, not one row per attempt.
- One attempt: `delivery_service.dispatch`; send one delivery again: `delivery_service.redeliver`.
- The signed-in lead list: `staff_list_service.list_leads`.

## What is added

- `staff_list_service`: the lead query, its filters and its state rule become one shared function for the signed-in list and the new one. Change on the signed-in list: a removed receiver no longer keeps a lead on "Failed" once a receiver in use has it.
- `services/delivered_lead_service.py`: the page and `send_again`. `send_again` locks the lead (the clean-up and `redeliver` take the same lock), so two requests at once send once.
- Two gateway routes. Both take the key only (`leads` is enough). `/delivered-leads` rather than `/leads/...`, so a host can keep its rule never to forward `/leads`.
- Audit: `lc_api_audit` per call as for every route, and `lead_sent_again` in the source's History.
- Package `@foundryx/lead-capture`: `LeadDeliveries`, `LeadCaptureAdapter.deliveredLeads` (optional). The channel filter reads the package's one channel list, so Google Forms joins it with #464.

## Own form

A consumer's own form never passes through the shared service (its leads are created on the consumer's own server), so no lead of it is held here and the filter does not offer it.

Reuse ladder: data to existing module (delivery records, list query, retry worker, package list shell); two routes are new because none lists deliveries.

Transition: nothing changes until a host mounts the screen.
