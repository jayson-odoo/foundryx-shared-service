# 02 - Sorento addendum: document ingest reaches xlsx-import parity (contract v2)

> **Audience:** the Sorento CRM session (repo `sorento-crm`, `origin/main` b9150f49+).
> **Requested by:** shared-service plan `sprint-5/02-autocount-document-mapping.md` (ESB side).
> **Baseline contract:** `documentation/plans/autocount/PLAN-autocount-cross-repo-contract.md`
> §3 (A3 document ingest) on Sorento origin/main; `app/schemas/canonical_documents.py`;
> `app/services/document_ingest_service.py`.
> **Goal:** `POST /api/v1/external/ingest/{sales_orders|purchase_orders|shipping_orders}` from
> the ESB (AutoCount DB source of truth) produces the SAME Sorento state as
> `POST /api/v1/scm/outstanding/{sales-orders|purchase-orders}/apply` does from the xlsx book,
> then keeps it current (create / update / delete, header and line).
> **Versioning:** the ESB gates every new field behind `sorento_contract_version = 2` on its
> consumer connection, so v1 Sorento never receives an unknown key (`extra="forbid"` stays).
> Please expose the version you implement (e.g. `GET /api/v1/external/contract` →
> `{"version": 2}`) or tell us the release tag so we can flip the gate.
> *(2026-09-06 update: Sorento answers `"version": "2.1"` - a string point release; the ESB
> compares MAJORS only, and the gate is the connection's own `sorentoContractVersion`, see
> section 11.)*

## 1. Accept code+name fallbacks and back-create masters (parity with the upload)

The customer's SQL login may expose only the document tables. The ESB therefore ALWAYS sends the
codes/names the documents carry; refs are sent too whenever the master task exists.

Add to `CanonicalSalesOrder`: `customer_code?`, `customer_name?`, `agent_code?`.
Add to `CanonicalPurchaseOrder` (+ `CanonicalShippingOrder`): `supplier_code?`,
`supplier_name?`, `agent_code?`.
Add to every line: `product_code?`, `product_name?`, `warehouse_code?`, `line_number?` (int,
AutoCount `Seq`; see §9).

Resolution order per FK, mirroring `outstanding_import_service`:
1. `*_ref` via `integration_references` (existing behaviour).
2. else `*_code` against the master's code column (UPPER/TRIM, company-scoped).
3. else (supplier only) `supplier_name` after stripping the `(RMB)`-style suffix
   (`_CURRENCY_SUFFIX_RE`), as today.
4. else back-create: supplier (`back_create_supplier`, slug code), sales agent
   (`resolve_or_create`), customer (NEW - by code+name; today the upload keeps the raw code and
   links nothing; please back-create instead so `customer_id` resolves), and **register the new
   row in `integration_references` under the ref the ESB will send next time**
   (`{DatabaseName}:{AutoKey}` when a ref was sent, else `{DatabaseName}:{code}`), so the next
   push resolves by ref.
   Product / warehouse: NOT back-created (a typo must never become a SKU) - a miss stays
   `retryable` with the line error naming the code.
Also write `sales_orders.debtor_code` = `customer_code` always (the upload does).

## 2. Demand classification on ingest

Run the upload's 4-step `_classify_demand` at ingest for sales orders: stored `order_type` →
payload `order_type?` (new optional header field, fill-only) → agent `demand_class` → customer
`market_segment_code`. Unclassifiable documents must NOT be refused (the ESB cannot fix them);
land them and report `warnings: ["unclassified_demand"]` on the record. Keep `demand_class`
itself non-writable from the payload.

## 3. Shipping orders as an ingest entity

**Sorento correction (2026-09-05):** there is no shipping-order header table; a shipping order is
the set of `spo_allocations` rows keyed `(company_id, spo_number, spo_line_number)`. So
`shipping_orders` ingest is a LINE-SET entity: Sorento adds `spo_allocations.source_ref` (DtlKey)
+ `source_doc_ref` (DocKey), looks the header up by `source_doc_ref`, adopts xlsx-era rows by
`spo_number`, closes absent lines IN PLACE (GRN lines + claims point at them), returns header
`entity_id: null`, and does not use `integration_references` for SPO. Wire shape as proposed:

```
CanonicalShippingOrder: source_ref* (DocKey), spo_number* (DocNo), supplier_ref?, supplier_code?,
  supplier_name?, agent_code?, issue_date?, expected_date?, currency?, status*
  (open|partial|fulfilled|closed|cancelled), lines[]
CanonicalShippingOrderLine: source_ref* (DtlKey), product_ref*, product_code?, product_name?,
  warehouse_ref?, warehouse_code?, qty_ordered* → allocated_quantity, qty_received →
  quantity_received, unit_cost?, uom?, expected_date?, from_so_numbers?: list[str]
```
Line identity = `source_ref` (DtlKey) via `integration_references` (entity `spo_allocations`),
replacing the upload's `(spo, item, location, occurrence)` → `spo_line_number` plan; keep
writing `spo_line_number` for display. `receipt_status`/`line_status` derived as today
(`pending|fully_received`, `open|closed`). `source_system='autocount'`.
Family is the ESB's job (each task filters by your `doc_family` rule, `SPO-` prefix); Sorento
should still refuse an `SPO-` number arriving under `purchase_orders` (per-record `failed`) as a
guard.

