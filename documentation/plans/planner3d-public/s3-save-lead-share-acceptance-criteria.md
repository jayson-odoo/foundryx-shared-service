# UAC: public bathroom planner, slice 3 - Save, lead with consent, share link (PLANNER-3D-PUB-S3)

Status: contract for the lane. Plan: `s3-save-lead-share.md`. Flow: the owner-approved click-through v2
(20/11/2026), step "Save design" with consent, then the design link + priced list (wording: crew answer s1, 4/12/2026). Wire contract:
`documentation/planner3d/module-contract.md` 5.5 and 7.3 (v1.0 amendment in this lane).

Tags: [BE] backend test, [FE] vitest, [E2E] browser pass at 375 and 1280 px, [T] manual check.

## A. Save on the page

- **S3-AC-01 [FE][E2E]** On the Products step with an empty room, "Suggest a layout" is the one filled
  button. Once the room holds a product, "Save design" is the one filled button (foot of the side rail,
  under the priced list) and "Suggest a layout" is outline. No Get quotation, Book a visit or render
  buttons in this slice.
- **S3-AC-02 [FE][E2E]** "Save design" opens a centred dialog titled "Save your design": Name, Mobile,
  Email (optional), in that order, and ONE tick, empty until the customer ticks it: "I agree to <company
  display name> contacting me about this design." (no privacy link exists in SS, so the "privacy notice"
  part is left out, never a dead link); one filled "Save" button. Missing name, missing or unreadable mobile, a bad email or an
  unticked contact consent is shown next to its field and nothing is sent.
- **S3-AC-03 [FE][E2E]** While saving the button shows busy; on success the same dialog shows
  "Your design link" (read-only field with a Copy link icon button), then the priced list (one line per product, quantity, line price, Total;
  "-" when unpriced). On a failure the plain reason shows with "Try again"; the design stays on screen.
- **S3-AC-04 [FE]** Saving again on the same page by the same person updates the same design. The
  edit token is held by the page only; the tab keeps just the saved design id. The person's details
  are never written to the browser's storage and are cleared once a Save succeeds. Another person,
  or a Save after a reload, makes a new design and never updates an earlier visitor's design (review
  rounds 2 and 3: a showroom tablet is shared by visitors).
- **S3-AC-05 [FE][E2E]** A product that left the catalogue (422 `unavailableCodes`) is named; the
  customer removes it and sends again.

## B. Share link

- **S3-AC-06 [FE][E2E]** `/p/<code>/planner?design=<id>` opens the saved room on the Products step with
  its priced list, prices read live from the catalogue. A product no longer offered shows
  "No longer available". An unknown design shows the same not-found page as an unknown code.
- **S3-AC-07 [FE]** A shared design opened in another browser has no edit token: Save there makes a new
  design. The browser that saved it keeps updating its own design.
- **S3-AC-08 [FE]** `ref` from the link is kept for the visit and sent with Save; the share link keeps it.

## C. Backend

- **S3-AC-10 [BE]** `POST /public/planner3d/{company}/designs` with contact consent stores the design and
  answers `201 {designId, revision: 1, editToken, shareUrl}`. `designId` and `editToken` carry at least
  128 bits; only the token's hash is stored.
- **S3-AC-11 [BE]** No contact consent, a missing name or mobile, a bad email, no lines, a bad room, or a
  scene over 512 KB answers `422` and stores nothing.
- **S3-AC-12 [BE]** Every line's product code is checked against the company's catalogue (placeable
  rows); a missing code answers `422` with `details.unavailableCodes`; CRM down answers
  `503 catalogue_unavailable`; nothing is stored in either case.
- **S3-AC-13 [BE]** `PUT /designs/{id}` with the right `X-Planner3d-Edit-Token` saves again, revision +1;
  a wrong or missing token, another company's code or another tenant answers the same `404`.
- **S3-AC-14 [BE]** `GET /designs/{id}` returns room, lines, scene, revision and the planner code; never
  person, consent, token or ids of the tenant. Another company's code answers `404`.
- **S3-AC-15 [BE]** Each Save queues one `design.saved` (contract 5.5) to every active receiver that
  subscribed to it, signed like the other events; the event id is the same on every receiver; the body
  is stored encrypted. Receivers can subscribe to `design.saved`.
- **S3-AC-16 [BE]** Person details are stored Fernet-encrypted, never in a plain column, never logged;
  mobile is normalised to E.164 when it parses.
- **S3-AC-17 [BE]** A filled honeypot answers `201` with a made-up design of the normal shape, stores
  nothing and sends nothing; a later call with it answers `404`.
- **S3-AC-18 [BE]** Save is limited to 10 per IP per hour (own bucket) and `publicDailySaves` (default
  200) per tenant per UTC day; over either answers `429 rate_limited`. The per-IP public bucket still
  counts every call.
- **S3-AC-19 [BE]** `/config` returns `consentText`, naming the display name; the stored consent text is
  that sentence. `consent.marketing` is optional on the wire and defaults to `false` (no tick on screen).
- **S3-AC-20 [T]** Migration 0008 (new table + one column with a server default) runs on a real Postgres;
  time recorded in the test report.
