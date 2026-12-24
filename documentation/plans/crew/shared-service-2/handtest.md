# SHARED-SERVICE-2: hand test

## URL
crew test copy

## Setup
- A company with an active AutoCount database task.
- [mac-only] A worker that is running, not inline.

## Steps
1. Open AutoCount, Companies, the company, the task. Open the Runs tab. Press "..." and Run now.
2. Open Settings, Integrations. Read the Type column. Press Export and open the file.
3. Press Connect integration, pick a provider that is already connected, fill in the form and save.
4. Open 3D Planner, Settings. Type "abc" in Renders per day and press Save settings. Type the saved number back.
5. At 375 px: open Lead Capture, Leads, a lead whose receiver has a long address.
6. At 375 px: cause an error message, then press the menu button in the header.
7. At 375 px: open 3D Planner, Settings, the gear, Scheduled tasks. Tap a task name that is cut.
8. Sign out, then open the start page.

## Expected
1. "Run started." shows. The run appears in the list and gets its result without a reload.
2. No raw words such as scm or meeting_bot. The file has the same words, "Connected" and not ACTIVE, and times like 05/11/2026, 3:04 pm.
3. The refusal stands beside the Provider field and names the service in words.
4. "Enter a whole number from 0 to 10,000." shows; it goes away when the saved number is typed back.
5. No sideways scroll.
6. The menu opens. The message stays until it is closed.
7. The full name shows.
8. The sign-in page opens.
