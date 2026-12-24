"""CRM-owned read-model: schema `crm`, table `crm.items` (a Podio item mirror the
CRM fully owns — independent of 360proactive's `public.podio_items`). Fed by the
CRM's own backfill + live webhook pipeline. Upserts are idempotent by podio_item_id
and revision-guarded.

Performance note: Podio apps have 100s of fields, so we MATERIALIZE just the agenda
fields into a slim `slim jsonb` + a real `follow_up date` column at write time. The
agenda then reads small indexed columns instead of expanding a 500-field blob per
row at query time (that made the list 88s → 11s → <100ms).
"""
from __future__ import annotations

from datetime import date

import asyncpg

from app.podio_fields import M1_EXTERNAL_IDS

DDL = """
CREATE SCHEMA IF NOT EXISTS crm;

CREATE TABLE IF NOT EXISTS crm.items (
    podio_item_id  bigint PRIMARY KEY,
    app_id         integer NOT NULL,
    app_item_id    bigint,
    title          text,
    status         text,
    fields_json    jsonb NOT NULL DEFAULT '[]'::jsonb,
    link           text,
    podio_created  timestamptz,
    podio_updated  timestamptz,
    revision       integer,
    deleted        boolean NOT NULL DEFAULT false,
    synced_at      timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE crm.items ADD COLUMN IF NOT EXISTS slim jsonb;
ALTER TABLE crm.items ADD COLUMN IF NOT EXISTS follow_up date;
ALTER TABLE crm.items ADD COLUMN IF NOT EXISTS lead_status text;

CREATE INDEX IF NOT EXISTS crm_items_app_idx     ON crm.items(app_id);
CREATE INDEX IF NOT EXISTS crm_items_app_followup_idx
    ON crm.items(app_id, follow_up) WHERE NOT deleted;

-- Team Members roster (Podio app 27996137). `item_id` is what Seller Leads'
-- `acquisition-manager-2` app-reference points at, so it's the join key for
-- pulling leads *per acquisition team* server-side. `department` is the team
-- ('Acquisitions','Disposition','Transaction Coordinator', ...).
CREATE TABLE IF NOT EXISTS crm.team_members (
    item_id        bigint PRIMARY KEY,
    app_item_id    bigint,
    name           text,
    email          text,
    department     text,
    employment     text,
    podio_user_id  bigint,
    profile_id     bigint,
    phone          text,
    smrtphone      text,
    slack_userid   text,
    fields_json    jsonb NOT NULL DEFAULT '[]'::jsonb,
    synced_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_team_members_dept_idx ON crm.team_members(department);
CREATE INDEX IF NOT EXISTS crm_team_members_user_idx ON crm.team_members(podio_user_id);
-- Profile photos pulled from Podio contact profiles (scripts/pull_avatars.py);
-- served by GET /api/team/avatar/{email} so the browser never needs Podio auth.
ALTER TABLE crm.team_members ADD COLUMN IF NOT EXISTS avatar bytea;
ALTER TABLE crm.team_members ADD COLUMN IF NOT EXISTS avatar_mime text;

CREATE TABLE IF NOT EXISTS crm.webhook_events (
    id           bigserial PRIMARY KEY,
    app_id       integer,
    item_id      bigint,
    type         text,
    revision     integer,
    received_at  timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz,
    raw          jsonb
);
CREATE INDEX IF NOT EXISTS crm_webhook_item_idx ON crm.webhook_events(item_id);

-- Agent dispositions — the CRM's own durable record of every worked lead. Always
-- written; `podio_synced` flips true once the disposition is pushed to Podio.
CREATE TABLE IF NOT EXISTS crm.dispositions (
    id            bigserial PRIMARY KEY,
    podio_item_id bigint NOT NULL,
    app_id        integer,
    disposition   text NOT NULL,
    note          text,
    follow_up     date,
    agent         text,
    podio_synced  boolean NOT NULL DEFAULT false,
    podio_error   text,
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_dispositions_item_idx ON crm.dispositions(podio_item_id);

-- Internal DNC / opt-out suppression (phone = normalized last-10 digits).
CREATE TABLE IF NOT EXISTS crm.suppression (
    phone       text PRIMARY KEY,
    reason      text,
    added_by    text,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Click-to-call attempt log: smrtPhone has no voice API so we can't observe call
-- *results* here (those arrive later via the communications sync), but logging the
-- attempt lets the power-dial queue advance/report and feeds dial-count KPIs.
CREATE TABLE IF NOT EXISTS crm.call_attempts (
    id            bigserial PRIMARY KEY,
    podio_item_id bigint NOT NULL,
    phone         text,
    agent         text,
    callable      boolean,
    reasons       text,
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_call_attempts_item_idx ON crm.call_attempts(podio_item_id);

-- Inbound SMS audit log. EVERY inbound payload is persisted here BEFORE parsing, so a
-- STOP opt-out is recoverable even if smrtPhone's field names differ from what we parse
-- (TCPA defensibility rests on never losing an opt-out). `matched_stop` flags auto-suppress;
-- `from_phone` NULL means we couldn't extract a sender → needs manual review.
CREATE TABLE IF NOT EXISTS crm.inbound_sms (
    id           bigserial PRIMARY KEY,
    from_phone   text,
    body         text,
    matched_stop boolean NOT NULL DEFAULT false,
    raw          jsonb,
    received_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_inbound_sms_from_idx ON crm.inbound_sms(from_phone);
CREATE INDEX IF NOT EXISTS crm_inbound_sms_received_idx ON crm.inbound_sms(received_at);

-- Idempotency for the auto-text cadence: one fallback SMS per lead after N
-- "No Answer" dispositions. Presence of a row => already auto-texted.
CREATE TABLE IF NOT EXISTS crm.auto_text_sent (
    podio_item_id bigint PRIMARY KEY,
    phone         text,
    sent_at       timestamptz NOT NULL DEFAULT now()
);

-- Named auto-dial strategies (the "Set Strategy" UI). Each defines how many times
-- to auto-call a lead, the random retry delay window, and which smrtPhone inbox
-- template to text as the no-answer fallback. The dial loop itself runs in the
-- agent's browser (calls voiceout + polls getRecentCalls); this just stores the rules.
CREATE TABLE IF NOT EXISTS crm.dial_strategies (
    id                 bigserial PRIMARY KEY,
    name               text NOT NULL UNIQUE,
    max_attempts       integer NOT NULL DEFAULT 3,
    delay_min_sec      numeric NOT NULL DEFAULT 1,
    delay_max_sec      numeric NOT NULL DEFAULT 5,
    sms_enabled        boolean NOT NULL DEFAULT true,
    sms_template_id    bigint,          -- smrtPhone inbox template id
    sms_template_title text,            -- denormalized for display
    is_default         boolean NOT NULL DEFAULT false,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);
-- Sequence options added 2026-06-25: text-before-call (+ wait) and auto VM-drop clip.
ALTER TABLE crm.dial_strategies ADD COLUMN IF NOT EXISTS sms_before_call boolean NOT NULL DEFAULT false;
ALTER TABLE crm.dial_strategies ADD COLUMN IF NOT EXISTS sms_before_delay_sec integer NOT NULL DEFAULT 10;
ALTER TABLE crm.dial_strategies ADD COLUMN IF NOT EXISTS vm_recording_id bigint;
-- Parallel dialing + outbound caller-ID pool added 2026-07-15: 1 line = sequential;
-- 2..4 = the run goes through the multi-line Power Dialer. caller_numbers = E.164
-- pool calls rotate through (empty = browser pick → agent assignment → TWILIO_FROM).
ALTER TABLE crm.dial_strategies ADD COLUMN IF NOT EXISTS parallel_lines integer NOT NULL DEFAULT 1;
ALTER TABLE crm.dial_strategies ADD COLUMN IF NOT EXISTS caller_numbers jsonb NOT NULL DEFAULT '[]'::jsonb;

-- Prerecorded voicemail-drop clips. The CALL stays on smrtPhone (Twilio Device); the
-- agent injects one of these into the live call when they reach a lead's voicemail.
-- Audio stored inline (clips are a few seconds / tens of KB).
CREATE TABLE IF NOT EXISTS crm.vm_recordings (
    id          bigserial PRIMARY KEY,
    name        text NOT NULL,
    mime        text NOT NULL DEFAULT 'audio/webm',
    audio       bytea NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- First-party call records for the CRM-owned Twilio path (status/recording webhooks
-- + agent notes/disposition). smrtPhone-era calls arrive out-of-band via the Podio
-- communications sync instead; this table is the CRM finally owning its own CDRs.
CREATE TABLE IF NOT EXISTS crm.call_logs (
    call_sid           text PRIMARY KEY,
    parent_sid         text,          -- browser-leg sid for calls a Device placed
    direction          text,          -- outbound-client | outbound-pd | inbound | ...
    from_phone         text,
    to_phone           text,
    status             text,          -- Twilio lifecycle: ringing/in-progress/completed/...
    duration_secs      integer,
    answered_by        text,          -- AMD verdict: human / machine_end_beep / ...
    agent              text,
    podio_item_id      bigint,
    notes              text,
    disposition        text,          -- agent-picked outcome (Answered / Busy-No Answer)
    recording_sid      text,
    recording_url      text,
    recording_duration integer,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_call_logs_parent_idx ON crm.call_logs(parent_sid);
CREATE INDEX IF NOT EXISTS crm_call_logs_item_idx   ON crm.call_logs(podio_item_id);
CREATE INDEX IF NOT EXISTS crm_call_logs_to_idx     ON crm.call_logs(to_phone);
-- Podio Communications item logged for this call (dedup + audit; 0 = claim in flight).
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS podio_comm_item_id bigint;

-- AssemblyAI transcription + Haiku AI notes (app/transcribe.py).
-- transcript_status: NULL=untouched, pending=claimed, submitted=AAI job created,
-- completed, error. The NULL->pending claim dedups double recording callbacks.
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS transcript_id text;
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS transcript_status text;
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS transcript text;
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS ai_notes text;
CREATE INDEX IF NOT EXISTS crm_call_logs_transcript_idx ON crm.call_logs(transcript_id);

-- Power-dialer outcome per lead leg (bridged / abandoned / vm_dropped / done ...):
-- the trailing-30-day abandonment rate (FCC 64.1200(a)(7), ≤3%) is computed from it.
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS pd_outcome text;
CREATE INDEX IF NOT EXISTS crm_call_logs_pd_outcome_idx ON crm.call_logs(created_at) WHERE pd_outcome IS NOT NULL;
-- Per-number daily attempt caps (FL/OK/MD) count lead legs to a number in 24h.
CREATE INDEX IF NOT EXISTS crm_call_logs_to_created_idx ON crm.call_logs(to_phone, created_at);
-- Stable agent key. `agent` (display name) is only set on the ONE row per call the
-- dashboards count — the customer-facing leg (manual + PD: the lead leg, inbound:
-- the caller leg); agent_email (lowercased) is on every leg the CRM can attribute.
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS agent_email text;
CREATE INDEX IF NOT EXISTS crm_call_logs_agent_email_idx ON crm.call_logs(agent_email, created_at);
-- Call History (app/call_history.py) bounds + sorts every table by its time column.
CREATE INDEX IF NOT EXISTS crm_call_logs_created_idx ON crm.call_logs(created_at);
-- Blind (cold) transfer audit trail (app/handoff.py blind_transfer): who handed the
-- call to whom, and how it ended (ringing / answered / returned / voicemail / failed).
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS transferred_by text;
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS transferred_to text;
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS transferred_at timestamptz;
ALTER TABLE crm.call_logs ADD COLUMN IF NOT EXISTS transfer_outcome text;

-- Power-dialer session snapshots (app/twilio_dialer.py persist/restore): a CRM
-- restart restores live sessions instead of hanging up on whoever answers next.
CREATE TABLE IF NOT EXISTS crm.pd_sessions (
    id          text PRIMARY KEY,
    state       text NOT NULL,
    data        jsonb NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Voicemails left by inbound callers on the CRM's own Twilio numbers (recording
-- stays on Twilio; we keep the URL + transcription).
CREATE TABLE IF NOT EXISTS crm.inbound_voicemails (
    id            bigserial PRIMARY KEY,
    call_sid      text,
    from_phone    text,
    to_phone      text,
    recording_sid text,
    recording_url text,
    duration_secs integer,
    transcription text,
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_inbound_vm_from_idx ON crm.inbound_voicemails(from_phone);
CREATE INDEX IF NOT EXISTS crm_inbound_vm_created_idx ON crm.inbound_voicemails(created_at);

-- Inbox read-state (agent surfaces): who handled a voicemail / read a thread.
ALTER TABLE crm.inbound_voicemails ADD COLUMN IF NOT EXISTS read_at timestamptz;
ALTER TABLE crm.inbound_voicemails ADD COLUMN IF NOT EXISTS read_by text;
-- Threads are keyed on the counterpart number; inbound rows predate to_phone (which
-- CRM number they texted) so it's added here and backfilled from the raw payload.
ALTER TABLE crm.inbound_sms ADD COLUMN IF NOT EXISTS to_phone text;
ALTER TABLE crm.inbound_sms ADD COLUMN IF NOT EXISTS read_at timestamptz;
-- Podio Communications item mirrored for this text (dedup; 0 = claim in flight).
ALTER TABLE crm.inbound_sms  ADD COLUMN IF NOT EXISTS podio_comm_item_id bigint;
ALTER TABLE crm.outbound_sms ADD COLUMN IF NOT EXISTS podio_comm_item_id bigint;
UPDATE crm.inbound_sms SET to_phone = raw->>'To' WHERE to_phone IS NULL AND raw ? 'To';

-- First-party outbound SMS log (the telephony facade writes one row per send, any
-- provider). Twilio delivery receipts update `status` via /api/twilio/hooks/sms-status.
CREATE TABLE IF NOT EXISTS crm.outbound_sms (
    id            bigserial PRIMARY KEY,
    message_sid   text UNIQUE,       -- Twilio SM... sid when known
    from_phone    text,
    to_phone      text,
    body          text,
    provider      text,
    status        text,              -- queued/sent/delivered/undelivered/failed
    error_code    text,
    podio_item_id bigint,
    agent         text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_outbound_sms_to_idx ON crm.outbound_sms(to_phone);
CREATE INDEX IF NOT EXISTS crm_outbound_sms_created_idx ON crm.outbound_sms(created_at);

-- Phone-system settings the /admin UI edits (typed keys defined in app/phone_settings.py;
-- unset keys fall back to .env then code defaults, so this table can start empty).
CREATE TABLE IF NOT EXISTS crm.phone_settings (
    key        text PRIMARY KEY,
    value      jsonb NOT NULL,
    updated_by text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- First-party SMS templates (replaces smrtPhone inbox templates on the Twilio path).
-- Merge fields: {first_name} {name} {city} {state} — rendered by main._render_template.
CREATE TABLE IF NOT EXISTS crm.sms_templates (
    id         bigserial PRIMARY KEY,
    name       text NOT NULL UNIQUE,
    body       text NOT NULL,
    enabled    boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Per-agent outbound caller ID (email → owned Twilio number) + inbound-ring opt-out.
-- The dialer config prefers this over TWILIO_FROM for that agent's calls.
CREATE TABLE IF NOT EXISTS crm.agent_phone_prefs (
    email        text PRIMARY KEY,
    caller_id    text,
    inbound_ring boolean NOT NULL DEFAULT true,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- CRM-side metadata for owned Twilio numbers (friendly names live on Twilio itself;
-- notes/label metadata that Twilio has no field for lives here, keyed by number sid).
CREATE TABLE IF NOT EXISTS crm.number_meta (
    sid        text PRIMARY KEY,
    notes      text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
-- Twilio drops locality once a number is owned — capture it at purchase time.
ALTER TABLE crm.number_meta ADD COLUMN IF NOT EXISTS locality text;
ALTER TABLE crm.number_meta ADD COLUMN IF NOT EXISTS region   text;

-- Twilio Management: what each owned number is routed to — an agent (email), a
-- department queue, or a free-text campaign label. One assignment per number;
-- inbound routing consults this and falls back to the full roster when unset.
CREATE TABLE IF NOT EXISTS crm.number_assignments (
    phone_number text PRIMARY KEY,          -- E.164
    sid          text,
    kind         text NOT NULL CHECK (kind IN ('agent','department','campaign')),
    target       text NOT NULL,
    assigned_by  text,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- Per-number daily usage cache walked from Twilio's call/message records (each
-- record carries its actual price) — powers the trailing-30-day cost column
-- without a live Twilio walk per page load.
CREATE TABLE IF NOT EXISTS crm.number_costs (
    phone_number text NOT NULL,
    day          date NOT NULL,
    calls_out    integer NOT NULL DEFAULT 0,
    calls_in     integer NOT NULL DEFAULT 0,
    voice_secs   integer NOT NULL DEFAULT 0,
    voice_cost   numeric(12,4) NOT NULL DEFAULT 0,
    sms_out      integer NOT NULL DEFAULT 0,
    sms_in       integer NOT NULL DEFAULT 0,
    sms_cost     numeric(12,4) NOT NULL DEFAULT 0,
    synced_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (phone_number, day)
);

-- Cached Trust Hub / A2P registration status per number. Twilio exposes no
-- per-number carrier "spam score" API — spam_flagged is a manual admin flag.
CREATE TABLE IF NOT EXISTS crm.number_trust (
    sid             text PRIMARY KEY,       -- PN sid
    phone_number    text,
    shaken          text,
    cnam            text,
    voice_integrity text,
    a2p_brand       text,
    a2p_campaign    text,
    spam_flagged    boolean NOT NULL DEFAULT false,
    detail          jsonb,
    checked_at      timestamptz
);

-- Manager-assigned call tasks: a lead list + dial strategy handed to an agent.
-- worked_ids ⊆ lead_ids; the task auto-completes when every lead has a disposition
-- by the assignee after assignment (hooked into POST /api/leads/{id}/disposition).
CREATE TABLE IF NOT EXISTS crm.tasks (
    id            bigserial PRIMARY KEY,
    name          text NOT NULL,
    strategy_id   bigint,          -- crm.dial_strategies.id (strategy may be deleted later)
    assignee      text NOT NULL,   -- employee name, same convention as dispositions.agent
    created_by    text NOT NULL,
    lead_ids      bigint[] NOT NULL,
    worked_ids    bigint[] NOT NULL DEFAULT '{}',
    status        text NOT NULL DEFAULT 'open',   -- open | completed
    created_at    timestamptz NOT NULL DEFAULT now(),
    completed_at  timestamptz
);
CREATE INDEX IF NOT EXISTS crm_tasks_assignee_idx ON crm.tasks(assignee) WHERE status = 'open';
-- Per-lead pattern map for mixed-pattern playlist runs: {"<podio_item_id>": <strategy_id>}.
-- Leads without an entry use the task-level strategy_id.
ALTER TABLE crm.tasks ADD COLUMN IF NOT EXISTS lead_strategies jsonb NOT NULL DEFAULT '{}'::jsonb;

-- In-app notifications (bell in the top nav). Delivered live over SSE when the
-- recipient has the app open; persisted here so they survive until read.
CREATE TABLE IF NOT EXISTS crm.notifications (
    id         bigserial PRIMARY KEY,
    user_name  text NOT NULL,      -- recipient, matched like dispositions.agent
    kind       text NOT NULL,      -- task_assigned | task_completed
    payload    jsonb NOT NULL DEFAULT '{}'::jsonb,
    read_at    timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_notifications_user_idx ON crm.notifications(user_name, created_at DESC);

-- Inbound calls nobody answered (app/inbound_rules.py). One row per call: who
-- called, which CRM number, why it was missed, who was rung (emails) and the
-- number's assigned agent — those people get the live alert and see the row in
-- the Inbox's Missed tab. A voicemail, if left, joins on call_sid.
CREATE TABLE IF NOT EXISTS crm.missed_calls (
    id               bigserial PRIMARY KEY,
    call_sid         text UNIQUE,
    from_phone       text,
    to_phone         text,
    reason           text NOT NULL DEFAULT 'no_answer',  -- no_answer | abandoned | after_hours | nobody_available | no_targets | fallback
    rang             text[] NOT NULL DEFAULT '{}',
    assigned_to      text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    handled_at       timestamptz,
    handled_by       text,
    handled_by_email text
);
CREATE INDEX IF NOT EXISTS crm_missed_calls_created_idx ON crm.missed_calls(created_at DESC);
-- Per-agent "Away" switch (Inbox header): an Away agent's softphone is not rung.
-- Its own table, not a column on agent_phone_prefs: a prefs row would add a
-- non-roster user to the inbound ring roster as a side effect.
CREATE TABLE IF NOT EXISTS crm.agent_availability (
    email text PRIMARY KEY,                 -- lowercased
    away  boolean NOT NULL DEFAULT false,
    since timestamptz NOT NULL DEFAULT now()
);
-- Inbound MMS attachments: [{"url", "content_type"}] exactly as Twilio posted them
-- (served to the browser only through the authenticated /api/inbox/media proxy).
ALTER TABLE crm.inbound_sms ADD COLUMN IF NOT EXISTS media jsonb;

-- One team chat channel (the dashboard's chat rail). @mentions are resolved at
-- post time against the roster and denormalized here for highlight rendering.
CREATE TABLE IF NOT EXISTS crm.chat_messages (
    id           bigserial PRIMARY KEY,
    author_email text NOT NULL,
    author_name  text,
    body         text NOT NULL,
    mentions     jsonb NOT NULL DEFAULT '[]'::jsonb,   -- display names tagged
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_chat_messages_id_idx ON crm.chat_messages(id DESC);

-- Per-user read cursor -> unread badge on the collapsed chat rail.
CREATE TABLE IF NOT EXISTS crm.chat_reads (
    email        text PRIMARY KEY,
    last_read_id bigint NOT NULL DEFAULT 0,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- ============================ SLACK BRIDGE ============================
-- Per-agent Slack OAuth (USER tokens) — replies post as the real agent, not a
-- bot. token_enc is Fernet-encrypted at rest (app/slack_bridge.py). One row per
-- agent who has connected their Slack account; "disconnect" deletes the row.
CREATE TABLE IF NOT EXISTS crm.slack_accounts (
    email          text PRIMARY KEY,          -- CRM agent (lowercased)
    slack_user_id  text NOT NULL,
    slack_team_id  text,
    token_enc      text NOT NULL,             -- Fernet-encrypted xoxp user token
    scopes         text,
    connected_at   timestamptz NOT NULL DEFAULT now(),
    revoked        boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS crm_slack_accounts_user_idx ON crm.slack_accounts(slack_user_id);

-- Bridged channel messages, both directions. (channel_id, slack_ts) is UNIQUE:
-- when an agent sends from the CRM we record the ts as 'out', so Slack redelivering
-- that same message as an inbound event is a no-op (ON CONFLICT DO NOTHING). That
-- is the echo-loop guard.
CREATE TABLE IF NOT EXISTS crm.slack_channel_messages (
    id            bigserial PRIMARY KEY,
    channel_id    text NOT NULL,
    channel_name  text,
    slack_ts      text NOT NULL,
    thread_ts     text,
    slack_user_id text,
    author_name   text,
    author_email  text,                       -- mapped CRM agent, if known
    body          text NOT NULL DEFAULT '',
    direction     text NOT NULL DEFAULT 'in', -- 'in' (from Slack) | 'out' (from CRM)
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (channel_id, slack_ts)
);
CREATE INDEX IF NOT EXISTS crm_slack_msgs_channel_idx
    ON crm.slack_channel_messages(channel_id, id DESC);

-- ============================ MANAGE AGENDAS ============================
-- An "agenda" = a saved Seller-Leads filter + an attached dial strategy. The
-- manager builds these once (e.g. status=Untouched AND temp=ULTRA -> the strategy
-- calls twice, drops a VM, texts on no-answer) and reuses them across the week.
-- `filter` is a LeadsQuery subset {q,statuses,temps,states,sources,buckets,
-- assigned,attempts,contacted}; bound as a raw dict (the pool's jsonb codec
-- serializes it — never json.dumps here).
CREATE TABLE IF NOT EXISTS crm.agendas (
    id          bigserial PRIMARY KEY,
    name        text NOT NULL,
    filter      jsonb NOT NULL DEFAULT '{}'::jsonb,
    strategy_id bigint,                    -- crm.dial_strategies.id (null = agent dials manually)
    color       text,                      -- calendar chip accent (optional)
    group_name  text,                      -- custom library group (null = ungrouped)
    created_by  text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE crm.agendas ADD COLUMN IF NOT EXISTS group_name text;

-- A named weekly template: a grid of agendas across Mon-Fri x Morning/Noon/Afternoon.
CREATE TABLE IF NOT EXISTS crm.agenda_patterns (
    id          bigserial PRIMARY KEY,
    name        text NOT NULL,
    created_by  text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- The cells of a template. day 0=Mon .. 4=Fri; slot in (morning|noon|afternoon).
CREATE TABLE IF NOT EXISTS crm.agenda_pattern_slots (
    id         bigserial PRIMARY KEY,
    pattern_id bigint NOT NULL REFERENCES crm.agenda_patterns(id) ON DELETE CASCADE,
    day        smallint NOT NULL,
    slot       text NOT NULL,
    agenda_id  bigint NOT NULL,
    position   integer NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS crm_agenda_pattern_slots_pid_idx ON crm.agenda_pattern_slots(pattern_id);

-- Published per-agent, per-week assignments. lead_ids is the materialized snapshot
-- taken at publish time, so "already assigned to X" collisions are detectable and
-- the agent's playlist is stable through the block. task_id links the crm.tasks
-- row created on publish (that's what surfaces on the agent's Playlist page).
CREATE TABLE IF NOT EXISTS crm.agenda_assignments (
    id           bigserial PRIMARY KEY,
    week_start   date NOT NULL,            -- Monday of the ISO week
    member_email text,
    member_name  text NOT NULL,           -- assignee, same convention as crm.tasks.assignee
    day          smallint NOT NULL,
    slot         text NOT NULL,
    agenda_id    bigint NOT NULL,
    pattern_id   bigint,
    lead_ids     bigint[] NOT NULL DEFAULT '{}',
    task_id      bigint,
    status       text NOT NULL DEFAULT 'assigned',   -- assigned | in_progress | done
    created_by   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS crm_agenda_assignments_week_idx ON crm.agenda_assignments(week_start);
CREATE INDEX IF NOT EXISTS crm_agenda_assignments_member_idx ON crm.agenda_assignments(lower(member_name), week_start);

-- ==================== PLAYLISTS & AGENDA PLANS (v2 model, 2026-07-14) ====================
-- Layered model: a crm.agendas row is now a PURE saved filter ("Filter" tab); a
-- *playlist* = ordered filters + ONE dialing pattern (crm.dial_strategies); an
-- *agenda plan* = ordered playlists. Leads resolve LIVE at run time — no
-- pre-materialized weekly snapshots (a crm.tasks row is created on Play).
-- assignees: empty array = global (visible to everyone); else a list of emails.
ALTER TABLE crm.agendas ADD COLUMN IF NOT EXISTS assignees text[] NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS crm.playlists (
    id          bigserial PRIMARY KEY,
    name        text NOT NULL,
    filter_ids  bigint[] NOT NULL DEFAULT '{}',   -- ordered crm.agendas ids
    strategy_id bigint,                           -- crm.dial_strategies.id (null = manual dialing)
    color       text,
    group_name  text,
    assignees   text[] NOT NULL DEFAULT '{}',
    created_by  text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
-- Per-filter dialing-pattern overrides: {"<filter_id>": <strategy_id>}. A filter
-- row without an entry falls back to the playlist-level strategy_id.
ALTER TABLE crm.playlists ADD COLUMN IF NOT EXISTS filter_patterns jsonb NOT NULL DEFAULT '{}'::jsonb;

CREATE TABLE IF NOT EXISTS crm.agenda_plans (
    id           bigserial PRIMARY KEY,
    name         text NOT NULL,
    playlist_ids bigint[] NOT NULL DEFAULT '{}',  -- ordered crm.playlists ids
    assignees    text[] NOT NULL DEFAULT '{}',
    created_by   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- Weekly assignment grid ("Assigned Agendas" tab): one agenda plan per
-- (week, agent, weekday). Planning board only — it does NOT drive what a rep
-- actually dials yet. PK enforces "one agenda per cell"; the FK cascades so a
-- deleted plan drops its scheduled cells.
CREATE TABLE IF NOT EXISTS crm.agenda_schedule (
    week_start   date NOT NULL,          -- Monday of the ISO week
    member_email text NOT NULL,          -- agent key (email, lowercased; name-fallback)
    member_name  text,                   -- display name
    day          smallint NOT NULL,      -- 0=Mon .. 4=Fri
    plan_id      bigint NOT NULL REFERENCES crm.agenda_plans(id) ON DELETE CASCADE,
    created_by   text,
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (week_start, member_email, day)
);
CREATE INDEX IF NOT EXISTS crm_agenda_schedule_week_idx ON crm.agenda_schedule(week_start);
"""

