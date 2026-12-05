# Test report: PLANNER-3D-PUB-S5 render after Save (final browser pass)

Head tested: `bca0e5da` (branch claude/3d-bathroom-planner-7413cg; backend restarted and frontend rebuilt from it).
Widths: 1280x800 and 375x812. Date 2026-12-05.

Screenshots are local only and NOT committed (the folder is excluded by `.git/info/exclude`):
`/home/user/foundryx-shared-service/documentation/plans/planner3d-public/s5-evidence/` (`1280-*`, `375-*`, `396-*`).
Fake data only (sample catalogue, "Test Person", example.com addresses).

## Rig

- Postgres local `foundryx_s5` (0009 applied by `scripts.bootstrap_db`). Backend :8001 (`ENVIRONMENT=development`,
  `PLANNER3D_SAMPLE_CATALOGUE=true`, eager Celery). Frontend prod build `rm -rf .next && npm run build`, `npm start -p 3001`.
- Tenant `default`, planner3d installed, company `demo-bath`, public switch on, `stubRendersOnPublicPage` on (no worker).
  `publicDailyRenders` raised to 200 for the run. IP throttle rows (`auth_throttle`, scopes planner3d_public / planner3d_save /
  render) cleared between runs (local DB only).
- Browser: `agent-browser` not installed; Playwright chromium headless, `--use-gl=angle --use-angle=swiftshader
  --enable-unsafe-swiftshader --ignore-gpu-blocklist`. Real clicks. A real GPU was not tried.

## Suites at this head

- Backend: `.venv/bin/python -m pytest -q tests/test_planner3d_*.py tests/test_storage_migration_registry.py -p no:cacheprovider -n 4 --dist loadfile`
  -> `449 passed, 24 warnings in 175.10s (0:02:55)`.
- Frontend: `npx vitest run components/planner3d-public lib/planner3d hooks services/planner-public-service 'app/(protected)/planner3d'`
  -> `Test Files  74 passed (74)`, `Tests  523 passed (523)`.

## Results by AC

Backend ACs cite `service_backend/tests/test_planner3d_renders_s5.py` (green in the 449 above, tests named `test_s5_acNN...`).

