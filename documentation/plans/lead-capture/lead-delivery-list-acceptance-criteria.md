# Leads and Send again in the lead capture package: acceptance criteria

Lane SS-LEAD-GOOGLE-FORMS, a later slice: not part of #462 or #464. The design is `lead-delivery-list.md`. Draft until the open points there are answered.

## Server [BE]

- **AC-LDL-1** Given a company's key, when a host reads the leads list, then every lead comes back, delivered or not, with its delivery state, worst first: Failed, Sending, Delivered, or none when no receiver took it. It is the same rule as this app's Leads page.
- **AC-LDL-2** Given one or more sources in the request, then only their leads come back and `total` counts only them. The filter, the search, the sort and the pages run on the server; a page holds at most 200.
- **AC-LDL-3** Given one lead, then its mapped fields, answers and every delivery attempt come back, never the raw platform payload and never a receiver's secret.
- **AC-LDL-4** Given a lead, a source or a delivery of another company, then the lead and the delivery answer 404 and the source gives no rows.
- **AC-LDL-5** Given a cleaned lead (#462), then no personal data comes back and Send again answers `409 lead_purged`.
- **AC-LDL-6** The number of queries is the same for 5 and for 200 leads in a page.
- **AC-LDL-7** `GET /leads` and every other route of 0.1.0 answer exactly as before.
- **AC-LDL-8** No answer, name, email or phone is in a log line or an audit row.

## Package [FE]

- **AC-LDL-9** Given `access.view`, then the list shows one line per lead with its source, form, arrival time and delivery state, and a row opens that lead.
- **AC-LDL-10** Given `access.manage`, then Send again is offered on the list row menu and on the lead, from one shared action. Without it, neither place shows it.
- **AC-LDL-11** Given a delivery that is still sending, or a cleaned lead, then Send again is not offered.
- **AC-LDL-12** Given Send again was pressed, then it stays busy until the lead has loaded again, and a refusal shows the server's reason in plain words.
- **AC-LDL-13** The words are plain: "Send again", "Sending", "Delivered", "Failed". No status code, id or address is on the list.
- **AC-LDL-14** Nothing is cut off and the page does not scroll sideways at 1280 and 375.
- **AC-LDL-15** A host written for 0.1.0 compiles and runs unchanged: the new adapter members are optional, and the new screen without them says it is not available and requests nothing.

## Proof [T] [E2E]

- **AC-LDL-16** The first commit of the slice after these documents is `test(red)`: tests for AC-LDL-1 to 15, seen failing, before any code.
- **AC-LDL-17** A plain host page mounts the built package, filters by source, opens a failed lead and sends it again, by real clicks, at both widths.
