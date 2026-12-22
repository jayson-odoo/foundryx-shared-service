# SS-SO-CREATED-BY - hand test

## URL
crew test copy

## Setup
- A Sorento company whose CRM advertises contract 2.24 or later, with an active Sales Order task in push mode.
- One sales order whose AutoCount created-by user is known (call it order A, user U).

## Steps
1. Open Services > AutoCount > the company > Sales Orders.
2. Press "Re-push all" and let the countdown finish.
3. Wait for the next run to finish in the run list.
4. [mac-only] Open order A in the CRM test copy.
5. Point the company at a CRM address that does not answer, then press "Run now".
6. Put the CRM address back and press "Run now".

## Expected
- Step 3: the run is green and its pushed count is above 0.
- Step 4: Created by shows user U exactly as AutoCount spells it.
- Step 5: the run shows an error naming the CRM contract version. Pushed is 0 and the orders are still waiting.
- Step 6: the waiting orders are pushed and the error is gone.
