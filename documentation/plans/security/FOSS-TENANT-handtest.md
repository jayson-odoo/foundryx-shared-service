# TAKEOVER-FOSS-TENANT hand test (FOSS-25, FOSS-28, FOSS-30)

Draft, written before code. Filled in as each fix lands.

## URL
crew test copy

## Setup
1. Two tenants: `default` (seeded Admin) and a second test tenant.
2. In `default`, a role "User manager" holding only the users permissions, and a user "Manager" with that role.

## Steps
1. Sign in as Manager. Open Users, open the seeded Admin user, try Trash.
2. As Manager, try to change the Admin user's roles.
3. Sign in as the seeded Admin. Try to remove the Admin role from yourself while you are the only active Admin.
4. Open Roles, create a role. Save.

## Expected
1. Refused with a message that the user has permissions the Manager does not hold.
2. Same refusal.
3. Refused with a message that the tenant needs at least one active Admin.
4. The role saves as a normal (not system) role; the role form keeps working.
