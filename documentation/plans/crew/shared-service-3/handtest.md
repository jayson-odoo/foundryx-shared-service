# SHARED-SERVICE-3: hand test

## URL
crew test copy

## Setup
- A company with an active AutoCount database task that has a change column, and a CRM that refuses one record (R1).
- A document feed that is switched on, with a worker that is running.
- A waiting 3D Planner job.

## Steps
1. Open AutoCount, Companies, the company, the task. Press Run now. Open the Runs tab.
2. Make the CRM accept R1. Press Run now again.
3. In the Source tab type `SELECT Passwd AS UserName FROM Users` and press Test query.
4. Open the task in a second window. Pause it in the first window. Go back to the second window.
5. Open the company, Document feeds. Press "..." and Run now. Wait.
6. Open 3D Planner, Jobs. Right-click or press "..." on the waiting job and press Cancel job. Wait for the countdown.
7. Press "..." on a job with a long error and press View full text.
8. Open Settings, Integrations. Read the times. Open the filter Type.
9. Open the AutoCount connection, press Edit, set Page size to 5 and save.
10. Open the task, Runs tab. Read the times.

## Expected
1. The run shows R1 as refused.
2. R1 is sent.
3. A refusal under the query; no rows.
4. The second window shows Paused without a reload.
5. The run appears and gets its result without a reload.
6. The job becomes Cancelled.
7. The whole error shows.
8. Times like 05/11/2026, 3:04 pm. Payment, Calendar and Source control can be picked.
9. "Page size must be between 50 and 1000." beside the field.
10. Times like 05/11/2026, 3:04 pm.
