# FOSS-27 stored token hardening (plan)

Lane TAKEOVER-FOSS-TOKEN. Finding FOSS-27 of the REG5-R20 Shared Service pen-test fix plan.
Already closed elsewhere (TAKEOVER-FOSS-11, `REG5-R20-findings.md` row 1): the impersonation
permission ceiling re-checked on every request. This lane closes the rest of FOSS-27.

## Owner intent

A leaked database or backup no longer yields working reset, invite, email-change, share or
feedback links; an embed assertion without an expiry is refused; an impersonation session ends
after a maximum age.

## General cause

Bearer secrets stored and trusted without hashing, expiry or maximum age.

## 1. Stored link tokens (inventory, `git grep token_urlsafe` on main d64884968f2)

| Table (schema) | Column(s) today | Link | Shown again later? | New storage |
|---|---|---|---|---|
| `invite_tokens` (public) | `token` | invite + password reset `/change-password?token=` | no (mailed once) | `token_hash` only |
| `email_change_requests` (public) | `old_token`, `new_token` | `/approve-email-change`, `/verify-email-change` | no (mailed once) | `old_token_hash`, `new_token_hash` only |
| `file_shares` (public) | `token` | document share `/public/documents/{token}` | yes (share dialog, Shared with me) | `token_hash` + `token_enc` (Fernet) |
| `ideas` (app_ideation) | `status_token` | feedback status page `/public/feedback/{token}`, `/public/ideas/{token}` | yes (outbound messages rebuild it) | `status_token_hash` + `status_token_enc` |
| `idea_contact_links` (app_ideation) | `token` | personal feedback board `/public/feedback/board/{token}` | yes (one live link re-sent) | `token_hash` + `token_enc` |
| `idea_share_links` (app_ideation) | `token` | feedback share `/feedback/share/{token}` | yes (one live link re-shown) | `token_hash` + `token_enc` |

Out of scope (already hashed or not a stored link capability, checked): API keys of
omnichannel / autocount pull / dashboards / hub / lead capture / planner3d / ideation build keys
(prefix + hash already), webhook signing secrets (must be reversible to sign), partner connect
state (already `_hash_state`), planner3d design ids. Listed as a finding for a later sweep:
planner3d `design_service` edit tokens and studio tickets (read separately).

### One helper

`app/link_tokens.py`: `hash_token` (sha256 hex), `seal` / `unseal` (Fernet through
`app/secrets.py`), and a `LinkToken` descriptor every model uses, so each table keeps its
attribute name (`row.token`, `idea.status_token`) and every call site keeps working:

- write: `row.token = raw` sets the hash (and the sealed copy where the link is shown again) and
  leaves the plaintext column empty;
- read: the raw value of this request, else the unsealed copy, else the legacy plaintext;
- lookup: `Model.token.matches(raw)` compares `token_hash` with `hash_token(raw)`.

A database dump alone no longer gives a working link: the hash is not the URL value and the
sealed copy needs `FERNET_KEY`, which is not in the database.

### Migration (back-compat)

Core alembic `foss27_link_token_hash` + ideation module alembic `0027_ideation_link_token_hash`,
single head each. Steps (`app/link_tokens_migration.py`, frozen once applied):

1. add `*_hash` and, for links shown again, `*_enc` (nullable); make the plaintext nullable;
2. backfill `*_hash = encode(sha256(convert_to(plaintext, 'UTF8')), 'hex')` in keyset batches
   of 10,000 rows (by `id`), so every link already emailed or shared keeps working; for the
   mailed-once tokens (`invite_tokens`, `email_change_requests`) the same UPDATE clears the
   plaintext (crew review, fix 1);
3. build the unique hash index once, after the backfill;
4. install a `BEFORE INSERT OR UPDATE` trigger per table: during a blue/green deploy the old
   colour keeps serving and still writes plaintext; the trigger hashes it (and clears it for
   the mailed-once tokens), so no link minted in that window is lost;
5. lookups switch to the hash; new rows store no plaintext.

