# AutoCount mapping: presets, "Reset to preset", formula variables

Scope: the `autocount` module's field-mapping surface - what a preset is, how a mapping gets
seeded, how an operator re-adopts an improved preset, which variables the formula builder
offers, and the Enabled flag. Engine-wide rules (layering, tenancy, Resource shell) are in
`AGENTS.md` and `PRINCIPLES.md`; the per-slice contracts are the sprint plans
(`documentation/plans/sprint-4/22-*`, `sprint-5/01-*`, `02-*`, `08-*`, `10-*`, `12-*`).

Code: `service_backend/modules/autocount/presets.py`,
`services/company_service.py`, `routers/companies.py`;
`service_frontend/app/(protected)/autocount/companies/[id]/entities/[entityType]/mapping/`.

## 1. Presets and first-save seeding

A **preset** is a registered list of `PresetField`s (source column, canonical Sorento field,
transform, optional formula, `required`, `enabled`) for one (entity, source type). There are
exactly three registries and `resolve_preset_rows(config)` is the ONE function that picks between
them:

| Task | Registry | Entities |
|---|---|---|
| `source_impl == autocount_http` | `HTTP_PRESETS[entity].rows` | product, customer, warehouse, product_category, brand, item_class, payment_term, unit_of_measure, stock_balance, branch |
| a `sql_database` task of a flat master | `SQL_MASTER_PRESETS[entity].rows` | external_user (AutoCount `Users`; `is_plain_users_query` refuses any query but a plain read of its six columns) |
| anything else (a `sql_database` task) | `DOCUMENT_PRESETS[entity].header` | sales_order, purchase_order, shipping_order - **header scope only** |

Anything else answers `None`. Deliberately NOT a preset: `company_service`'s own
`DEFAULT_MAPPINGS` starter rows for a legacy `autocount_read` company - they have no registry
entry, so such a task reads `hasPreset=false` and a hand-posted reset 422s. That is the safe
direction.

Seeding is **seed-if-absent and one-shot**: `seed_http_preset_mapping` / `seed_sql_master_mapping` / `seed_document_mapping`
run on the first clean save of an EMPTY mapping (a document also needs a successful header
preview, so the rows never reference a query that has not proven it runs). A preset row whose
source column is not in `available_columns` is created `is_enabled=false`, never omitted.

`plan_rows(...)` is the pure row planner split out of `_seed_rows`, so the seed, the reset
preview and the reset apply cannot drift: one enable rule, one `is_required` rule, one place.

**`is_required` comes from the mapping CATALOG, not from `PresetField.required`**
(`planned_is_required`, falling back to the preset flag only when the catalog has no entry for
that entity/scope). This is what `replace_mapping` already wrote on every ordinary Save, so
seed == save == reset; before it, a plain Save silently rewrote the flag and the reset preview
reported phantom `changed` rows forever.

**The line-fingerprint sweep query is not an editor field** (plan 36). A Save that sends no
`fingerprintQuery`, or null / blank (the editor only echoes back what it loaded), keeps the stored one;
a document task with none stored takes its entity preset's sweep query, company database
substituted - the same policy as `backfill_document_fingerprint_queries`. Any change of the sweep
text clears the task's `ac_doc_fingerprint` rows so the next sweep re-seeds instead of staging the
whole window. Before plan 36 every Source-tab Save stored `None`, so a
UI-made task had no sweep and line-only edits / AR knock-offs waited for the daily reconcile.

## 2. "Reset to preset"

`POST /autocount/companies/{companyId}/entities/{entityType}/mapping/reset-preset`
`{dryRun: bool}`, permission `autocount.companies.manage` (no new permission, no migration).

- **The resolver is the first-save seed's own rule** (section 1). One registry, never a second
  list of rows to keep in step.
- **Header scope only.** A document entity's line rows are not read, not diffed and not written
   - a reset is `DELETE header rows` + `_seed_rows(header)` in ONE transaction. Line-scope rows
  are byte-identical before and after, operator customisations included.
- **`dryRun: true` writes nothing** and returns `{label, rows[], removed[]}` where each row
  carries `change` = `added` / `changed` / `unchanged` and, when it will land disabled, a
  `disabledReason` naming the ACTUAL cause:
  - `"column not returned by the source"` - the preset row's source column is absent from
    `available_columns` (= `effective_result_columns(result_columns, lookups)`, `None` when the
    task has never previewed, in which case every row lands enabled).
  - `"withheld by the preset"` - `PresetField.enabled=False`, e.g. `uom_code` per AC-10-74.

  Never one string for both: telling an operator a column is missing when it is not sends them
  to add a lookup that would change nothing.
