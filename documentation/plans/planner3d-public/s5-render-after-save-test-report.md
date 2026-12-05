# Test report (DRAFT, early browser pass): PLANNER-3D-PUB-S5 render after Save

Tested head: `f7eac302` (branch claude/3d-bathroom-planner-7413cg). Early pass only; the final pass on the
exact head after review fixes is still to come. Section D plus live behaviour of A-C. Unit suites were not
re-run in this pass.

## Rig

- Postgres local `foundryx_s5` (migrated to 0009 by `scripts.bootstrap_db`). Backend uvicorn :8001 from the
  lane worktree with `ENVIRONMENT=development`, `PLANNER3D_SAMPLE_CATALOGUE=true` (sample catalogue; no CRM
  connection), eager Celery, throwaway demo passwords via the environment. Frontend prod build
  (`rm -rf .next && npm run build`, `npm start -p 3001`).
- Tenant `default` with planner3d installed, company code `demo-bath` (operator API), public switch on,
  `stubRendersOnPublicPage` on (staff settings API). Fake data only: "Test Person", test@example.com, sample products.
- Browser: `agent-browser` not installed; Playwright chromium headless with
  `--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader --ignore-gpu-blocklist`
  (WebGL2 available; the 3D canvas renders). Real clicks throughout.
- Evidence: `s5-evidence/` (`1280-*`, `375-*`, `396-*` PNGs).

## Results

| AC | Result | Evidence |
|---|---|---|
| S5-AC-30 captures at Save | PASS | Save (multipart) answered 201. DB after Save: 9 `p3_design_capture` rows per design (hero/top/current x scene/depth/mask), all `image/png`, 1536 x 1268 (long side 1536). Server accepted the REAL (swiftshader) GPU mask colours: no 422 `captures` in any of 8 saves across 1280 and 375. Query: `select view,role,mime,width,height,size from app_planner3d.p3_design_capture where design_id=...` -> 9 rows. Caveat: Playwright cannot read the multipart body (postDataBuffer empty), so part names were proven by the backend accepting them and storing the 9 rows, not by sniffing the request. A real GPU (not swiftshader) was not tried. |
| S5-AC-31 frame 6a | PASS | `1280-3-saved.png`, `375-3-saved.png`: label "Change the look", placeholder "e.g. warmer lighting, grey stone walls", button "Render", 3D picture, product names with green ticks, priced list below. No "Sample picture", no products heading. With stub off (`1280-7-stub-off.png`, `375-7-stub-off.png`): `/config` `rendersEnabled:false`, no input, no Render button, no "Change the look" (script output `OFF render block: input count 0 ... Render button 0`). |
| S5-AC-32 frame 6b | PASS | `1280-5-before-after.png`, `375-5-before-after.png`: typed text kept, chips "warmer lighting" and "grey stone walls", button "Render again", "Before" and "After" side by side, same ticked list, no heading, no "Sample picture". Visual check: product pixels (toilet, cabinet) identical in After; only the room tint differs. Not pixel-diffed in the browser pass. |
| S5-AC-33 states end in content or plain error | PASS | Busy: with the POST delayed 4 s the button is disabled with a spinner (`1280-8-busy-during.png`), then Before/After. Limit: renders 1-3 succeed, 4th answers 429, UI shows "Try again" and "No more pictures for this design right now." (`1280-6-iter2.png`, `375-6-iter2.png`), nothing hangs. Network failure (request aborted): button becomes "Try again", text "Something went wrong." (`1280-8-neterr-after.png`). |
| S5-AC-34 browser pass, no horizontal scroll | PASS (early head) | `scrollWidth <= clientWidth` at 375 and 1280 at room, products, saved, render, limit and error states (script output `... scroll [375, 375] OK`). |
| S5-AC-20 stub live | PASS | `select count(*),engine,status from app_planner3d.p3_job group by 2,3` -> `9 | stub | succeeded`; each render finished when the submit answered. |
| S5-AC-12 / 22 | PASS | Stub off: `/config` `rendersEnabled:false`, UI block absent. On: true. |
| S5-AC-14 limits | PASS (live) | Per-design limit 3 (4th = 429). IP limit: after 4 renders from one IP the next 375 run's FIRST render got 429 immediately (same "No more pictures" message); cleared by deleting the local `auth_throttle` render row, then passed. The UI cannot tell the IP limit from the design limit (same wording): acceptable, noted. |
| S5-AC-10, 11, 13, 15-17, 21, 23-25 | NOT RE-RUN | Covered by the backend suites; not part of this browser pass. 0009 ran on real Postgres via `bootstrap_db` (S5-AC-25 PASS for the live apply). |

## Findings (no product code changed)

1. Minor: at 375 the placeholder is clipped ("e.g. warmer lighting, grey stone wa"); still readable as a placeholder, no overflow.
2. Minor: the ticked name list and the priced list show the same product names twice in the Save dialog (by design of frames 6a/6b? confirm with captain).
3. The IP throttle store is the DB (`auth_throttle`), not Redis: restarting the backend does NOT reset it.
4. Console in the planner flow: only WebGL "GPU stall due to ReadPixels" performance warnings (swiftshader, from capture readback) and the expected 429. No page errors.

## #396 Planner companies tab (branch claude/planner3d-company-codes-screen, head 9ad35c61)

Frontend-only build in the worktree `.claude/worktrees/agent-a9f854a4e0fa7356d`, prod build on :3002 (own throwaway `.env.local`,
gitignored, NEXTAUTH_URL http://platform.localhost:3002) against the same :8001 backend. Logged in as the platform operator at
`platform.localhost:3002`. Opened tenant `default` (record page `/platform/tenants/<id>`).

- Tab "Planner companies" shows after Details / Modules / Branding: PASS (`396-1280-1-tab.png`). Existing `demo-bath` listed.
- Create: "New company code" dialog (Code *, Display name, Cancel, Create) (`396-1280-2-dialog.png`); creating `demo-spa-1280` lists it, 2 of 2 (`396-1280-4-listed.png`); the 375 run added `demo-spa-375` and lists 3 (`396-375-4-listed.png`). Operator API calls answered 2xx. No horizontal scroll at 1280 or 375 (`scroll [375, 375]`). PASS.
- Not checked: hidden on the platform tenant itself; permission denial for an operator without tenants.manage_modules; edit / deactivate actions.
- Unrelated noise: ~22 static `/media/...` 404s (avatars, brand logos) in that worktree build; not caused by the tab.