Everything runs in the migration's own transaction (no side connection, no mid-run COMMIT).
Lock risk: `ALTER TABLE ... ADD COLUMN` takes the table's ACCESS EXCLUSIVE lock, held until the
migration commits, so reads and writes of these six tables wait for the whole backfill (old
colour included). This is also what guarantees no row slips past the backfill.

Timing on a local Postgres 16 with synthetic rows (1,000,000 per table, fake values):

| Step | Rows | Seconds |
|---|---|---|
| core `invite_tokens.token` | 1,000,000 | 13.7 |
| core `email_change_requests.old_token` | 1,000,000 | 22.6 |
| core `email_change_requests.new_token` | 500,000 | 12.7 |
| core `file_shares.token` | 1,000,000 | 33.6 |
| core revision total (with index build + triggers) | | 90 |
| ideation revision total (`ideas`, `idea_contact_links`, `idea_share_links`) | 3,000,000 | 116 |

Rule for the deploy (DEPLOY.md: a migration over about 4 minutes aborts the deploy): at up to a
few hundred thousand rows per table the two revisions take seconds; at around 1M rows per table
they take about 3.5 minutes together, so run them out of band first (`SKIP_MIGRATIONS=1` path).
Production counts were not available; crew should check
`select count(*)` on the six tables before deploy.

Round trip checked: main `bootstrap_db` -> this branch `bootstrap_db` (upgrade, 6M rows hashed)
-> `downgrade` both heads (3 s, no FOSS-27 column/trigger left) -> `upgrade` again -> second
`bootstrap_db` (5 s, idempotent, drift guard clean). After upgrade: 0 plaintext left in
`invite_tokens` / `email_change_requests`, every reshown row's hash equals sha256 of its legacy
plaintext, ORM lookups by hash find legacy links, an old-colour INSERT is hashed by the trigger.

Downgrade drops triggers, functions, indexes and the new columns; the plaintext stays nullable.
After a rollback, links minted after the deploy stop working (no plaintext) and the
mailed-once links whose plaintext was cleared stop working too (60 min / 7 days / TTL, re-send).
Since F50 **do not downgrade past FOSS-27**: the first housekeeping pass (as soon as the new version
starts, even if that deploy is then aborted) leaves old share, board and status links only in the
hash and `*_enc` columns, which the downgrade drops, so every one of them would be lost for good.
Rolling back the code alone is safe: any version since FOSS-27 reads the sealed copy.

Follow-up F50 (FOSS-27-B), first half, done: the dispatcher's housekeeping seals the legacy
plaintext of reshown links into `*_enc` and nulls it (`seal_legacy_link_tokens`), and replaces the
`share:<token>` actor of old workflow runs with `share:<share id>` (`hide_share_tokens_in_runs`).
No migration: it needs the Fernet key, runs in batches of 500, skips locked rows and picks them up
on a later pass. Check after the deploy that the plaintext is gone:
`select count(*) from file_shares where token is not null` (the same for
`app_ideation.idea_contact_links` and `app_ideation.idea_share_links`, and `status_token` on
`app_ideation.ideas`). Without `FERNET_KEY` nothing is touched.

Second half, a release after that count is 0 on production: drop the plaintext columns, the
triggers and the descriptor's legacy fallback. Not in the same release: the running version still
selects the column while a deploy swaps, and after a rollback.

Still open after that: the omnichannel message log and the ideation mail bodies keep the links they sent
(section 6 and S3 of section 7).

## 2. Assertions without `exp`

Externally signed assertions are decoded with `options={"require_exp": True}`:

- `modules/ideation/services/embed.py` (feedback embed, CRM-signed);
- `modules/omnichannel/services/embed_session_service.py` (webchat embed, host-signed).

Already requiring `exp`: `modules/connector/crypto.py` (int `exp` check), planner3d studio
(`exp` check after decode). Self-issued tokens (`app/security.py`, ideation portal) are minted
with `exp` by our own code.

A missing `exp` is a 401 with code `invalid_assertion` and the message
"Assertion must carry an exp claim."

## 3. Impersonation maximum age

