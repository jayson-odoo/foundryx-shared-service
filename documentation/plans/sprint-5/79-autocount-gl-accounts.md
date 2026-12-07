# 79 - AutoCount GL accounts feed (lane GL-ACCOUNTS-SS, size M)

Status: Build. Pairs with lane GL-ACCOUNTS-CRM (sorento-crm PR #3321, `CONTRACT-gl-accounts-feed.md`, the
contract of record). Owner 7 Dec: "the shared service should have an entity for GL because there's a GL table
... then the CRM should have a GL page also, and then I can configure there". Not urgent; quality over speed.
Contract summary here: `32-autocount-billing-feed-contract.md` section 14c. Engineering note:
`documentation/engineering/autocount-doc-feeds.md` (GL accounts).

## Why

The GL journal preset (`presets.py` `_GL_ACCOUNTS`, plan 76) hard-codes the sales / return accounts as
`AccNo LIKE '500%' OR AccNo LIKE '510%'`, and the CRM mirrors it in `companies.sales_account_prefixes`. Nobody
holds a copy of the chart of accounts, so nobody can pick accounts by name. This lane adds the chart feed; step 2
(below) lets the journal feed read the accounts the CRM marks.

## Who does what

- Operator (Shared Service): on each AutoCount DB company, "Add entity" -> GL accounts, "Use preset" fills the
  queries and mapping; Schedule, Review & Activate, Runs as every other feed.
- Owner (CRM, lane GL-ACCOUNTS-CRM): the GL page lists each company's chart and marks Sales / Sales adjustment /
  Return. The marking stays in the CRM and is never sent by this feed.

## Behaviour (agreed with GL-ACCOUNTS-CRM through crew, 7 Dec)

1. Entity `gl_accounts`, a SQL feed shaped like `gl_journal_lines`: ONE record per book (`{db}:GL`) carrying the
   WHOLE chart as `accounts[]`. Read-only SELECT on `GLMast` only; never a write.
2. Per account (live `GLMast` schema, crew 7 Dec): `account_no` = `AccNo` trimmed (unique in the record),
   `name` = `Description` (account no when blank, cut to 255), `account_type` = `AccType` code (the `AccType`
   table is not readable by the read-only login), `parent_account_no` = `ParentAccNo` (blank = null).
   GLMast has no active flag and no `LastModified`.
3. Change detection: the watermark is a constant floor, so the incremental pass never re-reads the header after
   the first run; a change is caught by the fingerprint sweep (`COUNT` + `CHECKSUM_AGG(BINARY_CHECKSUM)` over the
   four sent columns, every run once its interval passes) and by the daily reconcile (the same aggregates in the
   header move its row hash). BINARY_CHECKSUM so a case-only rename counts on a case-insensitive book.
   `source_modified_at` = read time (MYT).
4. Gate: contract 2.20 AND `gl_accounts` advertised; below it the record stays STAGED (`CONTRACT_GATE`, never
   the logging fallback) and lands on the first run after the CRM advertises it. No deletions door: the CRM
   flags an account missing from a later record.
5. Size: ~5,900 accounts on the largest book, ~3,100 on the other; the CRM raised its cap to 20,000. The SQL
   source's per-document line cap (5,000) gets a per-entity override: 20,000 for `gl_accounts`
   (`sql_source/source.py` `DOCUMENT_LINE_CAP_OVERRIDES`), also enforced on Simulate.
6. The GL journal preset's 500 / 510 filter is NOT touched (owner rule: keep the #3281 tally intact until the CRM
   page is live and accounts are marked). Pinned by `test_the_gl_journal_filter_is_untouched`.

## Step 2 (planned, not built here): journal feed reads the CRM's marked accounts

Contract 2.21 (CRM lane adds it after the page is live): the CRM exposes the marked accounts per company. Before
each journal run the shared service reads that list and binds it into the preset's account filter as a parameter
list (never string-built SQL). CRM below 2.21, a failed call, or an empty selection keeps the current 500 / 510
filter, so the tally never goes blank; a changed selection re-sends the months from `from_date`.

## Decisions

- Q1 schema: crew data reply 7 Dec (above). Q2 source: SQL preset on `GLMast`. Q3: all accounts with parent.
- Q4 version: 2.20 per the CRM draft. Note: the SS already uses 2.20 for DELIVERY-BRANCH (#405); the entity-name
  gate keeps `gl_accounts` shut on any CRM not listing it, so sharing the number is safe; if the CRM moves it,
  `GL_ACCOUNTS_CONTRACT_VERSION` is the one constant to change.
- Q5 schedule: hourly run (fingerprint sweep) + daily reconcile, operator-editable.
- Step 2 is backlog BL-SS-382.
- No migration, no backfill (new entity, no rows or tasks), no new permission (existing sync permissions).

## Reuse

`gl_journal_lines` end to end: `DocumentPreset` + `DOCUMENT_PRESETS` (Use preset, seeding, reset),
`EntityProfile.line_ref_marker`, `flat_source_ref`, `CONTRACT_GATED_ENTITIES`, `PUSH_REFUSES_LOGGING_FALLBACK`,
`NO_DELETION_ENTITY_TYPES`, `AR_SNAPSHOT_ENTITY_TYPES`, `_AR_NO_MODIFIED` floor, `LineCount` guard,
`fetch_fingerprints`. FE: the entity lists / label / schedule cadence exclusions the journal feed added.

## Tests

`service_backend/tests/test_autocount_gl_accounts.py` (39): gate, registration, scheduling, identity, SQL shape
(read only, GLMast only, no AccType), mapping to the exact contract record, wire keys, duplicate / caps errors,
staged round trip, sink door, refuse-not-log, journal filter untouched. Pins moved: entity parity, document
mapping count, AR snapshot set, FE add-entity counts and autocount-meta list.
