# 77 - AutoCount BranchCode on SO + billing, DO link on billing (contract 2.20)

Lane DELIVERY-BRANCH-S5-SS (Shared Service half of plan slice S5 of the CRM
plan "DO branch search + dealer branch access"; S6 item 1 needs the DO link).

## What exists today (main @ 9dae30d5)

* SO header query selects no `BranchCode`
  (`service_backend/modules/autocount/presets.py:189-206`, `SO_PRESET` header
  rows `presets.py:253-273`).
* Billing (IV/CS/CN/DN) header query selects no `BranchCode`
  (`presets.py:840-887`, header rows `presets.py:932-949`).
* Billing LINES already carry the DO link: the `DODTL` join gives
  `LinkDODocKey` (`presets.py:815-816`, `presets.py:890-917`) and the engine
  mints `from_line_ref = {book}:DO:{DocKey}:{DtlKey}`
  (`mapping.py:1563-1606`). The DO's own header ref (`{book}:DO:{DocKey}`,
  the DO feed's `source_ref`, `doc_feed/records.py:127`) is never on the
  billing record header.
* The DO doc feed already sends AutoCount's raw DO row verbatim
  (`doc_feed/records.py:186-195`), so a DO carries its `BranchCode` today.
* Newest contract in use: 2.19 (`sinks_sorento.py:380`).

## Change (additive, gated on the CRM advertising contract >= 2.20)

1. SO header selects `h.BranchCode AS BranchCode` -> `branch_code` (string).
2. IV/CS/CN/DN header selects `h.BranchCode AS BranchCode` -> `branch_code`.
3. Billing header `do_refs`: the distinct `{book}:DO:{DocKey}` of every DO
   its lines came from (exact `DODTL` key link only, owner rule "exact links
   only"; never matched by DO number), in first-seen line order; `[]` when
   none. IV/CS only (CN/DN never come from a DO).
4. Below 2.20 the payload is byte-identical to today (CRM ingest is
   `extra="forbid"`).
5. Existing tasks: module Alembic + `update_tenant` rewrite a STORED header
   query only when byte-identical to the frozen pre-lane preset text, and add
   the `BranchCode -> branch_code` row; a customised query is left untouched
   with one WARNING (same posture as SS-ACCOUNT-NO, 0055).

## Acceptance (lane-local)

* AC-77-01 [T] SO preset header query selects `BranchCode`; row `branch_code`.
* AC-77-02 [T] each billing preset header query selects `BranchCode`; row `branch_code`.
* AC-77-03 [T] a mapped invoice whose lines link two DOs carries `do_refs`
  with both `{book}:DO:{DocKey}` once each; no DO link -> `[]`.
* AC-77-04 [T] advertised < 2.20: SO and billing payloads carry neither
  `branch_code` nor `do_refs`; >= 2.20: both present.
* AC-77-05 [T] backfill rewrites a stock stored header query, adds the row,
  is idempotent, leaves a customised query alone with a warning.
* AC-77-06 [T] consumer guide / contract doc lists the 2.20 fields.
