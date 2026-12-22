## URL
crew test copy

## Setup
1. Sign in as an admin of a company with Lead Capture installed and at least one stored lead.
2. [mac-only] In the test copy's database, set `received_at` of one lead to 91 days ago and of another to 89 days ago.

## Steps
1. [mac-only] Run `python -m scripts.lead_clean_up_count` in `service_backend`.
2. [mac-only] Run the task `lead_capture.clean_up_due` once.
3. Open Lead Capture, Leads.
4. Open the 91-day lead.
5. Press Redeliver on its delivery.
6. Open the 89-day lead.
7. [mac-only] Run `python -m scripts.lead_clean_up_count` again.

## Expected
- Step 1 prints `Leads due: 1`.
- Step 3 lists both leads; the 91-day one has no name, email or phone.
- Step 4 shows no answers.
- Step 5 shows "This lead's personal data was deleted; it cannot be resent."
- Step 6 shows every answer as before.
- Step 7 prints `Leads due: 0`.
