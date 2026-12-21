# REG5-R20 pen-test fixes: hand test

## URL
crew test copy

## Setup
1. Sign in as the tenant Admin of the test copy.
2. A second staff user with Documents view and Share documents but WITHOUT Manage documents.
3. A file in Documents. Give the second user a long name (at least 25 characters). As Admin, share it with "Anyone in the workspace" as Editor and add the second user as Editor (so the second user holds standing Editor grants; not "Anyone with the link", which refuses every change without Manage documents).
4. AutoCount installed on the tenant; a third user with AutoCount Companies view, Pull view and Pull manage, but WITHOUT AutoCount Sync view.

## Steps
1. Open the sign-in page in a browser tab at 1280 px wide.
2. Sign in as Admin and open Documents from the sidebar.
3. Right-click the file (long-press on touch) and choose Share.
4. Sign out, sign in as the second user, right-click the same file and choose Share.
5. Read the closed role picker next to the person and the closed General access role picker, then open each and pick "Editor (locked)".
6. In the same dialog, set the person to Viewer, then try "Editor (locked)" again.
7. [mac-only] From a page on another origin, load the sign-in page and the Documents page inside an iframe.
8. Sign in as the third user and open AutoCount, then Pull.
9. Repeat steps 1 to 6 at 375 px wide.
10. As Admin, remove AutoCount Companies view from the third user's role. Sign in as the third user, open AutoCount, then Pull, then Find document, with the browser's network panel open.

## Expected
1. Sign-in page loads normally.
2. Documents list loads normally.
3. Admin can choose Editor for people and for general access.
4. The dialog shows "Edit access requires the Manage documents permission."
5. Both closed pickers read "Editor (locked)" in full; picking it changes nothing.
6. The person stays Viewer.
7. The browser refuses to show both pages inside the frame; a /public page still opens in a frame.
8. The Keys list loads and there is no Issue key button.
9. Same results at 375 px: the person row stays inside the dialog with the remove button reachable, a long name ends in "..." and shows in full on hover, no sideways scroll.
10. Pull shows "Issuing a key requires the AutoCount Companies: View and AutoCount Sync: View permissions." with no Issue key button; on Snapshots it reads "Building a snapshot requires the AutoCount Companies: View permission." with no Build snapshot button. Find document shows "Finding a document requires the AutoCount Companies: View permission." instead of the search. No request to /autocount/companies and no 403 on either page.
