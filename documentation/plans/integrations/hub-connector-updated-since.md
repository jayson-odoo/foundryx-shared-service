# Hub Connector - `updated_since` pull option (lane HUB-CONNECTOR-UPDATED-SINCE)

Owner 2 Dec: give the hub both options - the existing `availability.updated`
webhook AND a changed-since pull on `GET /api/v1/hub-connector/products`.

## Contract (v1, additive)
- No `updated_since` = byte-identical response to today (golden test).
- `updated_since=<ISO 8601 with Z/offset>`: per-customer change stream ordered
  `(updated_at, code)`; rows carry `updated_at`; response adds `as_of`,
  `removed` (codes removed since), `full_resync_required`, `next_updated_since`.
- Bad value = 422 `invalid_request` with `details`.
- Policy change / Show price flip: every row whose view changed gets a new
  `updated_at` (no flag needed); `full_resync_required` only when the cursor
  predates what is tracked (tombstones kept >= 30 days).

## Design
- Change detector = the SAME `availability.view_for` + `view_hash` the webhook
  diff uses; per-customer change times in `hc_view_states` (separate from
  `hc_sent_views`, which is delivery state and only exists for hubs with a
  receiver URL - a pull-only hub has none).
- Refreshed lazily under the tenant lock when the inputs changed.

## UAC
- AC-1 [T] no param = byte-identical response.
- AC-2 [T] since-filter returns only rows changed after the instant.
- AC-3 [T] removal (brand unticked / item left catalogue) shows in `removed`.
- AC-4 [T] policy change bumps only affected rows; price switch bumps every row.
- AC-5 [T] keyset paging stays complete under a concurrent sync.
- AC-6 [T] invalid value = 422 invalid_request; per-key scoping holds; rate limits unchanged.
- AC-7 [T] stale cursor (older than kept tombstones) = full_resync_required.