- **It never touches `source_config`.** Lookups live on the Source tab and editing them re-arms
  the Test/Activate gate; a reset that silently edited them would hide a prerequisite. An
  un-previewed column lands disabled and is NAMED in the preview instead (BL-SS-258 tracks
  lookup reset as separate work).
- **Nothing else on `ac_entity_config` is written** - `status`, `last_preview_at`,
  `activated_at`, `preview_job_id`, `result_columns` and the lookups are identical before and
  after. A reset has exactly the side effects of saving the mapping, no more.

Frontend: `MappingViewResponse.hasPreset` is SERVER-derived, so the UI never guesses "does this
entity have a preset" from its entity type - an HTTP task and a DB task of the same entity can
legitimately differ. The `ActionMenu` item is gated on `hasPreset && can('autocount.companies.manage')`.
The dialog is a preview surface, not a `confirm` and not a `deferred` action (the value is
SEEING the diff; the apply stays reversible through the still-editable mapping). After the
apply the table re-renders from the `MappingViewResponse` the POST returned - there is no
second `GET .../mapping`, because a refetch would leave the pre-reset rows on screen for a
round trip.

**Two surfaces carry the action, one definition (sprint-5/12, AC-12-27):** the standalone
mapping page (`mapping/components/mapping-editor-view.tsx`, where `company-detail-view.tsx`
sends a non-`sql_db` entity) AND the task editor's Mapping tab
(`entities/[entityType]/components/task-editor-view.tsx`, where it sends a `sql_db` task - i.e.
every DOCUMENT entity, since `HTTP_PRESETS` carries no document). Both mount the same
`useMappingResetAction` (`mapping/components/mapping-reset-action.tsx`), which owns the action
descriptor AND the dialog - add a third surface by calling that hook, never by copying the
JSX. Adding a NEW mapping surface without it reintroduces the sprint-5/12 S3 gap (the action
existed but no document entity could click it). On the task editor the menu is the FORM-level
`ActionMenu`, so the item shows on every tab, not only Mapping (BL-SS-263).

## 3. Formula variables on a master entity

`map_document` passes `facts = dict(raw)` for a NON-document entity, so a master-entity formula
has always been evaluated against the whole raw row, and the save gate has always accepted any
name in `effective_result_columns(result_columns, lookups) | LINE_AGGREGATE_NAMES`.

The formula builder now matches that. `mapping-editor-body.tsx` builds ONE variable group for a
master entity, **"Source columns"**, from `view.acFields` - which the backend fills from that
same `effective_result_columns`. Three consumers (client validator, save gate, evaluator), one
function: the builder can never offer a name the server rejects, or the reverse.

- `acFields` empty (the Source tab has never previewed clean) -> **no group at all**, and no
  instructional copy explaining why (foolproof-UI). The builder falls back to its single-`value`
  model and a formula naming a column fails the client validator as before.
- Document entities keep their existing "Header columns" / "Line columns" / "Line aggregates"
  groups byte-identically.
- With variables present the client-side sample Test is hidden: a single-`value` sample cannot
  evaluate a multi-column formula, so the server-side Test is the one offered.

Worked example, the shipped product preset's `description` row:

```
trim(if(default(Desc2, "") != "", concat(Description, " ", Desc2), Description))
```

`concat` never trims, so an inner double space in the source data is preserved in the VALUE
(HTML collapses it for display - a browser rule, not a mapping-engine one).

Caveat, BL-SS-259: `default(X, "")` on a fact key ABSENT from the raw row returns `None` rather
than the default. Every live `/itembypage` row carries `Desc2`, so the shipped preset is
unaffected; a future formula over a genuinely optional column would not be.

## 4. The Enabled flag

`ac_field_mapping.is_enabled` decides whether a row is delivered. The mapping table renders it:
a disabled row is dimmed with a `StatusBadge` "Disabled" in read mode and carries a per-row
`Switch` in edit mode (the existing "Column not in query" badge stays for a stale column - both
may show).

**Save never auto-enables a row.** `use-mapping-draft.ts` `toWrite` sends `isEnabled` exactly as
stored. The earlier sprint-5/02 save-time revive (`isEnabled || acFields.includes(sourcePath)`)
is gone: with two distinct disabled causes it is an ambiguous auto-derived action, and it
silently re-enabled `uom_code`, which **AC-10-74 withholds on purpose**, on every single Save.
Re-picking a source column on a row (`onChangeRow`) may still enable that row - that is an
explicit operator action on that row, which is the line the foolproof-UI rule draws.

