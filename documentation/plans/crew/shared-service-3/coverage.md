# SHARED-SERVICE-3: coverage

One line per finding, all in PR #496. "Red" = the named test failed on the old code (the `test(red):` commits). "Browser" = real clicks on a local copy with a real worker and a stand-in CRM.

| Finding | State | Fix and evidence | Other places with the same cause |
|---|---|---|---|
| F1033 | done | A press (Run now, Sync now) sends what the CRM refused again, the newest version only. A refused delete is closed, so the next full read stages it again if the record is still missing. Red: `tests/test_autocount_refused_goes_again.py`. The statement was also run on PostgreSQL: right answer per case, 0.26 s over 200,000 rows. Browser: 3 sent, 1 refused; after the CRM accepts, Run now sends that one only and the run reads "1 sent"; the next press sends nothing | Every entity and source goes through `run_autocount_sync`. Tasks without a change column already sent refused records again (F633) |
| F968 | done | `docker-compose.yml` passes `PLANNER3D_MAX_QUEUED_JOBS`, default 20. Red: `tests/test_deploy_env_passthrough.py` | `PLANNER3D_LEASE_MINUTES` and `PLANNER3D_SAMPLE_CATALOGUE` are not passed either; not in this finding, left alone |
| F984 | done | One rule, `assert_typed_query` (`sql_source/guard.py`). Red: `tests/test_autocount_users_columns.py`. Browser: the refusal stands under the query | Test query, Save, the line query and the fingerprint query share it. A run of a task saved before keeps the plain SELECT check, so nothing that works stops |
| F985 | done | The warning asks `sorento_supports_entity`, as the push does. Red: `tests/test_autocount_item_class_master.py`, `lib/autocount-etl.test.ts` | Every entity in `CONTRACT_GATED_ENTITIES`, one test over all of them |
| F980 | done | Cancel job (row and job page, `planner3d.jobs.manage`, countdown) and View full text (row). Red: `use-planner3d-job-list.test.tsx`, `tests/test_planner3d_staff.py`. Browser: countdown, Cancelled; full error at 1280 and 375 px | The operator list gets View full text; it has no cancel, its route is one tenant's |
| F1030 | done | The task page reads itself again on focus, without a loader; unsaved edits keep their form. It does so too when a run it follows shows or ends, so "Last run failed" goes after a good run. Red: `use-autocount-etl.focus.test.ts`. Browser: paused in one window, shown in the second | The "Re-push finished" line is in open PR #480 and reads the same task |
| F1007 | done | A run carries its `jobId`; the list follows it to its end, one run per feed. Red: `tests/test_s14_doc_feed_structure.py`, `use-follow-etl-run.test.ts`, `doc-feeds-tab.test.tsx`. Browser: Running, then its result, without a reload | Sync now on the company page: two entities started one after the other are both followed now |
| F1008 | done | The sentences use the labels of the form. Red: `tests/test_connection_refusal_names_the_field.py`. Browser: 375 px | Checked for every provider with a save rule; the Sorento base URL had it too |
| F1009 | done | The filter takes its types from the provider catalogue. Red: `use-connections-list-config.test.tsx` | The picker groups already did |
| F1029 | done | The shared formatter (`lib/datetime.ts`) writes dd/mm/yyyy, h:mm am/pm. The new form needs 178 px, so 28 narrower date columns are 180 px now. Red: `lib/datetime.test.ts`. Browser: 1280 and 375 px | Every screen that uses `useDatetime()`. The day line in a chat ("5 November 2026") and chart axes are words, not this form |

## Older tests changed
They pinned what the findings reverse, nothing else.
- `test_a_failed_verdict_is_QUARANTINED_while_retryable_carries_over`: its second run was a press; it is an automatic run now (F1033).
- The four files that looked for `pageSize`, `requestTimeoutSeconds`, `maxConcurrentPages` or `baseUrl` in a sentence (F1008).
- The Type filter and the job list's empty action list (F1009, F980), and the pinned dates (F1029). In the parity snapshots only dates, times and column widths changed.
