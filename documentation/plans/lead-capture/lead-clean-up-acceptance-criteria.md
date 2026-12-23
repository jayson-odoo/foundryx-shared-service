# Lead capture clean-up: acceptance criteria

A company may have the personal data of its old leads deleted. Source: contract section B (B2 to B6), test D8, and the owner's decision of 23 Dec: off by default, each company can switch it on and set the days, and a lead that was never delivered is never deleted. These replace B1's one fixed number.

- **AC-LCU-01 [BE]** Off for every company until a person turns it on; with it off nothing is ever cleaned. (23 Dec)
- **AC-LCU-02 [BE]** Each company has its own number of days, 30 to 3650, 90 to start with. Given 90, a delivered lead received 91 days ago is cleaned and one received 89 days ago is not. Platform and test flag make no difference; another company's leads are never touched. (23 Dec, B1)
- **AC-LCU-03 [BE]** A cleaned lead has no `fields_encrypted`, `raw_encrypted`, `email` or `phone_e164`; its deliveries hold an encrypted empty object; `purged_at` is set. Every other column is unchanged. (B2)
- **AC-LCU-04 [BE]** The daily run never cleans a lead that was not delivered: no push made, a push waiting, a push failed, or one of several receivers missed. A lead only read through `GET /leads` counts as not delivered, as nothing records that read. (23 Dec)
- **AC-LCU-05 [BE]** Nobody can delete a lead that was not delivered: the page shows how many are past the days and offers no Delete, and no request of this clean-up deletes them. Uninstalling Lead Capture still wipes all of the company's lead data, as before. Once such a lead is delivered, the daily run treats it like any other. (Owner, 23 Dec)
- **AC-LCU-06 [BE]** The cleaned row stays, so the same platform lead read again is not stored or pushed a second time. (B3, D8)
- **AC-LCU-07 [BE]** `GET /leads` leaves cleaned leads out, and its cursor still walks every remaining lead. Redelivery answers `409 lead_purged`, as today; a redelivery asked while the clean-up works either keeps the whole lead or gets that answer, never a push without a body. The lead page shows when the data was deleted and offers no Redeliver. (B4)
- **AC-LCU-08 [BE]** A Google Ads form whose leads were all cleaned still answers its questions (keys and labels, no answers), from its newest lead, whichever lead was cleaned last; the source's other settings are untouched. (B5)
- **AC-LCU-09 [BE]** At most 1,000 leads per batch, until none is due; a second run changes nothing. A malformed lead, or an error in one company, never stops the others, and a failed run says so. (B6, D8)
- **AC-LCU-10 [BE]** Runs once a day on the existing scheduler. Its log holds counts only. (B6)
- **AC-LCU-11 [BE]** `python -m scripts.lead_clean_up_count` prints how many leads and deliveries are due and how many undelivered leads are kept, and changes nothing.
- **AC-LCU-12 [BE]** Migration `20261223_0320_lc_clean_up` adds two columns and one index, runs twice safely on Postgres, one head.
- **AC-LCU-13 [FE]** Lead Capture, Fields has the switch and the days; both save together, a wrong number is refused beside the field with the cursor in it, and someone without `lead_capture.manage` can read but not change them.
- **AC-LCU-14 [BE]** Only a signed-in person with `lead_capture.manage` can change the setting; a gateway key cannot.
- **AC-LCU-15 [BE]** A company that deactivated Lead Capture, or is suspended, keeps its lead data: the daily run skips it.
