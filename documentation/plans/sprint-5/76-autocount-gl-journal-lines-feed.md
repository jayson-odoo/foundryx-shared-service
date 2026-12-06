# 76 - AutoCount GL journal lines feed (SS half of contract 2.19)

Status: Build. Lane SS-GL-JOURNALS. Contract of record: the CRM copy,
`documentation/plans/sales/CONTRACT-gl-journal-lines-feed.md` (sorento-crm, SALES-JOURNALS-TALLY).

Scope (owner 6 Dec): FETCH ONLY. Read AutoCount `GLDTL` rows with `SourceType = 'JE'` on the sales and
return accounts (prefixes 500, 510) read-only, one record per company-month, and push them raw to the CRM
door `POST /api/v1/external/ingest/gl_journal_lines`. No totals and no include/exclude rules in the shared
service: the CRM decides what counts.

Wire: see contract section 2. Sent only when the CRM advertises contract >= 2.19.
