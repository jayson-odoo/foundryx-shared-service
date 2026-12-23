## URL
crew test copy

## Setup
1. Sign in as an admin of a company with Lead Capture installed, a connected receiver and at least three stored leads. A cloud pass runs the [mac-only] lines itself, in its own database.
2. [mac-only] In the test copy's database, set `received_at` of two leads to 91 days ago and of a third to 89 days ago.
3. [mac-only] Set every delivery of the first 91-day lead and of the 89-day lead to `SUCCESS`, and one delivery of the second 91-day lead to `FAILED`.

## Steps
1. Open Lead Capture, Fields, and look at Old lead data.
2. Turn the switch on, type 20, press Save setting.
3. Type 90, press Save setting.
4. [mac-only] Run the task `lead_capture.clean_up_due` once. Steps 5 to 7 need this.
5. Open Lead Capture, Leads, then the first 91-day lead, and look at its delivery.
6. Open the second 91-day lead and the 89-day lead.
7. Go back to Fields and look at Old lead data.
8. Turn the switch off and save.
9. On a fresh test copy, repeat the setup and steps 1 to 8 at phone width.

## Expected
- Step 1: the switch is off and the days show 90.
- Step 2: "Enter 30 to 3650 days." beside the field with the cursor in it, nothing saved.
- Step 3: "1 lead will be deleted in the next daily run." and "1 undelivered lead kept."
- Step 5: no name, email, phone or answers; "Personal data deleted" shows the date and time, and there is no Redeliver button.
- Step 6: both show every answer as before.
- Step 7: "1 undelivered lead kept.", no line about leads to be deleted, and no Delete button.
- Step 8: "Lead data setting saved."; the line about the kept lead goes, and the switch is still off after a reload.