`container_number` (feat/spo-container-number, 2026-09-07): AutoCount's generic `PO.Ref` column - raw text, max 100, on shipping_orders ingest only at contract 2.1+, never on purchase_orders.
Sourced by `SPO_PRESET.header` (`Ref -> container_number`); `PO_PRESET` maps no such field, so a
purchase-order payload never carries it at any version. Same absent-vs-null rule as every other
field (section 11): omitted from the payload entirely when the AutoCount value is unset, never
sent as an explicit `null` that would clear an already-stored container on Sorento's side.

ShipInfo fallback (SS-SPO-CONTAINER-SHIPINFO, 2026-12-08, module 0.33.0 / Alembic 0061): some SPOs
have no `PO.Ref` but hold the container in the header `PO.ShipInfo`. The SPO header query's `Ref`
column is now `h.Ref` when not blank (unchanged), else the first ISO 6346-shaped token in
`h.ShipInfo` (3 letters + U/J/Z + 7 digits, not inside a longer code), uppercased, else `h.Ref`.
Free text such as "BY COURIER" never becomes a container. Same column name and mapping row, so only
SPOs whose container changes get a new row hash and re-stage. Alembic 0061 rewrites only stock SPO
header queries; a hand-edited one is left alone with one WARNING. The PO preset is unchanged.

## 4. SO↔PO line linkage (contract 2.2, frozen with the Sorento owner 2026-09-08)

Sorento's `order_link_service` (via `claim_book_pairing` and the reservation ranking that
consumes it) wants the source PO/SPO line and, where it resolves, the source SO line - not
only a comma list of SO numbers. Frozen 2026-09-08 (session `sorento-crm-2b`), in the
owner's words: we pass the key and the number, Sorento links. **The ESB resolves nothing
into a Sorento id** - `order_link_service` does, same as every other ref in this addendum.

`CanonicalPurchaseOrderLine` (+ `CanonicalShippingOrderLine`) gain five wire fields, all
optional, `product_code` (already on the wire, section 1) sitting beside them on the same
line payload. Absent means unknown, same as every other optional field here - never sent as
`null`, never sent as `[]`:

```
from_so_line_ref?:  str, max 255, "{database}:{SO DocKey}:{SODTL DtlKey}"
from_so_numbers?:   list[str], max 50 entries of max 100 chars each, deduped
from_so_external?:  { db: str (required whenever the object is present), doc_key?: int,
                       doc_no?: str max 100, dtl_key?: int }
from_po_line_ref?:  str, max 255, "{database}:{PO DocKey}:{PODTL DtlKey}"
from_po_number?:    str, max 100
```

