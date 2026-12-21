# TAKEOVER-FOSS-TENANT hand test (FOSS-25, FOSS-28, FOSS-30)

## URL
crew test copy (its own frontend and backend ports), at 375px and 1280px.

## Setup
1. Two tenants: `default` (seeded Admin) and a second test tenant with Lead Capture, Ideation, Meetings and Omnichannel installed.
2. In `default`, a role "User manager" holding only the users permissions, and a user "Manager" with that role.
3. In `default`, a role "Product importer" holding `products.create` and `imports` permissions but NOT `products.update`, and a user "Importer" with that role.

## Steps
1. Sign in as Manager. Users, open the seeded Admin user, try Trash. Then try Block. Then try changing the Admin's roles.
2. Sign in as the seeded Admin. Users, open yourself (the only active Admin), remove the Admin role, Save.
3. Roles, create a role. Look at the "System role" row. Save.
4. Sign in as Importer. Import, Products, choose a file, pick mode "Update existing" (or Upsert), Test.
5. Still as Importer, open an import job another user started (its URL from step 4 by another user).
6. As tenant Admin, open Planner 3D settings, Scheduled tasks. Look for "Run now".
7. Lead Capture, Keys, New key. Pick Access "No keys or settings", create. Copy the key once.
8. Feedback, Embed connections, new connection, pick a product from the list, create.
9. Omnichannel, Settings, Media, change a cap, Save.

## Expected
1. Each action refused: "You can only change users whose permissions you also have." Nothing changes on the Admin.
2. Refused: "A tenant needs at least one active Admin." The role stays.
3. The row reads "Custom role" (no switch). The role saves.
4. Refused before any row runs (missing `products.update`). Mode "Create new" still works.
5. "Import job not found."
6. No Run now for a tenant user. A platform operator runs it with `POST /platform/planner3d/scheduled-tasks/{job}/run`.
7. The key list shows Access "No keys or settings" for the new key; existing keys show "Full access". The full key is shown once only.
8. Saves; only the tenant's own products are offered.
9. Saves (the tenant default row; no workspace id is sent).

The cross-tenant cases (another tenant's product, LLM connection, workspace, user ids) cannot be reached from the UI because pickers list only the tenant's own records; they are covered by `service_backend/tests/test_foss30_tenant_refs.py`.
