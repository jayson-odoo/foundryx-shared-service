# 81 - GL journal lines feed, part B: account prefixes as a mapping row (lane SS-GL-JOURNALS-FEED)

Status: Build. Follows plan 80 (part A, #408). Crew ruling 7 Dec (answer to the part B ask): move the sales and
return account prefixes (default 500, 510) out of the preset query text into a mapping row the operator edits on
the task. Additive, clear of #407, minimal, no extra options.

Owner rulings that bind this change:
- 7 Dec ~12:4x: the sales figure = NET sales = account 500 minus 510 returns, hand journals included.
- 7 Dec ~11:5x: account 500-1000 (cash sales) counts as Sales. The default prefix `500` keeps matching it
  (a prefix match, `500-1000` starts with `500`). The net figure must not move on ship.

## Design

1. **Mapping row.** One header row on the `gl_journal_lines` task: canonical field `account_prefixes`, transform
   `string`, a constant formula `"500,510"` (the operator edits the text on the Mapping tab). Not on the wire.
2. **Record.** `CanonicalGlJournalLines` keeps only the lines whose `account_no` starts with one of the
   comma-separated prefixes (trimmed, blanks dropped). The 5000-line cap (part A) counts the kept lines. A blank
   or missing row is a named mapping error for the month (never "send every account").
3. **Queries.** The three preset queries lose the account text: the line query reads every `JE` line of the
   month; the month list and the fingerprint aggregates read the `JE` rows of each month. The bounded GL line read
   is raised to a raw ceiling (`GL_JOURNAL_MAX_RAW_LINES`) so a month with many non-sales journal lines still maps;
   over the raw ceiling the month is refused by name, the rest of the run continues.
4. **Existing tasks (backfill).** Module version bump + one Alembic data migration (`backfill.py`, the ss#384
   shape): a stored GL query byte-identical to the frozen part-A preset text is rewritten to the new text and the
   `account_prefixes` row is added (`"500,510"`); a customised query is left untouched with one WARNING naming the
   task. `update_tenant` runs the same pass per tenant.

## Acceptance (tests, red first)

- Default row `"500,510"`: lines on 500-0000, 500-1000 and 510-0000 are kept; a line on 400-0000 is dropped. Plain
  prefix matching, as the CRM's own `sales_account_prefixes` check.
- Net unchanged: for a fixed fake month the sum of kept amounts equals the part-A query's sum (500 minus 510).
- An edited row `"500"` drops 510 lines; a blank row is a named error.
- The cap counts kept lines; raw lines over the raw ceiling refuse that month only.
- The three queries carry no account text; still read-only and guard-clean.
- Backfill: a stock stored task is rewritten + gets the row; a customised one is left alone with one warning;
  idempotent on a second run.

## Review notes (accepted)

- N1: line mapping runs before the prefix filter, so a malformed non-sales JE line (for example a JE `GLDTL` row with no JE header) fails that month by name.
- N2: the fingerprint amount now sums every JE line (about 0); the count and the latest change still catch edits.
- N3: staged `raw_json` holds every JE line of the month (watch the table size).
- N4: deploy window: new code before 0058 gives named FAILED rows that retry; old code after 0058 sends every JE account and the CRM re-checks its own prefixes.
- N7: every month re-sends once after the deploy, idempotent at the CRM.

## Prod fix 7 Dec

The line query bound `CAST(CONCAT(:doc_key, '-01') AS date)`; Test line query and the Source-tab Save bind a NULL key, which SQL Server refuses with error 241. Both month bounds are now `TRY_CONVERT(date, CONCAT(:doc_key, '-01'), 23)` (NULL bounds, no rows). Module 0.31.0, Alembic 0059 rewrites stock stored line queries; a customised one is left with one WARNING.

## Prod fix 2, 7 Dec

`TRY_CONVERT` raised SQL Server error 195 (not a recognized built-in function name) on an AutoCount database below compatibility level 110, so Test line query and the GL runs failed. Both month bounds are now `CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END`: a NULL key never reaches the CAST, and a `YYYY-MM` key gives the original bounds. Module 0.32.0, Alembic 0060 rewrites only stored line queries still equal to the 0059 text; a hand-edited one is left with one WARNING. A guard test keeps `TRY_` functions, `FORMAT` and `IIF` out of the GL line query.
