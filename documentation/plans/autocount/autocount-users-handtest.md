# AutoCount users - hand test

## URL
crew test copy

## Setup
A database company whose book has a `Users` table with made-up users (at least one inactive), and a test CRM connection. The company's delivery target is Sorento, with that connection and a company code.

## Steps
1. Open AutoCount, then Companies, then the company.
2. Press Add entity and pick "AutoCount user".
3. Press Configure.
4. Press Edit.
5. On the Source tab pick "AutoCount Users" under Use preset.
6. Press Test query.
7. Press Save task.
8. Open the Mapping tab.
9. Open the "Review & Activate" tab.
10. Press Run preview.

## Expected
- Step 5, also at 375 px: the connection name and database are readable and the picker sits below them.
- Step 5: the query names UserID, UserName, Department, EmailAddress, IsActive and Guid, and nothing else; the key is UserID.
- Step 6: one row per user of the book, inactive users included.
- Step 8: six mapped rows: login, display name, department, email, is active, external GUID.
- Step 10, CRM without the users door: one warning that users land when the CRM contract is deployed; nothing is sent.
- Step 10, CRM with the users door: the preview counts every user of the book.
