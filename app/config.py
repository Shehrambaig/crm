"""Typed application configuration, loaded from the project .env.

Only the keys the CRM backend needs are declared here; `extra="ignore"` lets the
existing shared .env (Slack bots, BoldSign, etc.) coexist untouched.
"""
from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,  # App_ID, Token_for_Transactions, neon, ... all match
        extra="ignore",
    )

    # --- Podio API client (primary + fallback share the per-key rate-limit trick) ---
    podio_client_id: str = Field(validation_alias="PODIO_CLIENT_ID")
    podio_client_secret: str = Field(validation_alias="PODIO_CLIENT_SECRET")
    podio_client_id_fallback: str | None = Field(
        default=None, validation_alias="PODIO_CLIENT_ID_fall_back"
    )
    podio_client_secret_fallback: str | None = Field(
        default=None, validation_alias="PODIO_CLIENT_SECRET_fall_back"
    )

    # --- App-authentication for the one app we already hold a token for ---
    # (App_ID + Token_for_Transactions = the "Transactions" Podio app's developer creds.)
    podio_transactions_app_id: int | None = Field(default=None, validation_alias="App_ID")
    podio_transactions_app_token: str | None = Field(
        default=None, validation_alias="Token_for_Transactions"
    )

    # --- Podio Communications app (per-call log — mirrors what smrtPhone wrote) ---
    podio_communications_app: int = Field(default=27967429, validation_alias="Podio_communications_app")
    podio_communications_app_token: str | None = Field(
        default=None, validation_alias="Token_Communications_app"
    )
    # Gate: create a Communications item per finished call. Default OFF until verified
    # against the live app (it writes to production Podio).
    crm_podio_comm_log: bool = Field(default=False, validation_alias="CRM_PODIO_COMM_LOG")

    # --- Dedicated integration user (username/password flow): cross-app read+write ---
    podio_username: str | None = Field(
        default=None, validation_alias=AliasChoices("PODIO_USERNAME", "PODIO_USER")
    )
    podio_password: str | None = Field(
        default=None, validation_alias=AliasChoices("PODIO_PASSWORD", "PODIO_PASS")
    )

    # --- AI helpers (Anthropic Claude) ---
    anthropic_api_key: str | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    crm_ai_model: str = Field(default="claude-sonnet-4-6", validation_alias="CRM_AI_MODEL")
    # Live NEPQ coach model — Sonnet by default (the nuance in smoke-screen/objection
    # reads is where Sonnet beats Haiku; latency is masked by the post-turn gap + streaming).
    crm_coach_model: str = Field(default="claude-sonnet-4-6", validation_alias="CRM_COACH_MODEL")
    # AssemblyAI streaming STT (live voicemail detection on the call's incoming audio)
    assemblyai_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("ASSEMBLY_AI", "Assembly_ai", "ASSEMBLYAI_API_KEY")
    )
    # --- Post-call transcription (AssemblyAI pre-recorded) + Haiku call notes ---
    # Gated OFF by default: recordings >= min_secs are transcribed, summarized by
    # crm_notes_model, and pushed onto the call's Podio Communications item.
    crm_transcribe: bool = Field(default=False, validation_alias="CRM_TRANSCRIBE")
    crm_transcribe_min_secs: int = Field(default=90, validation_alias="CRM_TRANSCRIBE_MIN_SECS")
    # None -> omit speech_model so AssemblyAI serves its current top model
    crm_transcribe_model: str | None = Field(default=None, validation_alias="CRM_TRANSCRIBE_MODEL")
    crm_notes_model: str = Field(default="claude-haiku-4-5", validation_alias="CRM_NOTES_MODEL")

    # --- Slack (reuses the existing Scout/Sentry bot creds in the shared .env) ---
    slack_bot_token: str | None = Field(
        default=None, validation_alias=AliasChoices("SLACK_BOT_TOKEN", "SCOUT_BOT_TOKEN")
    )
    slack_tag_channel: str | None = Field(default=None, validation_alias="SENTRY_TAG_CHANNEL_ID")
    slack_manager_ids: str | None = Field(default=None, validation_alias="SENTRY_MANAGER_USER_IDS")
    # optional separate channel for agent clock-out posts; defaults to the tag channel
    slack_status_channel: str | None = Field(default=None, validation_alias="CRM_SLACK_STATUS_CHANNEL")

    # --- Slack bridge (DEDICATED CRM Slack app; per-agent user-token OAuth so
    # channel messages post as the real agent, not a bot). Separate from the shared
    # Scout/Sentry bot creds above so event subscriptions here can't disturb them.
    # See app/slack_bridge.py + app/slack_routes.py. ---
    slack_client_id: str | None = Field(default=None, validation_alias="SLACK_CLIENT_ID")
    slack_client_secret: str | None = Field(default=None, validation_alias="SLACK_CLIENT_SECRET")
    slack_signing_secret: str | None = Field(default=None, validation_alias="SLACK_SIGNING_SECRET")
    # optional explicit OAuth redirect (else derived from the request host); must be
    # https + registered on the Slack app.
    slack_redirect_uri: str | None = Field(default=None, validation_alias="SLACK_REDIRECT_URI")
    # optional allowlist of channel IDs to surface (comma-sep); empty = every channel
    # the app receives events for.
    slack_bridge_channels: str | None = Field(default=None, validation_alias="CRM_SLACK_BRIDGE_CHANNELS")

    # --- Google Calendar (follow-up sync via the bots' domain-wide-delegation SA) ---
    google_service_account_file: str | None = Field(
        default=None, validation_alias="GOOGLE_SERVICE_ACCOUNT_FILE"
    )
    crm_calendar_enabled: bool = Field(default=False, validation_alias="CRM_CALENDAR_ENABLED")
    crm_calendar_tz: str = Field(default="America/New_York", validation_alias="CRM_CALENDAR_TZ")

    # --- CRM-owned Twilio account (first-party telephony; replaces smrtPhone's resale) ---
    # smrtPhone is a Twilio reseller — the browser Device already speaks Twilio WebRTC.
    # When these keys are set (see scripts/twilio_provision.py) the CRM mints its own
    # tokens, owns its numbers, and routes every webhook to itself; smrtPhone becomes
    # the fallback. Provider selection: crm_telephony_provider below.
    # (aliases: the user keeps the live-account pair under twilio_live_* in .env)
    twilio_account_sid: str | None = Field(
        default=None, validation_alias=AliasChoices("TWILIO_ACCOUNT_SID", "twilio_live_account_sid")
    )
    twilio_auth_token: str | None = Field(
        default=None, validation_alias=AliasChoices("TWILIO_AUTH_TOKEN", "twilio_live_prime_auth_token")
    )
    # API key pair — required to mint Voice access tokens (auth token alone can't).
    twilio_api_key_sid: str | None = Field(default=None, validation_alias="TWILIO_API_KEY_SID")
    twilio_api_key_secret: str | None = Field(default=None, validation_alias="TWILIO_API_KEY_SECRET")
    # TwiML Application whose Voice URL points at {public base}/api/twilio/hooks/voice —
    # every browser Device.connect() flows through it, so call control lives in the CRM.
    twilio_twiml_app_sid: str | None = Field(default=None, validation_alias="TWILIO_TWIML_APP_SID")
    # Default outbound caller ID (E.164). Must be a number owned by / verified on the account.
    twilio_from: str | None = Field(default=None, validation_alias="TWILIO_FROM")
    # Optional comma-separated E.164 inventory for the caller-ID picker; when unset the
    # account's IncomingPhoneNumbers are fetched (and cached) instead.
    twilio_numbers: str | None = Field(default=None, validation_alias="TWILIO_NUMBERS")
    # Public HTTPS base Twilio can reach for webhooks/TwiML (prod URL or an ngrok tunnel
    # in dev). Signature validation reconstructs request URLs against this base.
    crm_public_base_url: str | None = Field(default=None, validation_alias="CRM_PUBLIC_BASE_URL")
    # "auto" = Twilio when fully configured, else smrtPhone; or force "twilio"/"smrtphone".
    crm_telephony_provider: str = Field(default="auto", validation_alias="CRM_TELEPHONY_PROVIDER")
    # Inbound routing: extra PSTN numbers (comma-sep E.164) to simul-ring alongside the
    # agents' browser Devices before rolling to voicemail.
    twilio_inbound_ring: str | None = Field(default=None, validation_alias="TWILIO_INBOUND_RING")
    twilio_inbound_ring_secs: int = Field(default=20, validation_alias="TWILIO_INBOUND_RING_SECS")
    # Multi-line power dialer: max simultaneous outbound legs per session (start small;
    # the <3% abandonment governor ratchets this down live if humans get dropped).
    twilio_pd_lines: int = Field(default=4, validation_alias="TWILIO_PD_LINES")
    # Record calls placed through the CRM's Twilio path (dual-channel, from answer).
    # 12 states need all-party consent — leave off until the disclosure flow exists.
    twilio_record_calls: bool = Field(default=False, validation_alias="TWILIO_RECORD_CALLS")
    # Phone-system /admin area allowlist (comma-separated emails, case-insensitive).
    # These users see + can hit /api/admin/* (numbers, buy, DNC, settings) and use
    # the live-monitoring coach controls (listen/whisper/join). Empty = owner only.
    crm_admin_emails: str = Field(
        default="dev@360homeoffers.com", validation_alias="CRM_ADMIN_EMAILS"
    )
    # Login access: a Podio user is admitted if they match the employees roster OR
    # their (verified) email is on one of these domains. Closes the "any Podio
    # account" hole without locking out staff who aren't in `employees` yet.
    # Comma-separated; defaulted in code so no box env change is needed.
    crm_allowed_email_domains: str = Field(
        default="360homeoffers.com", validation_alias="CRM_ALLOWED_EMAIL_DOMAINS"
    )

    # --- smrtPhone telephony (chromeapi: server-side calls + SMS + templates) ---
    # Legacy SMS-send key/url — kept for back-compat; the chromeapi client below
    # supersedes them (different endpoint + token auth).
    smrtphone_api_token: str | None = Field(
        default=None, validation_alias=AliasChoices("smrtphone", "SMRTPHONE_API_TOKEN")
    )
    smrtphone_send_url: str = "https://phone.smrt.studio/sms/send"
    smrtphone_from: str | None = Field(default=None, validation_alias="SMRTPHONE_FROM")
    # Chrome-extension session tokens (auto-refresh on "Invalid Token"); the
    # access token expires and is traded for a fresh pair via the refresh token.
    smrtphone_access_token: str | None = Field(
        default=None, validation_alias="SMRTPHONE_ACCESS_TOKEN"
    )
    smrtphone_refresh_token: str | None = Field(
        default=None, validation_alias="SMRTPHONE_REFRESH_TOKEN"
    )
    smrtphone_account_id: str = Field(default="10905", validation_alias="SMRTPHONE_ACCOUNT_ID")
    # Pusher app (live call-status events) for the 360 Home Offers account
    smrtphone_pusher_key: str = "3d97861f1aa5fdb5e708"
    smrtphone_pusher_cluster: str = "us2"

    # --- smrtDialer campaign puppet (web-app surface, NOT chromeapi) ---
    # The multi-line power dialer lives on phone.smrt.studio's own Symfony API
    # (/dialer/session/*, /dialer/campaign/*), authenticated by the web SESSION
    # cookies (smrtTrusted 60d + smrtPhone + Cloudflare cf_clearance), NOT the
    # chromeapi token. run3 POSTs need no CSRF (verified). We drive it server-side.
    # `smrtstudio_cookie` = the raw Cookie header copied from a logged-in tab
    # (cf_clearance rotates ~hourly → refresh; programmatic login is the durable fix).
    smrtstudio_base: str = Field(default="https://phone.smrt.studio", validation_alias="SMRTSTUDIO_BASE")
    smrtstudio_cookie: str | None = Field(default=None, validation_alias="SMRTSTUDIO_COOKIE")
    smrtstudio_campaign_id: str | None = Field(default=None, validation_alias="SMRTSTUDIO_CAMPAIGN_ID")

    # --- TEST-MODE allowlist: when set (comma-separated numbers), the backend will ONLY
    # dial / SMS those numbers and BLOCK everything else — a hard safety net for confirming
    # smrtPhone end-to-end without risking a real lead blast. Empty/unset = no restriction. ---
    crm_dial_test_numbers: str | None = Field(default=None, validation_alias="CRM_DIAL_TEST_NUMBERS")

    # --- Auto-text cadence: after this many "No Answer" dispositions on a lead, send
    # the fallback SMS once, automatically (0 disables). Calls stay manual. ---
    auto_text_after_no_answers: int = Field(default=3, validation_alias="CRM_AUTO_TEXT_AFTER")
    auto_text_template: str = Field(
        default=(
            "Hi {first_name}, this is 360HomeOffers — we've tried reaching you a few times "
            "about your property. Is there a better time to connect, or is a quick text easier?"
        ),
        validation_alias="CRM_AUTO_TEXT_TEMPLATE",
    )

    # --- CRM auth: Sign in with Podio (OAuth2 authorization-code) ---
    crm_jwt_secret: str | None = Field(default=None, validation_alias="CRM_JWT_SECRET")
    # Shared secret gating the vcard MMS webhook (/api/vcard/send) that a Podio
    # GlobiFlow button POSTs to. Every fire is a live, paid MMS — this token is the
    # only thing between a button and real spend, so a missing secret = endpoint off.
    crm_vcard_secret: str | None = Field(default=None, validation_alias="CRM_VCARD_SECRET")
    crm_redirect_uri: str = Field(
        default="http://localhost:5173/auth/callback", validation_alias="CRM_REDIRECT_URI"
    )
    crm_app_url: str = Field(default="http://localhost:5173", validation_alias="CRM_APP_URL")
    # dev-only: lets you log in as an employee without the full Podio OAuth round-trip
    crm_dev_auth: bool = Field(default=False, validation_alias="CRM_DEV_AUTH")
    podio_oauth_authorize: str = "https://podio.com/oauth/authorize"
    podio_oauth_token: str = "https://api.podio.com/oauth/token/v2"

    # --- Neon Postgres read-model (two vars exist in .env: DATABASE_URL and neon) ---
    database_url: str | None = Field(default=None, validation_alias="DATABASE_URL")
    neon: str | None = Field(default=None, validation_alias="neon")

    # --- Podio mirror freshness (app/reconcile.py): the webhook backstop. Podio's
    # documented hook death modes + 30-min delivery tail mean crm.items goes stale
    # silently without these. 0 disables either loop. ---
    crm_reconcile_secs: int = Field(default=300, validation_alias="CRM_RECONCILE_SECS")
    crm_hook_health_secs: int = Field(default=900, validation_alias="CRM_HOOK_HEALTH_SECS")

    # --- CRM-owned mirrors of public.* (communications/inbound/kpis) so we can index
    # them ourselves and decouple from 360proactive's sync. Refreshed on a timer since
    # these tables get no Podio webhooks. Disable to read public.* live (the fallback). ---
    crm_mirror_enabled: bool = Field(default=True, validation_alias="CRM_MIRROR_ENABLED")
    crm_mirror_refresh_secs: int = Field(default=60, validation_alias="CRM_MIRROR_REFRESH_SECS")

    podio_api_base: str = "https://api.podio.com"

    # --- Canonical source app IDs (discovered live 2026-06-22) ---
    app_seller_leads: int = 26741112
    app_buyers: int = 28143479
    app_dispositions: int = 27791369
    app_communications: int = 27967429  # active Communications app (15.7k synced rows)
    app_communications_alt: int = 30252990  # newer Communications app (0 synced)
    app_inbound_calls: int = 28812574
    app_transactions: int = 30403879
    app_task_lists: int = 26744444


@lru_cache
def get_settings() -> "Settings":
    return Settings()  # type: ignore[call-arg]
