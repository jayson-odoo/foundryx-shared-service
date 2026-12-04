# 75 - Item reorder level and reorder quantity on the product feed

Crew lane SS-ACCOUNT-NO, job 2 (owner ask 4 Dec: "our item sync in shared service and sorento
needs to support reorder level and reorder qty also"). Partner: sorento-crm #3183, which fixes
the CRM side of the contract below. Release together with the CRM part.

## Wire contract (POST `ingest/products`, `records[]`)

| Key | Type | Rule |
|---|---|---|
| `reorder_level` | JSON number, optional | `>= 0` and `<= 2147483647` |
| `reorder_qty` | JSON number, optional | `>= 0` and `<= 2147483647` |

- A key left out (or `null`) changes nothing on the CRM. The ESB never sends `null`: a blank
  value, a missing column, or a task with no mapping row for the key leaves the key OUT (the
  master rule in `CanonicalMaster.sink_payload`). A blank is never turned into `0` by the ESB.
- `0` is a value and is sent. In practice the API sends a blank AutoCount cell as `0`, so the
  CRM writes `0` (same as the Excel import).
- A decimal is sent as it is (`2.5`); the CRM rounds. A whole value is sent as an integer
  (`10.00000000` -> `10`). Both keys go out as JSON numbers, never strings (unlike `list_price` /
  `cost_price`, which stay Decimal strings).
- The pull gateway's product snapshot rows carry the same keys (same `sink_payload`).

## Source

`ReOLevel` and `ReOQty` (JSON numbers) on `GET /itemuombypage`, one row per item and unit, read
live by crew on both books. They are NOT on `/itembypage`. They come through the product task's
existing unit lookup (`/itemuombypage`, joined `ItemCode = ItemCode` and `BaseUOM = UOM`, so the
base unit row), which so far brought in only `Price` as `BaseUOMPrice`.

- `PRODUCT_HTTP_PRESET`: the lookup's fields are now `Price -> BaseUOMPrice`,
  `ReOLevel -> BaseUOMReorderLevel`, `ReOQty -> BaseUOMReorderQty`; two header rows map
  `BaseUOMReorderLevel -> reorder_level` and `BaseUOMReorderQty -> reorder_qty` (`decimal`,
  enabled). The frontend copies (`lib/autocount-etl.ts`, the mock) carry the same rows.
- An item with no base unit row never gets the aliases (an enrich miss): both keys are left out.
- `CanonicalProduct.reorder_level` / `reorder_qty`: `Decimal`, `ge=0`, `le=2147483647`, in
  `SINK_FIELDS` after `cost_price`, not required. The mapping catalog offers both and the Mapping
  save guard accepts them.
- Text that is not a number, a negative or a value over the cap fails THAT item at mapping time
  (named error on the Run detail), like `list_price` / `cost_price`; other items go through.

## Existing tasks: `backfill_product_reorder` (module Alembic 0053, `update_tenant` < 0.25.0)

Only `autocount_http` product tasks on `/itembypage`. Per task:

1. Find the unit lookup (`/itemuombypage`, join exactly `ItemCode` + `BaseUOM = UOM`).
2. For each of `ReOLevel` / `ReOQty`: if a field already reads it (exact column name, as the
   lookup engine matches at run time), reuse that field and its name (the owner's own
   `ReorderLevel`, for example). A field whose remote differs only in case or spaces never
   yields a value, so it is left alone with one WARNING. Otherwise append the remote under the
   stock name. A stock name already taken by another field or a source column: that remote is
   skipped with one WARNING.
3. A non-empty `comparedFields` gains the alias, so the reconcile row comparison sees a reorder
   change. An empty list already means every column, aliases included.
4. A header row `alias -> reorder_level|reorder_qty` (`decimal`, enabled, source-owned) is added
   only when no row targets that field in any state. Operator rows are never touched. A task with
   no header rows at all keeps its first-save preset seed (BL-SS-300).

No unit lookup, or one joined differently: the task is left untouched with one WARNING naming
the config id. Running it twice changes nothing.

## Change detection and the first full sync

- `/itemuombypage` has no `LastModified`; the task's watermark is the item's `LastModified`. It
  moves when the unit row changes in practice (seen on price changes), not proven for the level
  alone. So the two aliases are part of the row comparison (row hash) of the full reconcile.
- A task that does not map the keys sends exactly today's payload: the staged canonical gains
  `null` keys, and `compute_diff` reads a missing key and `null` as equal.
- After deploy, the lookup aliases enter the row hash of every item (the hash covers every
  effective column unless `comparedFields` is set). Consequence:
  - an INCREMENTAL run only fetches items past the watermark, so only those go out, now with the
    two keys;
  - the next RECONCILE run fetches every item, every row hash differs once, and every item is
    re-sent once with `reorder_level` / `reorder_qty`. After that an item is re-sent only when
    something it compares changes, including the reorder level alone.
- Starting the first full sync: it happens on its own at the Item task's next scheduled
  reconcile (Schedule tab). To start it at a chosen time instead: AutoCount > Companies > the
  book > Item task > Activate tab > "Re-push all" (sets the next reconcile to now; the
  scheduler picks it up within a minute). "Run now" is NOT a full sync: it runs incrementally
  from the watermark. Size: one push of every item per book.
- A preview saved before the change lists no reorder columns, but the mapping picker adds every
  configured lookup alias regardless (`effective_result_columns`), so both aliases are offered
  without a new preview. A new preview of `/itemuombypage` lists `ReOLevel` / `ReOQty` for the
  lookup's remote-column picker.
