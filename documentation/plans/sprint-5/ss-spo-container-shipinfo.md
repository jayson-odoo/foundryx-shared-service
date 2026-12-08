# SS-SPO-CONTAINER-SHIPINFO - SPO container falls back to AutoCount `PO.ShipInfo`

## Why
Some SPOs carry no `PO.Ref` but do carry the container number in `PO.ShipInfo`
(e.g. an SPO from June 2026 in the Mocha book: Ref empty, ShipInfo `CSNU7568570`).
The SPO preset only selected `h.Ref`, so those SPOs reach Sorento with no
`container_number` and the CRM last-in cell shows a bare quantity.

## Rule
1. `PO.Ref` holds a container-shaped token -> send Ref as today (CRM cleans it).
2. else `PO.ShipInfo` holds a container-shaped token (ISO 6346: 3 letters +
   U/J/Z + 7 digits) -> send that token.
3. else Ref as today (non-blank) or nothing (omitted, never a clear signal).
   Free text such as "BY COURIER" never becomes a container.

## Acceptance
- AC-1 [T] Ref empty + ShipInfo `CSNU7568570` -> payload `container_number = CSNU7568570`.
- AC-2 [T] Ref empty + ShipInfo `01.12.26 BY COURIER` -> `container_number` omitted.
- AC-3 [T] Ref `CMAU4422230 (SORENTO)` -> unchanged (Ref wins).
- AC-4 [T] Only the SPO header query's `Ref` column changes: `h.Ref` when not blank (byte-identical), else the ISO 6346 token in `h.ShipInfo`, else `h.Ref`. Same column name, so no new column, no `ShipInfo` mapping row, no `result_columns` change; PO preset unchanged.
- AC-5 [T] Backfill: existing SPO tasks on the previous stock header text are rewritten (mapping rows and `result_columns` untouched); hand-written queries untouched with one WARNING; PO tasks untouched; idempotent; the 0016/0018 SPO backfills stay silent on the new text.
- AC-6 [BE] Dry-run count before deploy (live AutoCount, read-only, run by crew 2026-12-08): Mocha 12 SPOs re-stage in the 2026 window, Sorento 0; the expression ran on both books without error. Older SPOs outside the window are not re-sent (crew decision).