SEED_FROM_PODIO_ITEMS = """
INSERT INTO crm.items
    (podio_item_id, app_id, app_item_id, title, status, fields_json, link,
     podio_created, podio_updated, revision, synced_at)
SELECT podio_item_id, app_id, app_item_id, title, status, fields_json, link,
       podio_created, podio_updated, NULL, now()
FROM public.podio_items
ON CONFLICT (podio_item_id) DO NOTHING
"""

# One-time backfill of slim/follow_up for rows that predate the columns — computed
# in SQL from fields_json so it needs no Podio calls.
MATERIALIZE = """
UPDATE crm.items SET
    slim = COALESCE((
        SELECT jsonb_object_agg(f->>'external_id', f->'values')
        FROM jsonb_array_elements(fields_json) f
        WHERE f->>'external_id' = ANY($1::text[])), '{}'::jsonb),
    follow_up = (
        SELECT NULLIF(f->'values'->0->>'start_date', '')::date
        FROM jsonb_array_elements(fields_json) f
        WHERE f->>'external_id' = 'task' LIMIT 1),
    lead_status = (
        SELECT f->'values'->0->'value'->>'text'
        FROM jsonb_array_elements(fields_json) f
        WHERE f->>'external_id' = 'lead-status' LIMIT 1)
WHERE app_id = $2 AND (slim IS NULL OR lead_status IS NULL)
"""

