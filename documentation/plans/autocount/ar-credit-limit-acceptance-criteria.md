# Credit limit and overdue limit on the customer feed - acceptance criteria

Lane AR-CREDIT-LIMIT-SS, CRM contract 2.25 (partner of the CRM's AR-CREDIT-COLLECTION slice 4b). Read only: two numbers
from the AutoCount Debtor travel on the existing customer feed. No screen, no new entity. All values are made up.

| Wire key | Source | Row value | Sent |
|---|---|---|---|
| `credit_limit` | `CreditLimit` | positive amount | the amount, at most 2 decimals |
| `overdue_limit` | `OverdueLimit` | key present, empty or 0 | `0` (the CRM reads 0 as no limit) |
| both | | key not in the row | nothing (the CRM keeps what it has) |
| both | | negative or not an amount | that customer fails with a named error, the rest of the batch goes |

| Id | Tag | Criterion |
|---|---|---|
| AC-CL-01 | [BE][T] | Both keys are sent to a CRM advertising 2.25 or 3.0, and neither at 2.24 or on an unknown contract |
| AC-CL-02 | [BE][T] | Every row of the wire table above holds for both fields |
| AC-CL-03 | [BE][T] | A negative limit names the field and fails only its own customer |
| AC-CL-04 | [BE][T] | A supplier never carries either field; the catalogue offers both on customers only |
| AC-CL-05 | [BE][T] | The `/debtorbypage` preset maps both, enabled |
| AC-CL-06 | [BE][T] | Backfill gives every existing HTTP customer task both rows; a second run changes nothing |
| AC-CL-07 | [BE][T] | A `credit_limit` row switched off by module revision 0013 is turned on again, never doubled |
| AC-CL-08 | [BE][T] | A task whose source lacks the column gets a disabled row and one warning |
| AC-CL-09 | [BE][T] | A change of only a limit stages the customer again on the next run |
| AC-CL-10 | [BE][T] | At 2.24 the whole payload equals the payload before this lane |
| AC-CL-11 | [BE][T] | A module update, by any tenant, never switches an existing limit row on or off |
| AC-CL-12 | [BE][T] | One module Alembic head; no real host in the lane's test output |
