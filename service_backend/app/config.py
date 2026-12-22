"""Configuration settings for the FastAPI application."""
import logging
from typing import List, Union

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Sorento's per-request ingest ceiling (`MAX_BATCH` on their side): the hard
# upper bound for `autocount_sink_batch_size`. Lives here (not in the module)
# because the validator below needs it and core config must not import from
# `modules/`; `modules/autocount/sinks_sorento.py` re-exports it under the
# same name.
SORENTO_MAX_BATCH = 1000


class Settings(BaseSettings):
    """Application settings loaded from environment variables (.env)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Database
    database_url: str

    # JWT Authentication (shared secret: FastAPI issues, FastAPI verifies)
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60 * 24  # 24h, matches NextAuth maxAge

    # Long-session expiry when the user checks "Remember me" (plan 10 D4).
    # The backend JWT exp is the real session boundary either way.
    remember_me_expire_minutes: int = 43200  # 30d

    # Maximum age of an impersonation session (FOSS-27). Past it the session
    # ends and requests run as the admin again (signed back to themselves,
    # never signed out). Env IMPERSONATION_MAX_AGE_MINUTES.
    impersonation_max_age_minutes: int = 60

    # ── Auth hardening (plan 10) ─────────────────────────────────────────────
    # Single-use token TTLs (per-tenant control = BL-039).
    reset_token_ttl_minutes: int = 60
    invite_token_ttl_minutes: int = 10080  # 7d
    # Change-email ceremony (plan sprint-2/04) - ONE window for the whole
    # request (old-side approve AND new-side verify share it).
    email_change_token_ttl_minutes: int = 60
    # Public self-signup kill-switch (D3) - BL-032 re-enables with real tenant
    # provisioning. While false the endpoint 404s.
    signup_enabled: bool = False
    # Honor X-Forwarded-For only when deployed behind a known proxy - false for
    # direct uvicorn in dev, or attackers mint fresh counters per spoofed header.
    trust_proxy_headers: bool = False
    # Proxies whose X-Forwarded-For is believed (CSV of IPs/CIDRs). Empty =
    # nobody, even with trust_proxy_headers on; an invalid entry = nobody. The
    # resolver walks the chain right-to-left and takes the first untrusted hop
    # (issue #118 - the old first-hop read was forgeable). Keep it equal to
    # gunicorn's FORWARDED_ALLOW_IPS (docker-compose.yml) so both walks agree.
    trusted_proxies: str = ""
    # Dual throttle policy (D6): email = temp lock (never permanent - a hard
    # lockout is an attacker DoS on victims); IP = window throttle.
    throttle_email_max_fails: int = 5
    throttle_email_window_minutes: int = 15
    throttle_email_lock_minutes: int = 15
    throttle_ip_max_fails: int = 20
    throttle_ip_window_minutes: int = 15
    # Public-form submissions per IP (plan sprint-3/02 D12). Higher ceiling than
    # login (legit event registration is bursty) but still spam-bounded.
    throttle_form_public_max_fails: int = 30
    throttle_form_public_window_minutes: int = 15
    # Public document-share access per IP (plan sprint-3/05 D6) - own bucket for
    # failed unlock attempts + anonymous uploads.
    throttle_doc_share_max_fails: int = 30
    throttle_doc_share_window_minutes: int = 15
    # Profile Portal auth per IP (plan sprint-4/06 slice 0a, AC-06-16) - own
    # bucket so portal login/OTP/forgot/set-password spam never locks the staff
    # login bucket. Window-throttle like IP (no permanent lock).
    throttle_portal_max_fails: int = 20
    throttle_portal_window_minutes: int = 15
    # Omnichannel embed session exchange per IP (plan sprint-4/11H, AC-11H-08) -
    # own bucket so assertion-exchange spam never locks the staff login bucket.
    # Window-throttle like IP (no permanent lock).
    throttle_embed_max_fails: int = 30
    throttle_embed_window_minutes: int = 15
    # Claude connector OAuth (plan sprint-4/19) - DCR + token failures per IP;
    # window-throttle (no permanent lock).
    throttle_connector_max_fails: int = 30
    throttle_connector_window_minutes: int = 15
    # tools/call per grant: calls per window.
    throttle_connector_call_max: int = 120
    throttle_connector_call_window_minutes: int = 1
    # Web chat visitor session/message endpoints (plan sprint-4/34 / A7b S2,
    # AC-WEB-30, D-A7B-22) - own bucket, TWO independent key namespaces
    # (`ip:<ip>`, `v:<visitorId>`) so a single busy office IP and a single
    # abusive visitor id are rate-limited independently. Window-throttle like
    # IP (no permanent lock - a public chat widget must self-heal).
    #
    # The IP ceiling is deliberately HIGH (review round 1, S7). Unlike every
    # other bucket here, a "fail" is not a failed credential attempt: it is
    # one ordinary page view of the customer's website (the loader starts a
    # session on load) or one visitor message. The whole budget is shared by
    # an entire egress IP - one NAT'd office, one school, one CGNAT range -
    # and on 429 the loader renders nothing at all, so the customer sees the
    # widget "randomly disappear" with no signal on the page. The per-visitor
    # namespace (`v:<visitorId>`, unchanged) is the actual abuse control; the
    # IP ceiling is the crude backstop against a single host minting fresh
    # visitor ids. A session start that presents an ALREADY-VALID token for
    # the channel (a page reload by a visitor who has been here before) does
    # not spend an IP token at all - see `routers/webchat_public.py`.
    throttle_webchat_max_fails: int = 600
    throttle_webchat_window_minutes: int = 5
    # AutoCount pull gateway per IP (sprint-5/10 S4, AC-10-35) - own bucket,
    # mirrors throttle_embed_*. A 401 (missing/malformed/unknown/revoked key)
    # records one failure; every other outcome (403/404/409/429/2xx) never
    # touches it - the gateway's own business gates (one `building` snapshot
    # per triple, the 60s build cooldown) bound volume structurally.
    throttle_pull_max_fails: int = 30
    throttle_pull_window_minutes: int = 15
    # Per-KEY request budget (sprint-5/10 S4 security round 1, MEDIUM 4) -
    # generous defaults: Appendix A7 suggests a consumer polls a snapshot
    # every 5s, so 600 requests / 5 minutes is comfortably above legitimate
    # traffic for one key while still bounding an out-of-scope probing spree.
    throttle_pull_key_max_requests: int = 600
    # Ideation build write-back per IP (AC-STB-16): failures (401s) only.
    throttle_build_max_fails: int = 5
    throttle_build_window_minutes: int = 15
    # Ideation public status-page comments (plan 19, AC-19-30): posts per token
    # and per client IP per window (every successful post counts).
    throttle_idea_comment_token_max: int = 5
    throttle_idea_comment_ip_max: int = 20
    throttle_idea_comment_window_minutes: int = 15
    # Idea portal (lane IDEA-PORTAL): comments per signed-in principal per window.
    throttle_idea_portal_comment_max: int = 20
    throttle_idea_portal_comment_window_minutes: int = 60
    throttle_idea_portal_submit_max: int = 10
    throttle_idea_portal_upload_max: int = 100
    # Personal feedback link exchange (lane PUBLIC-IDEAS-BOARD): failed
    # (unknown / cancelled) link exchanges per client IP; window-throttle.
    throttle_idea_feedback_link_max_fails: int = 20
    throttle_idea_feedback_link_window_minutes: int = 15
    # Files read through a feedback share link (lane FEEDBACK-IMAGE-PREVIEW):
    # every read (thumbnails + previews) per client IP; window-throttle.
    throttle_idea_share_file_max: int = 600
    throttle_idea_share_file_window_minutes: int = 15
    # Share-link phone step (lane FEEDBACK-SUBSCRIBE): send/verify requests per
    # client IP and per phone; window-throttle (the product also locks a phone).
    throttle_idea_follow_phone_max: int = 10
    throttle_idea_follow_phone_window_minutes: int = 15
    throttle_pull_key_window_minutes: int = 5
    # Lead Capture gateway (plan 64 AC-64-72): 401s per IP, requests per key.
    throttle_lead_gateway_max_fails: int = 30
    throttle_lead_gateway_window_minutes: int = 15
    throttle_lead_gateway_key_max_requests: int = 600
    throttle_lead_gateway_key_window_minutes: int = 5
    # Hub Connector hub read API: bad keys per IP, then requests per key.
    throttle_hub_api_max_fails: int = 30
    throttle_hub_api_window_minutes: int = 15
    throttle_hub_api_key_max_requests: int = 300
    throttle_hub_api_key_window_minutes: int = 5
    # Planner 3D gateway (lane PLANNER-3D-S1, contract 2.1 + 4): failed keys per IP,
    # and the per-key request budget (600 per 5 minutes, the lead-capture defaults).
    throttle_planner3d_gateway_max_fails: int = 20
    throttle_planner3d_gateway_window_minutes: int = 15
    throttle_planner3d_gateway_key_max_requests: int = 600
    throttle_planner3d_gateway_key_window_minutes: int = 5
    # Public bathroom planner page (PLANNER-3D-PUBLIC-S1): every request counts per IP.
    # One visit is about 3 calls; 120 per 5 minutes leaves room for retries and reloads.
    # Public planner (PLANNER-3D-PUBLIC-S1): serve the neutral sample catalogue when a tenant
    # has no catalogue connection. Honoured only with ENVIRONMENT=development.
    planner3d_sample_catalogue: bool = False
    throttle_planner3d_public_max_requests: int = 120
    throttle_planner3d_public_window_minutes: int = 5
    # Public planner Save (PLANNER-3D-PUB-S3, contract 7.3): every Save attempt counts.
    throttle_planner3d_save_max_requests: int = 10
    throttle_planner3d_save_window_minutes: int = 60
    # Public planner render (PLANNER-3D-PUB-S5, contract 7.3): every render request counts.
    throttle_planner3d_render_max_requests: int = 5
    throttle_planner3d_render_window_minutes: int = 60
    # Designer studio guest start (SS-STUDIO-ADAPTER-S4 G3): each start makes a design, 5 per IP per hour.
    throttle_planner3d_studio_start_max_requests: int = 5
    throttle_planner3d_studio_start_window_minutes: int = 60
    # Every studio guest request (editor reads, draft saves, prices), per IP.
    throttle_planner3d_studio_guest_max_requests: int = 300
    throttle_planner3d_studio_guest_window_minutes: int = 5
    throttle_dashboards_gateway_max_fails: int = 20
    throttle_dashboards_gateway_window_minutes: int = 15
    throttle_dashboards_gateway_key_max_requests: int = 600
    throttle_dashboards_gateway_key_window_minutes: int = 5
    # Omnichannel replace-token attempts per channel (plan 42).
    throttle_channel_token_max: int = 10
    throttle_channel_token_window_minutes: int = 10
    # Profile Portal email one-time-code TTL (short - emailed login fallback).
    profile_otp_ttl_minutes: int = 10
    # Form upload caps (D12). Per-file hard ceiling (DoS guard - capped reads
    # never buffer beyond this) + per-submission total. Field-level maxSizeMb
    # (author setting) is enforced under this ceiling.
    form_upload_max_file_mb: float = 10
    form_upload_max_total_mb: float = 25

    # API Server
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # Frontend origin - used to build invite / set-password / reset links.
    frontend_url: str = "http://localhost:3001"

    # CORS - Next.js auto-bumps ports (3000 -> 3001 ...); parallel worktree
    # builds (sprint-4/23 T3/T5) run their own frontend on 3001..3005, each
    # talking to its own backend port - cover the whole local range so a
    # sibling worktree's :3001/3002/... build isn't silently CORS-blocked.
    cors_origins: str = (
        "http://localhost:3000,http://localhost:3001,http://localhost:3002,"
        "http://localhost:3003,http://localhost:3004,http://localhost:3005"
    )
    # Tenants live on subdomains (plan 07 §6) - allow <slug>.localhost in dev
    # (any of the local frontend ports) and <slug>.<prod-domain> in prod
    # (override in env).
    cors_origin_regex: str = r"http://[a-z0-9-]+\.localhost:300[0-5]"

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: Union[str, List[str]]) -> str:
        if isinstance(v, list):
            return ",".join(v)
        return v

    @property
    def cors_origins_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    # AutoCount write gate (plan 63): comma list of books that may be written, inside the
    # code ceiling in modules/autocount/write_back/guard.py.
    autocount_write_allowed_books: str = "db3"

    @property
    def autocount_write_allowed_books_list(self) -> List[str]:
        return [b.strip() for b in self.autocount_write_allowed_books.split(",") if b.strip()]

    # FOSS-22: host names (or host:port pairs) an AutoCount SQL source may use
    # although they point at a private address. Operator setting, never
    # tenant-editable; the default is the production SQL relay name (the pinned
    # compose gateway, documentation/ops/sorento-sql-relay.md). Every other
    # private, loopback, link-local or metadata host is refused at save and
    # before connecting (modules/autocount/sql_source/host_guard.py).
    autocount_sql_allowed_hosts: str = "host.docker.internal"

    @property
    def autocount_sql_allowed_hosts_list(self) -> List[str]:
        return [h.strip() for h in self.autocount_sql_allowed_hosts.split(",") if h.strip()]

    # Plan 72 (AUTOCOUNT-PROJECT-SYNC S0): comma list of books the project
    # registrations feed may read. Default the test book only (owner: db3,
    # never db1 / db2 while the feed is being proven); widen per environment.
    autocount_project_registrations_feed_books: str = "db3"

    @property
    def autocount_project_registrations_feed_books_list(self) -> List[str]:
        return [
            b.strip() for b in self.autocount_project_registrations_feed_books.split(",")
            if b.strip()
        ]

    # Plan 72 - the pause between two backfill days of the project
    # registrations feed (contract 2.15 section 2: one call in flight per book
    # with a pause between days), so a 20-year walk never hammers the book.
    autocount_project_registrations_day_pause_seconds: float = 1.0
    # SS-BACKFILL-CHUNKED - one doc-feed backfill JOB reads days for at most
    # this long, then saves `next_day` and queues the next segment, so a
    # multi-year backfill never meets `jobs.run`'s soft time limit
    # (`background_job_soft_time_limit_seconds`, 7200). 30 minutes also frees
    # the shared `jobs` slot between segments for the other AutoCount jobs.
    autocount_doc_feed_backfill_segment_seconds: int = 1800

    # AutoCount project registration (plan 71): the admin switch of the four
    # /api/v1/autocount/project-registrations routes. OFF = every route refuses
    # VENDOR_UNSUPPORTED with no AutoCount call, and the capability feed says so.
    # Read per call (env AUTOCOUNT_PROJECT_REGISTRATION_ENABLED).
    autocount_project_registration_enabled: bool = False

    # AutoCount write timeout read-back: how many times a write that timed out and reads back as not
    # saved is sent again (0 = never resend, read back only). Read per call (env
    # AUTOCOUNT_WRITE_TIMEOUT_RETRIES); AutoCount itself governs whether a repeat applies.
    autocount_write_timeout_retries: int = 1

    # Environment. FOSS-29: "production" when ENVIRONMENT is unset, so a host
    # started without it runs no development relaxation (unsigned webhooks, the
    # AI stub, loopback hosts, open API docs ...). Dev boxes, CI, the test suite
    # (tests/conftest.py) and crew test copies (scripts/test-copy.sh) set it.
    environment: str = "production"
    debug: bool = False
    # Demo/operator login accounts are created at boot ONLY when this explicit
    # non-prod flag is set (default off) and never when environment is
    # "production". Passwords come from the two env vars below; when blank a
    # random one is generated and printed once to the dev console.
    seed_demo_users: bool = False
    seed_demo_password: str = ""
    seed_platform_admin_password: str = ""

    # ── Integration core (plan 09) ──────────────────────────────────────────
    # Core Fernet key for encrypting connection credentials at rest
    # (app/secrets.py). Ephemeral per-process key when unset (dev only - set a
    # stable FERNET_KEY in prod or stored credentials die on restart).
    fernet_key: str = ""

    # Platform-default SMTP - seeded into the PLATFORM tenant's `connections`
    # row at bootstrap (zero-touch on-prem). Unset = no row = dev-log fallback.
    platform_smtp_host: str = ""
    platform_smtp_port: int = 587
    platform_smtp_security: str = "starttls"  # starttls | ssl | none
    platform_smtp_username: str = ""
    platform_smtp_password: str = ""
    platform_smtp_from_email: str = ""
    platform_smtp_from_name: str = "Foundryx EMS"

    # Email outbox (plan 09 §5) - dispatcher cadence + retention housekeeping.
    # `email_dispatcher_enabled` is the explicit kill-switch (tests/one-off
    # scripts set it False) - never sniff the runtime for test frameworks.
    email_dispatcher_enabled: bool = True
    email_outbox_retention_days: int = 90
    email_dispatch_interval_seconds: float = 2.0
    email_send_timeout_seconds: int = 10

    # Workflow run retention (plan sprint-2/10 D4) - the scheduler minute-tick
    # prunes workflow_runs (+ cascade workflow_run_nodes) older than this window
    # so run history can't grow unbounded. Mirrors the email-outbox prune.
    workflow_run_retention_days: int = 30
    # Keyed workflow serialization. Redis leases are renewed while a run is
    # active; the beat backstop wakes durable Pending scopes older than the
    # recovery age without changing their state. Lease floor 30 seconds: the renew
    # thread also stamps the run heartbeat in the database before its next wait,
    # so the lease must outlast one slow renew plus that write.
    workflow_serialized_lease_seconds: int = 120
    workflow_serialized_recovery_age_seconds: int = 60
    # Workflow Redis action (S3): every workflow-data key carries a TTL so a
    # tenant's workflows can never grow platform Redis without bound. A blank
    # TTL on `set` (and keys created by increment / list push) gets the
    # default; an explicit TTL above the maximum is rejected at publish/run.
    workflow_redis_default_ttl_seconds: int = 7 * 24 * 3600
    workflow_redis_max_ttl_seconds: int = 30 * 24 * 3600
    # External Code runner (sprint-4/19 S4, D20). Unset = the Code action is
    # unavailable (editor warning, publish blocked). Builder Python NEVER runs
    # in this process - see code_runner/ and app/workflow_engine/code_runner.py.
    code_runner_url: str = ""
    code_runner_token: str = ""
    code_runner_timeout_seconds: float = 15.0

    # ── Import engine (plan sprint-3/09, F8) ────────────────────────────────
    # Global per-tenant cap defaults (import_settings row overrides). Enforced
    # fail-fast at upload. Heavy import files (source + error report) are pruned
    # after this global window; the job row + counts are kept forever.
    import_max_rows: int = 10_000
    import_max_file_mb: int = 10
    import_file_retention_days: int = 30

    # ── Background jobs (plan sprint-4/10) ──────────────────────────────────
    # Centralized background_jobs retention - the beat housekeeping pass prunes
    # TERMINAL jobs (done/failed/aborted) older than this window; running,
    # pending and needs_review jobs are never pruned.
    background_job_retention_days: int = 30
    # A RUNNING job whose worker has not heart-beaten (or, for a legacy /
    # pre-first-checkpoint row, has not started) for this long is treated as
    # orphaned - failed by ``JobService.fail_orphaned_running_jobs`` at app
    # startup and by the autocount scheduler when the in-flight job it would
    # skip for is this stale (prod incident 2026-09-07: a deploy's 30s drain
    # killed a 4-minute PO run and nothing released it). Well above any
    # legitimate gap between checkpoints (one page or one push batch); the
    # floor is 5 so a slow-but-alive page can never be reaped mid-flight.
    background_job_orphan_after_minutes: int = 15
    # Run the orphan sweep in the API process lifespan. Off for a process
    # that must never touch job state at boot (a one-off script, a rig).
    background_job_orphan_sweep_on_startup: bool = True
    # A PENDING job (``started_at`` NULL) older than this is a LOST message,
    # never a backlogged queue - the Celery message itself never reached a
    # worker (sprint-5/11 S2, incident 2026-09-21: a deploy restarted the
    # worker mid-``pending``, the message was lost, and the job sat for 8+
    # hours until an operator reset it by hand in SQL). Failed, never
    # re-dispatched (R6/D12/D13) - the next tick enqueues a FRESH job. Well
    # above any legitimate queueing wait. The field's OWN validator floor is
    # 15 (higher than the RUNNING-orphan floor of 5: a busy queue can
    # legitimately sit PENDING far longer than a heartbeat gap) - but the
    # cross-field validator below raises the EFFECTIVE minimum further: it
    # must exceed ``background_job_soft_time_limit_seconds / 60`` (121 at
    # the 7200s/150min defaults), and 15 only survives at all if
    # ``background_job_soft_time_limit_seconds`` is lowered to well under an
    # hour. 15 stays as the field's absolute floor (a config with a tiny
    # soft time limit is a legitimate thing to want); it is not, by itself,
    # a value this setting can land on at the shipped defaults.
    #
    # 150, not 60 (owner-approved amendment 2026-09-21, review round 1): the
    # window must exceed `background_job_soft_time_limit_seconds` (default
    # 7200s = 120 minutes) - see the cross-field validator below - so a
    # message that IS queued (not lost) but sitting behind a legitimately
    # long-running build on a busy `-c 2` worker_jobs is never mistaken for
    # undispatched and failed out from under it.
    background_job_undispatched_after_minutes: int = 150
    # ── Worker starvation fix (sprint-5/11 S1, incident 2026-09-20/21) ──────
    # `jobs.run`'s own declared soft/hard Celery time limit (AC-11-82, R10):
    # generous, sized above the longest legitimate build measured in this
    # plan (a 25+ minute Mocha snapshot) so it can never fire on a real run -
    # it exists only to fail a WEDGED job cleanly instead of holding the
    # `jobs` worker's slot forever. The hard limit is soft + 300s, derived in
    # code (app/jobs/worker.py), never a second independent setting.
    background_job_soft_time_limit_seconds: int = 7200
    # Review round 1 - the workflow app's own two "unbounded" tasks
    # (`workflows.run_workflow`, `workflows.wake_serialized`) had NO declared
    # limit of their own, so they silently inherited the app-level tick-family
    # bound (`task_soft_time_limit=300`) - wrong for a run that legitimately
    # executes many nodes, and wrong for a serialized drain that legitimately
    # processes several queued runs in one wakeup. 30 minutes, well above any
    # normal run/drain; the hard limit is soft + 300s, derived in code
    # (`app/workflow_engine/worker.py`), mirroring `jobs.run`'s own pattern.
    workflow_run_soft_time_limit_seconds: int = 1800
    # Worker-process-only Postgres session bounds, settings-driven (AC-11-85).
    # 0 = unset on every axis (the default, and the API's PERMANENT profile -
    # never wired through the API's own engine construction). Wired through
    # `app/database.py::worker_connect_args()` into the compose `worker_
    # workflow` / `worker_jobs` services' `connect_args` ONLY. Seconds here;
    # Postgres' GUCs want milliseconds (converted in `worker_connect_args`).
    # R10 recommends 120s / 30s / 300s once confirmed against the measured
    # slowest statement of a full SRT build - S0 could not complete that
    # measurement on the shared dev Postgres (see 11-evidence/s0-baseline/
    # README.md (c)); the compose defaults below carry R10's recommended
    # values as a starting point, not a confirmed measurement.
    worker_db_statement_timeout_seconds: int = 0
    worker_db_lock_timeout_seconds: int = 0
    worker_db_idle_in_transaction_session_timeout_seconds: int = 0
    # Postgres `application_name` for this process's app-DB connections
    # (plan 34). Empty = derived from argv (`foundryx-api`,
    # `foundryx-worker-<queue>`, `foundryx-beat`, `foundryx-<script>`) in
    # `app/database.py::process_application_name()`, so the DEPLOY.md
    # lock-holder report names the owning process. Capped at 63 chars.
    db_application_name: str = ""
    # Lock-wait bound for the API process only (seconds, 0 disables). Carried
    # as `-c lock_timeout` in the libpq `options` of connections whose
    # application name is `foundryx-api`; a wait past it ends in a clean 503
    # busy answer. bootstrap keeps its own lock timeout from PGOPTIONS (an
    # explicit libpq `options` value would override it) and workers use the
    # `worker_db_*` settings above, so neither gets this.
    api_db_lock_timeout_seconds: int = 10
    # Ceiling for request paths that do long locked work (module install,
    # tenant purge, storage-migration Complete): applied per transaction with
    # SET LOCAL by `allow_long_lock_wait`. Must be >= the normal limit.
    api_db_long_lock_timeout_seconds: int = 300

    # ── Platform LLM default (Phase B-i slice 1) ───────────────────────────
    # Env-seeds the PLATFORM tenant's LLM connection, exactly like
    # PLATFORM_SMTP_* / PLATFORM_STORAGE_*: the platform row is the deployment
    # default a tenant without its own key falls back to (Bi-D18).
    #
    # This is a BOOTSTRAP CONVENIENCE ONLY. It is not an alternative runtime
    # credential path - resolution always reads `connections.credentials_json`
    # (Fernet, write-only). Keys entered through the UI behave identically.
    #
    # `GRILL_API_KEY` is accepted as a fallback alias so an existing .env keeps
    # working unchanged; the canonical name is PLATFORM_LLM_API_KEY, because
    # `app/ai/` is core and will serve workflows/forms/omnichannel too, not
    # just grilling.
    platform_llm_provider: str = "gemini"
    platform_llm_model: str = "gemini-2.5-flash"
    platform_llm_api_key: str = ""
    grill_api_key: str = ""  # deprecated alias for platform_llm_api_key

    @property
    def resolved_platform_llm_api_key(self) -> str:
        """Canonical name wins; the legacy alias is the fallback."""
        return (self.platform_llm_api_key or self.grill_api_key or "").strip()

    # ── Core AI subsystem (Phase B-i slice 1, AC-BI-10) ────────────────────
    # Trace retention, swept by the beat task. `ok` traces are noise once the
    # feature works, so they go early; `error`/`flagged` traces are the reason
    # traces exist (attributing a bad result to a prompt version) and keep a
    # deliberately longer window.
    ai_trace_retention_days: int = 14
    ai_trace_error_retention_days: int = 90

    # ── Developer Logs / Integration Activity (plan sprint-4/12) ────────────
    # Global default retention for integration_activity rows (a per-tenant
    # integration_log_settings.retention_days NULL falls back to this). The beat
    # pruner deletes rows older than the effective window per tenant.
    integration_activity_retention_days: int = 30
    # Volume guard (AC-DLC-26) - a lightweight per-process cap on activity writes
    # so a burst degrades to dropping rows (with a logged counter) rather than
    # hammering the DB or blocking. Async/buffered writer = the scale path
    # (backlog). Set generously; 0 disables the guard.
    integration_activity_max_writes_per_second: int = 500

    # ── Omnichannel module (WhatsApp BSP) ───────────────────────────────────
    # Meta app (Foundryx = Tech Provider). Embedded Signup exchanges the code
    # against this one app. Empty in dev until the Meta app is configured.
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_graph_version: str = "v19.0"
    meta_es_config_id: str = ""
    # Partner connect sessions (FSS-1). All empty = the feature is off and its
    # routes answer 503 connect_not_configured; nothing else reads them.
    # The redirect URI registered in the Meta app for the partner flow (the
    # existing /wa-callback page); the code exchange always sends this value,
    # never one from a request. Required in every mode.
    omni_partner_wa_redirect_uri: str = ""
    # Graph version used in the Embedded Signup dialog URL the server builds
    # (separate from meta_graph_version, which the Graph calls keep using).
    # Required only when the Meta app is configured.
    meta_es_dialog_version: str = ""
    # Facebook Login for Business configuration id for the partner Page connect
    # (channelType FACEBOOK: Messenger + the linked Instagram account). Its
    # permissions: pages_show_list, pages_manage_metadata, pages_messaging,
    # pages_read_engagement, business_management, instagram_basic,
    # instagram_manage_messages. Required for FACEBOOK sessions only when the
    # Meta app is configured; WhatsApp sessions never read it.
    omni_partner_meta_config_id: str = ""
    # How long a partner connect session stays usable, in minutes.
    partner_connect_session_ttl_minutes: int = 30
    # Lead Capture: Facebook Login for Business configuration id for the hosted
    # connect wizard (plan 64 AC-64-20). Unset with META_APP_ID set = the
    # Facebook channel is not offered (AC-64-13); META_APP_ID unset = simulated.
    lead_capture_login_config_id: str = ""
    # Lead Capture Google sign-in (plan 68, G-D8). OAuth web client + Google Ads
    # API developer token from the owner's Google Cloud project / Ads manager
    # account. GOOGLE_ADS_CLIENT_ID unset = the Google sign-in is simulated
    # (dev + tests): any code works, sample accounts and forms come back.
    google_ads_client_id: str = ""
    google_ads_client_secret: str = ""
    google_ads_developer_token: str = ""
    # Manager account id (digits) when the signed-in person reaches accounts
    # through a manager; empty = none. Confirmed by spike S-GOOGLE (G4).
    google_ads_login_customer_id: str = ""
    google_ads_api_version: str = "v20"
    # Offer "Continue with Google" in the hosted wizard. OFF until Google has
    # verified the app for the Google Ads scope (plan 68 risk 1); ON without a
    # client id = simulated sign-in for dev / test copies.
    lead_capture_google_signin: bool = False
    # Planner 3D Mac pull worker (render / convert jobs). SS keeps ONLY the sha256 hex of the
    # worker token; unset = every worker call is 401. A job whose worker stops
    # heart-beating for this many minutes is handed out again.
    planner3d_worker_token_sha256: str = ""
    planner3d_lease_minutes: int = 10
    # S1 gateway (contract 4): jobs of one tenant that may wait as `queued`; one
    # more submit answers 429 queue_full.
    planner3d_max_queued_jobs: int = 20
    # Claude engine inside Shared Service (SS-PLANNER3D-CLAUDE-WORKER): the
    # `planner3d` Celery worker runs the loop and posts each model-written script
    # to the separate, secret-free, no-internet planner3d_runner container. Off =
    # the beat tick claims nothing (queued Claude jobs wait).
    planner3d_claude_enabled: bool = True
    planner3d_runner_url: str = "http://planner3d_runner:8012"
    # Fernet key for encrypting channel credentials at rest. A throwaway dev
    # key is generated per-process if unset (NEVER rely on that in prod - set
    # OMNICHANNEL_FERNET_KEY so encrypted credentials survive a restart).
    omnichannel_fernet_key: str = ""

    # ── Omnichannel message processing (plan 05 Phase B) ───────────────────
    # Redis = Celery broker + WS pub/sub fan-out. Local dev = native
    # redis-server (brew install redis), same no-Docker stance as Postgres.
    redis_url: str = "redis://localhost:6379/0"
    # Plan 50: per-key limits on the API key routes. Overrides = JSON map
    # {"<key id>": {"max_per_minute": n, "max_in_flight": n}}; invalid JSON
    # means no overrides.
    omni_key_max_in_flight: int = 10
    omni_key_max_per_minute: int = 600
    omni_key_limit_overrides: str = "{}"

    @field_validator("omni_key_max_in_flight", "omni_key_max_per_minute", mode="before")
    @classmethod
    def _omni_key_limit_number(cls, v, info):
        """Empty = unset; a value that is not a whole number of at least 1 is
        ignored with a warning and the default applies."""
        default = 10 if info.field_name == "omni_key_max_in_flight" else 600
        if v is None or (isinstance(v, str) and not v.strip()):
            return default
        try:
            n = int(str(v).strip())
        except ValueError:
            n = 0
        if n < 1:
            logging.getLogger(__name__).warning(
                "%s must be a whole number of at least 1; default used", info.field_name
            )
            return default
        return n

    @field_validator("omni_key_limit_overrides", mode="before")
    @classmethod
    def _omni_key_limit_overrides_empty(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return "{}"
        return v
    # Celery eager mode runs tasks inline (tests; also a no-worker dev escape
    # hatch - real deploys run a worker process and leave this false).
    celery_task_always_eager: bool = False
    # Webhook callback base (the public URL Meta calls; ngrok etc. in dev).
    public_base_url: str = "http://localhost:8001"
    # Signed media URLs on the public gateway (respond.io parity): the returned
    # mediaUrl is an ABSOLUTE, HMAC-signed, time-limited link that opens in a raw
    # browser click (no Authorization header). TTL below (seconds).
    media_signed_url_ttl_seconds: int = 3600
    # Conservative fallback pacing for a broadcast send chunk (plan 29 S2,
    # D-A4-12) when the channel carries no `broadcast_rate_per_second` of its
    # own - Meta's per-number quality-rating throttling makes a slow default
    # safer than a fast one.
    omnichannel_broadcast_rate_per_second: int = 10
    # Meta webhook verify-token for the GET handshake (set the same value in
    # the Meta app's webhook config).
    meta_webhook_verify_token: str = "foundryx-omnichannel-verify"
    # Media storage (plan sprint-2/06 D1/D10): backend selection is DATA -
    # tenant storage connection → platform connection → local disk. The old
    # STORAGE_BACKEND env is retired; media_root remains for the local adapter.
    media_root: str = "./media"
    # Deployment-default storage connection, env-seeded onto the PLATFORM
    # tenant at bootstrap (mirrors PLATFORM_SMTP_*). provider: "s3" | "r2";
    # unset = no row = local-disk dev fallback.
    platform_storage_provider: str = ""
    platform_storage_bucket: str = ""
    platform_storage_region: str = ""            # s3 only
    platform_storage_account_id: str = ""        # r2 only (endpoint derived)
    platform_storage_endpoint_url: str = ""      # s3 only, MinIO/Wasabi
    platform_storage_access_key_id: str = ""
    platform_storage_secret_access_key: str = ""
    platform_storage_cdn_base_url: str = ""
    # Tenant S3 calls run on API request paths and storage jobs; the library
    # defaults allowed very long waits, so connect, read and retries are bounded.
    # On uploads the connect timeout also bounds each stalled send of the request
    # body (botocore sends under the connect timeout and switches to the read
    # timeout only for the response), so an upload with no progress for longer
    # than the connect timeout is retried; the read timeout is the idle window
    # for responses and downloads.
    storage_s3_connect_timeout_seconds: int = 5
    storage_s3_read_timeout_seconds: int = 60
    # Total tries per call, including the first.
    storage_s3_max_attempts: int = 3

    # ── Meetings bot fleet (sprint-5 S2) ───────────────────────────────────
    # The image one bot container runs. Empty = the pilot image built locally
    # from modules/meetings/bot; a deploy pins a published tag here.
    meetings_bot_image: str = ""

    # ── Meetings STT (sprint-5 S3) ───────────────────────────────────────────
    # Platform setting, not per-tenant (R5) - one pilot host runs one model.
    # "deepgram" is a recognised NAME with no driver until the first real mlx
    # outage or the prod move names the trigger (M12) - get_provider() fails
    # loudly rather than silently falling back to mlx_local.
    meetings_stt_provider: str = "mlx_local"
    # The dedicated STT venv's python (built by scripts/setup_stt_venv.sh) -
    # NOT the backend's own venv; mlx-whisper needs its own deps on Metal.
    meetings_stt_python: str = "~/foundryx-stt/venv/bin/python"
    # Non-turbo (S3 code-switch fix, R3 amended, 2026-09-01): under the
    # chunked per-chunk detection eval, the turbo model missed the Chinese
    # chunk entirely (detected en) and produced worse code-switch output;
    # the non-turbo model correctly detected zh 0.565 / ms 0.523 on the same
    # chunks. Detection cadence (once vs per-chunk) is the RUNNER's property,
    # not the model's - this setting is only about which model transcribes.
    meetings_stt_model: str = "mlx-community/whisper-large-v3-mlx"
    meetings_stt_timeout_s: int = 3600
    # Chunk length (seconds) the runner segments audio into before detecting
    # language PER CHUNK - what actually fixes code-switched meetings.
    meetings_stt_chunk_s: int = 30
    # Allowlist the per-chunk language detector is constrained to. A quiet or
    # silent chunk misdetects as es/pt/etc without this; the pilot's meetings
    # are only ever en/ms/zh.
    meetings_stt_languages: str = "en,ms,zh"
    # A fixed absolute path, not `tempfile.gettempdir()` - the flock (R1) that
    # serializes transcription only works if every process opens the SAME
    # file; TMPDIR differs per-user/per-shell and is not guaranteed stable.
    meetings_stt_lock_path: str = "/tmp/foundryx-meetings-stt.lock"

    # ── Payment gateways (sprint-4/07 Cluster F slice 3) ───────────────────
    # Webhook anti-replay: reject events whose timestamp is older than this
    # tolerance window (seconds). Stripe's own SDK uses 300s; mirror it.
    payment_webhook_tolerance_seconds: int = 300
    # Abandoned-checkout reaper: a Pending gateway payment with no webhook older
    # than this is swept to Expired (frees the buyer to re-pay, AC-07-33).
    payment_checkout_ttl_minutes: int = 60

    # ── AutoCount bulk document load (plan sprint-5/03) ─────────────────────
    # Paged extraction: `sync.py`'s run loop reads these AT CALL TIME (never
    # cached at import time), so an operator can retune a running deployment
    # without a restart and a test can monkeypatch the shared singleton. A
    # page is `AUTOCOUNT_PAGE_SIZE` header rows in one statement; a run stops
    # starting new pages once `AUTOCOUNT_RUN_TIME_BUDGET_SECONDS` has elapsed
    # and finishes the page in flight (AC-03-06). Refused BELOW the floor at
    # startup - never silently clamped, which would look like a working
    # config while quietly extracting the whole 306k-header table per page.
    autocount_page_size: int = 2000
    # SS-SO-FAST-QUEUE (owner 8 Nov) - the Celery queue a DOCUMENT
    # incremental (`autocount_sync`, mode=incremental, SO/PO/IV/CN/...) is
    # published on, consumed by the dedicated `worker_jobs_docs` compose
    # service, so an SO edit never waits behind a stock_balance / product
    # walk on the shared `jobs` queue. Empty = no split (rollback lever:
    # documents ride `jobs` again). Read at enqueue time.
    autocount_docs_queue: str = "jobs_docs"
    autocount_run_time_budget_seconds: int = 600
    # The Sorento sink's own HTTP client timeout (round 5) - a 1,000-record
    # document batch with lines can genuinely take Sorento longer than the
    # OLD hard-coded 30s to ingest, which recorded a push FAILURE while
    # Sorento was still processing it (the batch itself was fine). Read at
    # CALL time by `sorento_sink_from_connection` (never cached at import
    # time), same "retune a running deployment without a restart" contract
    # as `autocount_page_size`. Floored at 30s - the sink's own CONNECT
    # timeout stays short regardless (a dead endpoint should fail fast);
    # this setting only widens the read/write/pool budget.
    autocount_sink_timeout_seconds: int = 300
    # A page's changed-header LINE fetch, one connection each, sequential
    # (S5, plan sprint-5/03 performance round) - a live pass over ZeroTier
    # (~25ms RTT) spent ~60s per page on 2,000 sequential line queries.
    # Read at CALL time by `SqlDbSource._attach_lines` (never cached), same
    # "retune without a restart" contract as `autocount_page_size`. Bounded
    # 1..8 - `workers=1` is the exact old sequential loop (no thread pool at
    # all); the source engine's own pool (`pool_size`, `runtime.py`) is
    # bumped to fit the configured worker count plus the page's own header
    # connection, so a high worker count can never starve the pool.
    autocount_line_fetch_workers: int = 4
    # The sink's chunked push, up to N POSTs in flight (S5b, same performance
    # round). Concurrency 1 is byte-identical to the original fully
    # sequential loop (same request order, one POST at a time) - the only
    # thing concurrency changes.
    #
    # `fix/push-marks-per-chunk` (2026-09-07) replaced the ORIGINAL
    # all-or-nothing contract with a per-chunk one: `write_batch`/
    # `delete_batch` call `on_chunk` as each chunk resolves, and the caller
    # (`SyncService`) marks + COMMITS that chunk immediately, so ONE failed
    # chunk costs only that chunk - every sibling chunk's already-delivered
    # verdict is durable and never re-offered. A raised setting therefore
    # widens the blast radius of a single bad chunk hardly at all (still one
    # chunk's rows, just possibly N of them retrying at once) rather than
    # the old "one failure discards the whole batch" risk.
    #
    # The default stays 1 EVERYWHERE (this application default AND
    # `docker-compose.yml`'s deployed `AUTOCOUNT_SINK_CONCURRENCY`) - a user
    # ruling after Sorento accepted 2 as an achievable ceiling following
    # their #710 capacity measurement: the platform-wide default is left
    # alone and `feat/sink-concurrency-ui`'s per-connection "Push
    # concurrency" field (`SorentoSink._resolve_concurrency`) is the ONE
    # lever an operator raises, per tenant, from that Sorento connection's
    # own edit form. Bounded 1..4 at every level.
    autocount_sink_concurrency: int = 1
    # Records per Sorento ingest POST (2026-09-06 prod incident: a 1,000-record
    # purchase_order batch with per-record supplier back-create ran past
    # Sorento production nginx's 60s proxy timeout and came back 504; Sorento
    # asked for 200 per document ingest and a configurable size). Read at
    # CALL time by `sorento_sink_from_connection` (same "retune without a
    # restart" contract as `autocount_sink_timeout_seconds`), so it applies to
    # the next push. Bounded 1..`SORENTO_MAX_BATCH` - the ceiling is Sorento's
    # own per-request limit and cannot be raised from here.
    autocount_sink_batch_size: int = 200
    # Bounded retry for a TRANSIENT Sorento 5xx (502/503/504 - prod finding
    # 2026-09-07: their own nginx answers a bare 502 on roughly 1 in 25 chunk
    # POSTs, upstream momentarily unreachable, never reaching their app). A
    # plain 500 (still a guard-rail error until the companion Sorento fix
    # lands) or a 4xx is NEVER retried - only a 502/503/504 is. Read at CALL
    # time by `SorentoSink._post_with_retry`. Bounded 1..5.
    #
    #     !!  THE BACKOFF BETWEEN ATTEMPTS IS SHORT (1s/2s/4s...) - THE
    #         DOMINANT WORST CASE PER CHUNK IS THE 429 WAIT INSIDE EACH
    #         ATTEMPT, NOT THIS BACKOFF (S5, review round 2).  !!
    # Each retry ATTEMPT is one `_call`, which internally loops on its own
    # 429 handling up to `max_rate_limit_waits` times (default 2) at up to
    # `_retry_after_seconds`'s 60s cap - so ONE attempt can itself take up to
    # `max_rate_limit_waits * 60s` before it ever reaches the transient-5xx
    # check this setting governs. Worst case for a whole chunk is therefore
    # roughly `autocount_sink_retry_attempts * (max_rate_limit_waits * 60s)`
    # plus the (small) backoff between attempts - at the defaults, up to
    # ~6 minutes, not "a few seconds". A run's own time budget
    # (`autocount_run_time_budget_seconds`) is what actually bounds a stuck
    # chunk from running away with a whole tick; this setting only bounds
    # how many TIMES a transient fault is retried, never how long any one
    # attempt can take.
    autocount_sink_retry_attempts: int = 3
    # SS-SO-CREATED-BY - send the raw line notes (`further_description_rtf`, up
    # to 2 MB a line) on BULK sales / purchase order pushes to a CRM that
    # accepts them. Off until the CRM's request limit is confirmed.
    autocount_sink_line_notes: bool = False
    # feat/line-fingerprint-sweep + SS-RECONCILE-SKIP-FIX - the line check
    # (fingerprint query) on INCREMENTAL runs whose page pass finished (never
    # the initial load, never reconcile - a reconcile already re-hashes every
    # header). Owner ruling 27 Oct: lines are checked on EVERY incremental
    # run, at the task's own cadence. Prod cost (crew, Sorento SO from
    # 2026-01-01: ~1M logical reads per full pass) rules out a full pass every
    # minute, so the check has two shapes over the SAME per-document hash:
    #   * FULL - the whole `fromDate` range, at most every
    #     `autocount_fingerprint_sweep_minutes` (gate: `now -
    #     AcWatermark.last_fingerprint_sweep_at >= this`, NULL = due).
    #     0 = full on every run. Floor 0.
    #   * FAST - every other incremental run: only documents whose DocKey is
    #     at least the first DocKey dated inside the last
    #     `autocount_fingerprint_fast_window_days` (a seekable DocKey bound,
    #     looked up once per window day). 0 = no fast pass (lines are then
    #     checked only on the full cadence). Floor 0.
    # Read at CALL time ("retune without a restart").
    autocount_fingerprint_sweep_minutes: int = 15
    autocount_fingerprint_fast_window_days: int = 60
    # SS-SO-FAST-QUEUE (owner 8 Nov) - the FAST pass above runs at most once
    # per this many seconds per task. A document task may now run every 15-30
    # s; its header watermark read stays every tick (header edits in seconds)
    # while the 60-day line check - the expensive part of an SO incremental -
    # keeps its old once-a-minute rate. 0 = every run (the old behaviour).
    autocount_fingerprint_fast_min_interval_seconds: int = 60
    # SS-OPEN-BELOW-FLOOR - a billing task's reconcile also reads documents
    # dated before its `fromDate` that AutoCount's AR still lists open
    # (header-only), so CRM debtor aging matches AutoCount. False = the floor
    # alone, as before. Read per call (env AUTOCOUNT_OPEN_BILLS_BELOW_FLOOR).
    autocount_open_bills_below_floor: bool = True

    @field_validator("api_db_lock_timeout_seconds")
    @classmethod
    def _api_db_lock_timeout_floor(cls, v: int) -> int:
        if v < 0:
            raise ValueError("api_db_lock_timeout_seconds must be 0 or more.")
        return v

    @model_validator(mode="after")
    def _api_db_long_lock_timeout_not_below_normal(self) -> "Settings":
        if self.api_db_long_lock_timeout_seconds < 1:
            raise ValueError("api_db_long_lock_timeout_seconds must be at least 1.")
        if (
            self.api_db_lock_timeout_seconds > 0
            and self.api_db_long_lock_timeout_seconds < self.api_db_lock_timeout_seconds
        ):
            raise ValueError(
                "api_db_long_lock_timeout_seconds must be at least "
                "api_db_lock_timeout_seconds."
            )
        return self

    @field_validator("background_job_orphan_after_minutes")
    @classmethod
    def _background_job_orphan_after_floor(cls, v: int) -> int:
        if v < 5:
            raise ValueError(
                "background_job_orphan_after_minutes must be at least 5 minutes."
            )
        return v

    @field_validator("storage_s3_connect_timeout_seconds")
    @classmethod
    def _storage_s3_connect_timeout_floor(cls, v: int) -> int:
        if v < 1:
            raise ValueError(
                "storage_s3_connect_timeout_seconds must be at least 1 second."
            )
        return v

    @field_validator("storage_s3_read_timeout_seconds")
    @classmethod
    def _storage_s3_read_timeout_floor(cls, v: int) -> int:
        if v < 5:
            raise ValueError(
                "storage_s3_read_timeout_seconds must be at least 5 seconds."
            )
        return v

    @field_validator("storage_s3_max_attempts")
    @classmethod
    def _storage_s3_max_attempts_range(cls, v: int) -> int:
        if v < 1 or v > 10:
            raise ValueError("storage_s3_max_attempts must be between 1 and 10.")
        return v

    @field_validator("workflow_serialized_lease_seconds")
    @classmethod
    def _workflow_serialized_lease_floor(cls, v: int) -> int:
        if v < 30:
            raise ValueError(
                "workflow_serialized_lease_seconds must be at least 30 seconds: "
                "the lease is renewed every third of its length, so it must "
                "outlast one slow renew plus the run heartbeat write the renew thread "
                "makes in the database before its next wait."
            )
        return v

    @field_validator("background_job_undispatched_after_minutes")
    @classmethod
    def _background_job_undispatched_after_floor(cls, v: int) -> int:
        if v < 15:
            raise ValueError(
                "background_job_undispatched_after_minutes must be at least 15 minutes."
            )
        return v

    @model_validator(mode="after")
    def _background_job_undispatched_after_exceeds_soft_time_limit(self) -> "Settings":
        # Review round 1 (S1): a queued-but-not-lost message sitting behind a
        # legitimate long `jobs.run` build (bounded by
        # `background_job_soft_time_limit_seconds`) on a busy worker must
        # never be failed out by the undispatched sweep as if its message
        # were lost. The window has to outlive the longest a job is allowed
        # to legitimately run before its OWN slot frees up.
        window_seconds = self.background_job_undispatched_after_minutes * 60
        if window_seconds <= self.background_job_soft_time_limit_seconds:
            raise ValueError(
                "background_job_undispatched_after_minutes "
                f"({self.background_job_undispatched_after_minutes} min = "
                f"{window_seconds}s) must exceed background_job_soft_time_limit_seconds "
                f"({self.background_job_soft_time_limit_seconds}s) - otherwise a queued "
                "message sitting behind a legitimately long jobs.run build can be "
                "mistaken for a lost message and failed out from under it."
            )
        return self

    @field_validator("autocount_page_size")
    @classmethod
    def _autocount_page_size_floor(cls, v: int) -> int:
        if v < 100:
            raise ValueError(
                "autocount_page_size must be at least 100 rows."
            )
        return v

    @field_validator("autocount_run_time_budget_seconds")
    @classmethod
    def _autocount_run_time_budget_floor(cls, v: int) -> int:
        if v < 30:
            raise ValueError(
                "autocount_run_time_budget_seconds must be at least 30 seconds."
            )
        return v

    @field_validator("autocount_sink_timeout_seconds")
    @classmethod
    def _autocount_sink_timeout_floor(cls, v: int) -> int:
        if v < 30:
            raise ValueError(
                "autocount_sink_timeout_seconds must be at least 30 seconds."
            )
        return v

    @field_validator("autocount_line_fetch_workers")
    @classmethod
    def _autocount_line_fetch_workers_bounds(cls, v: int) -> int:
        if v < 1 or v > 8:
            raise ValueError(
                "autocount_line_fetch_workers must be between 1 and 8."
            )
        return v

    @field_validator("autocount_sink_concurrency")
    @classmethod
    def _autocount_sink_concurrency_bounds(cls, v: int) -> int:
        if v < 1 or v > 4:
            raise ValueError(
                "autocount_sink_concurrency must be between 1 and 4."
            )
        return v

    @field_validator("autocount_sink_batch_size")
    @classmethod
    def _autocount_sink_batch_size_bounds(cls, v: int) -> int:
        if v < 1 or v > SORENTO_MAX_BATCH:
            raise ValueError(
                f"autocount_sink_batch_size must be between 1 and {SORENTO_MAX_BATCH} "
                f"(Sorento's per-request ingest ceiling)."
            )
        return v

    @field_validator("autocount_write_timeout_retries")
    @classmethod
    def _autocount_write_timeout_retries_bounds(cls, v: int) -> int:
        if v < 0 or v > 5:
            raise ValueError("autocount_write_timeout_retries must be between 0 and 5.")
        return v

    @field_validator("autocount_sink_retry_attempts")
    @classmethod
    def _autocount_sink_retry_attempts_bounds(cls, v: int) -> int:
        if v < 1 or v > 5:
            raise ValueError("autocount_sink_retry_attempts must be between 1 and 5.")
        return v

    @field_validator(
        "autocount_fingerprint_sweep_minutes", "autocount_fingerprint_fast_window_days"
    )
    @classmethod
    def _autocount_fingerprint_sweep_minutes_floor(cls, v: int, info) -> int:
        if v < 0:
            raise ValueError(f"{info.field_name} must not be negative.")
        return v


settings = Settings()
