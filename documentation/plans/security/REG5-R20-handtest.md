# REG5-R20 pen-test fixes: hand test

## URL
crew test copy

## Setup
1. Sign in as the tenant Admin of the test copy.
2. Have a second staff user with Documents access (documents.read, documents.share) but WITHOUT Manage documents.
3. Have a document folder with at least one file.

## Steps
1. Open the sign-in page in a browser tab at 1280 px wide.
2. Sign in and open Documents from the sidebar.
3. Open the "..." menu of a file and choose Share.
4. Sign out, sign in as the second user, open the same file's Share dialog.
5. Open the role picker next to a person, then the General access role picker.
6. [mac-only] From a page on another origin, load the sign-in page and a staff page inside an iframe.
7. Open AutoCount, then Pull, as a user with AutoCount Pull manage but without AutoCount Sync view.
8. Repeat steps 1 to 5 at 375 px wide.

## Expected
1. Sign-in page loads normally.
2. Documents list loads normally.
3. The Admin can choose Editor for people and for general access.
4. The dialog shows "Edit access requires the Manage documents permission."
5. Editor reads "Editor (locked)" in both pickers and cannot be chosen.
6. The browser refuses to show both pages inside the frame (frame-ancestors 'self').
7. The Keys list loads and there is no Issue key button.
8. Same results at 375 px, nothing clipped.