UPSERT = """
INSERT INTO crm.items
    (podio_item_id, app_id, app_item_id, title, status, fields_json, link,
     podio_created, podio_updated, revision, slim, follow_up, lead_status, deleted, synced_at)
VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,false,now())
ON CONFLICT (podio_item_id) DO UPDATE SET
    app_item_id   = EXCLUDED.app_item_id,
    title         = EXCLUDED.title,
    status        = EXCLUDED.status,
    fields_json   = EXCLUDED.fields_json,
    link          = EXCLUDED.link,
    podio_created = EXCLUDED.podio_created,
    podio_updated = EXCLUDED.podio_updated,
    revision      = EXCLUDED.revision,
    slim          = EXCLUDED.slim,
    follow_up     = EXCLUDED.follow_up,
    lead_status   = EXCLUDED.lead_status,
    deleted       = false,
    synced_at     = now()
WHERE EXCLUDED.revision IS NULL
   OR crm.items.revision IS NULL
   OR EXCLUDED.revision >= crm.items.revision
"""


def compute_slim(fields_json: list | None) -> tuple[dict, date | None, str | None]:
    """Extract the agenda fields, the follow-up date, and the lead status."""
    wanted = set(M1_EXTERNAL_IDS)
    slim: dict = {}
    for f in fields_json or []:
        ext = f.get("external_id")
        if ext in wanted:
            slim[ext] = f.get("values")
    fu: date | None = None
    task = slim.get("task")
    if task:
        v0 = task[0] if task else {}
        raw = v0.get("start_date") or (v0.get("start") or "")[:10]
        try:
            fu = date.fromisoformat(raw) if raw else None
        except ValueError:
            fu = None
    lead_status: str | None = None
    ls = slim.get("lead-status")
    if ls:
        val = (ls[0] or {}).get("value")
        lead_status = val.get("text") if isinstance(val, dict) else val
    return slim, fu, lead_status


