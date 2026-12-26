# Delivered leads: acceptance criteria

From a consumer's Lead forms page a manager sees which leads the shared service sent, from which source, and sends one again. Source: owner R1001 (26 Dec), slice C of the lead capture plan.

- **AC-LDL-01 [BE]** `GET /api/v1/lead-capture/delivered-leads` answers the calling key's own company only. No body, query or header chooses another company, and another company's rows never change a row, a count or a state.
- **AC-LDL-02 [BE]** The list filters by channel (`platform`), by source, by delivery state, by test lead and by received time; two values of one filter match either, two filters both apply. A bad date, state or sort answers 422, never a 500 or a silently different list.
- **AC-LDL-03 [BE]** The server pages (at most 200 a page) and sorts; the order holds across pages, and the number of queries does not grow with the rows. Every column sorts, Last sent and Reason by the value they show (a lead with none comes last). One exception: Name, which is stored encrypted, so the database cannot order it (rule L2, crew ruling a84452396).
- **AC-LDL-04 [BE]** Each lead has one delivery state: `FAILED`, `RETRYING`, `PENDING`, `SUCCESS` or `NONE` (never sent). The worst state of the receivers in use wins; a removed receiver counts only while no receiver in use has the lead. The filter, the sort and the shown state are one rule.
- **AC-LDL-05 [BE]** `POST /delivered-leads/{leadId}/send-again` sends a failed lead again to the receivers that miss it, never to one that already has it. A lead every receiver has is sent again to all. A receiver added later gets the lead too. A retrying lead is tried at once. `canResend` is true only for a delivered, a retrying or a failed lead.
- **AC-LDL-06 [BE]** Idempotent: while the lead is on its way, or within a minute of its arrival, asking again sends nothing and answers the current state. A repeat keeps the same delivery id and body, so a receiver can tell it is the same lead.
- **AC-LDL-07 [BE]** Refused with a plain reason: another company's or unknown lead 404 `lead_not_found`, deleted personal data 409 `lead_purged`, no receiver in use 409 `no_receiver`, a lead never sent 409 `never_sent`.
- **AC-LDL-08 [BE]** A `leads` key may do both; a missing or revoked key gets 401.
- **AC-LDL-09 [BE]** A lead that was sent again is in its source's History: when, which key, which lead (its id, no personal data). A request that sent nothing adds no row. No log line holds a name, email, phone or answer.
- **AC-LDL-10 [FE]** The package exports `LeadDeliveries` (a list only): the standard list with search, filters (channel, source, delivery, received, test lead), columns, server sort and paging, day/month/year dates, one value per column.
- **AC-LDL-11 [FE]** "Send again" is in the row's menu only for a person who may manage and only on a lead the service will accept (`canResend`). It says what happened and the list reads again; a refusal shows the service's own words.
- **AC-LDL-12 [FE]** `createKeyAdapter` has the two calls. A host's own adapter without them still compiles, and the package sends no company, key or name of its own.
- **AC-LDL-13 [FE]** Usable at 375 px and 1280 px, no sideways page scroll.
- **AC-LDL-14 [BE]** On both routes `sourceIds` limits the leads to those sources (100 at most, else 400 `too_many_sources`; empty = none). `<id>~<time>` counts only that source's leads received at or after the time, in the rows, the total and send again (an older lead: the same 404 as an unknown one). A bad time is 400 `invalid_source_time`, never ignored.
