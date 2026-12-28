# Studio slice 5: host the designer studio (DESIGNER-3D-FINISH S2)

Goal: a salesperson can open the designer from a retail lead in production, and nothing about it is set in env.

## Rules (acceptance)
- AC-1 "Designer for sales staff" (3D Planner settings, off by default) off: no ticket, `409 designer_off`; open
  sessions answer 403. On: the rightful CRM user signs in as before.
- AC-2 "Public designer page" (off by default) off: guest start is the same 404 as an unknown company. It does not
  follow the public bathroom planner switch, in either direction.
- AC-3 A settings save that does not name a switch keeps its value. Existing tenants start with both off.
- AC-4 The image is pinned in `docker-compose.yml` (tag = fork commit sha), never in env and never in a public
  repository. `:unset` = neither started nor routed.
- AC-5 The cookie secret is derived from `JWT_SECRET` with its own label; it never shows in `.env`, a command line or
  the log. No secret = a warning, the release still succeeds and the studio signs nobody in.
- AC-7 The image is the private package `ghcr.io/jayson-odoo/sorento-designer`. The deploy pulls it as a robot GitHub
  account (token with `read:packages` only) saved on the operator's Settings > Integrations as "Designer image":
  encrypted, write only, with a Test button that reads this image. No other workspace is offered it or can make it.
  The token reaches docker on a pipe, under a throwaway docker config; it never shows in the log, on a command line or
  in a file left behind. No sign-in, a refused one or a registry that does not answer
  = a warning; the studio is the last step, with a time limit on each part, so the release is already complete and the
  running studio stays.
- AC-6 No `STUDIO_IMAGE`, `STUDIO_AUTH_SECRET`, `STUDIO_EN_ORIGINS` or `STUDIO_HOST_PORT` anywhere.

Who loses access: nobody. The studio was never hosted, so no open session exists; both switches are new.

Open: the robot account (the owner makes it once the page is live), so a real successful pull is not proven yet; the pin
itself; a history of connection changes, which no connection has today (crew finding); the memory figure on the host before the first deploy.

Reuse ladder: rung 2 (existing module: `p3_settings`, `company_service.resolve_public`, the settings form's switch
row, `blue_green_deploy.sh`'s line-notes check as the pattern for running a command in the new backend).
