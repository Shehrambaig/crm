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
