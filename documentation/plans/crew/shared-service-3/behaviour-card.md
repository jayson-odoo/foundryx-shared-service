# SHARED-SERVICE-3: what hurts and what changes

Order of work: top to bottom. No new permission. No AI change. Checked on main `00f836823`.

| # | Who and what they see today | What changes |
|---|---|---|
| F1033 | The person who looks after AutoCount. The CRM refuses customer C-0001 because its area is missing. They add the area in the CRM and press **Run now**. Nothing is sent: C-0001 stays out until somebody edits it in AutoCount or re-sends everything. A refused delete never goes again at all. | **Run now** and **Sync now** also send the refused records again, only the newest version of each. A refused delete goes with the next full read, if the record is still gone in AutoCount. Automatic runs stay as they are, so one bad record does not raise an alert every few minutes. |
| F968 | The administrator sets "at most 50 waiting 3D jobs" on the server. Nothing changes, it stays 20. | The setting reaches the program. One line. |
| F984 | A person who may edit tasks types a query on AutoCount's user table in **Test query** and can read any column, passwords too. | **Test query** and saving refuse every column of that table except user ID, name, department, email, active and the record ID. |
| F985 | Item classes, payment terms and the like: the CRM is new enough but does not take this record type yet. Nothing is sent and the page shows no warning. | The warning uses the same check as the sending. |
| F1030 | Two screens open on one task. A re-push is started on the first; the second still says "finished, all sent" from last time. | A task page reads itself again when you come back to it. What you are typing stays. The "finished" line itself is still in open PR #480; it gets this as soon as both are in. |
| F1007 | Document feeds, **Run now**: the list shows the run as running and never its end, until a reload. | The list follows the run and shows its result by itself. |
| F980 | 3D Planner, Jobs: a stuck job cannot be cancelled on any screen, and long errors are cut. | **Cancel job** in the "..." menu of the list and on the job page, for waiting and running jobs, with the usual few seconds to undo. **View full text** in the same menu. |
| F1008 | Saving an AutoCount connection with a wrong page size says "pageSize must be a whole number." | It says "Page size must be a whole number.", for every field of that form. |
| F1009 | Integrations, filter Type: only five types. Payment, calendar and source control cannot be picked. | The filter offers every type this workspace can connect. |
| F1029 | Integrations and AutoCount Runs show "05 Nov 2026, 15:04". | "05/11/2026, 3:04 pm". Fixed in the one shared place, so every screen in the normal look follows. The new Foundryx look keeps its own date form. |

## The parts of your message
- "more detail": the table above.
- "money self approval": it means approving your own discount via View-as. Not in this lane (WHO-MAY-SEE-4).
- "keep the permission straight forward": no new permission here. Cancel job uses the right that already exists for managing 3D jobs.
- "fine tune the AI MCP tool": no AI fine-tuning, here or elsewhere.
- "shared service": this lane. The other packages run in their own lanes.

## Questions
1. Should Test query refuse the other columns of AutoCount's user table? Recommendation: yes, they hold passwords.
2. When should a record the CRM refused go again? (a) when a person presses Run now or Sync now, (b) on every automatic run. Recommendation: (a), because (b) repeats the same refusal and its alert until someone fixes it.
