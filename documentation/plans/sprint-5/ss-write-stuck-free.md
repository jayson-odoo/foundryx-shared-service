# SS-WRITE-STUCK-FREE - a dead write run never holds a row

Lane: SS-WRITE-STUCK-FREE (incident INC-LINK-SLOW-1215).

Problem: an AutoCount write run that dies after its first vendor GET (no error, so the
guarded settle never runs) leaves its `ac_write_operation` row `in_progress` with no
snapshot. That row holds the document (one-in-progress unique index) until the busy
window (600 s) ends, and newer presses park older ops in `pending_verification`
forever, which then makes `row_needs_attention` refuse unlink/relink.

Plan (work in progress, filled in as the build lands):
1. Claim: a never-applied (no snapshot) in_progress row older than ~120 s is dead.
2. Beat sweep settles never-applied in_progress / pending_verification ops.
3. `row_needs_attention` ignores never-applied ops.
4. 409 OPERATION_IN_PROGRESS carries `retryAfterSeconds`.
5. `_ss_ties` stops loading full stored documents per past op.
6. One-off read + settle SQL for the 2 prod rows (crew runs it with the owner).
