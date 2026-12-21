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

Core alembic + ideation module alembic, one revision each, single head each:

1. add `*_hash` (unique index) and, for links shown again, `*_enc`;
2. make the plaintext column nullable;
3. backfill `*_hash = encode(sha256(convert_to(plaintext, 'UTF8')), 'hex')` in one UPDATE per
   column, so every link already emailed or shared keeps working;
4. lookups switch to the hash; new rows store no plaintext.

Downgrade drops the new columns. Rows created after the deploy have no plaintext, so after a
rollback their links stop working (legacy rows still work); reset / invite / email-change are
short-lived (60 min / 7 days / TTL) and can be re-sent.

Follow-up (later release, NOT this PR): seal the legacy plaintext of reversible links into
`*_enc`, then null every plaintext column and drop it.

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
fall-back): the admin is signed back to themselves, not signed out.
