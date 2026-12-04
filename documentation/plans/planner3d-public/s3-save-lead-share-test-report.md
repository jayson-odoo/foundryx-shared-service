# Test report: public bathroom planner, slice 3 - Save, lead with consent, share link (PLANNER-3D-PUB-S3)

Head: `162c7ffe`.

- Backend: `python -m pytest -q -n auto tests/ -k "planner3d or throttle"` -> 361 passed;
  `tests/test_planner3d_designs.py` -> 52 passed.
- Frontend: `npx vitest run components/planner3d-public lib/planner3d services/planner-public-service.test.ts hooks`
  -> 460 passed; eslint and `tsc --noEmit` clean on the touched files.
- Browser pass: a production build of this head (`rm -rf .next && npm run build`, `next start -p 3001`),
  run against this head's backend on :8001. Setup:
  - local Postgres 16, in its own throwaway database;
  - module migrations at `0008_planner3d_designs`;
  - the development sample catalogue;
  - company code `Demo-Bath`, display name "Demo Bathrooms".

  The run used real clicks with the `agent-browser` CLI (a local install, driving the preinstalled
  Chromium), at 1280 x 800 and 375 x 812. It went from the room step to the share link, then opened
  that link in a second browser. Test people: "Test Visitor" and "Other Visitor", with made-up
  local mobile numbers. The recordings stay in the session scratchpad and are not committed:
  they show the test details and sample prices.

  Between the two widths, the per-IP save limit (10 an hour) was reset in that throwaway database.
  One run reached the limit and showed "Too many saves. Try again later." in the dialog, which
  confirms S3-AC-18 in a real browser.

