# SS-AUTOCOUNT-SIMULATE - per-company AutoCount simulate mode

UAC: `ss-autocount-simulate-mode-acceptance-criteria.md`.

## Why
Owner 3 Dec: "decouple autocount out first ... i dont want to depend on autocount" and "we cannot write anything to
db1 during our testing". Every shared-service write route reads + writes AutoCount; the CRM link flows need real
read-backs (`FromSODtlKey` -> from_so_line_ref). A CRM sim session must run against the shared service with
AutoCount never called.

## Rule
- Production: unchanged. Mode is always `real`; turning simulate on is refused.
- Not production (`ENVIRONMENT` != production/prod): every company is `simulate` by default. An admin may set
  `real` only when the company's write connection is the test book (db3). db1 / db2 stay refused by the write
  guard with a plain reason.
- The setting is a row (`app_autocount.ac_write_mode`), set by an admin through the companies route or the CLI,
  never by env alone. Env only picks the default and the production refusal.

## Design
- `write_back/fake_vendor.py`: the plan 57 test vendor, promoted; gains `to_state`/`from_state`, project
  registration doors, and (simulate only) learning Location codes from written rows.
- `write_back/simulate.py`: mode resolution, `SimulatedBook` (an httpx transport that loads the company's state,
  row-locked, answers, saves, commits in its own session, logs `SIMULATED`), `SimulatedWriteClient` /
  `SimulatedDocReader` (same request shaping, call log and answer types as the real ones; no allowlist host, no
  server gate), `WriteModeService` (admin).
- `WriteFrame` (the one place every write-back flow resolves its AutoCount URL, client and reader):
  `_resolve_write_base_url` returns the simulated URL for a simulated company (no connection, no API key, no
  line-notes SQL read); `_client_for` / `_reader_for` build the simulated client / reader for it and ignore the
  injected factories. The test-company live-book check is skipped for a simulated book.
- Gateway frames (`write_v1._frame`, `pull_v1._write_route`) resolve the mode once, pin it on every service of
  the request, and add the marker field + header.
- `pull_docs.write_base_url` (db3 runner + document pull) refuses a simulated company: no path mixes.
- `docker-compose.yml`: `ENVIRONMENT: ${ENVIRONMENT:-production}` (prod unchanged; a non-prod compose host can
  now declare itself).

## Not in scope / follow-ups
- Scheduled doc feeds / sync pulls (reads that stage data) are not write-back routes and keep reading their
  configured source; they never write to AutoCount.
- No UI toggle (admin route + CLI only); a switch on the AutoCount company page is a possible follow-up.
