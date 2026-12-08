# 82 - GL journal lines feed carries Discount Allowed (520) from A/R credit / debit notes (lane SS-GL-FEED-520)

Status: Build. Follows plans 76 / 80 / 81 (contract 2.19).

## Why

AutoCount posts `520-0000 Discount Allowed` only on standalone A/R credit notes (`GLDTL.SourceType = 'RC'`,
`SourceKey` = `ARCN.DocKey`); an A/R debit note posts as `RD` (`ARDN.DocKey`). The `gl_journal_lines` feed read
`SourceType = 'JE'` only, and the sales document presets read Sales CN (`CN`/`CNDTL`) only, so no 520 posting ever
reached the CRM. Sorento Nov 2026: CRM headline 11,532,120.28 vs AutoCount Net Sales 11,180,440.83, gap
351,679.45 = the month's 520 RC/RD postings exactly (Sep 386,249.16, Oct 341,731.55; Mocha Nov 137,538.98).

## Design (option A)

1. **Queries.** The line query reads `GLDTL` rows with `SourceType` `JE`, `RC` or `RD` of the month, plus the row's
   `SourceType`. `journal_no` = the JE / ARCN / ARDN header's `DocNo` (joined per source type). The month header
   and the fingerprint aggregates count the same three source types, and the watermark is the latest
   `LastModified` of the month's JE / ARCN / ARDN headers, so a new, edited or deleted A/R note re-sends its month.
   Line `source_ref` keeps its shape `{SourceKey}:{GLDtlKey}` (GLDtlKey is the GLDTL key, unique across source
   types); JE refs are byte-identical to today's.
2. **Two account rows, per source.** JE lines keep the existing `account_prefixes` row (default `500,510`,
   unchanged). A/R note lines (`RC`, `RD`) keep only the new `note_account_prefixes` header row (default `520`).
   Never 500 / 510 note rows: those are the Sales CN / DN postings the CRM already counts from the documents (a
   double count). A note line with the row blank or missing is a named mapping error for that month.
3. **Line field.** New internal line field `source_type` (mapping row `SourceType`), never on the wire. A line
   without it reads as `JE` (staged rows and customised queries from before this change keep working).
4. **Wire unchanged.** Same contract 2.19 shape. The CRM tells the discount line by its account (520 = Discount
   allowed) and counts it under its own 500+510+520 rule (#3333), shown as its own "Discount allowed" line.
5. **Existing tasks (backfill).** Module 0.33.0 + Alembic 0061: the three stored queries are rewritten onto the
   new preset only when all three equal the stock 0060-era texts; the `note_account_prefixes` header row and the
   `source_type` line row are added to every task. A customised task keeps its queries (one WARNING).
   `update_tenant` runs the same pass.

## Acceptance (tests, red first)

- A month with a JE line on 500, an RC line on 520, an RC line on 500, an RC line on 510 and an RD line on 520:
  the record keeps JE 500 + RC 520 + RD 520 only; the amounts sum to the AutoCount net figure.
- A note line with a blank / missing `note_account_prefixes` row is a named error; a JE-only month without the row
  still maps (staged rows from before the deploy).
- A line with no `source_type` is treated as JE.
- `source_type` is never on the wire.
- The queries read `SourceType` JE / RC / RD, join ARCN / ARDN for `DocNo` and `LastModified`, carry no account
  text, no `TRY_` / `FORMAT` / `IIF`, and stay read-only.
- Backfill: stock task rewritten + both rows added; customised task left with one warning + rows added;
  idempotent.

## Risks (accepted)

- If a Sales CN line ever posts to 520, it is counted from the CN document AND from its RC GL row. Live Nov data:
  zero Sales CN lines on 520.
- The raw line read now includes every A/R note GL row of the month (debtor control, tax) before the Python filter;
  well under the 50000 raw ceiling (Sorento Nov ~500 A/R CNs).
- Every month re-sends once after the deploy (idempotent at the CRM). Sep-Nov resend for both books: run the
  task's reconcile (or move `from_date`) after deploy.

## Review notes (accepted)

- R1: a line with no `source_type` reads as JE. If an operator disables the `source_type` line row, or hand-edits a
  query to read RC / RD rows without selecting `SourceType`, the notes' 500 / 510 rows would be kept (double count).
  Not guarded in code: failing every line without `source_type` would break customised JE-only tasks that never read
  notes. The 0061 WARNING tells a customised task to select `g.SourceType AS SourceType`. A mapping-save guard is a
  possible follow-up.
- R2: a note line's description falls back to the JE header only (a blank GLDTL description sends null). `ARCN` /
  `ARDN` `Description` is not read because the read-only login's column grants on those tables are unverified.
- R3: every A/R note GL row (debtor control, tax) counts toward the 50000 raw-line ceiling before the filter.
