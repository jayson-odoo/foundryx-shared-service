# Test report: public bathroom planner, slice 4 (PLANNER-3D-PUB-S4)

UAC: `s4-salesperson-quotation-acceptance-criteria.md`. Heads under test: `527ce979`; browser pass repeated on `7abbf9af` (same results; no frontend change after the build).

## Scope (crew answer s1 on #393: option (a))

Part A = the four lows of the slice 3 security review (#392), plus contract v1.1 noting what C4 reads
from `design.saved`, pinned by a test. The salesperson page, its QR and the quotation are CRM piece C4
(paired CRM lane PLANNER-3D-C4). No SS screen changes.

## Results per AC

| AC | Result | Evidence |
|---|---|---|
| S4-AC-01 scene whitelist | PASS | `test_ac01_*`, `test_r1_huge_or_not_a_number_*`, `test_r1_bool_rotation_is_dropped`, `test_r1_a_design_stored_before_the_whitelist_is_served_rebuilt`; browser pass: a page Save of 6 items opens from the share link with 6 items, keys exactly the whitelist |
| S4-AC-02 name cleaned | PASS | `test_ac02_*`, `test_r1_line_separators_*`, `test_r1_a_200_char_name_*`; browser pass: a name typed with U+202E was stored as `TestPerson` |
| S4-AC-03 tokenless PUT | PASS | `test_ac03_*` (no catalogue call for a missing, empty or blank token; a token still checks it) |
| S4-AC-04 ref fixed | PASS | `test_ac04_*`, `test_c4_share_url_is_the_same_on_every_revision` |
| S4-AC-05 C4 fields | PASS | `test_c4_design_saved_carries_what_the_salesperson_page_reads`; contract 5.5 table |

Review round 1 also cleaned `lines[].zone` and refuses an `email` holding invisible characters (`test_r1_zone_*`, `test_r1_email_*`). Security re-check round 2: all four points FIXED, nothing at medium or above; its should-fix (lone surrogates reaching the CRM) is closed red-first (`test_r2_lone_surrogates_*`); the looser email pattern is logged as BL-SS-377 (both layers share it).

## Red proof

Red commit `10395848` with the fix stashed: 19 failed, 4 guard tests passed (they must stay true).
Review round 1 red commit: 6 failed, 4 passed (NaN and -1e400 were already dropped).

## Suites

- `tests/test_planner3d_designs_s4.py` + `tests/test_planner3d_designs.py`: 87 passed (on `527ce979`), 88 after security round 2.
- All `tests/test_planner3d_*.py` (before round 1): 343 passed.
- `scripts.bootstrap_db` on a fresh local Postgres 16, including the planner3d module migrations: OK (no new migration in this slice).

## Browser pass (no screen change; regression check of Save and the share link)

Playwright, built frontend (`rm -rf .next && npm run build`, `npm start` on 3001), backend on 8001, sample
catalogue, made-up company `Acme-Bath`. Steps: Room size Next, Door, Next, Suggest a layout, Save design,
Name / Mobile / consent tick, Save, read "Your design link", open it in a fresh browser.

| Viewport | Save | Share link | Items sent / opened | `ref` kept | Horizontal scroll | Console errors |
|---|---|---|---|---|---|---|
| 1280 x 900 | 201 | opens on Products | 6 / 6 | yes | none | none |
| 375 x 812 | 201 | opens on Products | 6 / 6 | yes | none | none |

Screenshots stay out of the repo (public repo rule).
