# REG5-R20 Shared Service pen test: ranked findings

Lane TAKEOVER-FOSS-11. Source: the 17 fix commits on `inf/fix-the-shared-service-pen-test-findings-reg5-9e0d`
(head `ec4d4457`), merged onto main in PR #445. The original plan file (`REG5-R20-SS-PENTEST-FIX.md`) is not on
disk anywhere, so this list is rebuilt from the commit messages, the diff and the FOSS-20..30 goals. The other
security lanes (TAKEOVER-FOSS-NET, -WEBHOOK, -TENANT, -TOKEN, -FILES) read this file to know what is already closed.

No exploit payloads here beyond what the commit messages already say.

## 1. Ranked list

Rank = impact if exploited (privilege or cross-tenant data first, then internal reach, then client-side).
"Kill test" = with the commit's non-test hunks reverted to its parent, its own tests fail (run in this lane; counts below).

| Rank | Finding | Cause class | Status | Evidence test (kill test) |
|---|---|---|---|---|
| 1 | An impersonation session kept the target's permissions after a role edit gave the target more than the admin holds, or made the target an impersonator | Start-time check never re-run (ceiling checked once) | Closed `cffe6088ca` | `tests/test_impersonation.py` (1 failed with fix reverted) |
| 2 | A user without the snapshot read permissions could issue an AutoCount pull key that reads every entity of the company (goods received notes: supplier and cost data) | Grant wider than the issuer (no issuer ceiling) | Closed `ac4f101e3c` | `tests/test_s10_s4_pull_key_routes.py`, `tests/test_autocount_write_back_gateway.py` (1 failed) |
| 3 | Share links: a password on the file-serve route could be guessed without limit; a sharer without Manage documents could hand out Edit (upload over files) | Missing throttle on a second guess path; grant wider than the granter | Closed `602516561c` (+ tests `0069e48f03`, `808d6d22ea`) | `tests/test_document_sharing.py` (2 failed), `share-dialog.test.tsx` (2 failed) |
| 4 | Meetings: a user could type a colleague's address as their calendar and, under domain-wide delegation, read that colleague's calendar | Stored id trusted (typed address not tied to its owner) | Closed `5a0ef52de0` | `tests/test_meetings_shared_calendar.py` (4 failed) |
| 5 | Omnichannel workspace members: a user id from another tenant could be added as a member and was then listed | Stored id resolved without tenant scope | Closed `a3078f11ea` (+ `0069e48f03`) | `tests/test_omnichannel.py` (1 failed; list filter test fails on HEAD with the fix reverted: `assert 204 == 422`) |
| 6 | Feedback embed: re-saving a connection id held by another tenant moved that connection to the caller's tenant | Stored id resolved without tenant scope | Closed `e23ee3eff1` | `tests/test_ideation_embed.py` (1 failed) |
| 7 | Calls to a tenant-set CRM address (ideation CRM poke, phone verify, AutoCount Sorento sink and provider) went to any address, private ranges included, and followed redirects | Tenant-set address not passed through the egress guard | Closed `9327a2809e` | `tests/test_tenant_address_egress.py` (was `test_crm_address_egress.py`; 6 failed) |
| 8 | A tenant SMTP host could point at a private or loopback address (save and connect) | Tenant-set address not passed through the egress guard (non-HTTP) | Closed `f8a34ff4e4` | `tests/test_smtp_host_guard.py`, `tests/test_integrations.py`, `tests/test_email_outbox.py` (5 failed) |
| 9 | The older AutoCount sign-in client connected to its base URL without the egress guard | Tenant-set address not passed through the egress guard | Closed `6e139a9201` | `tests/test_tenant_address_egress.py` (1 failed) |
| 10 | A stored CRM key could be sent to a plain http:// CRM address | Secret sent without transport check | Closed `f643932531` | `tests/test_tenant_address_egress.py` (2 failed) |
| 11 | An open live-update socket (staff, embed) kept receiving frames after sign-out, block, permission or membership loss, module or tenant switch-off; an embed socket outlived its token | Authorisation checked only at the handshake | Closed `ab632eefca`, `541604aaa4` | `tests/test_omnichannel_ws.py`, `tests/test_omnichannel_webchat_outbound.py` (6 + 1 failed) |
| 12 | Sign-in and staff pages could be framed by any site (clickjacking); the open-segment match also let `/wa-callback<anything>` skip the policy | Missing frame policy; prefix match instead of exact segment | Closed `781624565d`, `95b1ffd1be` | `middleware.test.ts` (11 failed, then 1 failed for the exact-path fix) |
| 13 | Frontend runtime dependencies with published advisories (next, next-auth, @auth/core, nodemailer, @faker-js/faker and transitive) | Outdated or unused dependencies | Partly closed `788d44e731`, `ec4d44575d`: `npm audit --omit=dev` 13 -> 4 (critical 2 -> 0). Still open: postcss (high, via next), zod (high), i18next (moderate), next (moderate, via postcss) -> FOSS-29 | `npm audit --omit=dev` on main vs head; build and vitest green |

