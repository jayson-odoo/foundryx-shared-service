# SS-REPUSH-ALL: a re-push is finished only when nothing waits any more

Lane kind: fix. No migration, no new screen, no change of pace.

## States (decided on the server, one function: `modules/autocount/repush_progress.py`)

| State | When | Line on the task page |
|---|---|---|
| reading | the full read that belongs to this re-push has not completed | "Re-push: reading orders, 9,000 waiting to be sent" |
| sending | read complete, N > 0 waiting | "Re-push: 165,000 waiting to be sent" |
| sending, N = 0 | the last answer is in, the time not written yet | "Re-push: finishing" |
| done | read complete, N = 0; time written once | "Re-push finished <date>, all sent" and, if any, "12 refused" |

Paused: "Paused, 12,000 waiting to be sent". Off hours: "12,000 waiting, goes on at 07:00".

## Criteria

- **SRA-01 [BE]** Given waiting rows of several companies, entities, tenants and a batch in review, when the task is read, then the count equals the rows the next pushes take.
- **SRA-02 [BE]** Given a re-push larger than one portion, when the read ends, then the task still says "sending" with the true number, and says "done" only at 0.
- **SRA-03 [BE]** Given a re-push, when all runs are over, then the CRM got every order exactly once, each with its creator name.
- **SRA-04 [BE]** Given a full read is open between two runs, when Re-push is pressed, then the next run reads from the beginning and every order is sent once more.
- **SRA-05 [BE]** Given a worker dies in the middle of a portion, when the next run starts, then an order whose answer was stored is not sent again.
- **SRA-06 [BE]** Given a whole re-push, then there is never more than one request in flight, at most 200 orders in a request and 5,000 in a run, and no more AutoCount statements per run than before.
- **SRA-07 [BE]** Given the CRM refuses 12, then "all sent" comes with 12 refused. Given it says "retry" for 5, they stay in the number and "done" does not come.
- **SRA-08 [BE]** Given a finished re-push, when new changes arrive, then it stays finished with the same time.
- **SRA-09 [BE]** A task without a change column and an API task show the same states; so does a changed push target.
- **SRA-10 [BE]** The count and the state are part of the task answer and have its permission.
- **SRA-14 [BE]** Given a worker dies while an API task stores what it read, or a run declared dead comes back after a new press, then every order is still sent again and "done" never comes before that.
- **SRA-15 [BE]** Given the full read of a re-push fails or is replaced, then the page gives the error and one of the next ordinary runs reads again, never two full reads in a row, none earlier than the schedule, and none after two failed within the hour.
- **SRA-16 [BE]** Given the delete guard throws a read away, or a page cannot be read or filtered, when the cause is gone, then every order of the re-push still goes.
- **SRA-17 [BE]** Given Pause is pressed while a run reads, then what the run stored keeps waiting, is counted, and goes after Resume.
- **SRA-18 [BE]** Given a press or a new target arrives at any moment of a run, then the run overwrites neither the new record nor the marks that make every order go again.
- **SRA-19 [BE]** Given an SQL task gets a new target, then an "all sent" about the old one is gone.
- **SRA-20 [BE]** Given a run declared dead is still sending when Re-push is pressed, then it marks no order as sent and sends no further request, and every order goes again with its newest content.
- **SRA-21 [BE]** Given a task becomes a draft while its re-push is not finished, then a run of the draft never completes it, and activating the task starts it over. A finished one stays finished.
- **SRA-11 [FE]** The line shows on every tab while a re-push is on or something waits, reads itself again about every 30 seconds, and never says "finished" or "all sent" while one waits.
- **SRA-12 [FE]** The finished line stays on Review & Activate; "N refused" opens the Runs tab.
- **SRA-13 [FE]** 1280 and 375 px: every state fits, no sideways scroll.
