# Coverage: AR-CREDIT-LIMIT-SS

Tests are in `service_backend/tests/test_autocount_customer_limits.py`. "Company A" and "Company B" stand for the two
companies that send customers; both use the same preset, catalogue and wire code, so only the task backfill can differ.

| Part | Company A task | Company B task | Test |
| --- | --- | --- | --- |
| Customer preset rows (`presets.py` `CUSTOMER_HTTP_PRESET`) | [x] | [x] | `the_preset_maps_the_limit_enabled` |
| Catalogue (`mapping_catalog.py`) | [x] | [x] | `the_catalogue_offers_both_on_customers`, `a_supplier_never_carries_either_limit` |
| Backfill (`backfill_customer_limits`, Alembic 0067) | [x] | [x] | `backfill_adds_both_rows_once[COMPANY_A]`, `[COMPANY_B]` |
| Wire table and 2.25 gate | [x] | [x] | see below |
| Supplier feed | n/a: a supplier has no such limit in the CRM | n/a: same | `a_supplier_never_carries_either_limit` |
| Vendor API and database customer tasks | n/a: the brief covers open-API tasks; an operator can add the rows by hand | n/a: same | `backfill_leaves_other_tasks_alone` |

| Check | Test |
| --- | --- |
| (a) sent at 2.25 and 3.0, not at 2.24 or unknown | `the_push_carries_both_limits_only_from_2_25`, `the_sink_reads_the_contract_for_a_customer_with_only_a_zero_limit` |
| (b) wire table | `a_positive_amount_...`, `a_key_present_and_empty_or_zero_...`, `a_key_not_in_the_row_is_not_sent` |
| (c) negative amount | `a_bad_amount_fails_only_its_own_customer_by_name`, `a_negative_amount_reads_as_negative_in_the_error` |
| (d) supplier | `a_supplier_never_carries_either_limit` |
| (e) backfill | `backfill_adds_both_rows_once`, `backfill_turns_the_row_revision_0013_switched_off_back_on`, `..._leaves_the_rows_off_with_a_warning_...` |
| (f) limit-only change | `a_limit_only_change_is_staged_by_the_next_run` |
| (g) 2.24 payload | `at_2_24_the_payload_is_the_one_sent_before_this_lane` |
| (h) kill test | gate taken out: the 2.24 and unknown cases of (a) and (g) fail |
| (i) no host in output | `..._leaves_the_rows_off_with_a_warning_...` checks the log; the PR text is searched by hand |
| the failed customer is named on the run page | `the_run_page_lists_the_customer_that_failed` |
| undo holds, no other tenant touched | `a_module_update_never_switches_a_limit_row_on_or_off` |
| (j) one Alembic head | `the_module_revision_runs_the_backfill_on_the_single_head` |
