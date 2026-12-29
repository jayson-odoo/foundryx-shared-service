# SHARED-SERVICE-FOLLOW-UP: coverage

One line per finding. "Red" = the named test failed on the old code.

| Finding | State | PR and evidence |
|---|---|---|
| F15 | done | #500. Red: `lib/csv.test.ts`, `lib/csv-writer.guard.test.ts` |
| F172 | done | #501. Red: `tests/test_autocount_customer_payment_terms_code.py` |
| F1326 | done | #500. Red: `tests/test_s13_stock_push_contract_gate.py`, every gated type, by run and by approval |
| F50 | done, the empty columns go in a later release | #503. `tests/test_f50_old_share_links_sealed.py`; also run on PostgreSQL 16 |
| F348 | done | #502. Red: `tests/test_deploy_visitor_address.py`, `auth-options.test.ts`; the site file ran in a real Caddy |
| F246 | ready, the switch is the owner's | #502. Red: `tests/test_deploy_blue_green_script.py`; steps in DEPLOY.md |
| F61 | done | #504. Red: `drive-grid.test.tsx` |
| F267 | done | #504. Red: `use-tenant-actions.test.tsx` |
| F74 | done | #504. Red: `preferences-service.test.ts` |
| F309 | done | #504 (sort and filters in the address). Full text by tap: #492. Text box: already 16px on touch screens |
| F305 | done | #504. Red: `assigned-users-phone.test.tsx` |
| F331 | done | #504. Red: `tests/test_deferred_actions.py` |
| F367 | n/a: open PR #496 carries it | |
| F253 | n/a here: needs the CRM first | Question 2 of the behaviour card |
| F210 | n/a here: the fault is in the CRM | Question 3 |
| F170 | n/a here: the limits are the CRM's | Question 3; the switch stays off |
| F211 | n/a: the Mocha task has its own query, so it is a data change | Data request on #500 |
| F37 | n/a: fixed by #445 | |
| F272, F316 | n/a: fixed by #470 | |
| F312, F313 | n/a: fixed by #492 | |
| F304 | n/a: fixed by #475 | |
| F434 | n/a: fixed by #476 | |
| F385 | n/a: fixed by #477 | |
| BD5, L23 (the exports of #508) | done | #508. Red: `tests/test_document_list_exports.py`, `list-export-scope.test.tsx`, `list-export-text.test.ts`, `downloads-manager.test.tsx` |
