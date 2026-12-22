# Lead capture clean-up: plan

Fulfils `lead-clean-up-acceptance-criteria.md`.

- `lc_settings.clean_up_enabled` (off) and `clean_up_days` (90). Staff only: `GET` / `PUT /lead-capture/clean-up`. No gateway route: deleting is a person's decision.
- `services/clean_up_service.py`: `run_due` goes company by company (Lead Capture active only), batch by batch, and reads the setting again before every batch, so switching off stops a run. `clean_batch` is one set-based transaction (`FOR UPDATE SKIP LOCKED`).
- Delivered = at least one push arrived and none is waiting or failed.
- Undelivered leads: counted for the warning on the Fields page. Deleting them is the grace-window action `lead_capture_clean_up.delete_undelivered`, which carries when the count was made and the days it was made with. `lc_delivery.changed_at` (written on every change) keeps out a lead whose deliveries changed after that, or up to a minute before it (a change is stamped just before it is saved).
- Order inside a batch: pick and lock due leads, ask again whether they still qualify (`redeliver` takes the same lock), keep the Google Ads questions of their forms on the source (`config_json.formQuestions`), empty the leads, empty their deliveries, commit. A crash leaves the whole batch as it was.
- Beat entry `lead-capture-clean-up` on the `workflow` queue, once a day. A run that uses up its time budget queues itself again.
- Index: `ix_lc_lead_tenant_kept` on `(tenant_id, received_at, id)` where `purged_at IS NULL`.

Reuse ladder: function in an existing module, because retention is a rule on this module's own tables; the scheduler, encryption, settings table, grace-window actions and question reader are the existing ones.

Transition: nothing changes for anyone until a company turns it on.
