# MODEL-QUEUE-SS: acceptance criteria

The gateway tells a caller how long to wait and when a job really started. Additive only: every field and
status word that exists today keeps its value. Contract: `documentation/planner3d/module-contract.md` 3.1, 3.7.

- **AC-01 [BE]** Given a tenant at `PLANNER3D_MAX_QUEUED_JOBS`, when it calls `POST /models`, then the answer is
  `429 queue_full` with a `Retry-After` header in whole seconds.
- **AC-02 [BE]** The same answer carries `error.details.queued` (this tenant's waiting jobs) and
  `error.details.queuePosition` (the place the job would have taken). `error.code` and `error.message` are unchanged.
- **AC-03 [BE]** `Retry-After` is waiting jobs x the typical time of this tenant's recent model jobs, never under 30
  seconds and never over 30 minutes.
- **AC-04 [BE]** `GET /jobs/{id}` of a queued job returns `queuePosition` (1 = next) in the order the worker really
  takes jobs; any other job returns `null`.
- **AC-05 [BE]** The job object returns `state`: `queued`, `started`, `done` or `failed` (a cancelled job is `failed`
  with `error.code` `cancelled`). `status` is unchanged.
- **AC-06 [BE]** `startedAt` is null while a job waits, also when it waits again after a lost worker, and is the moment
  a worker took it otherwise.
- **AC-07 [BE]** A job whose worker died goes back to `queued`, and after the third lost attempt is `failed` with
  `error.code` `worker_lost`.
- **AC-08 [BE]** A refused submit is not remembered: the same `Idempotency-Key` is accepted once there is room.
- **AC-09 [BE]** A job the engine fails is `state: failed` with a reason in `error.code`. SS does not run it again; the
  caller submits a new job with a new `Idempotency-Key`.
