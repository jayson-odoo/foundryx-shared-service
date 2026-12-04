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
  AutoCount cell, a missing column, or a task with no mapping row for the key leaves the key OUT
  (the master rule in `CanonicalMaster.sink_payload`). A blank is never sent as `0`.
- `0` is a value and is sent.
- A decimal is sent as it is (`2.5`); the CRM rounds. A whole value is sent as an integer
  (`10.00000000` -> `10`). Both keys go out as JSON numbers, never strings (unlike `list_price` /
  `cost_price`, which stay Decimal strings).
- The pull gateway's product snapshot rows carry the same keys (same `sink_payload`).

## ESB side

- `CanonicalProduct.reorder_level` / `reorder_qty`: `Decimal`, `ge=0`, `le=2147483647`, in
  `SINK_FIELDS` after `cost_price`. The mapping catalog therefore offers both in the Sorento field
  list and the Mapping save guard accepts them. Neither is required.
- Text that is not a number, a negative or a value over the cap fails THAT item at mapping time
  (named error on the Run detail), exactly like `list_price` / `cost_price` today; the other items
  in the run go through. With the `decimal` transform the error names the field and the value;
  with `string` it is the canonical validation message.

## Change detection: what the first sync after the mapping does

- Adding the fields changes nothing for a task that does not map them: the staged canonical gains
  `null` keys, and `compute_diff` reads a missing key and `null` as equal, so no item is re-sent.
  The source row hash is untouched (it hashes source columns, and `/itembypage` already returns
  the reorder columns).
- Once the operator saves the two mapping rows, an item is re-sent when it is next FETCHED and
  its reorder value is not blank: the canonical now differs from the last pushed one
  (`sync._stage` skips only when the hash did not move AND the canonical did not change).
  - Incremental run: fetches only items whose `LastModified` is past the watermark, so only those
    go out with the new keys.
  - Reconcile run (scheduled, or "Run reconcile" by hand): fetches every item; every item with a
    non-blank reorder value is sent once, then never again until it changes. Items whose reorder
    cells are blank produce no diff and are not sent.

## Waiting on crew

- The real `/itembypage` column names (the live screen shows `ReorderLevel`, the repo sample
  `ReOLevel` / `ReOQty`). Until then there is no preset row on `PRODUCT_HTTP_PRESET`, no row in
  `lib/autocount-etl.ts` / `services/autocount-service.mock.ts`, and no backfill (module Alembic
  in the style of 0028 / 0034). Operators can still add the two rows by hand on the Mapping tab.
