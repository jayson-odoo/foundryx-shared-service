# SS-SO-CREATED-BY - sales orders carry the AutoCount creator

## Cause
A sales order's `created_by` goes on the wire only when the CRM accepts contract 2.24 or later. `sink_for_company` read the CRM's version only for entities whose whole door is gated, so sales, purchase and shipping order pushes had no version and dropped every gated field, on sync, Re-push and manual approval alike.

## Change
- `CONTRACT_FIELD_ENTITIES` (`modules/autocount/sinks_sorento.py`) lists the entities whose door is open but whose fields are gated. `sink_for_company` reads the version for them, with the same retry count and waits as a push.
- A version that cannot be read is a failed run: nothing is pushed or marked pushed, and the rows go out on the next run that can read it. A single write-back document is held the same way; the write itself still answers.
- A guard test fails when an entity with a version-gated field is in neither list.
- The Sorento connection's "Send line notes" (default Off; a server setting before PO-FURTHER-DESC) keeps the raw line notes (`further_description_rtf`) off bulk pushes. The key is left out, never null, so the CRM keeps what it has. Single write-back documents carry their notes as before.

## Gated fields that were never read on a bulk push
| Field | Entity | From contract | Now |
|---|---|---|---|
| `created_by` | sales order | 2.24 | sent |
| `branch_code` | sales order | 2.20 | sent |
| `further_description_rtf` | sales order and purchase order lines | 2.16 | off behind the switch |
| `replaces_line_ref` | sales, purchase and shipping order lines | 2.12 | sent when present (only the write flow fills it) |

## Filling the existing orders
Orders that do not change are not re-sent by themselves. "Re-push all" on a company's Sales Orders task re-sends every order that task covers; it has no date range or open-only choice. It is per company and per entity. No migration and no backfill script.
