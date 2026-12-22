# TAKEOVER-FOSS-TENANT hand test (FOSS-25, FOSS-28, FOSS-30)

## URL
crew test copy (its own frontend and backend ports), at 375px and 1280px.

## Setup
1. Two tenants: `default` (seeded Admin) and a second test tenant with Lead Capture, Ideation, Meetings and Omnichannel installed.
2. In `default`, a role "User manager" holding only the users permissions, and a user "Manager" with that role.
3. In `default`, a role "Product importer" holding `products.create` but NOT `products.update` and NOT `imports.read_all`, and a user "Importer" with that role.
4. If the seed made a second active Admin in `default`, deactivate it before step 2 (step 2 needs the seeded Admin to be the only active Admin).

## Steps
1. Sign in as Manager. Users, open the seeded Admin user, try Trash. Then try Block. Then try changing the Admin's roles.
2. Sign in as the seeded Admin. Users, open yourself (the only active Admin), remove the Admin role, Save.
3. Roles, create a role. Look at the "System role" row. Save.
4. API check (the Products list has no Import button): as Importer, `POST /imports` for entity `product` with mode `update_only` (then `upsert`).
5. Still as Importer, open an import job another user started (its URL from step 4 by another user).
6. As tenant Admin, open 3D Planner settings, the gear button, Scheduled tasks. Look for "Run now".
7. Lead Capture, Keys, New key. Pick Access "No keys or settings", create. Copy the key once.
8. Feedback, Embed connections, new connection, pick a product from the list, create.
9. Omnichannel, Settings, Media, change a cap, Save.
10. As the seeded Admin (the only active Admin): Roles, Admin role, Assigned Users, unassign yourself.
11. In `default`, a role "Role manager" holding roles read/update/delete and `users.read`, a user with it, and a role "Finance" held by a user who has more permissions than the role manager. Sign in as the role manager, open Finance, Edit, remove a permission, Save.
12. As Manager (step 1): Users, tick the Admin and one weaker user, bulk Trash, let the countdown finish.

## Expected
1. Each action refused with the message "You can only change users whose permissions you also have." on screen (toast; the form stays open). Nothing changes on the Admin.
2. Refused with "A tenant needs at least one active Admin." on screen (toast; the form stays open). The role stays.
3. The row reads "Custom role" (no switch). The role saves.
4. 403 "Missing permission: products.update" at upload, before any row runs. Mode `create_only` still works.
5. The page shows "Import job not found." and a Back button (no endless loading block), at 375 and 1280 px.
6. No Run now for a tenant user. A platform operator runs it with `POST /platform/planner3d/scheduled-tasks/{job}/run`.
7. The key list shows Access "No keys or settings" for the new key; existing keys show "Full access". The full key is shown once only.
8. Saves; only the tenant's own products are offered.
9. Saves (the tenant default row; no workspace id is sent).
10. Refused with "A tenant needs at least one active Admin." on screen (toast). You stay listed.
11. Refused with "You can only change users whose permissions you also have." on screen (toast; the form stays open). The role is unchanged after reload.
12. One toast: "User trashed. Not done for <Admin name>: You can only change users whose permissions you also have." The list reloads: the weaker user is gone, the Admin stays Active.

The cross-tenant cases (another tenant's product, LLM connection, workspace, user ids) cannot be reached from the UI because pickers list only the tenant's own records; they are covered by `service_backend/tests/test_foss30_tenant_refs.py`.
