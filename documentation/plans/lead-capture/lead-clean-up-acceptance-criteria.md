# Lead capture clean-up: acceptance criteria

Captured personal data does not stay longer than needed. Source: contract section B (B1-B6), test D8.

- **AC-LCU-01 [BE]** Given a lead received 91 days ago and one received 89 days ago, when the clean-up runs, then only the first is cleaned. Platform, tenant, test flag and delivery state make no difference. (B1)
- **AC-LCU-02 [BE]** A cleaned lead has no `fields_encrypted`, `raw_encrypted`, `email` or `phone_e164`; its deliveries hold an encrypted empty object; `purged_at` is set. Every other column is unchanged. (B2)
- **AC-LCU-03 [BE]** The cleaned row stays, so the same platform lead read again is not stored or pushed a second time. (B3, D8)
- **AC-LCU-04 [BE]** `GET /leads` leaves cleaned leads out, and its cursor still walks every remaining lead. (B4)
- **AC-LCU-05 [BE]** Redelivery of a cleaned lead answers `409 lead_purged`, as today; a delivery still pending is marked `FAILED` and never sent. (B4)
- **AC-LCU-06 [BE]** A Google Ads form whose leads were all cleaned still answers its questions (keys and labels, no answers), and a new lead's questions win over the kept ones. (B5)
- **AC-LCU-07 [BE]** At most 1,000 leads per batch, until none is due; a second run changes nothing. (B6, D8)
- **AC-LCU-08 [BE]** Runs once a day on the existing scheduler. Its log holds counts only: no id, answer, email or phone. (B6)
- **AC-LCU-09 [BE]** `python -m scripts.lead_clean_up_count` prints how many leads and deliveries are due and changes nothing.
- **AC-LCU-10 [BE]** Migration `0007_lc_lead_clean_up_idx` adds one index only, runs twice safely on Postgres, one head.
