# Lead capture clean-up: plan

Fulfils `lead-clean-up-acceptance-criteria.md`.

- `services/clean_up_service.py`: `count_due` (dry run), `clean_batch` (one transaction, set-based, `FOR UPDATE SKIP LOCKED`), `run_due` (batches until none is due or the time budget is used).
- Order inside a batch: pick due leads, keep the Google Ads questions of their forms on the source (`config_json.formQuestions`), empty the leads, empty their deliveries, commit. A crash leaves the whole batch as it was.
- `lc_delivery.body_encrypted` is not nullable, so it gets an encrypted empty object.
- Beat entry `lead-capture-clean-up` on the `workflow` queue, once a day. A run that uses up its time budget queues itself again, so it never holds the queue for long.
- `read_service.pull_leads` leaves out cleaned rows. The staff list keeps showing the row (time, source, delivery state) without personal data, as it already handles `purged_at`.
- Index: `ix_lc_lead_clean_up_due` on `received_at` where `purged_at IS NULL`. No backfill: nothing has set `purged_at` before.

Reuse ladder: function in an existing module, because retention is a rule on this module's own tables; the scheduler, encryption and question reader are the existing ones.

Transition: staff and consumers see no change until a lead is 90 days old. From then its answers are gone from the staff list and it leaves `GET /leads`.