| AC | Result | Evidence |
|---|---|---|
| S5-AC-01 captures stored, plain JSON still works | PASS | `test_s5_ac01*`; live: each browser Save stored 9 `p3_design_capture` rows (hero/top/current x scene/depth/mask, image/png, 1536x1268); total 126 rows over 14 designs at the end |
| S5-AC-02 invalid captures refused 422 | PASS | `test_s5_ac02*`; live: no 422 `captures` in any Save, so the real swiftshader mask colours were accepted |
| S5-AC-03 multipart 46 MB cap | PASS | `test_s5_ac03*` |
| S5-AC-04 re-save replaces captures | PASS | `test_s5_ac04*` |
| S5-AC-05 honeypot stores none | PASS | `test_s5_ac05*` |
| S5-AC-06 storage key registered | PASS | `test_s5_ac06*`, `tests/test_storage_migration_registry.py` |
| S5-AC-10..17 render routes | PASS | `test_s5_ac10`..`ac17*`; live: Render answered 202/201 flow, files ordered before then render, 4th render per design answered 429 |
| S5-AC-20 stub engine | PASS | `test_s5_ac20*`; live: `select engine,status,count(*) from app_planner3d.p3_job group by 1,2` -> `stub | succeeded | 15+` (all succeeded) |
| S5-AC-21 worker leaves job queued | PASS | `test_s5_ac21*` (no worker in the browser rig) |
| S5-AC-22 `rendersEnabled` | PASS | `test_s5_ac22*`; live `/config` true with stub on, false with stub off |
| S5-AC-23 settings fields | PASS | `test_s5_ac23*`; live: staff page save persisted (below) |
| S5-AC-24 `render.ready` event | PASS | `test_s5_ac24*` (not exercised in the browser) |
| S5-AC-25 migration 0009 on Postgres | PASS | `bootstrap_db` applied 0009 on the real local Postgres; module orchestrator ran |
| S5-AC-30 captures at Save | PASS | 9 rows per Save at 1280 and 375 (above); Playwright cannot read the multipart body, so part names are proven by the backend accepting and storing them |
| S5-AC-31 frame 6a | PASS | `1280-3-saved.png`, `375-3-saved.png`: label "Change the look", placeholder fully visible (no clipping at 375: `placeholder clipped: false`; input 325 px wide with the full-width Render button stacked below, y 256 then 298), button "Render", 3D picture, exactly one product list (the priced list), green ticks on both rows (`priced ticks 2 priced rows 2`), no "Sample picture", no separate ticked list. Stub off: no input, no button, no "Change the look", priced list `ticks 0` (`OFF priced ticks 0`) |
| S5-AC-32 frame 6b | PASS | `1280-5-before-after.png`, `375-5-before-after.png`: typed text, chips "warmer lighting" / "grey stone walls", "Render again", "Before" and "After" side by side, same ticked priced list. Product pixels in After look unchanged (visual check only) |
| S5-AC-33 every state ends in content or plain error | PASS | Busy: POST delayed 4 s, button disabled with spinner (`1280-8-busy-during.png`, `375-8-busy-during.png`), then Before/After. Limit: render 4 -> "Try again" + "No more pictures right now." (`1280-6-iter2.png`, `375-6-iter2.png`). Network abort: "Try again" + "Something went wrong." (`*-8-neterr-after.png`) |
| S5-AC-34 browser pass | PASS | `scrollWidth <= clientWidth` at 1280 and 375 in room, products, saved, render, limit, busy, error, and stub-off states |
| Stub off: plain JSON Save, 0 new captures | PASS | At 1280 and 375 the Save request `content-type` was `application/json` (resp 201); `p3_design_capture` count 126 before and 126 after |
| Staff settings page | PASS | `1280-9-staff-settings.png`, `375-9-staff-settings.png`: "Renders per design", "Renders per day", "Sample renders on the public page" switch show (no worker; API `workerConfigured:false`). Saved 4 at 1280 and reload showed 4; 375 save persisted too (`publicRendersPerDesign` read back via API). Note: Save is disabled until an Anthropic connection is chosen (existing form rule); a fake local connection (no network call) was added to test it |

## Observations (non-blocking)

- Per-IP render and save throttles live in the `auth_throttle` table; a backend restart does not reset them.
- The IP limit and the design limit show the same UI message.
- Not run: AC-24 event delivery and AC-21 worker path in a browser (no worker here).

## #396 (separate report in that worktree)

See `.claude/worktrees/agent-a9f854a4e0fa7356d/documentation/plans/planner3d-public/s5-first-item-company-codes-test-report.md`
(head `47bc7227`, keyed by CC-AC-01..06).

## Addendum: re-check on lane head `0809ec95` (includes #396 plus the row-click fix)

Backend :8001 restarted and frontend rebuilt (`rm -rf .next && npm run build && npm start -p 3001`) from the main checkout at
`0809ec95`. (The local Postgres cluster had stopped and was restarted with `pg_ctlcluster 16 main start`; data intact.)
Operator login at `platform.localhost:3001`. Screenshots local only, not committed:
`documentation/plans/planner3d-public/s5-evidence/{1280,375}-0809-row-edit.png`.

- Row click opens Edit: PASS at 1280 and 375. Clicking the `demo-bath` row opens the dialog "Company demo-bath" (Code, Display name, Active, Cancel, Save), code field value `demo-bath`.
- Escape closes it: PASS (dialog count 0) at both widths.
- Row "..." menu: PASS, still `["Edit","Turn off"]` at both widths.
- No horizontal page scroll: PASS (`[1280,1280]`, `[375,375]`).
- Public planner at 1280 on this build: PASS. Save answered 201 and stored 9 new capture rows (126 -> 135); frame 6a shows the placeholder unclipped and ticks on the priced list (2 ticks, 2 rows); Render gives Before / After with chips and "Render again"; no horizontal scroll in any state. (Per-design setting was 4 at this point, so the limit state was not re-driven.)
