# Plan: SS-RECEIVABLE-FEED

Fills the CRM's Debtor statement for every customer. Criteria: `receivable-accounts-acceptance-criteria.md`.

## Shape
New document entity `receivable_accounts` on the existing paged pipeline, keyed on `Debtor.AutoKey` like `ar_outstanding`. One header row per
account, one line query per account whose rows are documents, matches and cheques. The record is put together in the canonical model. The read
door runs the same document, match and cheque reads, for the codes asked. The old `ar_documents` entity stays as it is.

Reuse ladder: rung 2, the existing module (sink, gate, sweep, reconcile, #493's salesperson SQL). New code only for the per-account
grouping, the closing sync record and the door, because the CRM's contract has no other sender.

## Field mapping
| CRM field | AutoCount |
| --- | --- |
| `source_ref` | `Debtor.AutoKey` |
| `customer_code` | `Debtor.AccNo` |
| `header.name`, `address_lines` | `CompanyName`; `Address1` to `Address4`, blank lines left out, then `PostCode` unless a line already has it |
| `header.terms`, `statement_type`, `aging_on`, `currency_code` | `DisplayTerm`, `StatementType`, `AgingOn`, `CurrencyCode` |
| `opening_balance` | signed totals of documents before the start, less the matches between two of them |
| `documents` RI / RD | `ARInvoice` / `ARDN`: `NetTotal`, `Outstanding` |
| `documents` RC / RP | `ARCN.NetTotal` / `ARPayment.PaymentAmt`, both with `RefundAmt` |
| `documents` RF / CT | `ARRefund.PaymentAmt` / `ARAPContra.NetTotal` |
| `number`, `date`, `description`, `currency_code` | `DocNo`, `DocDate`, `Description` (500 characters), `CurrencyCode` |
| `cheque_numbers`, `returned_cheques` | `ARPaymentDTL`: `ChequeNo`; `IsRCHQ`, `RCHQDate`, `PaymentAmt`; by `DtlKey` |
| `matches` RP / RC / CT / RF | `ARPaymentKnockOff` / `ARCNKnockOff` / `ARContraKnockOff` / `ARRefundKnockOff` |
| `amount`, `discount` | `Amount`; `DiscountAmt` on receipts, else 0 |
| `target_type`, `target_key`, `target_date`, `target_number` | `KnockOffDocType`, `KnockOffDocKey`, the paid row's `DocDate`, `DocNo` |
| `target_salesperson_code` | the billing document's `SalesAgent`, else the receivable row's; none on a receipt |

Confirmed by crew on two live books (29 Dec): `CurrencyCode` on the six tables, `PaymentAmt` on `ARPayment` and `ARRefund`, and on `Debtor`
`Address1` to `Address4` and `PostCode`. Still to confirm before activating: `ARPaymentDTL.PaymentAmt`, and on `Debtor` `CompanyName`,
`StatementType`, `AgingOn`, `CurrencyCode`, `LastModified`.

## Decisions
1. Gate at 2.27, not 2.26, so the two target fields always go and no later full resend is needed.
2. An older document's open amount is worked out in the model from the full match list; the opening balance is summed in SQL. Two ways, so the
   CRM's add-up check means something.
3. The header row carries counts, sums and change stamps of everything on the account. It is both the row hash and the sweep's fingerprint,
   and the sweep runs in full on every incremental run (a match moves no document date).
4. A failed account keeps the row hash `failed`: the next run reads it again, and no sync record goes while one stands.
5. An account whose `Debtor` row is gone is sent once more, empty, from its last sent record.
   Its row hash reads `gone` until the next reconcile, so a refusal by the CRM can be marked and sent again.
6. Stored copies: the raw rows and the line-by-line difference are not kept for this entity, only the record itself.
7. A history over 100,000 rows fails that account by name, like a GL month.
