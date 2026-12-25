# Hand test: AR-CREDIT-LIMIT-SS

Crew only; the owner sees nothing new. Made-up figures; test copy and fake source only, never a live book.

## URL
crew test copy

## Setup
- One company with an open-API customer task on `/debtorbypage`, its CRM answering contract 2.25.
- CUST-001 with `CreditLimit` 30000 and `OverdueLimit` 0; CUST-002 with neither key; CUST-003 with `CreditLimit` -1.

## Steps
1. Open the company, then its Customer entity, then the Mapping tab.
2. Run the task.
3. Open the staged records of the run.
4. Change CUST-001 to `CreditLimit` 25000 in the fake source and run again.
5. Set the CRM's contract to 2.24, press Re-push and run again.

## Expected
- Step 1: the rows `CreditLimit` to `credit_limit` and `OverdueLimit` to `overdue_limit` are there and enabled.
- Step 3: CUST-001 is sent with `credit_limit` 30000.00 and `overdue_limit` 0; CUST-002 is sent without either; CUST-003
  fails with an error naming `credit_limit`.
- Step 4: only CUST-001 is sent again, with `credit_limit` 25000.00.
- Step 5: the customers are sent without either key.
