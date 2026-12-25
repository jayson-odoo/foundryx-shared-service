# Hand test: Re-push all shows what still waits

## URL
crew test copy

## Setup
A company with an active Sales Orders task that has more orders than one run sends, pointed at a test CRM.

## Steps
1. Open AutoCount, Companies, the company, the Entities tab. In the row menu of Sales Orders choose Configure source.
2. Open the Review & Activate tab.
3. Press Re-push all and let the countdown end.
4. Wait for the first run to end.
5. Open the Source tab. On a phone, tap the arrow on the line.
6. Open the form menu and press Pause.
7. Press Resume.
8. Wait until nothing waits any more.
9. Open the Review & Activate tab.
10. Open the task on two screens. On the first, press Re-push all, and Pause when something waits. Load the page on the second screen, then press Resume on the first.

## Expected
- Right after step 3: "Re-push: reading sales orders", without a number until something waits.
- After step 4: one line, "Re-push: reading sales orders, N waiting to be sent" or "Re-push: N waiting to be sent".
- After step 5: the same line is on this tab too, one row high, with the waiting number readable. The arrow opens the full text and closes it again.
- After step 6: "Paused, N waiting to be sent", and N does not go down. If a run was already sending when Pause was pressed, it still sends its portion (at most 5,000) and N drops once. A run that was still reading sends nothing until Resume, so N can rise.
- After step 7: N goes down with each run, with no reload of the page.
- After step 8: the line is gone from the other tabs.
- After step 9: "Re-push finished <date and time>, all sent" beside the button. "N refused" only if the CRM refused some.
- At no time do "finished" or "all sent" show while a number still waits.
- After step 10: within 30 seconds the second screen no longer says "Paused", and its number goes down too.
