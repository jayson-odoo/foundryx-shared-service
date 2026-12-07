# 78 - AutoCount GL accounts master (lane GL-ACCOUNTS-SS, size M)

Status: Plan (behaviour card, awaiting owner / crew answers). Pairs with lane GL-ACCOUNTS-CRM (sorento-crm).
Owner 7 Dec: "the shared service should have an entity for GL because there's a GL table ... then the CRM
should have a GL page also, and then I can configure there". Not urgent; quality over speed.

## Why

The GL journal preset (`presets.py` `_GL_ACCOUNTS`, plan 76) hard-codes the sales / return accounts as
`AccNo LIKE '500%' OR AccNo LIKE '510%'`, and the CRM mirrors the same idea in `companies.sales_account_prefixes`
(`{500,510}`). Nobody holds a copy of the chart of accounts, so nobody can pick accounts by name. This lane adds the
missing master; a later step lets the journal feed read the accounts the CRM marks, instead of the prefixes.

## Who does what

- Operator (Shared Service): on each AutoCount company, "Add entity" -> GL account. Source, Mapping, Schedule,
  Review & Activate, Runs: exactly the Invoice / Debtor task tabs. Nothing to type: the preset fills the query and
  the mapping.
- Owner (CRM, lane GL-ACCOUNTS-CRM): opens the new GL page, sees every company's chart of accounts, ticks which
  accounts are Sales / Sales adjustment / Return.

## Behaviour

1. New entity `gl_account`, a SQL-source MASTER (header query only, no lines), the same shape as the existing SQL
   masters (`sql_source/source.py` non-document path). One preset `GL_ACCOUNT_PRESET`, read-only `SELECT` on the
   AutoCount chart of accounts (`GLMast`, joined to `AccType` for the type name). No write to AutoCount, ever.
2. Fields pushed per account (proposed, to verify on db3, see Q1):

   | CRM field | AutoCount | Note |
   | --- | --- | --- |
   | `source_ref` | `{db}:{AccNo}` | key |
   | `account_no` | `GLMast.AccNo` | trimmed, required |
   | `name` | `GLMast.Description` | falls back to the account no when blank |
   | `name_2` | `GLMast.Desc2` | second description, may be blank |
   | `account_type` | `GLMast.AccType` | code, e.g. SL / SA / CS / CL |
   | `account_type_name` | `AccType.Description` | plain words for the CRM page |
   | `special_type` | `GLMast.SpecialAccType` | blank for most rows |
   | `parent_account_no` | `GLMast.ParentAccNo` | blank for a top-level account |
   | `is_active` | listed = active | AutoCount keeps no active flag on the account (to verify, Q1) |

3. Full list every run (the chart is small, a few hundred rows); changed-only staging means an unchanged account is
   never re-pushed. An account deleted in AutoCount is staged as a delete and pushed to the CRM's deletions door;
   the CRM deactivates (never hard deletes), like item class / brand.
4. Contract: new door `POST /api/v1/external/ingest/gl_accounts` (+ `/deletions`), gated on the CRM advertising
   contract >= 2.21 and listing `gl_accounts`. A CRM below that: rows stay STAGED with `CONTRACT_GATE` (never the
   logging fallback), exactly as `item_class` (plan 37 D3).
5. Schedule: default daily (the chart rarely changes), operator-editable on the Schedule tab; Run now works.
6. The GL journal preset is NOT touched in this lane (owner rule: keep the tally of #3281 intact until the CRM page
   is live and accounts are ticked). The second step is planned below, built only after that.

## Step 2 (planned, not built here): journal feed reads the CRM's ticked accounts

Contract 2.22 (proposed): the CRM exposes `GET /api/v1/external/gl_accounts/selection?companyCode=X` ->
`{"sales": ["500-0000", ...], "sales_adjustment": [...], "return": [...]}`. Before each journal run the shared
service reads that list and binds it into the preset's account filter (`g.AccNo IN :accounts`, a parameter list,
never string-built SQL). Rules:
- CRM below 2.22, or the call fails: keep the last good list; if there was never one, fall back to the preset's
  current 500 / 510 filter, so the tally never goes blank.
- The selection changing (an account added) re-sends every month from `from_date` (the fingerprint includes the
  account list hash).
- An empty selection = the company has no sales accounts ticked yet = keep the 500 / 510 fallback, and the task
  shows a one-line notice "No sales accounts chosen in the CRM yet".

## Questions (with recommendations)

- **Q1 (data request)**: confirm on hapi db3 the real `GLMast` columns and types (`AccNo`, `ParentAccNo`,
  `Description`, `Desc2`, `AccType`, `SpecialAccType`, any active / inactive flag, any `LastModified`) and the
  `AccType` table (code + description), plus 3-5 real account rows incl. one 500 and one 510 account.
  Recommendation: use whatever exists; if there is no active flag, "listed = active".
- **Q2 Source**: SQL preset (direct read-only, as the GL journal / billing feeds) or the wrapper REST API?
  Recommendation: SQL, because the GL journal feed already reads db3 by SQL and there is no known wrapper endpoint
  for the chart of accounts.
- **Q3 Which accounts**: all accounts, or only posting (leaf) accounts? Recommendation: all, with
  `parent_account_no`, so the CRM page can show the tree and the owner can tick a parent; the CRM decides.
- **Q4 Contract version**: 2.21 for the master, 2.22 for the selection read-back. Recommendation: two bumps so the
  master can ship and be used before step 2 exists. Agree numbers with GL-ACCOUNTS-CRM.
- **Q5 Schedule default**: daily. Recommendation: daily, the chart rarely changes, Run now covers the rest.

## Build (reuse map, no new framework)

- `canonical/masters.py`: `ENTITY_GL_ACCOUNT = "gl_account"`, `CanonicalGlAccount(CanonicalMaster)` (caps agreed with
  the CRM), joins `MASTER_ENTITIES`; deletions allowed (not in `NO_DELETION_ENTITY_TYPES`).
- `sinks_sorento.py`: `_ENTITY_PATH[gl_account] = "gl_accounts"`, `CONTRACT_GATED_ENTITIES` row
  `(2.21, "gl_accounts")`, joins `PUSH_REFUSES_LOGGING_FALLBACK` (full list, no watermark: the item class reason).
- `mapping.py`: `GL_ACCOUNT_PROFILE` in `ENTITY_PROFILES` (company-qualified `{db}:{AccNo}` ref, like warehouse).
- `presets.py`: SQL masters have no preset today (the DB-source masters are mapped by hand). Add a small
  `SQL_MASTER_PRESETS` registry (header query + key + rows, no line query), served by the SAME
  `list_mapping_presets` "Use preset" door and `resolve_preset_rows` reset, and seeded by the SAME seed-if-absent
  first clean save (`etl_service` save path, next to `seed_document_mapping`). FE: the Query tab's preset picker
  (`useAutocountMappingPresets`, today documents-only) also asks for `gl_account`.
- FE: entity type in the Add-entity list and the contract-gate banner label ("GL accounts"); mock fixtures.
- No migration, no backfill (new entity, no existing rows/tasks), no new permission (existing sync perms).

## Tests (red first, after answers)

`service_backend/tests/test_autocount_gl_account_master.py`: preset query is SELECT-only and master-shaped; mapping
of recorded db3 rows (name fallback, trim, type name); sink payload keys; ingest path `gl_accounts`; contract gate
(2.20 shut, 2.21 without `gl_accounts` shut, 2.21 with it open, refuse-not-log); vanished account staged as a delete.
Parity pins moved (`test_autocount_entity_parity.py`, FE `autocount-meta`). Journal preset untouched (pinned by its
existing tests).
