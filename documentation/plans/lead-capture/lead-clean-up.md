# Lead capture clean-up: plan

Fulfils `lead-clean-up-acceptance-criteria.md`.

- `lc_settings.clean_up_enabled` (off) and `clean_up_days` (90). Staff only: `GET` / `PUT /lead-capture/clean-up`. No gateway route: deleting is a person's decision.
- `services/clean_up_service.py`: `run_due` goes company by company (Lead Capture active only), batch by batch, and reads the setting again before every batch, so switching off stops a run. `clean_batch` is one set-based transaction (`FOR UPDATE SKIP LOCKED`).
- Delivered = at least one push arrived and none is waiting or failed.
- Undelivered leads are counted for the Fields page and never deleted: `clean_batch` is the only place that empties a lead and picks delivered ones only; there is no action to delete the others.
- Order inside a batch: pick and lock due leads, ask again whether they still qualify (`redeliver` takes the same lock), keep the Google Ads questions of their forms on the source (`config_json.formQuestions`), empty the leads, empty their deliveries, commit. A crash leaves the whole batch as it was.
- Beat entry `lead-capture-clean-up` on the `workflow` queue, once a day. A run that uses up its time budget queues itself again.
- Index: `ix_lc_lead_tenant_kept` on `(tenant_id, received_at, id)` where `purged_at IS NULL`.

- History: `lc_clean_up_event`, one row per change of the switch or days and per Run now, with ids that are turned into names inside the company. `GET /clean-up/history`, shown with the shared `RecordHistory`.
- Scheduled tasks: `lc_job_run` keeps the last run and error per company, because a run goes company by company. `GET /scheduled-tasks` and `POST /scheduled-tasks/{job}/run`, shown with the shared `ScheduledTasksDialog` like the 3D Planner and the Hub Connector. Run now works for up to 10 seconds in the request; the rest is queued for this company only. It asks no confirmation, like the Planner's own clean-up: it deletes what the next daily run would delete, and the page shows how many.
- Queries: companies, counts and Google Ads sources are read in one query each. Two loops stay, marked `rule-ok: BD3`: per company (an error stops only that company) and per batch (1,000 leads a transaction, and switching off stops the next batch).
- Change hint: `components/platform/change-hint`, one line, closed per browser.
- Assistant: not built. Turning this on deletes data for good, so it stays a signed-in person's step on the screen; Lead Capture has no assistant actions yet to add a read to.

Reuse ladder: function in an existing module, because retention is a rule on this module's own tables; the scheduler, encryption, settings table and question reader are the existing ones.

Transition: nothing changes for anyone until a company turns it on.
