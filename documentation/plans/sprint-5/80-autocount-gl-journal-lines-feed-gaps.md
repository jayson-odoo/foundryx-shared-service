# 80 - GL journal lines feed: contract 2.19 gap close (lane SS-GL-JOURNALS-FEED)

Status: Build. Builds on plan 76 (lane SS-GL-JOURNALS, #402, merged), which already ships the read-only preset over
`GLDTL` (`SourceType = 'JE'`, accounts starting 500 / 510, `TransDate` in the month), the mapping row, the canonical
record (`amount = HomeCR - HomeDR`, credit plus) and the 2.19 minimum-contract gate. This lane closes what the
contract asks and #402 does not.

## 1. The 5000-line cap per record (contract section 2)

- `GL_JOURNAL_MAX_LINES = 5000` (`canonical/documents.py`). A month with more lines is refused as a named mapping
  error on that month only ("the month YYYY-MM has N journal lines, over the 5000 per record the CRM accepts; this
  month is refused (a month is never split)"). The other months of the run map and push as normal. Exactly 5000 is
  sent. A refused month stays in the run's errors until it fits; tell the CRM lane if a month ever trips it.
- The generic per-document line cap (`MAX_DOCUMENT_LINES_PER_HEADER`, which fails the WHOLE run) is not applied
  to `gl_journal_lines`: the GL line read is bounded instead (`fetchmany(5001)`, the rest discarded), so one big
  month can never stop the other months.

## 2. Resend Sep, Oct, Nov 2026 and Nov 2025 on both books

The feed's task is per company: add it once on each book (Sorento and Mocha). Then, on each book:

1. AutoCount > Companies > the book > entity "GL journal lines" > Schedule tab: `From date` stays `2025-11-01`
   (the preset default; it must be on or before 2025-11-01 so Nov 2025 is read).
2. Activate tab: "Re-push all" (API: `POST /autocount/companies/{company_id}/entities/gl_journal_lines/etl-task/repush`,
   permission `autocount.companies.manage`). This invalidates the task's change tracking; the next reconcile
   re-reads every month from `From date` and pushes each as a whole-month record, the four target months included.
   The CRM replaces each month, so re-sending the months in between is harmless.
3. Optional, to go now instead of at the next sweep: "Run now" (`POST .../etl-task/run`, `autocount.sync.run`).
4. Do steps 2-3 for `invoice`, `cash_sale`, `credit_note` and `debit_note` on both books in the same window, so the
   ss#384 `account_no` resend lands together with the journals.

Precondition: the CRM's `GET /api/v1/external/contract` answers 2.19 or later and lists `gl_journal_lines`;
otherwise the months stay staged (`CONTRACT_GATE`) and go out by themselves on the first run after the CRM upgrades.

## 3. GLDTL columns

Beyond `AccNo`, `TransDate`, `SourceType`, `HomeDR`, `HomeCR` the preset reads `GLDTL.GLDtlKey`, `GLDTL.SourceKey`,
`GLDTL.Description` and the `JE` header's `DocKey`, `DocNo`, `Description`, `LastModified` (confirmed by crew on the
live book, plan 76). This sandbox has no route to the test book (db3); the read-only check there is a crew step.
