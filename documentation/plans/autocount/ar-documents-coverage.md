# Coverage: AR-DOCS-FEED-SS

Tests are in `service_backend/tests/`: Q = `test_autocount_ar_documents_queries.py` (the real queries on a made-up book),
W = `test_autocount_ar_documents.py` (record, gate, named failures). Queries are in
`service_backend/modules/autocount/presets.py`.

| Kind | Header (`_AD_DOCUMENTS`) | Lines and matches (`_AD_ONE_DOCUMENT`) | Fingerprint (`_AD_FINGERPRINT_QUERY`) | Test |
| --- | --- | --- | --- | --- |
| invoice | [x] `ARInvoice` | n/a: an invoice pays nothing | [x] amounts, unapplied, cancelled | [x] Q `one_record_of_every_kind` |
| debit note | [x] `ARDN` | n/a: a debit note pays nothing | [x] amounts, unapplied, cancelled | [x] Q `one_record_of_every_kind` |
| credit note | [x] `ARCN` | [x] `ARCNKnockOff` | [x] plus matches | [x] Q `one_record_of_every_kind` |
| receipt | [x] `ARPayment` | [x] `ARPaymentDTL`, `ARPaymentKnockOff` | [x] plus matches and returned marks | [x] Q `receipt_carries_its_payment_line`, `new_match_alone` |
| refund | [x] `ARRefund` | [x] `ARRefundDTL`, `ARRefundKnockOff` | [x] plus matches and returned marks | [x] Q `one_record_of_every_kind`, `refund_of_a_credit_note` |
| contra | [x] `ARAPContra` | [x] `ARContraKnockOff` | [x] plus matches | [x] Q `one_record_of_every_kind`, `new_contra` |

Both companies: every query names the book only through `{database}`; Q runs the full read on `BOOK_A` and `BOOK_B`.

| Check | Test |
| --- | --- |
| (a) one per kind | Q `one_record_of_every_kind_from_the_real_queries` |
| (b) cancelled sent | Q `cancelled_document_is_sent_flagged` (six kinds) |
| (c) returned cheque | Q `returned_cheque_keeps_its_line` |
| (d) discount, (e) partly returned | Q `named_failures_stop_that_record_only` |
| (f) resend on matches | Q `new_match_alone`, `match_removed`, `match_moved`, `two_matches_that_trade_places`, `returned_mark_moved` |
| (g) July 2024 | Q `nothing_before_july_2024_except_what_was_open_that_day` |
| (g) an older one that closes after it was sent | Q `older_document_already_sent_is_resent_when_it_closes`, `closes_before_its_first_line_check`, `reopens_and_closes`, `closes_wrong_is_named_until_it_is_right`, `stopped_by_the_delete_guard`, `fails_then_closes` |
| (h) gate | W gate tests at 2.25, 2.26 and unknown |
| push order | W `receipts_and_refunds_are_pushed_before`, `backlog_over_the_limit` |
| (i) cash sales | Q `cash_sale_in_the_period_is_named`, `no_cash_sale_says_nothing` |
| (j) SELECT only | Q `every_query_is_one_select_on_that_book` |
| (k) kill test | match terms taken out of the fingerprint: `new_match_alone`, `match_removed`, `match_moved` fail |
| (l) no host in output | Q `no_host_or_password_in_what_a_run_leaves` |
| (l2) salesperson | Q `salesperson_is_the_paid_invoices_never_the_customers` |