| AC | Result | Evidence |
|---|---|---|
| S3-AC-01 | PASS | agent-browser, both widths: with an empty room there is no "Save design"; after one product, "Save design" is the only filled button on the page (computed background of every visible button). Vitest "Suggest a layout is the main button while empty; Save design once a product is in the room" |
| S3-AC-02 | PASS | browser: dialog "Save your design", Name, Mobile, Email, one tick reading "I agree to Demo Bathrooms contacting me about this design.", unticked at open; Save with nothing filled shows "Enter your name", "Enter your mobile number", "Tick to agree" next to the fields; vitest "the dialog has Name, Mobile, Email ..." and "nothing is sent without the tick ..." |
| S3-AC-03 | PASS | browser: after Save the same dialog shows "Your design link" (read-only, Copy link icon button) and the priced list "Sample floor toilet, 1, MYR 890.00, Total MYR 890.00"; dialog inside the viewport and no sideways page scroll at both widths |
| S3-AC-04 | PASS | agent-browser, both widths: after a Save the dialog opens with Name, Mobile and Email empty. The same person typing again keeps the same design id. Another person on the same tab gets a new design id. The address bar moves to the saved link. Browser storage never holds the name or mobile; the tab keeps only the design id. Vitest "review round 2" (4 tests) and "after a Save the next visitor never sees the earlier details" |
| S3-AC-05 | PASS (vitest only) | "names products that left the catalogue and keeps the design"; a product cannot be taken out of the development sample catalogue at run time, so this refusal was not clicked in the browser |
| S3-AC-06 | PASS | browser, both widths: the share link opened in a fresh browser shows the saved room with its product and "Save design"; an unknown design id shows "This page is not available"; vitest "a shared design opens on Products with its priced list ..." |
| S3-AC-07 | PASS | browser, both widths: Save from the second browser gives a new design id; vitest same test; "a share link never overwrites this browser's own design until the customer saves" |
| S3-AC-08 | PASS | browser: opened with `?ref=ad-test`, the design link keeps `&ref=ad-test`; backend `test_ac10_share_url_without_ref`, `test_ac10_bad_ref_is_dropped_not_refused` |
| S3-AC-10 | PASS | `test_ac10_save_stores_the_design_and_answers_token_and_link` |
| S3-AC-11 | PASS | `test_ac11_*` (3) |
| S3-AC-12 | PASS | `test_ac12_*` (3) |
| S3-AC-13 | PASS | `test_ac13_*` (3) |
| S3-AC-14 | PASS | `test_ac14_*` (3) |
| S3-AC-15 | PASS | `test_ac15_*` (4) |
| S3-AC-16 | PASS | `test_ac16_*` (2); live database: 3 saved designs, the stored person text holds neither the test name nor the mobile |
| S3-AC-17 | PASS | `test_ac17_honeypot_stores_nothing_and_answers_a_normal_shape`, `test_r1_*` honeypot shape |
| S3-AC-18 | PASS | `test_ac18_*` (5) |
| S3-AC-19 | PASS | `test_ac19_*` (2); live: `/config` `consentText` and the stored consent text are the sentence shown in the browser |
| S3-AC-20 | PASS | after merging main (#372), 0008 chains on `0003_planner3d_job_cost`; `scripts/check_migration_heads.py` reports one planner3d head. On a fresh Postgres 16 scratch database with 2000 settings rows: 0007 -> head (0003, 0008) 0.017 s, downgrade one step (to 0003; `p3_design` gone, `cost_usd` kept) 0.014 s, upgrade again 0.016 s; every row got `public_daily_saves = 200` |

## Review rounds (each finding fixed with a test first)

Round 1 (`e2c8d78a`, `8f0e25ea`):

- The body is read only after the company check and the save throttle, and is capped at 640 KB.
- The honeypot answer has the same shape as a real save.
- The revision update takes a row lock, and the edit token is compared in constant time.
- Every refusal of a missing design gives the same 404 body.
- Products placed in the room must also be among the saved lines.
- Opening a share link never overwrites the browser's own design until the customer saves.
- The edit key is kept for this tab only (sessionStorage).
- After a save, the address bar shows the saved link.
- A refused room or product list gets a plain reason.

Round 2 (`0c747569`):

- Save again sends the edit token only when the same person saves again on the same page. Another visitor, or a Save after a reload, makes a new design.
- The honeypot meets every refusal a person would meet (daily budget, products) before the made-up answer.
- The catalogue is checked before the design row is locked.
- The customer's own link, reopened in the tab, keeps the edits.

Round 3 (`162c7ffe`):

- The person's details are cleared once a Save succeeds, so the next visitor of a shared tablet never sees them.
- The tab keeps the design id only, never the edit token.

Limit: the row lock (`with_for_update`) is not visible to the SQLite suite.

## Accepted or deferred (stated in the PR)

- The daily save budget is a soft cap: it checks the count, then inserts. Many IPs together can use it up. A captcha is contract open point 7.
- The per-IP throttle keys on the full address, not on an IPv6 /64 block.
- `ref` is a label only and is not trusted.
- No privacy link exists on the company or in settings, so the sentence leaves out "the privacy notice and to" (crew answer s1).

## Standing rules: 14 checked, 0 open

1. One filled main button per step.
2. Plain words, no how-to text.
3. "-" for an unknown price (priced list uses `priceText`).
4. Every failure gives a reason, and Try again where a retry can work.
5. Existing functions reused (`roomLines`, `priceText`, `totalText`, events delivery, throttle).
6. Personal data only with consent, encrypted at rest, never in browser storage.
7. White-label: the company display name; the platform name is never shown.
8. Every dropdown searchable (none added).
9. `ClampedText` for truncation.
10. No raw CSS and no `<style>`.
11. No em or en dashes.
12. Layering: no database access in the router, no fetch in a component.
13. The migration is additive and timed; the module does not alter core tables.
14. Checked at 375 and 1280 px with agent-browser.

## Review result

Round 3 re-review of `0c747569..162c7ffe`: clean, no findings at major or above.

## After merging main (#372)

- Commit `af6d8a5d` merges main and chains `0008_planner3d_designs` on `0003_planner3d_job_cost`. There is no merge revision, and `scripts/check_migration_heads.py` reports one planner3d head.
- Tests:
  - backend planner3d and throttle: 386 passed, including #372's `test_planner3d_job_list.py`;
  - vitest: 545 passed (planner public, lib, hooks, the #372 jobs pages, downloads, attachment preview);
  - tsc and eslint report nothing in a file this branch changes. The remaining tsc errors are in autocount and other test files that came from main.
- Live check: the backend restarted on this commit serves `/planner3d/job-list` and `/platform/planner3d/jobs` beside the design routes.
- agent-browser pass on `af6d8a5d` at 1280 x 800 and 375 x 812: every check above passed again, with no page errors.

## Security review

The security-reviewer seat ran on `af6d8a5d` over `dab83522..af6d8a5d`, covering the save, the customer details and the share link. Verdict: clean, with nothing at medium or above. Four lows are left for a follow-up:

1. Apart from the product codes, the scene is stored and served as sent. The server should rebuild it from a whitelist.
2. Control and bidi characters in the name reach the CRM. They should be stripped before saving.
3. A PUT with no token still fetches the catalogue before its 404.
4. A token holder can change `ref` on Save again.
