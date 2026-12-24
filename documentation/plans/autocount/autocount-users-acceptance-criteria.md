# AutoCount users - acceptance criteria

The user list of each connected AutoCount book reaches the CRM like every other master, so a
person can be mapped to an AutoCount user by user ID.

| Id | Layer | Given / When / Then |
|---|---|---|
| AU-01 | [BE] | Given a book's `Users` rows, when the task maps them, then each record carries `system` ("autocount"), `login` (UserID, trimmed, case kept), `display_name`, `department`, `email` (blank = none), `is_active` ('T'/'F' to true/false) and `external_guid`. |
| AU-02 | [BE] | Given a company, when the preset is read, then it offers one SELECT with exactly UserID, UserName, Department, EmailAddress, IsActive and Guid. No password, signature or other secret column is ever selected. |
| AU-03 | [BE] | Given any query but a plain read of those columns from the company's own `Users` table (`SELECT *`, an alias, a function, a subquery, a WHERE), when it is saved, then it is refused before it runs. A stored task changed behind the editor is refused at run time too. |
| AU-04 | [BE] | Given the first clean save, then the mapping rows are seeded; the task stays a draft until somebody activates it. |
| AU-05 | [BE] | Given a book with N users (active and inactive), when the task runs, then N records are staged and N are sent. Proven once per company, with two companies. |
| AU-06 | [BE] | Given a renamed UserName, then the record keeps the same `login` and the same reference (an update, never a second user). UserID is the only key a task accepts. |
| AU-07 | [BE] | Given two companies with the same UserID, then they stay two separate records. |
| AU-08 | [BE] | Given a CRM that does not advertise the users door, when a push is tried, then nothing is sent and the rows stay staged. |
| AU-09 | [BE] | Given a user that is gone from AutoCount, then no delete is staged or sent. |
| AU-10 | [FE] | Given a database company, then "AutoCount user" can be added, "Use preset" fills the query and the key, and the review tab warns while the CRM does not accept users yet. |

## CRM contract

- Door: `POST /api/v1/external/ingest/external_user`, contract version 2.25 or higher, and the name `external_user` in the advertised entity list. Both are needed; otherwise nothing is sent.
- Record: `source_ref` (`{book}:{UserID}`), `system`, `login`, `display_name`, `department`, `email`, `is_active`, `external_guid`. A blank value is left out.
- There is no deletions door: a user removed in AutoCount stays on the CRM.