## 2. Coverage of FOSS-20..30

Checked against the code on the PR head. None of FOSS-20..30 is closed outright by this branch.

| Lane goal | Overlap with this PR | Still open (owned by that lane) |
|---|---|---|
| FOSS-22 | `url_guard.public_addresses` / `guarded_client` now shared | The AutoCount SQL source host: `modules/autocount/sql_source/runtime.py` untouched, no egress guard |
| FOSS-24 | `ideation/services/phone_verify.py` calls the CRM through `guarded_client` (https only) | Phone verify enumeration; tenant suspension check |
| FOSS-26 | Share-link password throttle on the file-serve route (finding 3) | CSV and ZIP export paths |
| FOSS-27 | Impersonation ceiling re-checked on every request (finding 1) | Token hashing, embed token `exp` and age cap |
| FOSS-29 | Next 15.5.31, NextAuth 4.24.15; @auth/core, nodemailer, faker removed | postcss, zod, i18next advisories above; python-jose, ecdsa; API docs exposure; environment default; PDF fetch |
| FOSS-30 | Workspace member tenant (finding 5) and embed connection id (finding 6) | The three other stored references named in FOSS-30 |
| FOSS-20, 21, 23, 25, 28 | No overlap found in this diff | All of their scope |

## 3. Who loses access (every new refusal)

| Refusal | Who could be refused | Legitimate caller still passes |
|---|---|---|
| Impersonation falls back to the real user (no error) | An admin impersonating a user whose roles grew past the admin's own after start | `test_impersonation.py` start/stop and normal session tests green |
| 403 issuing a pull key without `autocount.sync.read` (the one `SNAPSHOT_ENTITY_READ_PERMISSION` key) | Users holding `autocount.pull.manage` but not `autocount.sync.read`. Tenant Admin holds all installed-module keys (`tenant_admin_grant`), so Admin is unaffected; keys already issued keep working. Issuing is staff-UI only (`/autocount/pull`), no CRM or Sorento caller. This PR also hides Issue key for such users (`pull-view.tsx`, test in `use-pull-list-config.test.tsx`), so the UI never offers a guaranteed 403 | `test_s10_s4_pull_key_routes.py` admin issue path |
| None (silent 403s removed, crew finding s1) | `/autocount/pull` and `/autocount/find` asked for `/autocount/companies` for users without `autocount.companies.read` and got 403s. They now check the right first: no companies request, Pull offers neither Create action, Find shows no search, and both show the permission hint naming the missing right (`AutoCount Companies: View`, plus `AutoCount Sync: View` for Issue key). The closed Build snapshot dialog also asked for company `''` (`/autocount/companies/`, which redirects to the list); `useAutocountCompany` now asks for nothing until a company is picked. Users with the right see no change apart from that wasted call gone | `use-pull-list-config.test.tsx`, `use-autocount-pull.test.ts`, `use-autocount-company.test.ts`, `find-document-view.test.tsx` |
| 429 on the file-serve route after repeated wrong passwords | Only requests that carry a password header; the no-password and correct-password paths are not counted | `test_document_sharing.py` serve tests |
| 403 giving Edit without Manage documents | Sharers without `documents.manage` (before: they could give Edit to people and to workspace links). An Edit grant a manager already gave stays when such a sharer edits the share (`test_an_edit_grant_a_manager_gave_stays_when_a_sharer_edits_the_share`); the dialog locks Editor so the UI never sends it | share dialog tests |
| 409 saving a calendar address another user signs in with or set; DWD sync reads the login email only | A user who typed a shared room or colleague calendar under domain-wide delegation; the sync logs an error for such old rows | `test_meetings_shared_calendar.py` own-address tests |
| 422 adding a member from another tenant or a trashed user | No UI path offers those users; only crafted calls | `test_omnichannel.py` member tests |
| 409 re-saving an embed connection id held by another tenant | The same tenant re-saving its own id still upserts (seed scripts) | `test_ideation_embed.py` |
| Egress guard / https-only on tenant-set CRM, Sorento, AutoCount and SMTP addresses | A tenant whose CRM, Sorento or AutoCount base URL or SMTP host is a private address or plain http. Prod CRM origin is https. Development loopback stays exempt (`dev_loopback_exempt`, `_dev_local_exempt`). The platform SMTP row (deployment relay) may use any host (`operator_owned`). The newer AutoCount client already had this guard, so the older client now matches it | `test_tenant_address_egress.py`, `test_smtp_host_guard.py` allow cases |
| 4403 on an open socket | Staff after sign-out, block, permission or membership loss (an expired staff token alone does NOT close it). Embed sockets at token expiry: the widget renews at about 80% of the token life (`omnichannel-embed/use-embed-session.ts`) and the socket client reconnects with the fresh token after a 4403, retry budget reset on every open (`services/conversation-service.real.ts:345`) | `test_omnichannel_ws.py` live-socket tests |
| `frame-ancestors 'self'` + `X-Frame-Options: SAMEORIGIN` on sign-in and staff pages | Any site framing a staff page. Every partner frame lives under an open segment and keeps its policy: the CRM frames `/public/feedback/board` and `/public/feedback/share` (`feedback-link-contract.md`), embeds use `/embed/feedback` and `/embed/omnichannel`, public forms and documents `/public/*`, the portal `/portal/*`, the Meta callback `/wa-callback`. The planner3d page is top-level by contract (`planner3d/module-contract.md` item 10) | `middleware.test.ts` open-segment cases |

