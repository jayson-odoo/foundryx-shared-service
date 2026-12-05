# Test report: Planner companies tab on the tenant record (PR #396)

Head tested: `47bc7227` (docs-only commit on `9d069abf`, the code head). Prod build of the worktree frontend on :3002 against the
:8001 backend (operator API `/planner3d/platform/tenants/{id}/companies`). Playwright chromium headless, logged in at
`platform.localhost:3002` as the platform operator. Widths 1280 and 375. Fake data only. Screenshots are local only, NOT committed:
`/home/user/foundryx-shared-service/documentation/plans/planner3d-public/s5-evidence/396-*.png`.

Suites: `npx vitest run 'app/(protected)/platform/tenants' services/planner3d-companies-service.test.ts` -> `Test Files 5 passed (5)`, `Tests 34 passed (34)`.

| AC | Result | Evidence |
|---|---|---|
| CC-AC-01 tab visibility | PASS (one sub-case DEFERRED) | Tenant `default` (planner3d active): tabs Details, Modules, Branding, Planner companies at 1280 and 375. Platform tenant record: no tab. Tenant `noplanner` (created locally, planner3d not installed): no tab (`396-*-10-no-planner.png`). Platform user holding only the tenant read permission (local fake user): `default` record shows no tab. DEFERRED: "planner3d installed but switched off" was not run (only never-installed was). |
| CC-AC-02 list | PASS | Resource list with Code, Display name, Active. |
| CC-AC-03 create dialog | PASS | Dialog has Code and Display name; Create disabled for `bad code`, enabled for `cc-1280-70261` / `cc-375-99086`; created codes listed (`396-*-11-bad-code.png`). Duplicate-code server message not exercised. |
| CC-AC-04 edit and clear | PASS | Edit dialog, display name emptied and saved: row shows `-` (no name) at both widths (`396-*-12-cleared.png`). |
| CC-AC-05 turn off / on | PASS | Active row offers `["Edit","Turn off"]`; after turn off the row shows Off and offers `["Edit","Turn on"]`; turn on returns to Active (`396-*-13-on-again.png`). |
| CC-AC-06 browser pass | PASS | All of the above at 1280 and 375; `scroll [1280,1280]`, `scroll [375,375]`. |

Notes: ~22 `/media/...` static 404s (avatars, brand logos) appear in this worktree build; unrelated to the tab.
