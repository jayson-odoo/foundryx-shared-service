# AutoCount users - hand test

## URL
crew test copy

## Setup
A database company whose book has a `Users` table with made-up users (at least one inactive), and a test CRM connection.

## Steps
1. Open AutoCount, then Companies, then the company.
2. Press Add entity and pick "AutoCount user".
3. On the Source tab pick "AutoCount Users" under Use preset.
4. Press Test query.
5. Press Save.
6. Open the Mapping tab.
7. Open the review tab and press Preview.

## Expected
- Step 3: the query names UserID, UserName, Department, EmailAddress, IsActive and Guid, and nothing else; the key is UserID.
- Step 4: one row per user of the book, inactive users included.
- Step 6: six mapped rows: login, display name, department, email, is active, external GUID.
- Step 7, CRM without the users door: one warning that users land when the CRM contract is deployed; nothing is sent.
- Step 7, CRM with the users door: the preview counts every user of the book.