## 4. Security review on the PR head (lane TAKEOVER-FOSS-11)

Run on `950951ff` (security-reviewer, read-only). No blockers. Fixed in this PR, each with a red-first test:

| Review item | Fix | Test |
|---|---|---|
| A trashed staff user kept an open live socket and could open a new one (trash changes neither status nor the revocation stamp) | `user_session_valid` refuses a trashed user, so the socket, its re-check and the media route all follow REST (`app/dependencies.py`) | `test_omnichannel_ws.py::test_a_staff_socket_closes_when_its_user_is_trashed` |
| A revoked share's edit grants came back when a non-manager re-opened the dialog or re-enabled the link | Re-enabling without Manage documents turns every edit grant into view; a manager keeps them (`share_service.py` `_drop_edit_grants`) | `test_document_sharing.py` revoked-link tests (5) |
| The development loopback exemption matched any host name starting with "127." | Address literal check (`ipaddress.is_loopback`) plus `localhost` (`url_guard.dev_loopback_exempt`) | `test_tenant_address_egress.py::test_the_development_loopback_exemption_is_an_address_not_a_name_prefix` |
| Share dialog let a non-manager widen a restricted share stored as Editor, or anyone make it a public link under a view-only ceiling (guaranteed 403) | Widen as Viewer in both cases | `share-dialog.test.tsx` widen tests (3) |
| (code review) A change that left a revoked share revoked still dropped its edit grants | Only re-enabling drops them | `test_document_sharing.py::test_a_sharer_editing_a_revoked_link_it_leaves_revoked_keeps_the_grants`, `..._re_enabling_a_revoked_link_with_edit_is_refused` |

Left open, each with its owner (stored rows written before these fixes, or outside this branch's fixes):

| Open item | Owner |
|---|---|
| Cross-tenant `workspace_members` rows written before `a3078f11` stay; `member_exists`, `member_ids_subset` and `key_workflows.py` `omnichannelMember` read them without the user-tenant join. Needs a cleanup migration or the join | FOSS-30 / TAKEOVER-FOSS-TENANT |
| Meetings: calendar ownership is "not someone else's" only; duplicate `calendar_email` rows saved before `5a0ef52d` keep syncing; no unique index on `(tenant_id, lower(calendar_email))` | TAKEOVER-FOSS-TENANT |
| Pull keys issued before `ac4f101e` by issuers without `autocount.sync.read` keep reading goods received notes; needs a sweep | TAKEOVER-FOSS-TOKEN |
| The impersonation banner (`ImpersonationService.current`) does not apply the per-request ceiling, so it can say "impersonating" while the admin acts as themselves | FOSS-27 |
| `url_guard.public_addresses` calls `getaddrinfo` with no deadline (slow resolver can stall a dispatcher pass) | FOSS-22 / TAKEOVER-FOSS-NET |
| The older `modules/autocount/http_client._is_dev_local_host` keeps the "127." name-prefix match (development only) | TAKEOVER-FOSS-NET |
| `settings.environment` defaults to "development", which turns on every development exemption on a host started without it | FOSS-29 |
| `/portal/**` and `/public/**` pages (password entry, upload) can be framed by any site, by design | TAKEOVER-FOSS-FILES |
| Any `documents.share` holder can edit or revoke any share in the tenant (no owner scoping) | TAKEOVER-FOSS-FILES |
