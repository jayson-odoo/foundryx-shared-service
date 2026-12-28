# SS-CREATE-WAIT-BEFORE-RESEND - hand test

## URL
crew test copy

## Setup
- A test copy whose AutoCount address is a small stand-in that never answers a save and lists no documents.
- No live book and no db3: this test needs no real AutoCount.
- A CRM test copy connected to it, with one made-up order that is not in AutoCount yet.

## Steps
1. [mac-only] In the CRM test copy, open the made-up order and press Create in AutoCount.
2. [mac-only] When it says the result is not known, press Create again at once. Press it a third time.
3. Open Services > AutoCount > the company > Calls and count the saves sent for this order after step 1.
4. Wait 8 minutes, let the stand-in answer saves normally, then press Create once more.
5. Open Calls again.

## Expected
- Step 2: the answer is "AutoCount is still being checked. Press again in a few minutes." both times.
- Step 3: the presses in step 2 add no save. Only the saves of step 1 are listed (two when the retry setting is 1).
- Step 4: the order is created.
- Step 5: exactly one more save than in step 3.
