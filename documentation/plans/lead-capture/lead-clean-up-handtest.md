## URL
crew test copy

## Setup
1. Sign in as an admin of a company with Lead Capture installed and at least three stored leads.
2. [mac-only] In the test copy's database, set `received_at` of two leads to 91 days ago and of a third to 89 days ago.
3. [mac-only] Set every delivery of the first 91-day lead and of the 89-day lead to `SUCCESS`, and one delivery of the second 91-day lead to `FAILED`.

## Steps
1. Open Lead Capture, Fields, and look at Old lead data.
2. Turn the switch on, type 20, press Save setting.
3. Type 90, press Save setting.
4. [mac-only] Run the task `lead_capture.clean_up_due` once.
5. Open Lead Capture, Leads, then the first 91-day lead, and press Redeliver on its delivery.
6. Open the second 91-day lead and the 89-day lead.
7. Go back to Fields, press Delete in the warning, then Cancel.
8. Press Delete again and wait ten seconds.
9. Repeat steps 1 and 3 at phone width.

## Expected
- Step 1: the switch is off and the days show 90.
- Step 2: "Enter 30 to 3650 days." beside the field, nothing saved.
- Step 3: "1 lead will be deleted in the next daily run." and the warning "1 lead not delivered, still kept".
- Step 5: no name, email, phone or answers; Redeliver shows "This lead's personal data was deleted; it cannot be resent."
- Step 6: both show every answer as before.
- Step 7: the warning stays and the lead keeps its answers.
- Step 8: "Undelivered leads deleted." and the warning goes.
