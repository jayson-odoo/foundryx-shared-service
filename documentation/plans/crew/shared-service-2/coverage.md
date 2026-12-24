# SHARED-SERVICE-2: coverage

One line per finding, all in PR #492. "Red" = the named test failed on the old code. "Browser" = real clicks on a local
copy with a real worker, at 1280 and 375 px where a screen changed.

| Finding | State | Fix and evidence | Other places with the same cause |
|---|---|---|---|
| F633 | done | A database task without a change column stores and sends only what is new, changed or not yet accepted. Red: `tests/test_autocount_full_read_and_no_change_column.py`. Browser: 12,000 rows, three Run now: 7,000, 2,000, 0 waiting | Open API tasks already had the rule; tasks with a change column keep theirs |
| F634 | done | Run now goes on with an open full read. Red: same file | Sync now on the company page takes the same path in `sync.py` |
| F878 | done | "Run started." and the Runs tab reads itself again when the run shows and ends. Red: `task-editor-view.run-now.test.tsx`, `use-follow-etl-run.test.ts`. Browser: both buttons | Menu, Review & Activate button and Sync now on the company page share the new hook. Document feeds: raised as a finding |
| F665 | done | Cause: the signed-in layout drew nothing until the sign-in page had arrived, for good when no answer came. Now the loader stays, and after 5 s sign-in loads as a new page. Red: `app/(protected)/layout.test.tsx`. Browser: answer held back: blank for good before, sign-in after 7 s now | The one layout holds every signed-in page |
| F958 | done | An error goes when its field changes. Red: `planner3d-settings-form.test.tsx`. Browser | All number fields and the connection field of that form |
| F652 | n/a: already gone | No code, compose, deploy or guide reads `AUTOCOUNT_SQL_ALLOWED_HOSTS`; the one mention left is the test that keeps it out (`service_backend/tests/test_deploy_env_passthrough.py:100`) | - |
| F484 | done | The cards stay as wide as the phone. Browser: 375 of 375 px with a 170 character address; no unit test, jsdom does not lay out | The only such grid in Lead Capture |
| F666 | done | On a phone every message stands 8 px below the bar; errors still stay until closed. Browser: message at 68 px, bar ends at 60, menu opens with the error up | The one `Toaster` in `app/layout.tsx`; the public planner sets its own place |
| F957 | done | A tap shows the full text. Red: `clamped-text.test.tsx`. Browser: Scheduled tasks | Fixed in the shared `ClampedText`; inside a link or a button the tap stays theirs |
| F584 | done | The file says Connected, Unverified, Error, Never, and dd/mm/yyyy, h:mm am/pm in the time zone of the list. Red: `tests/test_connections_list.py`. Browser: file downloaded and read | Type and provider were in words already |
| F624 | done | One list of type names (`connection-types.ts`) for column, cards, picker headings and saved form; the second-connection refusal names the service. Red: `test_connection_refusal_names_the_field.py`. Browser | Backend `type_label` has the same words; its comment names the right file |
| F585 | done | The refusal stands beside its field, in focus, until the value changes; Advanced opens when the field is in there. The answer keeps `detail` and adds `fieldErrors`. Red: `connection-refusal.test.tsx`, `test_connection_refusal_names_the_field.py`. Browser | Every provider with a save rule; a test fails when a new one is left out |
| F659 | done | Replaced services are put back after every test. Red: `tests/test_dependency_overrides_are_restored.py` | One fixture for the whole suite |
| F670 | done | The staff socket test waits for the close, not for a fixed time. With a 0.4 s delay the old one failed | Shared helper `_open_until_closed` |
| F923 | done | Same helper, embed socket test | Same |

## Guard tests
Each one is green on main without this change, and after it.

| Changed behaviour | What must stay | Guard |
|---|---|---|
| F633 tasks without a change column | Every record, a change and a new record reach the consumer in each kind of run; a vanished record is still a delete; a killed worker loses no record | `test_shared_service_2_guards.py`; `test_autocount_full_read_and_no_change_column.py` (`..._is_still_a_delete`, `..._loses_no_record`) |
| F634 Run now | Without an open full read it stays a manual run | `test_run_now_without_an_open_full_read_stays_a_manual_run` |
| F878 Run now and Sync now | "Run finished." when it is over at once, a refusal shows its reason; every Sync now outcome reads as before | `task-editor-view.run-now.test.tsx` (2), `company-detail-view.sync-now.test.tsx` (7) |
| F584 export | Same rows, columns and order; chosen rows only; no secret | `test_shared_service_2_guards.py`, `test_connections_list.py::test_export_respects_ids` |
| F624 type names | The words that were right stay | `test_a_connection_type_reads_as_plain_words`, the integrations parity snapshots |
| F585 refused save | Same status and sentence; a refusal about no field is still a message; saving again works | `test_shared_service_2_guards.py`, `connection-refusal.test.tsx` (4) |
| F665 signed-in pages | Signed in shows the page and goes nowhere | `layout.test.tsx` (2) |
| F958 planner settings | Limits are still refused beside the field on Save | `planner3d-settings-form.test.tsx` |
| F484 lead page | The four cards, their values, two columns on a wide screen, Redeliver | `leads/[id]/page.test.tsx` |
| F666 messages | Same place on a wide screen, errors stay, can be closed | `sonner.offset.test.tsx` |
| F957 cut text | The mouse shows it; a tap in a row, link or button stays theirs | `clamped-text.guard.test.tsx`, `clamped-text.test.tsx` (3) |

Two older tests pinned what the approved rules reverse, and were changed: `test_f_control_a_sql_db_task_stages_every_record_every_run` (F633) and the CSV one that expected `UNVERIFIED` (F584). The toast snapshot has the new phone offset (F666), nothing else.

## Review fixes
Found by the separate reviewer on 93e05fc25 and on the first fixes. The tests went in alone first (two `test(red):` commits), all failing.

| Found | Fix | Test |
|---|---|---|
| After a new push target or company code a task without a change column sent nothing to it | The switch resets its row hashes too | `test_a_new_company_code_gets_every_record`, `test_a_sink_switch_resets_only_the_database_tasks_that_store_what_changed` |
| A reset made while a run stores was written over | A changed record carries a stamp until it is stored; only a stamp that still stands becomes the real hash | `test_a_reset_while_a_run_stores_stays_a_reset` |
| A record refused, or not mapped, after a re-push did not go again | It gets no "seen" hash | `test_a_record_refused_after_a_repush_is_tried_again`, `test_a_record_that_does_not_map_after_a_repush_goes_once_it_maps` |
| A batch discarded after a switch did not go again | Same as refused | `test_a_batch_discarded_after_a_switch_goes_with_the_next_run` |
| A record whose key holds a time did not reach a new target | Stored on every run, as on main | `test_a_key_with_a_time_goes_to_a_new_target_too` |
| Following a run could start after the page was left | Checked at the start | `use-follow-etl-run.test.ts` |
| An old refusal could return after the record was loaded again | Cleared with the reload | `connection-refusal.test.tsx` |
| The full text could open by itself when a text was cut again | Closed when the text has room | `clamped-text.test.tsx` |
| A failed Run now that goes on with a full read counts for the failure alert | Kept, written down in `autocount-integration-alerts.md` | - |

`confirm` on PostgreSQL: 12,000 rows in 0.4 s; hashes cleared or reset by a second session in between stayed so.