`from_so_line_ref` / `from_po_line_ref` are the SAME-book case: the source line's own
`{database}:{DocKey}:{DtlKey}`, the identical shape the line's own `source_ref` already
carries. `from_so_external` is the ICB (inter-company) case only - a source SO in a
DIFFERENT AutoCount book than the one this PO/SPO line was fetched from; `db` is set
whenever the object is present at all. The two describe DIFFERENT books (this book's own SO
vs. an external book's SO) and may both be present on the same line at once - a PO/SPO line
can be raised against a same-book SO AND separately reference a cross-book SO; the engine
does not resolve `from_so_external` into anything, it only records what the operator mapped
(review round S4 - corrected from an earlier draft that claimed the two are mutually
exclusive; the mapping engine enforces no such rule, and Sorento's `order_link_service` does
its own resolution downstream).

Operator-mappable INPUT fields feed the two ref pairs and are NEVER sent on the wire at any
contract version - the ESB mints `from_so_line_ref`/`from_po_line_ref`/`from_so_external`
after mapping, before the line reaches the sink: `from_so_doc_key`, `from_so_line_key`,
`from_so_external_db`, `from_so_external_doc_key`, `from_so_external_doc_no`,
`from_so_external_line_key`, `from_po_doc_key`, `from_po_line_key`. `from_so_numbers` (from
AutoCount's comma-separated `FromSODocList`, split/stripped/deduped/capped at 50 on the ESB
side - the upload ignores multi-value cells, we send them all) and `from_po_number` are
mapped directly, no minting.

Write path unchanged from the original ask: `order_link_service.claim_book_pairing(
so_number, po_number, item_code, source="autocount")` per `from_so_numbers` value, then
`resolve()` - the same as `_claim_stated_so_links`. `from_so_line_ref` / `from_so_external` /
`from_po_line_ref` are read-only context for Sorento's own line-level resolution; the ESB
does not call a second claim/resolve for them.

Live AED_SORENTO facts (2026-09-08 probe, read-only): `PODTL.FromSODtlKey` is populated on
20,802 of 37,692 PO lines since 2025 (`FromSODocList` populated on the same rows); 106,283
SPO lines carry `FromDocType='PO'` with `FromDocDtlKey` resolving to the source PO line.

## 5. Document deletions

**Sorento correction:** `/deletions` ALREADY exists for `sales_orders` and `purchase_orders`
(`deletion_service.ENTITY_MODELS` includes `DOCUMENT_SPECS`, two-stage line probe, cancel-in-place
when referenced; `tests/test_ingest_deletions.py`). Only `shipping_orders` needs adding.

`POST /api/v1/external/ingest/{sales_orders|purchase_orders|shipping_orders}/deletions` with
`{"companyCode", "source_refs": [header refs]}`: hard-delete the header + lines when nothing
references them; otherwise set header `cancelled` and every line `cancelled` in place (the
masters' hard-delete-with-fallback rule). Line-level deletes already ride re-push (`_sync_lines`).

## 6. Status vocabulary and committed demand

**Sorento answer:** `scm.committed_v` is `so.status='open' AND sol.line_status='open'`. Their
plan maps canonical `partial` -> stored `open` for SALES orders (per-line `qty_delivered` carries
the partial fact; read-back reports `open`). The ESB may emit `partial` once v2 ships; until then
the default formula stays `cancelled|closed|open`.

Original ask kept for the record:

Confirm (or widen) `scm.committed_v` / the SO binding's `live_statuses=("open",)`: an SO ingested
as `partial` → `partially_delivered` currently drops out of committed demand and out of
`_existing_lines`, so a later xlsx upload would re-add its lines. The ESB will NOT emit `partial`
by default until you confirm `partially_delivered` counts as committed.

## 7. Post-write hooks

`document_ingest_service` emits no lifecycle events. For parity, after a successful ingest
batch run the same hooks `outstanding_import_service.apply` runs:
- SO: `plan_exception_service.snapshot/generate_batch` for touched products;
  `planning_change_service.build_batch` when the diff is material.
- PO: `_supersede_crm_raised_pos` (close CRM-raised `scm_recommendation` POs the book supersedes),
  `ProjectOrderInquiryService.relink_to_matching_lines(trigger="autocount_ingest")`, the
  `FromSODocList` claims (§4).
- SPO: close-by-absence of upload/ingest-owned SPO lines within the pushed documents' scope.

## 8. Currency default

PO/SPO header + line `currency` absent → `CNY` (`DEFAULT_PO_CURRENCY`), as the upload does. The
ESB also defaults it in its mapping, so this is belt-and-braces.

## 9. Cutover: ADOPT xlsx-loaded lines in place (revised 2026-09-05, captain's ask)

Today `_sync_lines` deletes (or cancels in place when referenced) every ref-less line of a header
adopted by number, then inserts the pushed lines fresh. The captain's requirement: **ingested
lines must be identical to the xlsx-loaded lines** (same rows, same ids) except where AutoCount
changed them after the upload. So, for a header adopted by `so_number`/`po_number`/`spo_number`
whose lines carry no `source_ref`, please ADOPT before you delete:

1. Match each incoming line to one remaining ref-less line by business key
   `(product_id, warehouse_id-or-NULL, outstanding)` where `outstanding = qty_ordered -
   qty_delivered|qty_received` on BOTH sides (Sorento correction: the upload stored
   `qty_ordered = Remaining Qty` on insert, so raw `qty_ordered` is not comparable; the ESB side
   is `Qty - TransferedQty`); if several remain, take the one whose position equals
   `line_number` (else the first in `(created_at, id)` order).
2. Else match by `(product_id, warehouse_id-or-NULL)` when exactly one remains.
3. Else match by `line_number` position among the remaining ref-less lines when the counts agree.
4. A matched row keeps its id: stamp `source_ref` (DtlKey) + `source_system='autocount'` on
   the line COLUMN (lines are never registered in `integration_references` - A3 rule), then
   update its values (qty/price/dates) from the payload - allocations, claims, GRN links stay
   attached.
5. Only the ref-less lines still unmatched after 1-3 are deleted (or cancelled in place when
   referenced) - the existing rule, now applied to the true remainder.
6. Report per record `lines: {adopted, created, updated, deleted, cancelled}` (dry run too) so
   the cutover playbook BL-SS-085 can be rehearsed.
`line_number` is position-only on the Sorento side (not persisted; `spo_line_number` stays
Sorento's own sequence). Sorento: plan D11, UAC group V7, issue #668, slice S1b.

The ESB sends `line_number` (AutoCount `Seq`) on every line at contract v2 and always sends
`product_ref`/`warehouse_ref` (+ code fallbacks) so step 1 resolves the same masters the upload
linked. Header adoption by number stays automatic. Go-live sequence: masters → SO/PO/SPO with
reconcile disabled until the first full load.

## 10. Tests we will rely on

Per-entity ingest tests for the new fields, back-create paths, `shipping_orders` round-trip,
`/deletions` on documents, `from_so_numbers` claims, and a v1-compat test proving a v1 payload
(no new keys) still ingests identically.

## 11. Agreed answers to Sorento's questions (2026-09-05)

- ESB always sends `*_ref` next to the code/name fallbacks; Sorento registers a back-created row
  under the ref it was given (never mints `{DatabaseName}:{code}` itself).
- Customer back-create only when BOTH `customer_code` and `customer_name` are sent (customers'
  unique index is the pair); code-only -> `debtor_code` written, no link, warning.
- Warnings vocabulary (per record, omitted when empty): `customer_created`,
  `customer_unresolved`, `supplier_created`, `agent_created`, `unclassified_demand`,
  `warehouse_unresolved`. Product stays `retryable`, never a warning.
- `agent_code` on PO/SPO accepted and ignored; `product_name` accepted and never used.
- `from_so_numbers`: claim uses the resolved product's `product_code`; an SO Sorento does not
  hold yet still gets a claim, resolved when it arrives.
- v2 hooks: plan-exception batch, CRM-raised PO supersede, order-inquiry relink run on ingest;
  `planning_change` batches deferred (Sorento-side parity gap); SPO close-by-absence is the ESB's
  via reconcile -> `/ingest/shipping_orders/deletions`.
- `GET /api/v1/external/contract` -> `{"version": <v>, "entities": [...]}`, permission
  `integration.contract.read` granted with `scm.sales_orders.edit`. `version` was the integer `2`
  at contract 2 and is the STRING `"2.1"` from the ingest-parity release (a point release of the
  same major - section 10 of Sorento's cross-repo contract). Revised 2026-09-06
  (`fix/sorento-contract-version-field`): the ESB compares MAJORS only (`2` vs `"2.1"` agree); a 200
  that names no `version` reads as major 1; the endpoint is ADVISORY - the gate for v2 fields is the
  connection's own `sorentoContractVersion` (a select on the Sorento connection form, `1 (legacy)` /
  `2`, new connections default to `2`; since INGEST-LINE-DROP-GUARD (2026-11-04) a connection with
  no stored or unparseable value also runs at 2 via `resolve_contract_version`, and a connection
  explicitly at 1 refuses to push or dry-run a document whose lines contract 1 would strip
  (`product_code`; billing, AR outstanding and the four linked documents are exempt) with a loud
  `SorentoSinkError`), and `SorentoSink.fetch_contract` only feeds a non-blocking preview warning when Sorento
  advertises a HIGHER major than the connection is set to. The connection's Test refuses the
  opposite case (chosen major above the advertised one: "Sorento advertises contract 1; choose
  version 1 or upgrade Sorento"); a Sorento with no contract endpoint at all is reported, not failed.
- Sorento UAC/plan: `documentation/plans/autocount/autocount-document-ingest-v2-acceptance-criteria.md`
  (AC-V0..V6) + `PLAN-autocount-document-ingest-v2.md` (D1-D9, S0-S6) on sorento-crm main.
- Push concurrency (`feat/sink-concurrency-ui`, 2026-09-07): the Sorento connection form gained a
  second select, "Push concurrency" (`sinkConcurrency`, values `"1".."4"`, no stored default).
  Unset means the platform default, which is 1 EVERYWHERE by design (`app/config.py`'s
  `autocount_sink_concurrency` AND `docker-compose.yml`'s deployed `AUTOCOUNT_SINK_CONCURRENCY`
  - a user ruling after Sorento accepted 2 as an achievable ceiling following their #710
  measurement: the platform-wide default is left alone and the per-connection override is the
  one lever). A stored value on the connection overrides it for THIS tenant only, up to the
  ceiling of 4, so an operator can raise it to drain a backlog and set it back after, no deploy.
  Resolved inside `SorentoSink._resolve_concurrency`, clamped to 1..4 and to the number of chunks
  in the push; an invalid stored value falls back to the platform default and logs one warning
  per sink instance rather than raising.

## 12. Change log

- 2026-09-05: §9 rewritten from a note into an ask (adopt ref-less lines in place; `line_number`
  added to §1). Sorento D1-D10 as reported (ladder, customer code+name, SPO line-set, unclassified
  warning, SPO-under-PO failed, `partial`->`open`, hooks, contract endpoint, warnings vocabulary,
  `warehouse_unresolved`) accepted without change.
- 2026-09-05 (Sorento S1 as built): a SENT-but-unresolved `customer_ref`/`supplier_ref`/
  `sales_agent_ref` no longer makes the record retryable when a code/name rides alongside; the
  ladder falls through to code -> name -> back-create and registers the new row under that ref.
  Products stay retryable; warehouses land NULL + `warehouse_unresolved`. Cross-company conflicts
  are filed under the field name (`errors.customer_ref`, `errors.supplier_ref`), not
  `errors.source_ref`. Consequence for the ESB: masters-first sequencing is a hard prerequisite
  only for products + warehouses; the `documentPrerequisites` card and the cutover playbook
  (BL-SS-085) should say so, and the sink's error mapper must read the field-named keys.
- 2026-09-05 (Sorento S1b green): `line_number` accepted; adopt-in-place live (outstanding key ->
  single candidate -> position); verdict carries `lines: {adopted, created, updated, deleted,
  cancelled}` (dry run too). A push is authoritative for the WHOLE document: unnamed lines are
  swept. ESB rule (AC-02-04): always send the full line set per header, never a delta.
- 2026-09-05 (Sorento S3 green): `/ingest/shipping_orders`, `/read/shipping_orders`,
  `/ingest/shipping_orders/deletions` live (slugs `scm.shipping_orders.edit/view/delete`). Rows land
  in `spo_allocations` (`source_ref`/`source_doc_ref`), header `entity_id` null, leftover lines on
  a re-push are ALWAYS closed in place (hard delete only via the deletions call), read-back keyed by
  DocKey; `SPO-` under `purchase_orders` -> `failed` with `errors.po_number`. S4 (`from_so_numbers`)
  and S5 (hooks, `partial`->`open`) pending; v1 payloads until "S5 green".
- 2026-09-05 (Sorento S4 green): `from_so_numbers: list[str]` on PO + SPO lines -> one
  `order_link_claim` per (so_number, po_number, product_code), source `autocount`; blanks dropped;
  a non-list fails the record with `lines.N.from_so_numbers`. ESB: split `FromSODocList` on commas,
  strip, drop blanks, always a list (never a string).
- 2026-09-05 (Sorento "S5 green"): every build slice S0-S5 live on the local lane :8042; the local
  consumer connection may run at `sorento_contract_version = 2`. D6a confirmed: canonical
  `partial` on SALES orders is stored and read back as `open` (PO `partial` unchanged). Sorento S6
  (review + full suite) follows; any wire change will be announced before the proof completes.
  Production flip = BL-SS-084, on their release tag.
- 2026-09-05 (Sorento review round, wire unchanged, four tightenings): (1) caps -> record `failed`
  when exceeded: `customer_code`/`supplier_code` <= 50 chars, `spo_number` <= 50, lines <= 2000 per
  document, `from_so_numbers` <= 50 per line; (2) `warehouse_unresolved` fires only when a
  warehouse ref/code was SENT and missed; warnings deduped per record; (3) non-domain failures
  return `errors {"_": "internal error; see server logs"}`; cross-company conflicts read "already
  claimed outside this company anchor" under the field key; (4) SPO: a second DocKey for an
  `spo_number` with OPEN rows under another DocKey -> `failed` (`errors.spo_number` "already linked
  to another source"), closed rows do not block; quantities round half-up to integer columns; a
  cancelled SPO reads back `closed`. Sorento's full v2 deviation list: their
  `documentation/plans/autocount/PLAN-autocount-cross-repo-contract.md` §9 (14 items). ESB
  follow-up: the SPO push must send one DocKey per spo_number (the filter formula + preset already
  do; a duplicate DocNo across AutoCount PO rows would surface as this `failed`).
- 2026-09-05 (ESB local proof, BLOCKING bug found in Sorento's product-reference resolution):
  after the seven master tasks landed for company SRT (products=205 confirmed via `psql`),
  `POST /api/v1/external/ingest/sales_orders?dry_run=true` fails EVERY row (64/64 `would fail`,
  each with `errors: {"_": "internal error; see server logs"}` - the generic non-domain-failure
  shape from the review round above). The real exception, read from Sorento's own uvicorn log
  (`sorento_crm_backend`, `.claude/worktrees/autocount-ingest-v2`, port 8042), is:
  ```
  sqlalchemy.exc.IntegrityError: (psycopg2.errors.UniqueViolation) duplicate key value violates unique constraint "uq_integration_ref_entity"
  DETAIL:  Key (entity_type, entity_id)=(products, faacf7f7-0178-496f-b1f3-03d64b0ab934) already exists.
  [SQL: INSERT INTO integration_references (id, entity_type, entity_id, source_system, source_ref, source_doc_no, integration_id) VALUES (...) RETURNING ...]
  [parameters: {'entity_type': 'products', 'entity_id': 'faacf7f7-0178-496f-b1f3-03d64b0ab934', 'source_system': 'autocount', 'source_ref': 'ac_sim:174', ...}]
  ```
  followed by `ingest.batch entity=sales_orders integration=esb-local company=00000000-0000-0000-0000-000000000001 dry_run=True created=0 updated=0 failed=64 retryable=0`. Root cause (from the
  outside): when a sales-order LINE resolves its `item_code` to a product that a PRIOR masters
  ingest already registered under `integration_references` (unique on `(entity_type, entity_id)`),
  the document-ingest path attempts to INSERT a fresh `integration_references` row for that same
  product instead of finding the existing one first - a get-or-create gap, not a data problem (the
  product genuinely already has a reference, from the masters push, same `source_system=autocount`
  `source_ref=ac_sim:174`). This blocks EVERY document row that references an already-mastered
  product, i.e. it will block PO/SPO the same way once their lines resolve products. Masters-only
  runs (no documents) are unaffected. Repro: run the ESB's seven master tasks for a company, THEN
  push any document referencing one of those products (dry-run or real) - first push always hits
  it. Workaround attempted from the ESB side: none available (this is Sorento's own resolve step,
  not something the ESB payload shape can dodge without ALSO never running masters first, which
  breaks D-something's masters-first sequencing). Blocks AC-02-26 ("Review & Activate preview
  passes") and the whole SRT documents leg of the local parity proof until fixed. Suggest: the
  product-ref resolver should SELECT existing `integration_references` by `(entity_type,
  entity_id)` (or by `(source_system, source_ref)`) before insert, same get-or-create discipline
  already used for customer/supplier/agent per the S1 ladder above.
- 2026-09-05 (confirmation - all three document entities hit the SAME products bug, ESB side
  proven clean): after the coder round rewrote the SO/PO/SPO presets to the real join-based
  AutoCount SQL pack (table names `SO`/`SODTL`/`PO`/`PODTL`/`Debtor`/`Creditor`/`Item`/`Location`),
  re-ran all three document tasks against the synthetic `ac_sim` source. Extraction + mapping
  succeeded cleanly on the ESB side for every task - `sales_order` 64/64 Extracted, `purchase_order`
  6/6 Extracted (11 PO-table rows minus the 5 `SPO-` prefixed ones the SPO task owns), `shipping_order`
  5/5 Extracted (the 5 `SPO-` rows) - all correctly keyed (`ac_sim:<DocKey>`), all correctly split by
  the `filterFormula`. Every one of the 75 rows fails Review & Activate with the IDENTICAL
  `errors:{"_":"internal error; see server logs"}` from the products bug above (never a
  mapping-shape error) - confirming the block is 100% Sorento's product-reference resolver, not an
  ESB-side gap, across every document entity that references a mastered product.
- 2026-09-05 (SECOND Sorento-side bug found, masters leg, `customers` table schema drift):
  the `customer` master task (blocked all session on this) reports 27/27 `would fail` with an
  UNSANITIZED raw SQLAlchemy traceback (not the `errors:{"_":...}` shape - a different, less-hardened
  code path than the documents ingest):
  ```
  (psycopg2.errors.UndefinedColumn) column "credit_limit" of relation "customers" does not exist
  LINE 1: ...email, phone_number, registration_number, tax_id, credit_lim...
  [SQL: INSERT INTO customers (id, customer_code, customer_name, email, phone_number,
  registration_number, tax_id, credit_limit, payment_terms_days, country, is_active, company_id)
  VALUES (...)]
  ```
  Sorento's own `customers` table is missing the `credit_limit` (and, by the same INSERT, untested
  whether `payment_terms_days` also fails once `credit_limit` is added) columns its OWN master
  ingest code already references - a migration gap on their side, not an ESB mapping problem (the
  ESB's customer query/mapping resolves `acc_no`/`company_name`/`sales_agent`/`is_active` cleanly;
  Sorento's insert 500s before those even matter). Blocks the `customer` master entity for BOTH
  SRT and the eventual XLS masters-twin comparison. Suggest: a Sorento-side migration adding the
  missing `customers` columns (or dropping them from the INSERT if they were meant to be optional
  with server defaults).
- 2026-09-05 (masters proof final tally, company SRT): `product_categories`=1, `units_of_measure`=1
  (both global, no `company_id`), `suppliers`=6, `warehouses`=14, `products`=205, `sales_agents`=18
  (landed with a NULL `company_id` - unscoped, a Sorento-side observation, not re-raised here since
  it does not block anything), `customers`=0 (blocked by the bug immediately above). Every one of
  these six activated/ran masters entities matches the synthetic source's row count exactly
  (`ac_sim` via `python -m scripts.seed_autocount_shape_source`).
- 2026-09-05 (second-company XLS attempt, masters-twin per this addendum's own "share source refs"
  guidance): creating a company with Sorento code `XLS` against a NEW `sql_database` connection
  pointed at the SAME `ac_sim` Postgres database (required because the "Connect company" picker
  excludes a connection already claimed by an existing company) was refused by the ESB itself,
  before ever reaching Sorento, with the exact message: `'ac_sim' is already connected as company
  'ac_sim'.` (a 409 from `AcCompany`'s `uq_ac_company_tenant_db` - one physical database per
  company, tenant-wide). This is expected per plan-02's own design (AC-01-xx / the plan-01 company
  uniqueness rule) and is NOT a bug - logged here only because this addendum's own guidance above
  ("for the SRT/XLS masters twin they SHOULD share source refs... use the same `database_name`")
  turns out to be un-satisfiable through the current UI/API without either (a) loosening the
  uniqueness constraint to `(tenant_id, database_name, sorento_company_code)`, or (b) a documented
  masters-twin workflow that seeds a SECOND physical database with IDENTICAL AutoKeys (defeats the
  "share source refs" goal), or (c) Sorento receiving the SRT-side masters export directly rather
  than via a second ESB company. Recommend picking one of these explicitly rather than leaving the
  masters-twin comparison blocked on a UI limitation.
- 2026-09-05 (LOCAL PARITY PROOF PASSED - Sorento diff v3 vs xls): SO 461/461 lines identical incl.
  demand_class; PO 19/19 identical except settled `line_status` (`fulfilled` ingest vs `closed`
  upload - captain to decide: ESB maps settled -> `closed`, or Sorento normalises at ingest); SPO all
  12 xlsx rows matched, 6 lane-only rows = the rig's synthetic clones, currency MYR vs NULL expected.
  Bugs found on the way: Sorento (a) product reference INSERT crash -> `ref_mismatch` warning
  (root cause was the ESB proof config: watermark inside keyColumns, BL-SS-087), (b) customers
  `credit_limit`/`payment_terms_days` schema drift -> accepted-and-ignored; ESB (c) `CANONICAL_MODELS`
  lacked shipping_order (fixed 3dce123 + drift guard), (d) `DOCUMENT_PREREQUISITES` lacked
  shipping_order (fixed). Sorento posts the final table on PR #670.
- 2026-09-06 (sprint-5/04, Sorento contract 2.1 - contract of record: Sorento
  `documentation/plans/autocount/PLAN-autocount-cross-repo-contract.md` section 10 ("Contract v2.1
  (ingest parity)"; `PLAN-ingest-parity-standardisation.md` section 4 is now a pointer stub to it).
  Verified against Sorento branch `feat/ingest-parity` ref 39ddd8c0a (their PR #699):
  `GET /api/v1/external/contract` answers `"version": "2.1"` (a string) with `absent_vs_null: true`,
  and `field_notes.products` = "name is transitional, maps to description when description is absent"
  (D24, next lane). ESB changes, both unconditional: masters OMIT every `null`-valued key instead of
  sending it (2.1: absent = leave alone, `null` = clear - the (b) drift logged above becomes a hard
  rejection under 2.1), and `customers` no longer sends `credit_limit` (`payment_terms_*` was never
  sent). Sequencing (D15): the ESB stops sending `credit_limit` BEFORE Sorento removes it - Sorento
  main still declares `credit_limit` / `payment_terms_*` and treats `null` like absent, so both ESB
  changes are behaviour-neutral there, which is why they ship without a contract-version gate;
  Sorento's removal 422s (`extra="forbid"`, field-named, `IngestOutcome.FAILED`, never retryable)
  only once 2.1 answers the contract endpoint. The 27/27 SIM-customer 422 drill that opened this
  lane ran against Sorento's LOCAL ingest-parity lane (:8042, build b1c01aa2f), not Sorento main.
  Delivered backfill for existing tenants: module Alembic `0013_autocount_drop_credit_limit` +
  App Store 0.4.0 -> 0.5.0 (`update_tenant`) disable the now-dead enabled customer
  `credit_limit` rows. Known capability loss (no explicit-clear path under 2.1) = BL-SS-102.
- 2026-09-07 (`container_number`, feat/spo-container-number): Sorento added `container_number` to
  the 2.1 `shipping_orders` ingest schema and `fields_added.shipping_orders` in their PR #699
  (squash commit `6e6bed893`, 2026-09-06, tag `autocount-contract-v2.1`); production runs build
  `59dffc60d` (their #710 deploy, 2026-09-07T01:08Z), which contains `6e6bed893`
  (`git merge-base --is-ancestor` true) - production already accepts the field. Deploy-order note:
  the backfill (module Alembic 0016) re-stages 100% of existing SPOs on its first run, and the
  whole re-staged family pushes with `container_number` on it; a Sorento that did NOT yet accept
  the field would reject every one of them under `extra="forbid"` (the same guard that keeps
  `container_number` OFF `purchase_orders` - Sorento's `CanonicalPurchaseOrder` declares no such
  field either, which is why this ESB's own `CanonicalPurchaseOrder` carries none, only
  `CanonicalShippingOrder` does). Checked before shipping: `GET /api/v1/external/contract` on
  Sorento prod lists `container_number` under `fields_added.shipping_orders`, checked <UTC time>
  by the operator; Sorento build `<SHA>`.
- 2026-09-07 (`fix/spo-container-catalog`, hotfix on the above): `mapping_catalog.py`'s per-document
  fallback-field tuples (`_SO_FALLBACK_FIELDS`/`_PO_FALLBACK_FIELDS`/`_SPO_FALLBACK_FIELDS`) are
  derived directly from each canonical class's own `FALLBACK_FIELDS` rather than hand-typed, so the
  mapping editor's accepted-target list can never drift from what `sink_payload` actually gates
  again - the gap this fix closed (`container_number` reaching `CanonicalShippingOrder.
  FALLBACK_FIELDS` without the editor ever offering it as a mappable target, deployed in PR #59).
- 2026-09-08 (`sprint-5/06-autocount-line-linkage`, section 4 rewritten to the frozen shape
  above): `from_so_line_ref`, `from_so_external`, `from_po_line_ref`, `from_po_number` land
  under contract **2.2** (`from_so_numbers` already ships under 2.1, S4 green entry above).
  Deploy-order rule, same guard `container_number` needed under 2.1: before the ESB deploys
  this lane, `GET /api/v1/external/contract` on Sorento prod must list all four names under
  BOTH `fields_added.purchase_orders` and `fields_added.shipping_orders` - `extra="forbid"`
  rejects every re-staged PO/SPO document under the OLD contract otherwise. Checked
  <UTC time> by the operator; Sorento build `<SHA>`.
- 2026-09-10 (sprint-5/07, `ref` - project label, same `container_number` deploy-order
  guard): `CanonicalSalesOrder.ref: Optional[str]` (max 255), sourced from AutoCount `SO.Ref`
  and sent VERBATIM (no cleaning on the ESB side - sales staff stamp the project name into it
  alongside agent stamps, `"THE MET KL"`/`"JF- 9/9 3.50"`; Sorento's `label_from_ref` owns
  stripping the stamps to derive `sales_orders.project_label`). SO only, never sent for PO/SPO
  (`CanonicalPurchaseOrder`/`CanonicalShippingOrder` declare no `ref` attribute at all); v2+
  only (`FALLBACK_FIELDS`), omitted from the payload entirely when empty (`OMIT_WHEN_EMPTY_
  FIELDS`, the `container_number` rule generalised onto the HEADER base class) - absent means
  "leave Sorento's stored value alone", `ref` is never sent as an explicit `null`. Deploy order
  (plan section 2.6): Sorento's `feat/so-project-label` (stacked on their #809, which strips the
  RTF AutoCount stores in `SO.Note`) must accept `ref` under `sales_orders` (`GET
  /api/v1/external/contract` lists it under `fields_added.sales_orders`) BEFORE the ESB deploys
  this lane - `extra="forbid"` otherwise quarantines every SO the backfill re-stages.
- 2026-09-10 (sprint-5/07, `internal_note` RTF ownership - closes the "notes looked unmapped"
  investigation): `Note -> internal_note` has flowed since 2026-09-05 and was never broken -
  AutoCount stores `SO.Note` as RTF (`{\rtf1...}`, 166,868 of 234,480 staged SOs carry it) and
  Sorento's own `#809` now strips that RTF at their ingest edge; the ESB keeps sending the raw
  value verbatim, exactly as it always has, and owns no RTF-cleaning logic of its own (the
  anti-SSTI house line - substitution-only, never a hand-rolled RTF parser on tenant-authored
  content). Reconcile only re-pushes a row whose SOURCE hash changed, so an unchanged note on an
  otherwise-unmodified SO is correctly NOT re-pushed by a plain incremental/reconcile tick - the
  "Re-push all" task action (Group C, this plan) is the deliberate way to re-push an unchanged
  population after a mapping or consumer-side change.
- 2026-09-10 (review round, `OMIT_WHEN_EMPTY_FIELDS` falsy check confirmed for BOTH fields): an
  empty STRING is omitted the same way `None` is - `container_number == ""` and `ref == ""` are
  both dropped from the payload entirely (never sent as `""` or as an explicit `null`), same
  "absent = leave Sorento's stored value alone" semantics as addendum section 11. Pinned by
  `test_v2_payload_omits_container_number_when_empty_string` (`test_autocount_spo_container_
  number.py`) and the existing `test_v2_payload_omits_ref_when_empty` parametrization
  (`test_autocount_so_ref.py`, already covered `[None, ""]`).
- 2026-10-08 (SS-PO-REF, partner of sorento-crm #1528): `CanonicalSalesOrder.po_ref:
  Optional[str]` (max 255, same as Sorento's `CanonicalSalesOrder.po_ref`), the customer's own
  PO number, sourced by default from AutoCount `UDFNote` (SO preset row `UDFNote -> po_ref`,
  seeded disabled unless the task's own query returns a `UDFNote` column: a per-company UDF the
  shared header query never selects, SQL pack section 4b). Its own field: `ref` keeps feeding
  Sorento's Project label. SO only (PO/SPO declare no `po_ref`); v2+ only (`FALLBACK_FIELDS`);
  omitted when empty (`OMIT_WHEN_EMPTY_FIELDS`, the `ref` rule). Sorento writes `po_ref`
  whenever the key is sent ("blank clears"), but the ESB never sends a blank, so clearing
  `UDFNote` in AutoCount leaves Sorento's stored PO ref in place (same trade-off as `ref`).
  Deploy order: Sorento declares `po_ref` on its `extra="forbid"` model; #1528 merged and
  deployed to prod 2026-10-08 06:12, before this ESB change. No backfill: a backfilled row
  would land disabled on every preset-query task; the operator moves `UDFNote` from Ref to
  PO ref on the Sales Order Mapping tab and re-pushes open SOs.
- 2026-10-25 (FULFIL-SO-REMARK, partner of the Sorento CRM; the CRM drops unknown keys, so either
  deploy order is safe): three new sink fields, all v2+ (`FALLBACK_FIELDS`), SO only (PO/SPO
  declare none). Header `CanonicalSalesOrder.ship_info: Optional[str]` (max 255, like `po_ref`),
  AutoCount `SO.ShipInfo`; unlike `ref`/`po_ref` it is NOT omitted when blank, a blanked Shipping
  Info goes out as `null` and clears the CRM value. Lines `CanonicalSalesOrderLine.line_remark`
  (raw `SODTL.FurtherDescription`, RTF stripped by the CRM) and `section_heading` (Description of
  the nearest earlier text-only line of the same document), both sent as-is (`null` clears).
  Backfill `backfill_so_remark_fields` + module Alembic 0032; manifest 0.17.0.
- 2026-12-06 (DELIVERY-BRANCH-S5-SS, partner of the CRM's DELIVERY-BRANCH-S5-CRM): header
  `CanonicalSalesOrder.branch_code: Optional[str]` (max 50), AutoCount `SO.BranchCode`, sent only on a
  v2 connection AND when the CRM advertises contract >= 2.20 (`DELIVERY_BRANCH_FIELDS`; the CRM's SO
  ingest is `extra="forbid"`). Blank goes out as `null` (clears). Billing headers gain the same key
  plus the minted `do_refs` (`32-autocount-billing-feed-contract.md`). Backfill
  `backfill_header_branch_code` + module Alembic 0056; manifest 0.28.0.
- 2026-12-07 (SS-SO-MODIFIED-BY, partner of the CRM's STOCK-DEBT-CHANGED-BY-CS): header
  `modified_by: Optional[str]` on the SO wire, DERIVED (never a mapping target) from two plain string
  rows `LastModifiedUserID -> last_modified_user_id` and `CreatedUserID -> created_user_id`: the trimmed
  last-modified user, else the creating user (cut to 100 chars, the CRM's max), omitted when neither
  is known (absent = "no user"; the CRM label stays "Sync"). Sent on a v2 connection, NOT contract-
  gated: the CRM (sorento #3314) adds no contract version and its schemas drop unknown keys
  (`extra="ignore"`). The two source keys never go on the wire. Backfill `backfill_so_modified_by` + module Alembic 0057; manifest 0.29.0.
- 2026-12-10 (ASK-CS-AC-SS, partner of the CRM lane ASK-CS-AC-CRM, contract 2.24): header
  `created_by: Optional[str]` on the SO wire = `created_user_id` (AutoCount `SO.CreatedUserID`),
  trimmed, case kept, blank -> null, cut to 100. Sent only on a v2 connection to a CRM advertising
  >= 2.24 (`CREATED_BY_MIN_CONTRACT` / `sinks_sorento.CREATED_BY_CONTRACT_VERSION`); always present
  for such a CRM (null when unknown). `modified_by` unchanged. No query, row or migration change (the
  header query selects `CreatedUserID` since 0057); a Repush re-sends it for every SO.
- 2026-12-24 (AR-CREDIT-LIMIT-SS, partner of the CRM lane AR-CREDIT-COLLECTION, contract 2.25): `customers`
  takes `credit_limit` back (removed under 2.1, above) and gains `overdue_limit`: optional amounts >= 0, sent
  as a string with 2 decimals, from AutoCount Debtor `CreditLimit` / `OverdueLimit`. `"0"` = no limit (the
  source key is there, empty or 0); absent = the source row has no such key, keep the stored value; never
  `null`. Sent only to a CRM advertising >= 2.25 (`CUSTOMER_LIMITS_MIN_CONTRACT` /
  `sinks_sorento.CUSTOMER_LIMITS_CONTRACT_VERSION`). Suppliers never carry either. Backfill
  `backfill_customer_limits` + module Alembic 0067; manifest 0.38.0. Details: `autocount-mapping.md` section 11.
