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
- AC-MR-08 [BE] (crew (a)) The product row's `model_url` is stored on `hc_items.model_url` when it is an absolute https link (anything else = NULL, never truncated); the hub item view (read API and webhook `items`) carries `"model": {"url": ...}` only when set, so an item without a model keeps its exact old view and nothing is re-sent on deploy.
- AC-MR-09 [BE] Module migration `0005_hc_item_model_url` (after `0004_hc_events`) adds the nullable column with ADD COLUMN IF NOT EXISTS; no backfill (NULL = no model is true for every existing row).
