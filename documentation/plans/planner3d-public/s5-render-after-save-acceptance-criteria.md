# UAC: public bathroom planner, slice 5 - render after Save (PLANNER-3D-PUB-S5)

Plan: `s5-render-after-save.md`. Contract: `documentation/planner3d/module-contract.md` 3.4, 4, 5.6, 6.3, 7.3.
Flow v2 frames 6a (render ready) and 6b (render) from crew answer s1 on #395. Tags: `[BE]` backend,
`[FE]` frontend, `[E2E]` browser pass, `[T]` test only.

## A. Captures at Save

- **S5-AC-01 [BE]** Given a Save sent as multipart (`payload` JSON part + `capture:<view>:scene|depth|mask`
  PNG parts for `hero`, and optionally `top` and `current`), when it is valid, then the design is stored as
  before AND one `p3_design_capture` row per part is stored for that design and revision (view, role, mime,
  size, sha256, width, height, storage key). A plain JSON Save still works and stores no captures.
- **S5-AC-02 [BE]** Refused with `422 invalid_design`, `details.fields` containing `captures`, nothing stored:
  a view name outside hero / top / current; a view with one or two of its three parts; captures without
  `hero`; a view sent as files but missing from `payload.views` (or the other way round); a part that is not
  a PNG by its first bytes; a part over 5 MB; the three parts of a view not the same size; a long side over
  1536 px; a `maskColours` key that is not a `lineId` of the lines; a colour that is not `#rrggbb`, has red 0,
  or repeats; a mask pixel whose colour is neither black nor a colour of that view; a view colour with no
  pixel in the mask; any other file part name.
- **S5-AC-03 [BE]** A multipart Save over 46 MB is refused `413 body_too_large` while streaming. The JSON
  Save keeps its 640 KB cap.
- **S5-AC-04 [BE]** Save again (PUT, edit token) with captures stores the new revision's captures and
  removes the previous revision's capture rows (their blobs are deleted after the commit, best effort).
- **S5-AC-05 [BE]** A filled honeypot stores no capture.
- **S5-AC-06 [BE]** `p3_design_capture.storage_key` is registered with the storage-key registry (manifest
  `storage_locations`), so the storage drift test stays green.

## B. Public render routes

- **S5-AC-10 [BE]** `POST /public/planner3d/{company}/designs/{id}/renders` with the edit token header and
  `{"view": "hero", "prompt": "warmer lighting"}` answers `202` with the render object
  `{jobId, status, view, revision, prompt, files, products, error}` for the design's current revision.
- **S5-AC-11 [BE]** Missing or wrong edit token, an unknown design, a design of another company or tenant:
  the same `404 not_found` as the design routes.
- **S5-AC-12 [BE]** `rendersEnabled` false for the tenant (no worker configured and the test-tenant switch
  off): `409 renders_unavailable`, no job.
- **S5-AC-13 [BE]** Body refusals `422 invalid_render` with `details.fields`: a key other than `view` /
  `prompt` (`engine` and `stubOutcome` included), a view outside hero / top / current, a prompt that is not a
  string or is over 300 characters. A view the current revision holds no captures for: `422 view_not_saved`.
- **S5-AC-14 [BE]** Limits answer `429 rate_limited`: 5 render requests per IP per hour (own throttle
  scope, counted before the token check), `publicRendersPerDesign` (default 3) renders per design,
  `publicDailyRenders` (default 20) design renders per tenant per UTC day.
- **S5-AC-15 [BE]** The job is a `render` job linked to the design (`design_id`, `design_revision`, `view`);
  its inputs `scene.png`, `mask.png`, `depth.png` are copies of the stored captures; the paid engine is
  never used.
- **S5-AC-16 [BE]** `GET /public/planner3d/{company}/designs/{id}/renders/{jobId}` with the edit token
  answers the render object; a job of another design answers `404 not_found`.
- **S5-AC-17 [BE]** When the job succeeded the render object carries `files` = `[{role: "before", url,
  expiresAt}, {role: "render", url, expiresAt}]` (signed links, contract 3.1) and `products` =
  `[{productCode, unchanged: true}]` for the lines in that view (line order, no repeats); while queued or
  running, and when failed, `files` and `products` are empty; a failed job carries `error {code, message}`.

## C. Stub engine, settings, event

- **S5-AC-20 [BE]** With no worker configured (`PLANNER3D_WORKER_TOKEN_SHA256` unset) a render job runs on
  the in-process stub: `engine: "stub"`, it has finished when the submit answers, `render.png` is the scene's
  size, every product pixel (mask red > 0) equals the scene, other pixels differ, and the same input gives
  the same bytes. SS's own `product_diff` check runs on it.
- **S5-AC-21 [BE]** With a worker configured the job stays `queued` with engine `gpu` for the pull worker.
- **S5-AC-22 [BE]** `GET /config` `rendersEnabled` is true when a worker is configured or the tenant's
  `stubRendersOnPublicPage` is on; else false.
- **S5-AC-23 [BE]** Staff settings read and save `publicRendersPerDesign` (0 to 100), `publicDailyRenders`
  (0 to 10000) and `stubRendersOnPublicPage`; out of range answers `422`.
- **S5-AC-24 [BE]** A render job reaching a final state queues `render.ready` (contract 5.6) to receivers
  subscribed to it: `jobId`, `designId`, `revision`, `plannerCode`, `status`, `engine`, `files` (render +
  before, signed) only on success, `products`, `error`. Receivers may subscribe to `render.ready`.
- **S5-AC-25 [BE]** Migration 0009 adds the columns and the table; it runs on a real Postgres.

## D. Page

- **S5-AC-30 [FE]** At Save the page sends `hero`, `top` and `current` captures (scene, depth, mask) drawn
  from the 3D scene, at most 1536 px on the long side, mask without smoothing, one colour per line in view,
  listed in `views[].maskColours`.
- **S5-AC-31 [FE]** With `rendersEnabled` true, the Save success state shows frame 6a: label "Change the
  look", input placeholder "e.g. warmer lighting, grey stone walls", button "Render", the saved 3D picture,
  and a green tick on each row of the existing priced list (crew ruling s2: no second product list). With
  `rendersEnabled` false none of it shows and the priced list has no ticks.
- **S5-AC-32 [FE]** Render shows frame 6b once the picture is back: same label, the typed text, one chip per
  phrase, button "Render again", "Before" and "After" side by side, the same ticked priced list with no
  heading. No "Sample picture" label.
- **S5-AC-33 [FE]** Every render state ends in content or a plain error with Try again (limit reached,
  failed, network); the button shows its busy state while the picture is made.
- **S5-AC-34 [E2E]** Browser pass at 1280 and 375 px on the exact head: Save, Render, Before / After, no
  horizontal scroll.
