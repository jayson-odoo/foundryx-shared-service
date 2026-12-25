# Studio slice 7: AI room picture - build plan

Fulfils `s7-ai-room-picture-acceptance-criteria.md`. The routes in
section 1 are built, behind a switch that is off (crew, 24/12/2026: go on the proposed routes). The five card questions
are ruled as recommended (owner, 25 Dec). The parts that rest on them stay in one place each: paste-back (`picture_service._finished_picture`),
the caps (`render_service.check_budgets`) and the model (`picture_service.MODEL`). The contract of record is
`documentation/planner3d/module-contract.md` 3.10 G6.

## 1. Studio routes (prefix `/planner3d/studio`)

Studio token on each. A guest gets 403, another company's design 404, errors are `{"detail": ...}`.

| Route | Body | Answer |
| --- | --- | --- |
| `GET /v1/studio/render-providers` | - | the existing shape; when on: `available: true`, `options` = the styles, `defaultOption: "daylight"`, `optionLabel: "Style"`, `input` 1536 x 1024 |
| `POST /v1/studio/designs/{id}/renders` | multipart: `payload` `{"style": "daylight"}`, `scene` PNG, `mask` PNG | `202` picture object |
| `GET /v1/studio/designs/{id}/renders` | - | a bare array of picture objects (the fork records `[]` here), newest first, at most 100 |
| `GET /v1/studio/designs/{id}/renders/{jobId}` | - | picture object |

Picture object: `{id, status, style, createdAt, createdBy, outdated, url, expiresAt, error}`. `status` is `queued`,
`running`, `succeeded` or `failed`; `url` is the existing signed link and is `null` until it succeeded.

- `scene`: the 3D view on screen, with no selection frame or handles. `mask`: the same size, black, every product in a colour with
  red above 0 (the rule of `services/paste_back.py`), no soft edges.
- Refusals: `409` off or no connection, `422` bad picture, unknown style or no product in view, `429` a cap (the sentence is shown as is).

## 2. Found while planning (changes the design)

- `job_repository.requeue_stale` puts any running job that is silent for 10 minutes back in the queue. For a paid picture that
  would be a **second payment**. Picture jobs must end as failed there, with their cost kept.
- `job_repository.claim_oldest` gives any queued render to the Mac pull worker. It must skip picture jobs.
- `settings_service.monthly_spent` counts only `engine = claude`, so pictures do not use up the 3D model budget. They get
  their own month figure in settings.
- The studio body cap is 4 MB (`app/gateway_body_cap.py`). The POST needs its own allowance (two PNGs of at most 5 MB).
- `signed_files` links are attachments. An `<img>` still shows them, and Download needs nothing new.
- Queue: a `background_jobs` type on the default `jobs` queue (house rule for new async work). That worker runs two at a time and
  also does long AutoCount runs, so a picture can wait minutes at a busy moment. The panel keeps saying it is working.

## 3. Steps, red tests first in each

1. Client: `GeminiProvider.generate_image` with a hard answer size limit; errors never hold the key. AC-9, 11, 12.
2. Data: settings switch + connection id, one migration. The existing job row is the ledger: `engine` = provider,
   `usage_json` = model and tokens, `params_json` = person, `cost_usd`. AC-14, 17.
3. Start + caps: checks, tenant lock, count, insert, commit, then queue. AC-1 to 6.
4. Run: re-check switch and connection, one call, fit, paste back, check, store, real cost. AC-7, 8, 10, 13.
5. Studio routes, body cap, contract 3.10 text in the same commit. AC-3, 4.
6. Settings screen. AC-15. Fork panel: AC-16, by whoever crew names.
7. Reviewer, security review, browser at 390 and 1280, then one paid test by crew, on its own test copy.

## 4. Test copies

Tests use a fake transport, and `tests/conftest.py` blocks Google's picture call for every other test. The one paid test
is `s7-ai-room-picture-handtest.md`: crew runs it with its own dev-only key (crew, 24/12/2026).
