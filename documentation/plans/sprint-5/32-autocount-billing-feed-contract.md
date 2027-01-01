# 32 - Contract copy: billing documents (2.6) + ar_outstanding (2.10) + ar_knockoffs (2.17) + gl_accounts (2.20) + ar_documents (2.26)

Copied 20 Oct 2026 from the CRM repo (`documentation/plans/autocount/PLAN-autocount-cross-repo-contract.md`
sections 12 and 14, and `documentation/plans/finance/REF-autocount-billing-schema.md`) so the review sits
next to the diff, as plan 16's contract does. **The CRM copy stays the contract of record**: if this copy and
it ever differ, the CRM wins and this file is the bug. Example values are masked (company code, customer,
agent and project names replaced with placeholders; this repo is public).

Owner rulings made in this lane (PR #127, 20 Oct): the DO-line hop joins `DODTL` (DODTL joins the read-only
grant in RUNBOOK section 0.1); no draft `DocStatus` letter is guessed (the task's `filterFormula` is set after
REF check 6.2).

## 12. billing_documents (contract 2.6)

| Call | Slug | Body |
| --- | --- | --- |
| `POST /api/v1/external/ingest/billing_documents` (`?dry_run=true` optional) | `finance.billing_documents.edit` | `{"companyCode": "ABC", "records": [...]}` |
| `POST /api/v1/external/ingest/billing_documents/deletions` (`?dry_run=true` optional) | `.edit` and `finance.billing_documents.delete` | `{"companyCode": "ABC", "source_refs": [...]}` |
| `POST /api/v1/external/read/billing_documents` | `finance.billing_documents.view` | `{"companyCode": "ABC", "source_refs": [...]}` |

`GET /api/v1/external/contract` answers `"version": "2.6"` (2.10 since section 14), lists `billing_documents`
in `entities`. Batch cap 1000 records (413 `BATCH_TOO_LARGE`). A body without `records` / `source_refs` is
422 `INVALID_BODY`. Company anchor unchanged.

**Record** (`CanonicalBillingDocument`, unknown keys refused). Note: the example line's `from_line_ref`
(`...:SO:1234:1` on a `DO` line) is the CRM's example verbatim and contradicts section 14.3; the code follows
14.3 (SO line `{db}:{DocKey}:{DtlKey}`, DO line `{book}:DO:{DocKey}:{DtlKey}`). Reported to the CRM, PR #127.

```json
{
  "source_ref": "ABC_DB:IV:88213",
  "document_type": "invoice",
  "doc_no": "IV-2609/0142",
  "doc_date": "2026-09-26",
  "status": "posted",
  "source_modified_at": "2026-09-26T09:14:02",
  "customer_ref": "ABC_DB:300-X001", "customer_code": "300-X001", "customer_name": "...",
  "agent_code": "AGENT1",
  "currency_code": "MYR", "currency_rate": 1,
  "net_total": 1000.00, "tax_total": 100.00, "total": 1100.00, "local_net_total": 1000.00,
  "against_doc_no": null, "against_source_ref": null,
  "ref": "PROJECT X", "description": "...",
  "lines": [
    {
      "source_ref": "ABC_DB:IV:88213:1", "line_number": 1,
      "product_ref": "ABC_DB:ABC-1", "product_code": "ABC-1", "description": "...",
      "uom": "PCS", "quantity": 10, "unit_price": 100.00, "discount_amount": 0,
      "net_amount": 1000.00, "tax_code": "SV-10", "tax_rate": 10, "tax_amount": 100.00,
      "line_total": 1100.00,
      "from_doc_type": "DO", "from_doc_no": "DO-2609/0077", "from_line_ref": "ABC_DB:SO:1234:1"
    }
  ]
}
```

Required: `source_ref`, `document_type` (`invoice`, `cash_sale`, `credit_note`, `debit_note`), `doc_no`,
`doc_date`, `status` (`posted`, `cancelled`), `net_total`, `tax_total`, `total`, `local_net_total`; per line
`source_ref` and `quantity`. `currency_code` defaults to `MYR`, `currency_rate` to 1. Money and quantities
are JSON numbers. A record fails, field named, when: a key is unknown; `total` is not `net_total + tax_total`
within 0.01; a line on an `invoice` or `cash_sale` has a negative quantity; two lines share a `source_ref` or
there are more than 2000; the type or status is outside its list.

**Identity** `(company, document_type, source_ref)`; `source_ref` = `{database}:{IV|CS|CN|DN}:{DocKey}`;
lines keyed by their own `source_ref` (DtlKey) within the document. A ref already naming another type is
refused.