async def ensure_schema(conn: asyncpg.Connection) -> None:
    await conn.execute(DDL)


async def seed_from_podio_items(conn: asyncpg.Connection) -> int:
    res = await conn.execute(SEED_FROM_PODIO_ITEMS)
    return int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0


async def materialize(conn: asyncpg.Connection, app_id: int) -> str:
    return await conn.execute(MATERIALIZE, M1_EXTERNAL_IDS, app_id)


async def upsert_items(conn: asyncpg.Connection, items: list[dict]) -> int:
    if not items:
        return 0
    rows = []
    for it in items:
        slim, fu, lead_status = compute_slim(it.get("fields_json"))
        rows.append((
            it["podio_item_id"], it["app_id"], it.get("app_item_id"), it.get("title"),
            it.get("status"), it.get("fields_json") or [], it.get("link"),
            it.get("podio_created"), it.get("podio_updated"), it.get("revision"),
            slim, fu, lead_status,
        ))
    await conn.executemany(UPSERT, rows)
    return len(rows)


TEAM_MEMBER_UPSERT = """
INSERT INTO crm.team_members
    (item_id, app_item_id, name, email, department, employment,
     podio_user_id, profile_id, phone, smrtphone, slack_userid, fields_json, synced_at)
VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,now())
ON CONFLICT (item_id) DO UPDATE SET
    app_item_id   = EXCLUDED.app_item_id,
    name          = EXCLUDED.name,
    email         = EXCLUDED.email,
    department    = EXCLUDED.department,
    employment    = EXCLUDED.employment,
    podio_user_id = EXCLUDED.podio_user_id,
    profile_id    = EXCLUDED.profile_id,
    phone         = EXCLUDED.phone,
    smrtphone     = EXCLUDED.smrtphone,
    slack_userid  = EXCLUDED.slack_userid,
    fields_json   = EXCLUDED.fields_json,
    synced_at     = now()
"""


async def upsert_team_members(conn: asyncpg.Connection, rows: list[dict]) -> int:
    """Upsert clean roster rows into crm.team_members (keyed by Podio item_id)."""
    if not rows:
        return 0
    await conn.executemany(TEAM_MEMBER_UPSERT, [(
        r["item_id"], r.get("app_item_id"), r.get("name"), r.get("email"),
        r.get("department"), r.get("employment"), r.get("podio_user_id"),
        r.get("profile_id"), r.get("phone"), r.get("smrtphone"),
        r.get("slack_userid"), r.get("fields_json") or [],
    ) for r in rows])
    return len(rows)


async def mark_deleted(conn: asyncpg.Connection, podio_item_id: int) -> None:
    await conn.execute(
        "UPDATE crm.items SET deleted=true, synced_at=now() WHERE podio_item_id=$1",
        podio_item_id,
    )
