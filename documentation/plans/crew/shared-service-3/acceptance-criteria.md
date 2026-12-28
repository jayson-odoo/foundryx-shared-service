# SHARED-SERVICE-3: acceptance criteria

- **F1033-1 [BE]** Given a record the CRM refused, when a person presses Run now or Sync now, then it is sent again although it did not change in AutoCount.
- **F1033-2 [BE]** Given the same record, when an automatic run starts, then it is not sent again.
- **F1033-3 [BE]** Given a newer version of the record that was sent, waits or is a delete, when Run now is pressed, then the old version is never sent.
- **F1033-4 [BE]** Given a delete the CRM refused, when Run now is pressed, then the delete goes again with the next full read, if the record is still missing; never when it is back.
- **F1033-6 [BE]** Given a waiting record that is gone from AutoCount, when its delete is staged, then the waiting copy never creates it again; when the record is back, then it is sent.
- **F1033-5 [BE]** Given a record that never mapped, when Run now is pressed, then it is not sent as it is.
- **F968-1 [T]** Given `PLANNER3D_MAX_QUEUED_JOBS` in the env file, when compose starts the backend, then the backend has it; the default stays 20.
- **F984-1 [BE]** Given a query on `Users` with any other column, star, alias of another column, join or subquery, when it is tested or saved, then it is refused before anything is read.
- **F984-3 [BE]** Given any query, when a run reads, then the database gets the text that was checked, without comments.
- **F984-2 [BE]** Given a query that does not read `Users`, then nothing changes.
- **F985-1 [BE]** Given a gated entity, when the CRM has the version but does not advertise the name, then the warning shows; product keeps its version-only check.
- **F1030-1 [FE]** Given an open task page, when the window gets the focus, then the task is read again without a loader, and edits stay.
- **F1007-1 [BE/FE]** Given Run now on a document feed, when the run shows and ends, then the list shows it without a reload.
- **F980-1 [FE]** Given a waiting or running job, when the staff right is held, then Cancel job is in the row menu and on the job page; else it is not. The operator view of every tenant only looks.
- **F980-2 [FE]** Given a job with an error, then View full text shows all of it.
- **F1008-1 [BE]** Given any refused connection value, then the sentence holds no raw field key.
- **F1009-1 [FE]** Given the connectable providers, then the Type filter offers each of their types once, in words.
- **F1029-1 [FE]** Given a moment, when the normal look is on and the shared formatter writes it, then it reads dd/mm/yyyy, h:mm am/pm.
