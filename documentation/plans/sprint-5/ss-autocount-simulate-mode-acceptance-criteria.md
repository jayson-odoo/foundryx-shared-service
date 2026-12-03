# SS-AUTOCOUNT-SIMULATE - acceptance criteria

Headline rule (owner, 3 Dec): a NON-production shared service (dev, crew copies, sandboxes, CI) can never write
to a live AutoCount book (db1, db2). Plan: `ss-autocount-simulate-mode.md`. Tests:
`service_backend/tests/test_autocount_simulate_mode.py`.

| ID | Given / When / Then | Tag | Test |
|----|--------------------|-----|------|
| SIM-01 | Given ENVIRONMENT is not production and a company has no write-mode setting, when any write-back route runs, then it is SIMULATED | [BE][T] | `test_off_prod_default_is_simulate_and_autocount_is_never_called` |
| SIM-02 | Given a simulated company, when a route creates / reads / links, then AutoCount is never called (server gate, pooled client, line-notes SQL and the injected real factories all unused) | [BE][T] | same + `test_link_flow_reads_back_the_so_link_like_autocount` |
| SIM-03 | Given a simulated company, then the answer has the exact real contract shape (same keys and values as a real answer over the same vendor) plus `simulated: true` and header `X-AutoCount-Simulated: true`; each vendor call logs one `SIMULATED` line | [BE][T] | `test_simulated_answer_has_the_exact_real_contract_shape` |
| SIM-04 | Given a simulated PO row linked to an SO row, then the read-back carries `FromSODtlKey` as db3 does (CRM sets from_so_line_ref) | [BE][T] | `test_link_flow_reads_back_the_so_link_like_autocount` |
| SIM-05 | Given a simulated book, when the process restarts (new session / service), then earlier documents are still read back (state in `ac_write_mode.state_json`) | [BE][T] | `test_simulated_read_back_survives_a_restart` |
| SIM-06 | Given production, when an admin turns simulate on, then 409 `SIMULATE_NOT_ALLOWED_IN_PRODUCTION`; a stored simulate row is ignored (always real) | [BE][T] | `test_production_*` |
| SIM-07 | Given non-production, when an admin sets `real` for a company whose write connection is not the test book, then 409 `REAL_WRITE_TEST_BOOK_ONLY` | [BE][T] | `test_off_prod_real_mode_refused_for_a_live_book` |
| SIM-08 | Given non-production, db1 / db2 are never writable even when listed in `AUTOCOUNT_WRITE_ALLOWED_BOOKS`; a real write to them is refused 403 `WRITE_NOT_ALLOWED` with a plain reason and nothing sent | [BE][T] | `test_off_prod_live_books_*`, `test_off_prod_real_write_to_a_live_book_*` |
| SIM-09 | Given `real` mode, behaviour is unchanged (no marker, no simulated book) | [BE][T] | `test_real_mode_is_unchanged_behaviour` |
| SIM-10 | No mixing: a frame pins a company's mode for the whole request; the direct real-book paths (db3 runner, document pull) refuse a simulated company | [BE][T] | `test_a_frame_keeps_its_mode_*`, `test_direct_real_book_paths_*` |
| SIM-11 | The switch is an admin setting only (`GET/PUT /autocount/companies/{id}/write-mode`, `POST .../reset-book`, CLI `set-write-mode`), gated `autocount.companies.read/manage`, tenant-scoped | [BE][T] | `test_admin_route_*` |
