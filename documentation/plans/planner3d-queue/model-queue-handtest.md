# MODEL-QUEUE-SS: hand test

## URL
crew test copy

## Setup
- Before starting the test copy, export `PLANNER3D_MAX_QUEUED_JOBS=2` and `PLANNER3D_CLAUDE_ENABLED=false`, so jobs stay waiting.
- 3D Planner is installed. No tenant has a waiting model job; this tenant has no finished model job (else `Retry-After`
  in step 5 is any number from 30 to 1800). Create a gateway key in 3D Planner > Keys.
- Call `/api/v1/planner3d` with `Authorization: Bearer <the key>`.

## Steps
1. Upload one small PNG with `POST /uploads` and note its `id`.
2. Send `POST /models` with `Idempotency-Key: t1`, that upload id, a product code and `dimensionsMm`.
3. Send the same request with `Idempotency-Key: t2`.
4. Open `GET /jobs/{id}` for the second job.
5. Send the same request with `Idempotency-Key: t3`.
6. Cancel the first job with `POST /planner3d/jobs/{id}/cancel`, signed in as a user who may manage 3D Planner jobs
   (the staff route: the user's session token, not the gateway key; the Jobs screen has no Cancel).
7. Open `GET /jobs/{id}` for the second job again.
8. Send the request with `Idempotency-Key: t3` again.

## Expected
- Steps 2 and 3: `202`, `status` `queued`, `state` `queued`, `startedAt` null, `queuePosition` 1 then 2.
- Step 4: `queuePosition` 2.
- Step 5: `429`, `error.code` `queue_full`, `error.details` `{"queued": 2, "queuePosition": 3}`, header `Retry-After: 1800`.
- Step 6: `200`, `status` `cancelled`.
- Step 7: `queuePosition` 1.
- Step 8: `202`, `queuePosition` 2.
