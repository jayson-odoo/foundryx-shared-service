# 76 - AutoCount GL journal lines feed (SS half of contract 2.19)

Status: Build. Lane SS-GL-JOURNALS. Contract of record: the CRM copy,
`documentation/plans/sales/CONTRACT-gl-journal-lines-feed.md` (sorento-crm, SALES-JOURNALS-TALLY).

Scope (owner 6 Dec): FETCH ONLY. Read AutoCount `GLDTL` rows with `SourceType = 'JE'` on the sales and
return accounts (prefixes 500, 510) read-only, one record per company-month, and push them raw to the CRM
door `POST /api/v1/external/ingest/gl_journal_lines`. No totals and no include/exclude rules in the shared
service: the CRM decides what counts.

Wire: see contract section 2. Sent only when the CRM advertises contract >= 2.19.

Live schema (crew, 6 Dec, live SRT book): `GLDTL.GLDtlKey`/`SourceKey` bigint, `Description` nvarchar(100);
every `JE` GL row joins `JE.DocKey = GLDTL.SourceKey`; `JE.DocNo` nvarchar(50); cancelled journals keep no GL
rows, so no cancelled filter is needed.

Review (accepted, documented): (1) a month whose only 500 / 510 postings were journals, all deleted, drops out
of the month list and is not re-sent empty; invoices post to those accounts every month. (2) after a deletion
`source_modified_at` can move back to an earlier journal's change; harmless while the CRM replaces the whole month.
(3) the header month list scans the 500 / 510 GL rows each run (hourly, like `ar_knockoffs`).

Summary: `32-autocount-billing-feed-contract.md` section 14b; engineering note in
`documentation/engineering/autocount-doc-feeds.md`.

