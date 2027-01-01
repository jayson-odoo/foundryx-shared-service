# Hand test: SS-RECEIVABLE-FEED

## URL
crew test copy

## Setup
- CRM dev copy at contract 2.27, one integration key per company, `company_code` bound.
- [mac-only] The tunnel to AutoCount, read-only login.
- AutoCount > company > Add entity > Receivable accounts. Preset query, Preview, map, activate.

## Steps
1. [mac-only] Run the task once. Open Runs.
2. In the CRM dev copy open the Debtor statement page and pick 5 customers: one large, one with an opening balance, one with a payment
   discount, one with a returned cheque, one with a credit note.
3. [mac-only] Print the same 5 statements in AutoCount for the same month end.
4. Run the CRM's tie-out for the same company.
5. Wait for the next run with nothing changed.

## Expected
1. The run succeeds, no account failed, no `opening_balance` error.
2. The page shows "Updated" with the run's time and all 5 customers.
3. Every line, balance and month box equals AutoCount to the cent.
4. The tie-out reports 0 differences.
5. 0 accounts sent, and "Updated" still moves.
