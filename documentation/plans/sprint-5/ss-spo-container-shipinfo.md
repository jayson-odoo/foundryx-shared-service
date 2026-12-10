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
- AC-4 [T] SPO preset selects `h.ShipInfo AS ShipInfo` and maps `ShipInfo -> ship_info`; PO preset unchanged on the wire.
- AC-5 [T] Backfill: existing SPO tasks on the previous preset text are rewritten, the row added; hand-written queries untouched (warn); idempotent.
- AC-6 [BE] Re-stage of SPOs with no container: dry-run count first, then run; counts reported on the PR.
