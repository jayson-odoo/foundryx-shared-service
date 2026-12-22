-- SS-WRITE-STUCK-FREE (incident INC-LINK-SLOW-1215): one-off read + settle of the never-applied write
-- operations a dead run left on prod. FOR CREW TO RUN WITH THE OWNER. The worker never runs this.
--
-- Once this lane is deployed, the 60 s beat tick `autocount.settle_never_applied` does exactly this on its
-- own (and every new press on the PO does it for that PO). This script is only for settling the known rows
-- by hand, or before the deploy. It is the same rule as `repository.dead_never_applied_clause`:
--   a row operation (snapshot-gated op) with NO snapshot, NO step and NO write action under it,
--   that is parked `pending_verification`, or `in_progress` and not moved for 240 s.
-- Such a run provably wrote nothing to AutoCount (every row op stores its snapshot conditionally BEFORE its
-- first write, repository.store_snapshot); settling it only frees the PO lock and the PO row.
--
-- Run step 1 (read only), check the rows are the expected 2, paste their ids into step 2's pin, then step 2 in ONE transaction: it prints the
-- rows it would change (dry run) and ROLLS BACK. Change the last line to COMMIT only after the owner agrees.

-- ── step 1: read (no change) ───────────────────────────────────────────────────────────────────────────
SELECT o.id, o.tenant_id, o.company_id, o.op, o.doc_type, o.doc_key, o.dtl_key, o.status, o.error_code,
       o.created_at, o.updated_at, now() - o.updated_at AS idle_for
FROM app_autocount.ac_write_operation o
WHERE o.op IN ('link_row', 'unlink_row', 'relink_row', 'spo_link_row', 'spo_unlink_row', 'spo_relink_row',
               'po_move_row', 'split_link', 'link_batch', 'link_doc_batch', 'spo_move_row')
  AND o.snapshot_json IS NULL
  AND (o.steps_json IS NULL OR o.steps_json::text = '[]')
  AND NOT EXISTS (SELECT 1 FROM app_autocount.ac_write_action a
                  WHERE a.tenant_id = o.tenant_id AND a.company_id = o.company_id
                    AND a.doc_key = o.doc_key AND a.operation_id = o.id)
  AND (o.status = 'pending_verification'
       OR (o.status = 'in_progress' AND o.updated_at < now() - interval '240 seconds'))
ORDER BY o.updated_at;

-- ── step 2: settle (dry run: ends in ROLLBACK) ─────────────────────────────────────────────────────────
BEGIN;

UPDATE app_autocount.ac_write_operation o
SET status = 'recovered',
    error_code = 'OPERATION_NOT_APPLIED',
    result_json = '{"outcome": "recovered", "errorCode": "OPERATION_NOT_APPLIED", "message": "Nothing was changed in AutoCount. Please try again.", "warnings": [], "replacedLines": [], "document": null, "batch": null, "detail": null}'::json
WHERE o.op IN ('link_row', 'unlink_row', 'relink_row', 'spo_link_row', 'spo_unlink_row', 'spo_relink_row',
               'po_move_row', 'split_link', 'link_batch', 'link_doc_batch', 'spo_move_row')
  AND o.snapshot_json IS NULL
  AND (o.steps_json IS NULL OR o.steps_json::text = '[]')
  AND NOT EXISTS (SELECT 1 FROM app_autocount.ac_write_action a
                  WHERE a.tenant_id = o.tenant_id AND a.company_id = o.company_id
                    AND a.doc_key = o.doc_key AND a.operation_id = o.id)
  AND (o.status = 'pending_verification'
       OR (o.status = 'in_progress' AND o.updated_at < now() - interval '240 seconds'))
  -- REQUIRED: pin to the full ids step 1 printed (the incident's two parked ops start d529046f / 688b3e46).
  -- Left as placeholders it matches nothing, so a careless run changes no row.
  AND o.id IN ('<id-1>', '<id-2>')
RETURNING o.id, o.op, o.doc_key, o.dtl_key, o.status, o.error_code;

ROLLBACK;  -- dry run. Replace with COMMIT once the owner agrees with the RETURNING rows.

-- After COMMIT: the CRM's next look-up of those operations (same key + body) gets
-- recovered / OPERATION_NOT_APPLIED, its key is released and the press runs fresh; unlink / relink of the
-- PO row is no longer refused ROW_NEEDS_ATTENTION.