## 5. Production adoption

Re-adopting an improved preset on a live task is a written runbook, not an automatic migration
(D8 / BL-SS-257): Source tab (add or rename any lookup the preset's rows source, then Test) ->
Mapping -> Reset to preset -> read the diff -> Reset mapping -> Simulate -> Review and Activate
-> Run preview -> compare in Sorento. The `SRT` product task's exact sequence is
`documentation/plans/sprint-5/12-autocount-mapping-preset-reset.md` section 7.

## 6. SO Shipping Info, line remark and section heading (FULFIL-SO-REMARK)

The SO preset selects `h.ShipInfo AS ShipInfo` (header) and, per line, the raw
`d.FurtherDescription AS FurtherDescription` plus `SectionHeading` (the Description of the nearest
earlier text-only line of the same document, via an `OUTER APPLY`). They map to the SO fields
`ship_info`, `line_remark` and `section_heading`; the Sorento CRM strips RTF and drops unknown
keys. Module migration `0032_autocount_so_remark` (and `update_tenant` from a pre-0.18.0 version)
rewrites a task's header or line query only when it is byte-identical to the previous preset text,
and seeds the three rows enabled in that case.

A task with a hand-written SO query (production `AED_SORENTO`) is left untouched and gets the three
rows seeded DISABLED, with one warning naming the config id. Manual operator step for such a task:

1. Header query: add `h.ShipInfo AS ShipInfo`.
2. Line query: add `d.FurtherDescription AS FurtherDescription` and, after the existing joins,
   `OUTER APPLY (SELECT TOP 1 x.Description AS SectionHeading FROM {database}.dbo.SODTL AS x
   WHERE x.DocKey = d.DocKey AND x.Seq < d.Seq AND (x.ItemCode IS NULL OR x.Qty IS NULL)
   AND LTRIM(RTRIM(ISNULL(x.Description, ''))) <> '' ORDER BY x.Seq DESC, x.DtlKey DESC) AS sh`, selecting
   `sh.SectionHeading AS SectionHeading`. Keep the `ItemCode IS NOT NULL AND Qty IS NOT NULL` cut.
3. Run the query test so the new columns are recorded, then enable the three seeded rows on the
   Mapping tab (`ShipInfo -> ship_info`, `FurtherDescription -> line_remark`,
   `SectionHeading -> section_heading`).
4. Do steps 1-3 only after the Sorento CRM release that adds the `ship_info` / `line_remark` /
   `section_heading` columns (sorento-crm#1847) is live: an older CRM drops the keys, and an SO
   whose row hash does not change is not sent again. Then press Repush on the task so every SO is
   re-sent once with the new fields (line columns never enter the row hash, so without a Repush an
   unchanged SO keeps its old line remarks in the CRM).

## 7. Raw line Further Description on SO and PO (SS-FURTHER-DESC-SEND)

`further_description_rtf` carries the line `FurtherDescription` exactly as stored in AutoCount (RTF,
embedded images included; the `raw_text` transform never trims). It is on SO and PO lines (not
SPO) and is sent only when the CRM advertises contract 2.16 or later (sorento-crm#2766). Below that
version the key is left out. `line_remark` is unchanged. A value over 2 MiB (UTF-8) is not sent: the key
is left out (so the CRM keeps its stored copy) and one warning names the line. It is never cut, because
cut RTF is broken RTF. An ingest POST also closes early once its documents' RTF reaches 8 MiB.
One document's notes total at most 20 MiB as sent (`FURTHER_DESC_DOC_MAX_BYTES`): over it the largest are
left out the same way, with one warning naming the document. The CRM re-pull below fills those. A dry run is
split like the push.

**Off on bulk pushes (SS-SO-CREATED-BY).** The Sorento connection's "Send line notes" field (`sendLineNotes`,
Settings > Integrations, default Off, read on every push, no deploy) keeps the key off every sync, Repush and
approval, whatever the CRM advertises. Set it to On only when every proxy in front of the CRM takes at least
25 MB per request. A single write-back document still carries it.

- SO: the preset line query already selects `FurtherDescription`. The preset adds a second row
  for it, `FurtherDescription -> further_description_rtf` (`raw_text`).
- PO: the preset line query adds `d.FurtherDescription AS FurtherDescription`, plus the same row.
- Module migration `0050_autocount_further_desc` (and `update_tenant` from a pre-0.24.0 version)
  seeds that row on every existing SO and PO task. It is enabled when the task already reads the
  column, or when its PO line query was the previous preset text (which is then rewritten).
  Otherwise it is seeded DISABLED with one warning naming the config id. Manual step for such a
  task: add `d.FurtherDescription AS FurtherDescription` to the line query, run the query test,
  and enable the row.
- The SO and PO line check (`fingerprintQuery`) also reads the notes (total length, plus a checksum of notes up to
  8,000 bytes), so a note-only edit re-sends its document. Module migration `0068_autocount_line_notes_check` moves
  tasks on the old preset text; add the same two columns by hand to a customised check. The first check after the
  move only records a baseline.
- Line columns are not part of the row hash, so existing documents are not re-sent by themselves.
  The CRM re-pull reads each document through `GET /documents/{sales-orders|purchase-orders}/{docKey}`.
  Each `Details[]` row carries the stored `FurtherDescription` unchanged, read through the company's
  line-notes database connection. If no connection is set, or the read fails, the rows carry no
  `FurtherDescription` key at all, never a guessed value. Repush on the task is the SS-side
  alternative, only while "Send line notes" is On.

## 8. Customer area as `region` (SS-DEBTOR-AREA-REGION)

The customer feed carries the AutoCount Debtor `AreaCode` (Text, 12) as `region`, a key the CRM's
customer ingest already accepts (no contract gate: the CRM must accept `region` before the Shared
Service sends it). The CRM lane DEALER-COST-S1 maps it to local / outstation; the
Shared Service keeps no area list and does no translation.

| Wire key | Source | Rule |
|---|---|---|
| `region` | Debtor `AreaCode` | Sent as AutoCount holds it, trimmed only (no case folding). Blank or absent: the key is left out, never `null`, so the CRM keeps the region it has (including one typed by hand in the CRM). |

- The `/debtorbypage` preset and the vendor default customer mapping carry `AreaCode -> region`
  (`string`). `AreaCode` is offered in the customer source list.
- Module migration `0054_autocount_area_region` (and `update_tenant` from a pre-0.26.0 version)
  adds the row to every existing customer task that has no `region` row in any state, by the
  DebtorType rules (`backfill_customer_debtor_type`): enabled on the vendor Debtor API, on the
  `/debtorbypage` preset path, or when the task's result columns list `AreaCode`; otherwise added
  DISABLED with one warning naming the config id. Existing rows, including ones an admin changed
  by hand, are never edited. A task with no mapping rows is left to its first-save seed.
- Nothing is sent at deploy. An incremental run re-sends only the debtors AutoCount changed since
  the watermark. The task's next RECONCILE run re-reads every debtor and re-sends, once, each one
  with a non-blank area (the new key changes its payload hash), in ingest batches of
  `AUTOCOUNT_SINK_BATCH_SIZE` (default 200) at the connection's sink concurrency. Debtors with a
  blank area keep their hash and are not re-sent.

## 8. Document branch on SO and billing, linked DOs on billing (DELIVERY-BRANCH-S5-SS)

The SO header query selects `h.BranchCode AS BranchCode` (right after `ShipInfo`) and every IV/CS/CN/DN
header query selects it right after `Description`; each maps `BranchCode -> branch_code` (string, not
required). Every billing record also carries `do_refs`, minted by the engine (never a mapping target)
from the lines' exact `DODTL` link: the distinct `{book}:DO:{DocKey}`. Both go on the wire only when
the CRM advertises 2.20 (`advertises_delivery_branch`); the SO key also needs a v2 connection. Not in
any fingerprint. Module 0.28.0 / Alembic 0056 (`backfill_header_branch_code`) rewrites a stored header
query only when byte-identical to the frozen pre-lane text; the pass shares
`_backfill_billing_line_columns` (with `scope=SCOPE_HEADER`).

A task with a hand-written header query (production `AED_SORENTO` SO) is left untouched with one
warning naming the config id. Manual operator step for such a task, after the CRM advertises 2.20:

1. Header query: add `h.BranchCode AS BranchCode`.
2. Run the query test so the column is recorded, then add the header row `BranchCode -> branch_code`
   (string) on the Mapping tab.
3. Press Repush on the task so every document is re-sent once with the branch.

## 9. Who changed the sales order (SS-SO-MODIFIED-BY)

The SO header query also selects `h.LastModifiedUserID AS LastModifiedUserID, h.CreatedUserID AS
CreatedUserID` (right after `BranchCode`); each maps to `last_modified_user_id` / `created_user_id`
(string, not required). The record derives `modified_by` = the last-modified user, else the creating
user (cut to 100 chars), and sends only that key on a v2 connection, omitted when neither is known.
Not contract-gated: the CRM adds no version for it and ignores unknown keys. The CRM Stock Debt "Changed by" then shows "<user id> (AutoCount)". Not in
any fingerprint. Module 0.29.0 / Alembic 0057 (`backfill_so_modified_by`) rewrites a stored SO header
query only when byte-identical to the frozen branch-code text.

A hand-written SO header query (production `AED_SORENTO`) is left untouched with one warning. Manual
operator step, after the CRM release with sorento #3314:

1. Header query: add `h.LastModifiedUserID AS LastModifiedUserID, h.CreatedUserID AS CreatedUserID`.
2. Run the query test so the columns are recorded, then add the header rows
   `LastModifiedUserID -> last_modified_user_id` and `CreatedUserID -> created_user_id` (string).
3. Press Repush on the task so every SO is re-sent once with `modified_by`.

## 10. Who created the sales order (ASK-CS-AC-SS)

The SO also sends `created_by` = the `created_user_id` row (AutoCount `SO.CreatedUserID`, already
selected since section 9), trimmed with its case kept, blank -> `null`, cut to 100 chars. Unlike
`modified_by` it does not move when someone else saves the SO; `modified_by` is unchanged.
Contract-gated: sent only on a v2 connection to a CRM advertising >= 2.24 (`CREATED_BY_MIN_CONTRACT`);
for such a CRM the key is always present (`null` when unknown), an older CRM never sees it. Each book
sends its own AutoCount login (no merging across books). No new query, row or migration. After the CRM
release that advertises 2.24, press Repush on each SO task so every SO is re-sent once with `created_by`.

`CompanyService.sink_for_company` reads the CRM's version for every entity in `CONTRACT_FIELD_ENTITIES`
(SO, PO, SPO: open door, version-gated fields) and in `CONTRACT_GATED_ENTITIES` (the door itself needs a
version). A version that cannot be read, or an answer that names
none, holds the push: rows stay staged, the run shows the error, approve and preview answer 503. A new
version-gated field on another entity adds that entity to the list; a test enforces it.

## 11. Customer credit limit and overdue limit (AR-CREDIT-LIMIT-SS)

CRM contract 2.25. The customer feed carries two optional amounts, read only:

| Wire key | Source | Row value | Sent |
|---|---|---|---|
| `credit_limit`, `overdue_limit` | Debtor `CreditLimit`, `OverdueLimit` | positive amount | The amount as a string with 2 decimals (`"30000.00"`) |
| | | key present, empty or 0 | `"0"`: the CRM reads 0 as no limit, so a limit removed in AutoCount is removed there too |
| | | key not in the row | Nothing: the CRM keeps what it has, so a read fault never wipes a limit |
| | | negative or not an amount | That customer fails with an error naming the field; the rest of the batch goes |

- The empty = 0 rule is `mapping.limit_amount`, applied only to `CanonicalCustomer.LIMIT_FIELDS`. Every
  other master field still leaves an empty value out.
- Gate: `CUSTOMER_LIMITS_MIN_CONTRACT` (2, 25). Below it the push leaves both keys out. When the
  contract cannot be read, the customers wait instead (F172): nothing goes out and nothing is marked sent.
- The `/debtorbypage` preset maps both rows (`decimal`, enabled). The vendor default mapping does not.
- Module migration `0067_autocount_customer_limits` gives every existing open-API customer task both rows,
  and turns a `CreditLimit` row that `0013` switched off on again. When the task has a stored column list,
  that list decides: a column it lacks gives a DISABLED row and one warning naming the config id. Read the
  source again on the Source tab, then enable the row. `update_tenant` from a pre-0.38.0 version only adds
  missing rows; it never switches an existing one on or off.
- Rollout: the CRM advertises 2.25 first, then this version, then press Re-push on the customer task of each
  company (an active push task). An ordinary run sends only customers whose data changed, and customers
  staged while the CRM was below 2.25 count as sent.
- The first run that reads a customer again after this version sends it once more, because its record now
  holds a limit. Below 2.25 that extra push carries nothing new.
- A negative limit fails its customer at mapping time, whatever the CRM's contract. In a CRM still below 2.25
  that customer's other changes wait too, until the limit is corrected or the row is disabled.
- The run's page lists a failed customer with its error, beside the changed ones.
- Undo: disable the two mapping rows.