Setting `impersonation_max_age_minutes` (default 60). In `_maybe_apply_impersonation`, a session
older than the cap is ended (`ended_at` set) and the request runs as the admin (the existing
fall-back): the admin is signed back to themselves, not signed out. `GET /impersonation/current`
(the banner) ends it the same way, so the banner never says "impersonating" past the cap.

## 4. Other leaks found while testing (same cause class)

- Dev "no mail connection" fallback (`email_service.py`) logged the full link in every
  environment: the log line now masks `token=`; the full link prints to the console only when
  `ENVIRONMENT=development`.
- Anonymous public-edit uploads attributed the file event to `share:<token>`: now
  `share:<share id>`.
- The email outbox (`email_outbox`) kept the rendered reset, invite and email change mail with
  the raw token, so a dump (or the Email log, which serves the stored body to tenant admins)
  still yielded a working link (security review on the head). See section 6.

## 5. Fail closed without the key

A reshown link needs `FERNET_KEY`: without it, creating one answers 503 "Links cannot be created
or shown right now: the link encryption key is not configured." and writes nothing; with a
changed key, showing one answers 503 "This link can no longer be shown: the link encryption key
changed..." and never falls back to plaintext. The link itself still opens (hash lookup).

## 6. Stored mail (`email_outbox`)

- The stored body never holds a link token: `_enqueue` replaces it with the placeholder
  `link-token-hidden` (`app/link_tokens.py`). A mail still to be sent keeps the token sealed in
  `email_outbox.link_enc`; the dispatcher puts it back in memory for the send only, then clears
  `link_enc`. Without a connection (dev delivery) nothing is sealed: the mail is "sent" at once.
- Fails closed: with a connection and no `FERNET_KEY`, the request answers 503 before any outbox
  row is written. A sealed token that cannot be read fails that mail ("key changed"), the
  connection stays healthy, and no mail with a broken link goes out.
- Migration `foss27_outbox_link_mask` (core, after `foss27_link_token_hash`) adds `link_enc` and
  masks the token in every SENT link mail, keyset batches of 10k. Synthetic 1M-row outbox
  (798k link mails): 94 s first run, 0 rows / 2 s on a re-run; down, up, down round trip clean.
  The outbox is bounded by `email_outbox_retention_days`, so real counts are far smaller. Lock:
  the ADD COLUMN holds `email_outbox` ACCESS EXCLUSIVE until commit, so mail enqueue and the
  dispatcher wait for the mask (seconds at real volume).
- Housekeeping sweep `hide_stored_link_tokens` (dispatcher first pass, then every prune cycle):
  masks SENT link mails written with a raw token (by the old colour during blue/green), and
  seals FAILED / CANCELLED ones so an operator retry still sends a working link. PENDING rows
  written by the old code are masked right after the new dispatcher sends them.
- Out of scope: the omnichannel message log and ideation mails carry reshown links (status,
  board), the same class as F50.

## 7. Crew security review on 6e234729 (should-fix)

- S1 lock timeout: each FOSS-27 upgrade (`foss27_link_token_hash`, `foss27_outbox_link_mask`,
  ideation `0027_ideation_link_token_hash`) first runs `SET LOCAL lock_timeout = '5s'`
  (`set_lock_timeout`, frozen helper). Checked on PG 16: with another session holding a lock on
  `email_outbox`, the upgrade stopped after about 6 s with `LockNotAvailable`, the version
  stayed put, and a retry after the lock was released went through. Before deploy, check the
  row counts of the token tables and `email_outbox` on production (timings in section 1 and 6
  are for 1M rows).
- S2 embed `exp` ceiling: an assertion whose `exp` is more than 15 minutes ahead (plus 60 s
  clock skew) is refused `401 invalid_assertion` "Assertion exp must be at most 15 minutes
  ahead." (`app/assertions.py` `exp_too_far`, ideation `embed.py`, omnichannel
  `embed_session_service.py`). Who loses access: an issuer minting assertions longer than
  15 minutes. The omnichannel guide documents `iat + 900`; the ideation tests mint 2 minutes.
- S3 plain-text mail bodies: ideation board and status link mails and portal one-time codes go
  through `enqueue_raw` and are stored as written. Tracked with F50, not in this PR.
