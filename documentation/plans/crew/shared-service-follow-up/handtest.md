# SHARED-SERVICE-FOLLOW-UP: hand test

## URL
crew test copy

## Setup
- A form with one answer whose name is `=1+1`.
- A second tenant, and a role with one user.
- A folder with one file, shared by link.

## Steps
1. Open the form's submissions, press Export and open the file in Excel.
2. Open Users, sort by a column, type in the search box, then reload the page.
3. Open Platform, Tenants, a tenant, and press the menu beside Edit.
4. Choose Suspend and let the countdown end.
5. At 375 px: open Documents and choose the list view.
6. At 375 px: open Roles, a role, Assigned Users.
7. Open the shared link in a private window.
8. [mac-only] After a deploy: type a wrong password from two networks and read the counts per address in `auth_throttle`.
9. Open Documents, Shared links, tick one link, press Export, untick a column, press Export. Do the same on Document types.

## Expected
1. The cell shows `=1+1` as text, with an apostrophe in front.
2. The sort and the search are still there.
3. Suspend, Archive and Open tenant are in the menu.
4. The list opens and the tenant is suspended.
5. Each row shows its name beside the tick box.
6. No sideways scroll; name, date, status and the remove button show.
7. The folder opens.
8. Two addresses, neither of them Cloudflare's.
9. My downloads opens with `document-shares.csv` (`document-types.csv`) as Ready. Its Download saves a file with only the ticked row and columns.
