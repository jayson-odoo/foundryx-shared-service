# SS-HUB-MODEL-READY-SIGNAL - accept `model.ready` on POST /crm/v1/signals

Register R78 (3D builder output to EcoHub). The CRM sends `model.ready`
(`data: {company, codes[]}`) behind its OFF switch "Send 3D models to EcoHub".

## Acceptance criteria

- AC-MR-01 [BE] Given a signed v1 `model.ready` signal, POST /crm/v1/signals answers 200 (not 422).
- AC-MR-02 [BE] SS re-reads `GET /connector/v1/products?codes=<codes>` from the CRM for exactly those codes and updates the stored items.
- AC-MR-03 [BE] Hubs whose customers see a changed item get one availability delivery (existing ledger).
- AC-MR-04 [BE] Same signal id twice = nothing re-read, `duplicate: true`.
- AC-MR-05 [BE] Bad signature = 401; malformed body (no codes, >200 codes, bad code) = 422.
- AC-MR-06 [BE] `event.changed` behaves exactly as before (no regression).
- AC-MR-07 [BE] A code the CRM no longer lists is left untouched (the scheduled full sync owns removals).
