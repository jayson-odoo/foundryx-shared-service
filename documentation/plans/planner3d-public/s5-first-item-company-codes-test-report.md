# Test report: Planner companies tab on the tenant record (PR #396)

Head tested: `9ad35c61` (branch claude/planner3d-company-codes-screen). Prod build of the worktree frontend on :3002,
backend :8001 (S5 lane code, same operator API `/planner3d/platform/tenants/{id}/companies`). Browser: Playwright
chromium headless (agent-browser not installed). Logged in at `platform.localhost:3002`. Fake data only. Screenshots are
local only and NOT committed: `/home/user/foundryx-shared-service/documentation/plans/planner3d-public/s5-evidence/396-*.png`.

| Check | Result | Evidence |
|---|---|---|
| Tab shown on a normal tenant record (permission tenants.manage_modules) | PASS | Tenant `default`: tabs Details, Modules, Branding, Planner companies (`396-1280-1-tab.png`). |
| List a tenant's codes | PASS | `demo-bath` listed; columns Code, Display name, Active. |
| Add a code, at 1280 and 375 | PASS | "New company code" dialog (Code, Display name); `demo-spa-1280` and `demo-spa-375` created and listed (`396-1280-4-listed.png`, `396-375-4-listed.png`). |
| Hidden on the platform tenant's own record | PASS | `/platform/tenants/...0002` (slug platform): tabs Details, Modules, Branding only, at 1280 and 375 (`396-*-5-platform-tenant.png`). |
| Edit action | PASS | Row menu "Edit" opens dialog (Code, Display name, Active); renaming saved and shown in the list at both widths. |
| Deactivate action | PASS | Row menu "Turn off": row shows "Off" at both widths (`396-*-7-deactivated.png`). |
| User without tenants.manage_modules does not see the tab | PASS | Created a platform role holding only the tenant read permission and a user on it (local DB only, fake email, password set directly in the local DB). Their tenant record shows Details, Modules, Branding, no Planner companies (`396-1280-8-viewer.png`). |
| No horizontal scroll | PASS | `scroll [1280,1280]`, `scroll [375,375]` after the edit/deactivate runs. |

Notes: ~22 `/media/...` static 404s (avatars, brand logos) occur in this worktree build; unrelated to the tab.
Not verified: server-side 403 for a tenant-admin on the operator API (covered by the backend test `test_operator_api_is_closed_to_tenant_admins`).