**Resolution.** Customer (`customer_ref`, then `customer_code`), agent (`agent_code`), product
(`product_ref`, then `product_code`) linked only inside the anchor company, never created; unresolved lands
null with a warning. A CN/DN links its document by `against_source_ref`, else `against_doc_no` when exactly
one IV/CS/DN carries that number; the number is kept either way, and when that document lands later its
ingest fills the link. `from_line_ref` links to the anchor's sales-order line whose `source_ref`
it is; the three `from_*` values are kept as sent.

**Verdicts** `created`, `updated`, `failed`, `unchanged` (identical, or older by `source_modified_at`:
warning `stale_ignored`). `summary.unchanged` only when non-zero.

**Versions, cancels, deletes.** A push names the whole document: an omitted optional field is stored as null
and a line not sent is deleted. A push WITHOUT `source_modified_at` always applies and switches the guard
off: always send it. An offset timestamp is converted to UTC; a naive one is taken as UTC. `cancelled` is an
update. `/deletions` hard-deletes, or sets `cancelled` (`deactivated`) when a note still points at it;
unknown ref is `not_found`.

**Backfill.** Oldest first; IV and CS before CN and DN of the same day; batches up to 1000; start date is
shared-service configuration (1 Jan 2023).

**Package lines (contract 2.13, SS-PACKAGE-LINES, partner of sorento-crm #2230).** AutoCount sends a
package sale as one PARENT line (blank `ItemCode`, `ParentDtlKey` 0, carrying qty/price/total) plus N CHILD
lines whose `ParentDtlKey` is the parent's `DtlKey`; the FIRST child repeats the parent's `line_total`, the
others are 0, and the header `total` is one copy (M2601-0858: parent 20448971 and child 20448973 both
`17 x 329 = 5593`). The shared service sends every line unchanged and never drops one; the CRM decides what
counts. Two additive line keys, sent ONLY when the CRM advertises contract >= 2.13 (the ingest refuses unknown
keys, so an older CRM keeps receiving the 2.6 line exactly):

| key | type | meaning |
|---|---|---|
| `parent_line_ref` | string or null | A CHILD line's parent: the parent line's own `source_ref` (`{database}:IV:{DocKey}:{ParentDtlKey}`). Null on a top-level or parent line (`ParentDtlKey` 0 or NULL). |
| `line_type` | string or null | AutoCount's raw `DtlType`, as-is. Always null for now: not selected until the column is confirmed. |

A parent line is one that another line's `parent_line_ref` names. Today only invoices carry `parent_line_ref`
(IVDTL `ParentDtlKey` is the only confirmed column); CS/CN/DN send both keys as null until their tables are
checked (`presets.BILLING_PACKAGE_COLUMNS`).

**Rollout (read before deploying).** The staged/last-pushed canonical always carries the new keys; only the
wire is gated on 2.13. So a document pushed BEFORE the CRM advertises 2.13 is not offered again when the CRM
upgrades (nothing changed on our side), and keeps being double counted. Order: (1) ship the CRM accepting the
keys and advertising 2.13, (2) deploy this shared-service change, (3) the first full re-read then restages
every billing document once (its canonical gained keys) and pushes them with the keys. If the shared service
was deployed first, run **Re-push** on each company's Invoices task after the CRM advertises 2.13.

**Posting account (contract 2.18, SS-ACCOUNT-NO, partner of the CRM's SALES-FIGURE-PARITY B).** The CRM counts
a billing line as sales by its AutoCount posting account (500*, 510*). One additive line key on every IV / CS /
CN / DN line, sent ONLY when the CRM advertises contract >= 2.18 (the ingest refuses unknown keys). Once 2.18 is
advertised every line carries the key on every push (a push is the whole document; a missing key stores null):

| key | type | meaning |
|---|---|---|
| `account_no` | string or null, max 20 | The LINE's own `AccNo` (`IVDTL/CSDTL/CNDTL/DNDTL.AccNo`), trimmed, as AutoCount holds it (e.g. `500-0000`). Blank = null. Never the item's, the debtor's or GL's account. |

Stored task queries move to the new text through module 0.27.0 / Alembic 0055 (`backfill_billing_account_no`):
only a `lineQuery` byte-identical to the frozen pre-lane preset is rewritten; a customised one is left alone with
one WARNING naming the task. The header fingerprint does not read `AccNo` (an account edit is expected to bump
`LastModified`; unverified, to be checked on the live book). Past documents reach the CRM with the key only
through **Re-push all** on each company's Invoice / Credit Note / Debit Note task after both sides are deployed.

**Branch and linked DOs (contract 2.20, DELIVERY-BRANCH-S5-SS, partner of the CRM's DELIVERY-BRANCH-S5-CRM).**
The CRM searches deliveries by branch and limits a dealer to some of a customer's branches, and it links an
invoice to the delivery orders it billed. Two additive HEADER keys on every IV / CS / CN / DN record, sent ONLY
when the CRM advertises contract >= 2.20 (the ingest refuses unknown keys). Below 2.20 the payload is unchanged.
Once 2.20 is advertised every record carries both keys on every push:

| key | type | meaning |
|---|---|---|
| `branch_code` | string or null, max 50 | The document's own `BranchCode` (`IV/CS/CN/DN.BranchCode`), trimmed, as AutoCount holds it. Blank = null (null clears the CRM copy). The customer is `customer_code` (`AccNo`), so (`customer_code`, `branch_code`) names the `branch` master row. |
| `do_refs` | list of strings, may be empty | The distinct DO header refs `{book}:DO:{DocKey}` (exactly the DO feed's own `source_ref`) of every delivery order a line of this document came from, in first-seen line order. Read off the exact `DODTL` key link the lines already carry (`from_line_ref` = `{do_ref}:{DtlKey}`); a line with only a DO number (`FromDocDtlKey` NULL, 2025-26) adds nothing: never matched by number. Always `[]` on CN / DN. |

The SO header carries the same `branch_code` (`SO.BranchCode`) on a v2 connection when the CRM advertises 2.20
(see `documentation/engineering/autocount-mapping.md` section 8). Stored task header queries move to the new text
through module 0.28.0 / Alembic 0056 (`backfill_header_branch_code`): only a header `query` byte-identical to the
frozen pre-lane preset is rewritten (and gets its `BranchCode -> branch_code` row); a customised one is left alone
with one WARNING naming the task. The rewritten header changes every document's raw-row hash, so each document is
re-staged once. Deploy order: CRM advertising 2.20 first, then this change; otherwise press **Re-push all** on each
company's Sales Order / Invoice / Cash Sale / Credit Note / Debit Note task after the CRM advertises 2.20.

**E-invoice (contract 2.21, EINVOICE-LINK-SS, partner of the CRM's EINVOICE-LINK, sorento-crm #3334).** The
CRM shows the MyInvois e-invoice link on a billing document. Four additive HEADER keys on IV / CS / CN / DN
records, sent ONLY when the CRM advertises contract >= 2.21 (the ingest refuses unknown keys). Below 2.21 the
payload is unchanged. CRM spec of record: `documentation/plans/finance/SS-PATCH-einvoice-link-07dec.md`.

| key | type | source | meaning |
|---|---|---|---|
| `einvoice_link` | string or null, max 500 | `EInvoiceValidationLink` | The MyInvois validation (share) link, trimmed. A bearer link: never logged. The CRM stores it only when it is https on `myinvois.hasil.gov.my` or `preprod.myinvois.hasil.gov.my`. |
| `einvoice_uuid` | string or null, max 64 | `EInvoiceUuid` | The MyInvois document UUID, trimmed. |
| `einvoice_status` | string or null, max 20 | `EInvoiceStatus` | AutoCount's e-invoice status, as text. |
| `einvoice_validated_at` | ISO datetime or null | `EInvoiceValidatedDateTime` | AutoCount wall time sent with `+08:00`, the same convention as `source_modified_at`. |

**Absent vs null.** A key is sent only when the source holds its column: absent = the CRM keeps its stored value,
null = the CRM clears it. So a blank column goes out as null, and a book (or a header table) without the column
sends no key at all. The header query reads each column null-safe (unqualified inside an `OUTER APPLY` re-read
of the document's own header row, falling back to a NULL default row one scope out), so a book on an AutoCount
version without e-invoice keeps syncing; `EInvoiceColumns` (`COL_LENGTH`, comma list) names the columns the
table really has, and the engine sends keys only for those (`einvoice_keys`, minted, never sent). This covers
"CS / CN / DN only where the live table has the columns" per book, with no per-entity preset. A key is held only when
an enabled header row reads a SOURCE column the row returns (a formula-only row on an e-invoice field sends
nothing). An over-long value (link > 500, UUID > 64, status > 20) goes out as null; the document is never refused
for it, and the link is never echoed into an error.

Stored task header queries move to the new text through module 0.34.0 / Alembic 0062
(`backfill_billing_einvoice`): only a header `query` byte-identical to the frozen pre-lane preset is rewritten
(plus one header row per column); a customised one is left alone with one WARNING naming the task. The rewritten
header changes each document's raw-row hash, so each is re-read once; only a document holding e-invoice values
diffs and is pushed. Deploy order: CRM advertising 2.21 first, then this change; otherwise press **Re-push all**
on each company's Invoice / Cash Sale / Credit Note / Debit Note task after the CRM advertises 2.21. The
`billing_documents` door itself stays at 2.6: the e-invoice keys are gated per field, so an older CRM keeps
receiving billing documents.

## 14. ar_outstanding (contract 2.10) and the billing pull

| Call | Slug | Body |
| --- | --- | --- |
| `POST /api/v1/external/ingest/ar_outstanding` (`?dry_run=true` optional) | `finance.billing_documents.edit` | `{"companyCode": "ABC", "records": [...]}` |
| `POST /api/v1/external/read/ar_outstanding` | `finance.billing_documents.view` | `{"companyCode": "ABC", "source_refs": [...]}` |

No deletions door: a debtor with nothing open is pushed with `total_outstanding: 0` and `documents: []`.
`GET /api/v1/external/contract` answers `"version": "2.10"`.

```json
{
  "source_ref": "ABC_DB:debtor:1234",
  "customer_ref": "ABC_DB:1234", "customer_code": "300-X001",
  "as_of": "2026-10-26T09:00:00",
  "total_outstanding": 15230.40,
  "documents": [
    {"source_ref": "ABC_DB:IV:88213", "outstanding": 1100.00, "due_date": "2026-11-25"},
    {"source_ref": "ABC_DB:CN:4410", "outstanding": -200.00, "due_date": null}
  ]
}
```

- `source_ref` `{db}:debtor:{Debtor.AutoKey}`; customer resolved by ref then code; unresolved = `failed`.
- `total_outstanding`: AutoCount's own figure for the debtor in MYR (Q1 (a)); `as_of` -> `customers.ar_as_of`.
- `documents`: every OPEN AR item from an IV, CS, DN (`Outstanding`) or a CN (unapplied
  `NetTotal - KnockOffAmt`, sent negative), keyed by the 2.6 ref. AR entries keyed straight into AR are in
  the total, not in the list. An unlisted stored document with non-zero outstanding is set to 0 (paid); an
  unknown listed ref is skipped (`documents_unknown`).
- Stale guard on `as_of`: older = `unchanged` + `stale_ignored`; identical = `unchanged`.

**14.3 What the shared service adds.** Four SQL presets (IV, CS, CN, DN) on the `_linked_preset` pattern,
`key_columns=("DocKey",)`, watermark `LastModified`, `doc_date_column="DocDate"`, `from_date` 2023-01-01;
billing line cut (keep non-zero `SubTotal`, drop pure text lines); line fingerprint `COUNT(*), SUM(Qty),
SUM(SubTotal), SUM(Tax), MAX(DtlKey), COUNT(FromDocDtlKey)` (+ `SUM(TransferedQty)` on IVDTL / CSDTL) in the
header and the sweep; push IV and CS before CN and DN; reconcile vanishings to `/billing_documents/deletions`.
Line source refs: `FromDocType='SO'` -> `{db}:{SO.DocKey}:{SODTL.DtlKey}`; `'DO'` ->
`{book}:DO:{DocKey}:{DtlKey}` (the DO feed's book); `'IV'` (CN lines) -> `{db}:IV:{DocKey}:{DtlKey}`; NULL
`FromDocDtlKey` -> `from_doc_type` / `from_doc_no`, no ref. AR sweep over `ARInvoice`, `ARDN`, `ARCN` per
`DebtorCode`; per-debtor fingerprint `SUM(Outstanding), COUNT(open), MAX(LastModified)`; hourly plus a daily
full pass. AR row -> billing ref by `SourceType` / `SourceKey` if those columns exist, else `DocNo` +
`DebtorCode` (to confirm on access).

**14.4 Open bills below the start date (SS-OPEN-BELOW-FLOOR).** A billing task's start date (`fromDate`) stays
the floor for every read except one: a reconcile also reads an IV, CS, DN or CN dated before it whose AR item
is open (the 14.3 match, `DocNo` + `DebtorCode`, not cancelled, non-zero), so a 2.10 push can list it. Such a
document is pushed header-only (`lines: []`), so sales history before the start date gains no lines. Once
paid it leaves that scope but stays in AutoCount, so it is never sent to `/deletions`; the next 2.10 push
already sets its outstanding to 0. A debtor's AR snapshot is not re-pushed when only the CRM side changed:
after the first reconcile lands these documents, run Re-push all on the AR Outstanding task once. Off switch:
env `AUTOCOUNT_OPEN_BILLS_BELOW_FLOOR=false`.

## 14a. ar_knockoffs (contract 2.17), beside 2.10

Lane SS-AR-KNOCKOFFS (plan `ss-ar-knockoffs.md`). The CRM copy of record is sorento-crm
`documentation/plans/sales/CONTRACT-ar-knockoffs-feed.md` (PR #3259); if this summary and it differ, the CRM wins.

| Call | Slug | Body |
| --- | --- | --- |
| `POST /api/v1/external/ingest/ar_knockoffs` (`?dry_run=true` optional) | `finance.billing_documents.edit` | `{"companyCode": "ABC", "records": [...]}` |

No read door and no deletions door. `GET /api/v1/external/contract` answers `"version": "2.17"` and lists
`ar_knockoffs` in `entities`; the shared service pushes only when BOTH hold (`ContractVersion(2, 17)` plus the
advertised entity). An older CRM gets nothing: the logging fallback is refused, rows stay STAGED with
`CONTRACT_GATE`.

```json
{
  "source_ref": "ABC_DB:IV:88213",
  "as_of": "2026-10-26T09:00:00+08:00",
  "gross_total": 2000.00,
  "outstanding": 0.00,
  "cancelled": false,
  "knockoffs": [
    {"kind": "payment", "doc_no": "OR-0001", "date": "2026-03-10", "amount": 1200.00},
    {"kind": "credit_note", "doc_no": "CN-0001", "date": "2026-04-15", "amount": 800.00}
  ]
}
```

- One record per `ARInvoice` / `ARDN` row that matches exactly one billing document by `DocNo` + `DebtorCode`
  (one-to-one both ways, the 2.10 rule; an `ARInvoice` that also matches a cash sale is left out). Its
  `source_ref` is that billing document's own 2.6 ref `{db}:{IV|DN}:{DocKey}`. Cash sales never carry
  knock-offs.
- `outstanding` = the AR document's own `Outstanding` (AutoCount's figure, never derived from the list) and
  `cancelled` = its `Cancelled = 'T'` (crew ruling s4, 5 Dec: fully paid = Outstanding 0, because some
  documents settle outside the knock-off tables; 63 of 50910 on the live book). A cancelled AR document is sent,
  flagged, not left out. A NULL `Outstanding` is a named mapping error, never read as paid. Agreed with the CRM
  lane: CRM contract 2.17 revision 2 (sorento-crm #3259) carries both names as sent here.
- `gross_total` = the AR document's `NetTotal`. Revision 2: the CRM no longer reads it (unknown keys are dropped);
  it is still sent for the staging view and the fingerprint. `as_of` = read time in MYT, stamped at mapping time. Money is a
  JSON number; every key is sent every time; `knockoffs: []` when nothing is knocked off.
- `knockoffs[]`: one row per paying document. `payment` = `ARPaymentKnockOff` + `ARPayment`, amount
  `Amount + DiscountAmt` (a settlement discount settles the invoice too); `credit_note` = `ARCNKnockOff` +
  `ARCN`, amount `Amount`. `date` = the PAYING document's own `DocDate`. Rows of one paying document onto one
  AR document are summed; a non-positive sum is dropped. Only `KnockOffDocType` `RI` (ARInvoice) and `RD`
  (ARDN) attach. Cancelled (`Cancelled='T'`) and draft (`DocStatus='D'`) paying documents are left out.
- The CRM derives `paid_on` (revision 2): NULL when `cancelled` or `outstanding` > 0; else the latest
  knock-off date, or with no knock-offs the first `as_of` date it was told Outstanding was 0. The shared service
  never computes it.

**14a.1 What the shared service adds.** One SQL preset (`AR_KNOCKOFFS_PRESET`, read-only SELECTs over the
`sql_db` path, never a write), `key_columns=("DocRef",)` where `DocRef` is `IV:{DocKey}` / `DN:{DocKey}` of
the matched billing document, watermark `LastModified` = the later of the AR document's and its paying
documents' `LastModified`, `doc_date_column="DocDate"`, `from_date` 2026-01-01 (the earliest open target
window; the first run of the task is the one-off history backfill). Fingerprint sweep `COUNT`, `SUM(amount)` (raw
knock-off rows), `MAX(paying LastModified)`, `NetTotal`, `Outstanding`, `Cancelled` per document, so a reversed payment re-sends the shorter list. Pushed
after every billing document (`sweep_order_key` 2), hourly incremental plus the daily reconcile, never on the
seconds-cadence docs queue. Re-sends are safe (same refs, `as_of` stale guard on the CRM).

## 14b. gl_journal_lines (contract 2.19)

Lane SS-GL-JOURNALS (plan `76-autocount-gl-journal-lines-feed.md`). The CRM copy of record is sorento-crm
`documentation/plans/sales/CONTRACT-gl-journal-lines-feed.md` (lane SALES-JOURNALS-TALLY); if this summary and it
differ, the CRM wins. FETCH ONLY (owner 6 Dec): the shared service sends the raw journal lines; totals and
what counts as sales are the CRM's.

| Call | Slug | Body |
| --- | --- | --- |
| `POST /api/v1/external/ingest/gl_journal_lines` (`?dry_run=true` optional) | `finance.billing_documents.edit` | `{"companyCode": "ABC", "records": [...]}` |

No read door and no deletions door. Pushed only when the CRM advertises `"version": "2.19"` or later AND lists
`gl_journal_lines` (`ContractVersion(2, 19)` plus the advertised entity); otherwise rows stay STAGED with
`CONTRACT_GATE`, never the logging fallback.

```json
{
  "source_ref": "ABC_DB:JE:2026-11",
  "period": "2026-11",
  "source_modified_at": "2026-12-04T17:25:00+08:00",
  "lines": [
    {"source_ref": "ABC_DB:JE:9001:1", "journal_no": "JV-00001", "trans_date": "2026-11-30",
     "account_no": "500-0000", "description": "Revenue recognition", "amount": -1000.00}
  ]
}
```

- One record per company-month: every `GLDTL` row with `SourceType = 'JE'` on an account starting `500` or
  `510`, `TransDate` inside the month. A record exists for every month with any posting on those accounts, so a
  month whose journals were all deleted is re-sent with `lines: []`. Accepted risk: a month whose only postings
  on those accounts were journals, all deleted, is not re-sent (invoices post there every month). A line dated
  outside its `period` is a named mapping error here, never pushed.
- At most 5000 lines per record (lane SS-GL-JOURNALS-FEED, plan 80): a month with more is a named mapping error
  on that month only, never split, never pushed; the other months still go. The GL line read is bounded (5001
  rows), so the generic per-document line cap never fails the whole run for this feed.
- Line `source_ref` = `{db}:JE:{GLDTL.SourceKey}:{GLDTL.GLDtlKey}`; `journal_no` = the `JE` header's `DocNo`
  (`JE.DocKey = GLDTL.SourceKey`); `description` = the line's `Description`, else the journal's, cut to 255;
  `account_no` trimmed; `amount` = `HomeCR - HomeDR` to the cent (credit plus).
- `source_modified_at` = the month's latest `JE.LastModified` in MYT (`+08:00`, as 2.6); a month with no
  journal sends the read time.

**14b.1 What the shared service adds.** One SQL preset (`GL_JOURNAL_LINES_PRESET`, read-only), key `Period`
(`YYYY-MM`), watermark `LastModified` = the month's latest journal change (floor 2000-01-01), `doc_date_column`
= the month's first day, `from_date` 2025-11-01 (the contract's resend reaches back to Nov 2025). Fingerprint
sweep `COUNT`, `SUM(HomeCR - HomeDR)`, `MAX(JE.LastModified)` per month, so a deleted journal re-sends its month.
Hourly incremental plus the daily reconcile, never on the seconds-cadence docs queue (it is in
`AR_SNAPSHOT_ENTITY_TYPES`). The account prefixes are the `account_prefixes` header mapping row (default `"500,510"`, editable on the
Mapping tab, applied in Python; the queries carry no account text); the CRM re-checks its own
`sales_account_prefixes`.

**14b.2 A/R credit / debit notes (lane SS-GL-FEED-520, plan 82).** The record also carries the `GLDTL` rows with
`SourceType` `RC` (A/R credit note, `ARCN.DocKey = GLDTL.SourceKey`) and `RD` (A/R debit note, `ARDN`), kept only
on the `note_account_prefixes` accounts (default `"520"` Discount Allowed; never their 500 / 510 rows, which are the
Sales CN / DN returns already sent as documents). Same line shape: `source_ref` `{db}:JE:{SourceKey}:{GLDtlKey}`,
`journal_no` = the note's `DocNo`. The CRM tells a Discount Allowed line by its account (520). The month's
`source_modified_at` is the latest `JE` / `ARCN` / `ARDN` `LastModified`. The JE default `account_prefixes` is
`"500,510,520"` (AutoCount Net Sales sums 500 + 510 + 520 incl. journals).

**14b.3 Debtor and salesperson (lane SALES-CN-AGENT-8DEC, plan 83, contract 2.21).** From a CRM advertising 2.21 a line
may carry `debtor_code` (<= 64) and `agent_code` (<= 100); a journal line carries neither. An A/R credit note line
knocked off against two or more salespeople goes out as one line per salesperson (ref `{ref}:{n}`, amounts summing to
the GL line exactly). Below 2.21 the lines are unchanged.

## 14c. gl_accounts (contract 2.20)

Lane GL-ACCOUNTS-SS (plan `79-autocount-gl-accounts.md`). The CRM copy of record is sorento-crm
`documentation/plans/sales/CONTRACT-gl-accounts-feed.md` (lane GL-ACCOUNTS-CRM); if this summary and it differ,
the CRM wins.

| Call | Slug | Body |
| --- | --- | --- |
| `POST /api/v1/external/ingest/gl_accounts` (`?dry_run=true` optional) | `finance.billing_documents.edit` | `{"companyCode": "ABC", "records": [...]}` |

No read door and no deletions door. Pushed only when the CRM advertises `"version": "2.20"` or later AND lists
`gl_accounts` (`ContractVersion(2, 20)` plus the advertised entity); otherwise the record stays STAGED with
`CONTRACT_GATE` and lands on the first run after the CRM advertises it.

```json
{
  "source_ref": "ABC_DB:GL",
  "source_modified_at": "2026-12-07T10:00:00+08:00",
  "accounts": [
    {"account_no": "500-0000", "name": "SALES", "account_type": "SL", "parent_account_no": null},
    {"account_no": "152-0010", "name": "MERGER DEFICIT", "account_type": "RE", "parent_account_no": "152-0000"}
  ]
}
```

- One record per book = every `GLMast` row (5,000+ accounts on a large book; the CRM accepts up to 20,000).
- `account_no` = `AccNo` trimmed, unique in the record; `name` = `Description` trimmed, cut to 255, the account
  number when blank; `account_type` = the `AccType` code (the `AccType` table is not readable, display only);
  `parent_account_no` = `ParentAccNo` trimmed, blank = `null`. GLMast has no active flag.
- The CRM upserts by (company, `account_no`) and flags an account missing from a later record; the marking of
  which accounts count as sales is CRM-owned and never sent.
- `source_modified_at` = the read time in MYT (GLMast has no change time); the record is re-sent only when the
  chart changes (count + checksum), plus the daily reconcile.

**Step 2 (2.21, not built):** the CRM exposes the accounts it marks (Sales / Sales adjustment / Return) and the
GL journal preset reads them instead of the 500 / 510 prefixes; built only after the CRM page is live.

## 14d. ar_documents (contract 2.26)

Lane AR-DOCS-FEED-SS. The CRM copy stays the contract of record. Values below are made up.

| Call | Slug | Body |
| --- | --- | --- |
| `POST /api/v1/external/ingest/ar_documents` (`?dry_run=true` optional) | `finance.billing_documents.edit` | `{"companyCode": "ABC", "records": [...]}` |

No read door and no deletions door: a cancelled document is resent, flagged. Pushed only when the CRM advertises
`"version": "2.26"` or later AND lists `ar_documents`; otherwise the rows stay STAGED with `CONTRACT_GATE`.

```json
{
  "source_ref": "BOOK:OR:5001", "kind": "receipt", "doc_no": "OR-05001", "doc_date": "2026-11-12",
  "debtor_code": "CUST-001", "description": "Payment", "cancelled": false,
  "debit": 0.00, "credit": 10000.00, "unapplied": 4000.00,
  "source_modified_at": "2026-11-12T09:00:00+08:00", "as_of": "2026-11-12T10:00:00+08:00",
  "payments": [{"line_ref": "50011", "amount": 10000.00, "cheque_no": "000123", "post_dated_on": null,
                "returned_on": null, "returned": false}],
  "matches": [{"line_ref": "9001", "target_ref": "BOOK:IV:88213", "target_kind": "invoice",
               "target_doc_no": "IV-00001", "target_date": "2026-11-12", "target_agent_code": "AGENT1",
               "matched_on": "2026-11-12", "cash": 6000.00, "discount": 0.00}]
}
```

- `kind`: `invoice`, `debit_note`, `credit_note`, `receipt`, `refund`, `contra`. Ref codes: `IV`, `CS`, `DN`, `CN` = the
  billing document's own ref; `RI`, `RD`, `RC` = the receivable key of one with no billing document; `OR`, `RF`, `CT`.
- `matches` is the whole list each time and replaces the stored one. `cash` and `discount` are two figures, never added.
- `target_agent_code` is the salesperson on the paid document, never the customer's.
- A match AutoCount holds with no amount is sent with `cash` 0, as in `ar_knockoffs`.
- `post_dated_on` is always `null`: AutoCount keeps no such date.
- Scope: every document from 1 July 2024, plus the older ones still open that day; an older one already
  sent is sent again when it closes. Receipts and refunds go first.

## 14e. receivable_accounts and receivable_syncs (contract 2.27)

Lane SS-RECEIVABLE-FEED. The CRM copy (`CONTRACT-receivable-accounts-feed.md`) stays the contract of record. Made-up values.

| Call | Body |
| --- | --- |
| `POST /api/v1/external/ingest/receivable_accounts` (`?dry_run=true` optional) | `{"companyCode": "ABC", "records": [...]}`, at most 50 |
| `POST /api/v1/external/ingest/receivable_syncs` | one record `{"source_ref": "BOOK:receivables", "as_of": "...", "accounts_sent": 3}` |

Pushed only when the CRM answers 2.27 or later AND lists `receivable_accounts`; otherwise the rows stay STAGED.

```json
{
  "source_ref": "BOOK:debtor:77", "customer_code": "CUST-001", "as_of": "2026-11-12T02:00:00+00:00",
  "start_date": "2024-07-01", "opening_balance": "0.00",
  "header": {"name": "EXAMPLE 77", "address_lines": ["No 8"], "terms": "30 Days", "statement_type": "B", "aging_on": "I",
             "currency_code": "MYR"},
  "documents": [{"type": "RP", "key": "2001", "number": "OR-1", "date": "2026-11-12", "description": "Payment",
                 "amount": "1200.00", "currency_code": "MYR", "cheque_numbers": ["000123"], "returned_cheques": [],
                 "refund_amount": "0.00"}],
  "matches": [{"paying_type": "RP", "paying_key": "2001", "target_type": "RI", "target_key": "1001", "amount": "1150.00",
               "discount": "50.00", "paying_date": "2026-11-12", "target_date": "2026-11-03", "target_number": "IV-1",
               "target_salesperson_code": "AGENT1"}]
}
```

- The whole account each time. `opening_balance` equals the older documents listed, signed (`RI` `RD` `RF` plus).
- The customer's post code is the last of `address_lines`, unless a line already has it. No field of its own.
- Failed, cut short or still waiting accounts: no `receivable_syncs` record in that run.

### Read door: `POST /api/v1/autocount/debtor-statements/read`

`X-API-Key` of the pull gateway. Body `{"companyCode": "ABC", "debtorCodes": ["CUST-001"], "statementDate": "2026-11-30"}`, 1 to 20
codes. Answer: `contractVersion`, `companyCode` (of the book read), `statementDate`, `readAt`, `debtors[]` with `debtorCode`,
`found`, `header`, `documents`, `matches`: the same items in camelCase, without the opening balance and the two paid-document extras,
amounts as they stand. Receipts have no upper day.

| Status | Code |
| --- | --- |
| 422 | `VALIDATION`; `UNREADABLE_DOCUMENT` (no partial list) |
| 409 | `NOT_CONFIGURED`: no Receivable accounts task on a database for this company |
| 413 | `ROW_LIMIT`: over 20,000 rows |
| 503 | `SOURCE_TIMEOUT` (20 s) or `SOURCE_UNREACHABLE` |

## REF (schema reference, summary of what the presets rely on)

Header -> field: `DocNo` doc_no; `DocDate` doc_date; `Debtor.AutoKey` via `AccNo` customer_ref, `DebtorCode`,
`DebtorName`; `SalesAgent` agent_code; `CurrencyCode`, `CurrencyRate`; `TotalExTax` net_total; `Tax`
tax_total; `NetTotal` total (NOT `FinalTotal`); `LocalNetTotal - LocalTax` local_net_total [?];
`Cancelled='T'` cancelled else posted; `LastModified` source_modified_at (server local time); `Ref`,
`Description`; CN/DN `OurInvoiceNo` (first entry of a comma list) against_doc_no.

Line -> field: `Seq` line_number; `Item.AutoKey` via `ItemCode` product_ref (NULL on charge/discount/text
lines); `Description`, `UOM`, `Qty`, `UnitPrice`; `DiscountAmt` discount_amount; `SubTotalExTax`
net_amount; `TaxCode`, `TaxRate`, `Tax`; `SubTotal` line_total (includes tax); `FromDocType`, `FromDocNo`,
`FromDocDtlKey`. Billing line cut: keep any line whose `SubTotal` is non-zero; drop pure text lines
(`SubTotal` NULL/0 and `Qty` NULL); package parent/child must not double count.

AR: `ARInvoice` (one per IV and CS, plus hand-keyed) `DocKey, DocNo, DebtorCode, DocDate, DueDate,
Outstanding, Cancelled, LastModified, NetTotal, CurrencyCode`; `ARDN` `..., DueDate, NetTotal, Outstanding,
LastModified`; `ARCN` `..., NetTotal, KnockOffAmt, LastModified` (unapplied = `NetTotal - KnockOffAmt`). Most
AR columns are [C-3p]/[I]: nothing was run against the billing or AR tables yet (access after 25 Oct).
