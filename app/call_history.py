"""Call History / interaction audit log — the CRM's answer to smrtPhone's
"Interaction Logs": one newest-first list of calls (manual, power dialer, inbound,
transfer legs), voicemails and texts, with filters, a per-call detail view, a CSV
export and per-agent totals.

READ-ONLY over the tables the phone system already writes:
  crm.call_logs · crm.inbound_voicemails · crm.inbound_sms · crm.outbound_sms

How one logical call maps onto crm.call_logs rows
-------------------------------------------------
* manual dial  = TWO rows: the agent's browser leg (direction 'outbound-client',
  `agent` = Twilio identity, later overwritten by the status callback to Twilio's
  own 'inbound' + from 'client:<identity>') and the lead's PSTN leg ('outbound-conf',
  parent_sid = the browser leg, no agent). The list shows the LEAD leg and borrows
  agent / recording / transcript / notes from the parent; a browser leg is listed
  only when it has no lead leg (blocked or failed to originate).
* power dialer = one row per lead leg ('outbound-pd', pd_outcome).
* inbound      = one row ('inbound'); answered ⇔ answered_by = 'agent'. A call that
  left a voicemail is listed ONCE, as the voicemail row (crm.inbound_voicemails).
* transfer     = the receiving agent's conference leg ('handoff-agent').
* internal     = a bare browser leg with no phone number on it: the agent's parked
  power-dialer session leg, a coach monitoring leg, or a pass-off join whose
  direction the status callback has since overwritten (the three are
  indistinguishable in the data). Hidden unless include_internal / segment asks.

Visibility: admins (CRM_ADMIN_EMAILS) see everything; everyone else sees rows
attributed to them plus traffic on the numbers assigned to them (the same mailbox
scope as the Inbox — phone_admin._visible_numbers).

Columns are probed once (information_schema) so the queries keep working when an
`agent_email` attribution column is added to call_logs / outbound_sms.
"""
from __future__ import annotations

import csv
import io
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import AsyncIterator, Iterable
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Cookie, HTTPException, Query
from fastapi.responses import StreamingResponse

from app import auth, phone_admin, twilio_telephony as tw
from app.db import pool

log = logging.getLogger(__name__)
router = APIRouter()

DEFAULT_TZ = "America/New_York"
DEFAULT_DAYS = 30            # window when the caller gives no start date
MAX_LIMIT = 200
EXPORT_CHUNK = 1000
EXPORT_MAX_ROWS = 100_000
REC_LINK_TTL = 3600          # signed playback links minted for the UI live an hour
STALE_LIVE = "4 hours"       # a 'ringing'/'in-progress' row older than this lost its final callback

KINDS = ("call", "text", "voicemail")
DIRECTIONS = ("inbound", "outbound")
SEGMENTS = ("manual", "dialer", "inbound", "transfer", "internal", "text", "voicemail")
# normalised outcomes a filter may name (texts additionally carry delivered/sent/queued/received)
OUTCOMES = (
    "answered", "no-answer", "busy", "failed", "voicemail", "missed", "abandoned",
    "in-progress", "unknown", "delivered", "sent", "queued", "received",
)
_OUTCOME_ALIASES = {
    "no answer": "no-answer", "no_answer": "no-answer", "noanswer": "no-answer",
    "in progress": "in-progress", "in_progress": "in-progress", "live": "in-progress",
    "canceled": "no-answer", "cancelled": "no-answer", "undelivered": "failed",
    "vm": "voicemail", "machine": "voicemail",
}

_RE_SID = re.compile(r"RE[0-9a-fA-F]{32}")
_P10 = r"right(regexp_replace(COALESCE(%s, ''), '\D', '', 'g'), 10)"
_DIGITS = r"regexp_replace(COALESCE(%s, ''), '\D', '', 'g')"


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------

def phone_digits(raw: str | None) -> str:
    """Digits of a phone typed in any format, without the US country code:
    '+1 (727) 498-5166' / '1-727-498-5166' / '727.498.5166' -> '7274985166'.
    Partial searches keep whatever digits were typed ('498-51' -> '49851')."""
    d = re.sub(r"\D", "", raw or "")
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return d[-10:] if len(d) > 10 else d


def normalize_outcome(raw: str) -> str:
    k = (raw or "").strip().lower()
    k = _OUTCOME_ALIASES.get(k, k)
    if k not in OUTCOMES:
        raise HTTPException(400, f"unknown outcome '{raw}' — one of: {', '.join(OUTCOMES)}")
    return k


def _split(raw: str | None) -> list[str]:
    return [p.strip() for p in (raw or "").split(",") if p.strip()]


def parse_range(
    date_from: str | None, date_to: str | None, tz: str | None, *, now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Inclusive local calendar days -> a half-open [start, end) pair of AWARE
    datetimes (asyncpg needs real datetime objects for timestamptz binds)."""
    try:
        zone = ZoneInfo(tz or DEFAULT_TZ)
    except Exception:  # noqa: BLE001
        raise HTTPException(400, f"unknown time zone '{tz}'")
    today = (now or datetime.now(timezone.utc)).astimezone(zone).date()

    def _day(raw: str | None, default: date) -> date:
        if not raw:
            return default
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            raise HTTPException(400, f"bad date '{raw}' — use YYYY-MM-DD")

    end_day = _day(date_to, today)
    start_day = _day(date_from, end_day - timedelta(days=DEFAULT_DAYS - 1))
    if start_day > end_day:
        raise HTTPException(400, "date_from is after date_to")
    start = datetime.combine(start_day, dtime.min, tzinfo=zone)
    end = datetime.combine(end_day + timedelta(days=1), dtime.min, tzinfo=zone)
    return start, end


def agent_keys(email: str | None, name: str | None = None) -> list[str]:
    """Every spelling one person is stored under in the `agent` columns: calls
    record the Twilio identity ('agent_<email local part>'), the post-call card and
    SMS sends record the display NAME, and a future column may record the email."""
    out: list[str] = []
    em = (email or "").strip().lower()
    if em:
        out.append(em)
        ident = tw.identity_for_email(em)
        if ident:
            out.append(ident.lower())
    nm = (name or "").strip().lower()
    if nm:
        out.append(nm)
    return list(dict.fromkeys(out))


def _local_part(email: str | None) -> str:
    return (email or "").strip().lower().split("@")[0]


def sign_recording(recording_sid: str | None) -> str | None:
    """Playback path through the signed proxy (twilio_routes.hooks_rec_play). Raw
    Twilio recording URLs need account auth and are never sent to the browser."""
    if not recording_sid or not _RE_SID.fullmatch(recording_sid):
        return None
    try:
        return tw.sign_path(f"/api/twilio/hooks/rec-play/{recording_sid}", ttl_secs=REC_LINK_TTL)
    except Exception:  # noqa: BLE001 — no signing key configured -> no link
        return None


# ---------------------------------------------------------------------------
# Who is asking, and what may they see
# ---------------------------------------------------------------------------

@dataclass
class Scope:
    admin: bool
    email: str = ""
    keys: list[str] = field(default_factory=list)       # this user's agent spellings
    numbers10: list[str] = field(default_factory=list)  # last-10 of their assigned numbers


def _user(crm_session: str | None) -> dict:
    user = auth.verify_jwt(crm_session)
    if not user:
        raise HTTPException(401, "not authenticated")
    return user


async def resolve_scope(conn, user: dict) -> Scope:
    if phone_admin.is_admin(user):
        return Scope(admin=True, email=str(user.get("email") or "").lower(),
                     keys=agent_keys(user.get("email"), user.get("name")))
    nums = await phone_admin._visible_numbers(conn, user) or []
    return Scope(
        admin=False,
        email=str(user.get("email") or "").strip().lower(),
        keys=agent_keys(user.get("email"), user.get("name")),
        numbers10=phone_admin._last10s(nums),
    )


# ---------------------------------------------------------------------------
# Column probe (schema may gain agent_email while this module is deployed)
# ---------------------------------------------------------------------------

_TABLES = ("call_logs", "outbound_sms", "inbound_sms", "inbound_voicemails")
# what crm_store.py guarantees today — used when the probe itself fails
_BASELINE: dict[str, frozenset[str]] = {
    "call_logs": frozenset({
        "call_sid", "parent_sid", "direction", "from_phone", "to_phone", "status",
        "duration_secs", "answered_by", "agent", "podio_item_id", "notes", "disposition",
        "recording_sid", "recording_url", "recording_duration", "created_at", "updated_at",
        "podio_comm_item_id", "transcript_id", "transcript_status", "transcript", "ai_notes",
        "pd_outcome",
    }),
    "outbound_sms": frozenset({
        "id", "message_sid", "from_phone", "to_phone", "body", "provider", "status",
        "error_code", "podio_item_id", "agent", "created_at", "updated_at",
    }),
    "inbound_sms": frozenset({"id", "from_phone", "to_phone", "body", "matched_stop", "raw", "received_at"}),
    "inbound_voicemails": frozenset({
        "id", "call_sid", "from_phone", "to_phone", "recording_sid", "recording_url",
        "duration_secs", "transcription", "created_at",
    }),
}
_cols_cache: dict[str, frozenset[str]] | None = None


async def table_columns(conn) -> dict[str, frozenset[str]]:
    global _cols_cache
    if _cols_cache is not None:
        return _cols_cache
    try:
        rows = await conn.fetch(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'crm' AND table_name = ANY($1::text[])",
            list(_TABLES),
        )
        found: dict[str, set[str]] = {}
        for r in rows:
            found.setdefault(r["table_name"], set()).add(r["column_name"])
        if "call_logs" not in found:
            return dict(_BASELINE)  # nothing usable came back — don't cache a miss
        _cols_cache = {t: frozenset(found.get(t) or _BASELINE[t]) for t in _TABLES}
        return _cols_cache
    except Exception:  # noqa: BLE001
        log.exception("call history: column probe failed — using the baseline schema")
        return dict(_BASELINE)


# ---------------------------------------------------------------------------
# The unified interaction query
# ---------------------------------------------------------------------------

def _no_client(expr: str) -> str:
    """A browser leg's From/To is 'client:<identity>', never a phone number."""
    return f"NULLIF(CASE WHEN {expr} LIKE 'client:%' THEN NULL ELSE {expr} END, '')"


def unified_sql(cols: dict[str, Iterable[str]] | None = None) -> str:
    """The UNION every endpoint reads from. Binds $1/$2 = [start, end) timestamps,
    pushed into each branch so the date range bounds every table scan."""
    cols = cols or _BASELINE
    cl = set(cols.get("call_logs") or ())
    osms = set(cols.get("outbound_sms") or ())
    call_email = "COALESCE(c.agent_email, p.agent_email)" if "agent_email" in cl else "NULL::text"
    sms_email = "o.agent_email" if "agent_email" in osms else "NULL::text"

    outbound = "(c.from_phone LIKE 'client:%' OR c.direction LIKE 'outbound%' OR c.direction = 'handoff-agent')"
    # a browser (Twilio Client) leg; and whether it was aimed at a real phone number
    client_leg = "(COALESCE(c.from_phone, '') LIKE 'client:%' OR COALESCE(c.direction, '') = 'outbound-client')"
    has_to = f"(COALESCE(c.to_phone, '') NOT LIKE 'client:%' AND length({_DIGITS % 'c.to_phone'}) >= 7)"
    live = "c.status IN ('queued','initiated','ringing','in-progress')"
    fresh = f"c.created_at > now() - interval '{STALE_LIVE}'"
    return f"""
    SELECT 'call'::text AS kind, c.created_at AS at,
           CASE WHEN {outbound} THEN 'outbound' WHEN c.direction = 'inbound' THEN 'inbound' ELSE 'unknown' END AS direction,
           CASE WHEN c.direction = 'handoff-agent' THEN 'transfer'
                WHEN c.direction = 'outbound-pd' THEN 'dialer'
                WHEN {client_leg} AND NOT {has_to} THEN 'internal'
                WHEN {outbound} THEN 'manual'
                WHEN c.direction = 'inbound' THEN 'inbound'
                ELSE 'unknown' END AS segment,
           COALESCE(c.agent, p.agent) AS agent,
           {call_email} AS agent_email,
           CASE WHEN {outbound} THEN {_no_client('c.from_phone')}
                WHEN c.direction = 'inbound' THEN {_no_client('c.to_phone')} END AS our_number,
           CASE WHEN {outbound} THEN {_no_client('c.to_phone')}
                WHEN c.direction = 'inbound' THEN {_no_client('c.from_phone')} END AS other_number,
           COALESCE(c.podio_item_id, p.podio_item_id) AS podio_item_id,
           c.status AS status,
           CASE
             WHEN {outbound} THEN CASE
               -- a listed browser leg aimed at a number = its lead leg was never placed
               WHEN {client_leg} AND {has_to} AND COALESCE(c.direction, '') <> 'handoff-agent' THEN
                 CASE WHEN {live} AND {fresh} THEN 'in-progress' ELSE 'failed' END
               WHEN c.pd_outcome = 'abandoned' THEN 'abandoned'
               WHEN c.pd_outcome = 'vm_dropped' OR c.answered_by LIKE 'machine%' OR c.answered_by = 'fax' THEN 'voicemail'
               WHEN c.status IN ('busy','failed') THEN c.status
               WHEN c.status IN ('no-answer','canceled') THEN 'no-answer'
               WHEN c.status = 'completed' THEN
                 CASE WHEN COALESCE(c.duration_secs, 0) > 0 OR c.pd_outcome = 'bridged' OR c.answered_by = 'human'
                      THEN 'answered' ELSE 'no-answer' END
               WHEN {live} AND {fresh} THEN 'in-progress'
               ELSE 'unknown' END
             WHEN c.direction = 'inbound' THEN CASE
               WHEN c.answered_by = 'agent' THEN 'answered'
               WHEN c.status IN ('busy','failed') THEN c.status
               WHEN {live} AND {fresh} THEN 'in-progress'
               ELSE 'missed' END
             ELSE 'unknown' END AS outcome,
           c.duration_secs AS duration_secs,
           c.answered_by AS answered_by,
           COALESCE(c.disposition, p.disposition) AS disposition,
           COALESCE(c.notes, p.notes) AS notes,
           COALESCE(c.recording_sid, p.recording_sid) AS recording_sid,
           (COALESCE(c.transcript, p.transcript) IS NOT NULL) AS has_transcript,
           (COALESCE(c.ai_notes, p.ai_notes) IS NOT NULL) AS has_ai_notes,
           c.call_sid AS sid, NULL::text AS body, NULL::bigint AS ref_id
      FROM crm.call_logs c
      LEFT JOIN crm.call_logs p ON p.call_sid = c.parent_sid
     WHERE c.created_at >= $1 AND c.created_at < $2
       -- extra recording pieces of a call are shown inside its detail, never as rows
       AND COALESCE(c.direction, '') <> 'recording-segment'
       -- an agent's browser leg is folded into its lead leg when one exists
       AND NOT ({client_leg}
                AND COALESCE(c.direction, '') <> 'handoff-agent'
                AND EXISTS (SELECT 1 FROM crm.call_logs k WHERE k.parent_sid = c.call_sid))
       -- <Dial> child legs of an inbound call (ringing an agent / a forward) belong to the parent
       AND NOT (COALESCE(c.direction, '') = 'outbound-dial' AND p.call_sid IS NOT NULL)
       -- an inbound call that left a voicemail is listed once, as the voicemail
       AND NOT (COALESCE(c.direction, '') = 'inbound' AND COALESCE(c.from_phone, '') NOT LIKE 'client:%'
                AND EXISTS (SELECT 1 FROM crm.inbound_voicemails v WHERE v.call_sid = c.call_sid))
    UNION ALL
    SELECT 'voicemail', v.created_at, 'inbound', 'voicemail',
           NULL::text, NULL::text, v.to_phone, v.from_phone, NULL::bigint,
           'completed', 'voicemail', v.duration_secs, NULL::text, NULL::text, NULL::text,
           v.recording_sid, (v.transcription IS NOT NULL AND v.transcription <> ''), false,
           v.call_sid, v.transcription, v.id
      FROM crm.inbound_voicemails v
     WHERE v.created_at >= $1 AND v.created_at < $2
    UNION ALL
    SELECT 'text', i.received_at, 'inbound', 'text',
           NULL::text, NULL::text, i.to_phone, i.from_phone, NULL::bigint,
           'received', 'received', NULL::integer, NULL::text, NULL::text, NULL::text,
           NULL::text, false, false,
           NULL::text, i.body, i.id
      FROM crm.inbound_sms i
     WHERE i.received_at >= $1 AND i.received_at < $2
    UNION ALL
    SELECT 'text', o.created_at, 'outbound', 'text',
           o.agent, {sms_email}, o.from_phone, o.to_phone, o.podio_item_id,
           o.status,
           CASE WHEN o.status IN ('failed','undelivered') THEN 'failed'
                WHEN o.status IN ('delivered','sent','queued') THEN o.status
                ELSE COALESCE(o.status, 'unknown') END,
           NULL::integer, NULL::text, NULL::text, NULL::text,
           NULL::text, false, false,
           o.message_sid, o.body, o.id
      FROM crm.outbound_sms o
     WHERE o.created_at >= $1 AND o.created_at < $2
    """


@dataclass
class Filters:
    start: datetime
    end: datetime
    direction: str | None = None
    kinds: list[str] = field(default_factory=list)
    segments: list[str] = field(default_factory=list)
    agent: str | None = None          # an agent's email (admins) — matched on every spelling
    agent_name: str | None = None     # roster name for `agent`, when known
    our: str | None = None            # one of OUR numbers, any format
    other: str | None = None          # the other party's number, any format / partial
    outcomes: list[str] = field(default_factory=list)
    min_duration: int | None = None
    has_recording: bool | None = None
    missed: bool = False              # quick filter: inbound + not answered (incl. voicemail)
    include_internal: bool = False    # also list bare browser legs (dialer session / monitor / pass-off join)


def _phone_cond(column: str, raw: str, args: list) -> str | None:
    """Match a number typed in ANY format: 10+ digits -> exact last-10 match;
    3-9 digits -> substring of the stored digits. Fewer than 3 is not a search."""
    d = phone_digits(raw)
    if len(d) >= 10:
        args.append(d[-10:])
        return f"{_P10 % column} = ${len(args)}"
    if len(d) >= 3:
        args.append(f"%{d}%")
        return f"{_DIGITS % column} LIKE ${len(args)}"
    return None


def build_where(f: Filters, scope: Scope) -> tuple[str, list]:
    """Outer WHERE over the unified rows `u` + its bind list. $1/$2 are always the
    date range (consumed inside unified_sql); everything else is appended."""
    args: list = [f.start, f.end]
    conds: list[str] = []

    def bind(v) -> str:
        args.append(v)
        return f"${len(args)}"

    # ---- permission scope: never optional for a non-admin -----------------
    if not scope.admin:
        own = []
        if scope.keys:
            own.append(f"lower(u.agent) = ANY({bind(scope.keys)}::text[])")
        if scope.email:
            # rows are stamped with the ROSTER email; the session carries the LOGIN
            # one — same person when the local part (= the Twilio identity) matches
            b = bind(scope.email)
            own.append(f"lower(u.agent_email) = {b} OR "
                       f"split_part(lower(u.agent_email), '@', 1) = split_part({b}, '@', 1)")
        if scope.numbers10:
            own.append(f"{_P10 % 'u.our_number'} = ANY({bind(scope.numbers10)}::text[])")
        conds.append("(" + " OR ".join(own) + ")" if own else "false")

    # ---- user filters -------------------------------------------------------
    if f.missed:
        conds.append("u.direction = 'inbound' AND u.kind IN ('call','voicemail') "
                     "AND u.outcome IN ('missed','voicemail')")
    if f.direction:
        conds.append(f"u.direction = {bind(f.direction)}")
    if f.kinds:
        conds.append(f"u.kind = ANY({bind(f.kinds)}::text[])")
    if f.segments:
        conds.append(f"u.segment = ANY({bind(f.segments)}::text[])")
    elif not f.include_internal:
        conds.append("u.segment <> 'internal'")
    if f.agent:
        keys = agent_keys(f.agent, f.agent_name)
        conds.append(
            f"(lower(u.agent) = ANY({bind(keys)}::text[]) OR lower(u.agent_email) = {bind(f.agent.strip().lower())})"
        )
    if f.our:
        c = _phone_cond("u.our_number", f.our, args)
        if not c:
            raise HTTPException(400, "our number: type at least 3 digits")
        conds.append(c)
    if f.other:
        c = _phone_cond("u.other_number", f.other, args)
        if not c:
            raise HTTPException(400, "number search: type at least 3 digits")
        conds.append(c)
    if f.outcomes:
        conds.append(f"u.outcome = ANY({bind(f.outcomes)}::text[])")
    if f.min_duration is not None and f.min_duration > 0:
        conds.append(f"COALESCE(u.duration_secs, 0) >= {bind(int(f.min_duration))}")
    if f.has_recording is True:
        conds.append("u.recording_sid IS NOT NULL")
    elif f.has_recording is False:
        conds.append("u.recording_sid IS NULL")
    return (" AND ".join(conds) or "true"), args


ORDER = "ORDER BY u.at DESC, u.kind, u.sid DESC NULLS LAST, u.ref_id DESC NULLS LAST"


def list_sql(cols, where: str, n_args: int) -> str:
    return (f"SELECT u.* FROM ({unified_sql(cols)}) u WHERE {where} {ORDER} "
            f"LIMIT ${n_args + 1} OFFSET ${n_args + 2}")


def count_sql(cols, where: str) -> str:
    return f"SELECT count(*) FROM ({unified_sql(cols)}) u WHERE {where}"


def summary_sql(cols, where: str) -> str:
    return f"""
    SELECT lower(u.agent) AS agent_key, lower(u.agent_email) AS agent_email,
           count(*) FILTER (WHERE u.kind = 'call' AND u.segment IN ('manual','dialer')) AS calls_made,
           count(*) FILTER (WHERE u.kind = 'call' AND u.segment IN ('manual','dialer') AND u.outcome = 'answered') AS answered,
           COALESCE(sum(u.duration_secs) FILTER (WHERE u.kind = 'call' AND u.segment IN ('manual','dialer','inbound')
                                                   AND u.outcome = 'answered'), 0) AS talk_secs,
           count(*) FILTER (WHERE u.kind = 'call' AND u.direction = 'inbound' AND u.outcome = 'answered') AS inbound_answered,
           count(*) FILTER (WHERE u.direction = 'inbound' AND u.kind IN ('call','voicemail')
                              AND u.outcome IN ('missed','voicemail')) AS inbound_missed,
           count(*) FILTER (WHERE u.kind = 'text' AND u.direction = 'outbound') AS texts_sent,
           count(*) FILTER (WHERE u.kind = 'text' AND u.direction = 'inbound') AS texts_received
      FROM ({unified_sql(cols)}) u
     WHERE {where}
     GROUP BY 1, 2
    """


# ---------------------------------------------------------------------------
# Roster (agent display) + lead links
# ---------------------------------------------------------------------------

async def load_roster(conn) -> dict[str, dict]:
    """Every stored spelling of an agent -> {email, name}. Best-effort."""
    out: dict[str, dict] = {}
    try:
        rows = await conn.fetch(
            "SELECT name, email FROM crm.team_members WHERE email IS NOT NULL AND email <> ''"
        )
    except Exception:  # noqa: BLE001
        log.exception("call history: roster lookup failed")
        return out
    for r in rows:
        person = {"email": (r["email"] or "").lower(), "name": r["name"] or r["email"]}
        for k in agent_keys(r["email"], r["name"]):
            out.setdefault(k, person)
    return out


def resolve_agent(roster: dict[str, dict], agent: str | None, agent_email: str | None = None) -> dict | None:
    for k in ((agent_email or "").lower(), (agent or "").lower()):
        if k and k in roster:
            return roster[k]
    if agent_email:
        return {"email": agent_email.lower(), "name": agent or agent_email}
    if agent:
        return {"email": None, "name": agent}
    return None


async def lead_links(conn, rows: list[dict]) -> tuple[dict[int, str], dict[str, dict]]:
    """Titles for rows that carry a lead id, and a phone match (seller-lead
    mirror's phone-numbers) for the ones that don't. Best-effort."""
    ids = sorted({int(r["podio_item_id"]) for r in rows if r.get("podio_item_id")})
    p10s = sorted({phone_digits(r.get("other_number")) for r in rows if not r.get("podio_item_id")} - {""})
    p10s = [p for p in p10s if len(p) == 10]
    titles: dict[int, str] = {}
    by_phone: dict[str, dict] = {}
    try:
        if ids:
            for r in await conn.fetch(
                "SELECT podio_item_id, title FROM crm.items WHERE podio_item_id = ANY($1::bigint[])", ids
            ):
                titles[int(r["podio_item_id"])] = r["title"]
        if p10s:
            for r in await conn.fetch(
                f"""
                SELECT DISTINCT ON (p10) p10, podio_item_id, title FROM (
                    SELECT {_P10 % "(v->>'value')"} AS p10, i.podio_item_id, i.title
                      FROM crm.items i, jsonb_array_elements(i.slim->'phone-numbers') v
                     WHERE NOT i.deleted AND jsonb_typeof(i.slim->'phone-numbers') = 'array'
                ) m WHERE p10 = ANY($1::text[])
                """,
                p10s,
            ):
                by_phone[r["p10"]] = {"podio_item_id": r["podio_item_id"], "title": r["title"]}
    except Exception:  # noqa: BLE001
        log.exception("call history: lead link lookup failed")
    return titles, by_phone


def shape_row(r: dict, roster: dict[str, dict], titles: dict[int, str], by_phone: dict[str, dict]) -> dict:
    """One unified DB row -> the API row. Never includes a raw Twilio recording URL."""
    lead = None
    if r.get("podio_item_id"):
        pid = int(r["podio_item_id"])
        lead = {"podio_item_id": pid, "title": titles.get(pid), "matched_by": "call"}
    else:
        hit = by_phone.get(phone_digits(r.get("other_number")))
        if hit:
            lead = {**hit, "matched_by": "phone"}
    at = r.get("at")
    rec = r.get("recording_sid")
    return {
        "id": f"{r['kind']}:{r.get('sid') or r.get('ref_id')}",
        "at": at.isoformat() if isinstance(at, datetime) else at,
        "type": r["kind"],
        "segment": r.get("segment"),
        "direction": r.get("direction"),
        "agent": resolve_agent(roster, r.get("agent"), r.get("agent_email")),
        "our_number": r.get("our_number"),
        "other_number": r.get("other_number"),
        "lead": lead,
        "status": r.get("status"),
        "outcome": r.get("outcome"),
        "duration_secs": r.get("duration_secs"),
        "answered_by": r.get("answered_by"),
        "disposition": r.get("disposition"),
        "notes": r.get("notes"),
        "has_recording": bool(rec),
        "recording_url": sign_recording(rec),
        "has_transcript": bool(r.get("has_transcript")),
        "has_ai_notes": bool(r.get("has_ai_notes")),
        "sid": r.get("sid"),
        "body": r.get("body"),
        "ref_id": r.get("ref_id"),
    }


# ---------------------------------------------------------------------------
# Request -> Filters
# ---------------------------------------------------------------------------

def make_filters(
    scope: Scope, roster: dict[str, dict] | None = None, *,
    date_from: str | None = None, date_to: str | None = None, tz: str | None = None,
    direction: str | None = None, type: str | None = None, segment: str | None = None,
    agent: str | None = None, our: str | None = None, number: str | None = None,
    outcome: str | None = None, min_duration: int | None = None,
    has_recording: bool | None = None, missed: bool = False, include_internal: bool = False,
) -> Filters:
    start, end = parse_range(date_from, date_to, tz)
    direction = (direction or "").strip().lower() or None
    if direction and direction not in DIRECTIONS:
        raise HTTPException(400, "direction must be inbound or outbound")
    kinds = [k.lower() for k in _split(type)]
    if any(k not in KINDS for k in kinds):
        raise HTTPException(400, f"type must be one of: {', '.join(KINDS)}")
    segments = [s.lower() for s in _split(segment)]
    if any(s not in SEGMENTS for s in segments):
        raise HTTPException(400, f"segment must be one of: {', '.join(SEGMENTS)}")
    agent = (agent or "").strip().lower() or None
    agent_name = None
    if agent:
        # only admins may look at somebody else's activity
        if not scope.admin and agent != scope.email:
            raise HTTPException(403, "only phone admins can filter by another agent")
        agent_name = ((roster or {}).get(agent) or {}).get("name")
    return Filters(
        start=start, end=end, direction=direction, kinds=kinds, segments=segments,
        agent=agent, agent_name=agent_name, our=(our or "").strip() or None,
        other=(number or "").strip() or None,
        outcomes=[normalize_outcome(o) for o in _split(outcome)],
        min_duration=min_duration, has_recording=has_recording, missed=bool(missed),
        include_internal=bool(include_internal),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/api/calls/history")
async def history(
    date_from: str | None = None, date_to: str | None = None, tz: str | None = None,
    direction: str | None = None, type: str | None = None, segment: str | None = None,
    agent: str | None = None, our: str | None = None, number: str | None = None,
    outcome: str | None = None, min_duration: int | None = Query(None, ge=0),
    has_recording: bool | None = None, missed: bool = False, include_internal: bool = False,
    page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=MAX_LIMIT),
    crm_session: str | None = Cookie(default=None),
) -> dict:
    """Unified, newest-first interaction log. Dates are inclusive local days
    (`tz`, default America/New_York); without `date_from` the window is the last
    30 days. `type`, `segment`, `outcome` take comma-separated lists."""
    user = _user(crm_session)
    async with pool().acquire() as conn:
        scope = await resolve_scope(conn, user)
        roster = await load_roster(conn)
        f = make_filters(
            scope, roster, date_from=date_from, date_to=date_to, tz=tz, direction=direction,
            type=type, segment=segment, agent=agent, our=our, number=number, outcome=outcome,
            min_duration=min_duration, has_recording=has_recording, missed=missed,
            include_internal=include_internal,
        )
        cols = await table_columns(conn)
        where, args = build_where(f, scope)
        total = await conn.fetchval(count_sql(cols, where), *args)
        recs = await conn.fetch(list_sql(cols, where, len(args)), *args, limit, (page - 1) * limit)
        rows = [dict(r) for r in recs]
        titles, by_phone = await lead_links(conn, rows)
    return {
        "rows": [shape_row(r, roster, titles, by_phone) for r in rows],
        "total": int(total or 0), "page": page, "limit": limit,
        "range": {"from": f.start.isoformat(), "to": f.end.isoformat()},
        "scope": {"admin": scope.admin, "numbers": scope.numbers10},
    }


@router.get("/api/calls/history/meta")
async def history_meta(crm_session: str | None = Cookie(default=None)) -> dict:
    """What the filter bar offers: whether the viewer is an admin, the agent list
    (admins only) and the CRM numbers they may filter by."""
    user = _user(crm_session)
    async with pool().acquire() as conn:
        scope = await resolve_scope(conn, user)
        agents: list[dict] = []
        numbers: list[str] = []
        if scope.admin:
            seen: set[str] = set()
            for p in (await load_roster(conn)).values():
                if p["email"] and p["email"] not in seen:
                    seen.add(p["email"])
                    agents.append(p)
            agents.sort(key=lambda p: (p["name"] or "").lower())
            try:
                rows = await conn.fetch(
                    "SELECT phone_number AS n FROM crm.number_assignments "
                    "UNION SELECT caller_id FROM crm.agent_phone_prefs WHERE caller_id IS NOT NULL"
                )
                numbers = sorted({r["n"] for r in rows if r["n"]})
            except Exception:  # noqa: BLE001
                log.exception("call history: number list lookup failed")
        else:
            numbers = sorted(await phone_admin._visible_numbers(conn, user) or [])
    return {"is_admin": scope.admin, "agents": agents, "numbers": numbers,
            "outcomes": list(OUTCOMES[:7]), "default_days": DEFAULT_DAYS}


CSV_HEADER = [
    "time_utc", "type", "segment", "direction", "agent", "agent_email", "our_number",
    "other_number", "lead_id", "lead", "status", "outcome", "duration_secs", "answered_by",
    "disposition", "notes", "message", "has_recording", "recording_sid", "has_transcript", "sid",
]


def _csv_text(v) -> str:
    """Free text an attacker (or a seller's SMS) controls: neutralise spreadsheet
    formulas. Phone numbers are left alone — a leading '+' there is data."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def csv_row(r: dict, roster: dict[str, dict], titles: dict[int, str] | None = None) -> list:
    who = resolve_agent(roster, r.get("agent"), r.get("agent_email")) or {}
    at = r.get("at")
    pid = r.get("podio_item_id")
    return [
        at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if isinstance(at, datetime) else (at or ""),
        r.get("kind") or "", r.get("segment") or "", r.get("direction") or "",
        _csv_text(who.get("name")), who.get("email") or "",
        r.get("our_number") or "", r.get("other_number") or "",
        pid or "", _csv_text((titles or {}).get(int(pid)) if pid else ""),
        r.get("status") or "", r.get("outcome") or "",
        "" if r.get("duration_secs") is None else r["duration_secs"],
        r.get("answered_by") or "", _csv_text(r.get("disposition")), _csv_text(r.get("notes")),
        _csv_text(r.get("body")),
        "yes" if r.get("recording_sid") else "no", r.get("recording_sid") or "",
        "yes" if r.get("has_transcript") else "no", r.get("sid") or "",
    ]


def csv_line(values: list) -> str:
    buf = io.StringIO()
    csv.writer(buf).writerow(values)
    return buf.getvalue()


async def export_stream(cols, where: str, args: list, roster: dict[str, dict]) -> AsyncIterator[str]:
    """Header first, then the rows in chunks — each chunk borrows a pooled
    connection only while it is being read, so a slow download holds nothing."""
    yield csv_line(CSV_HEADER)
    sql = list_sql(cols, where, len(args))
    sent = 0
    while sent < EXPORT_MAX_ROWS:
        async with pool().acquire() as conn:
            recs = await conn.fetch(sql, *args, EXPORT_CHUNK, sent)
            rows = [dict(r) for r in recs]
            titles, _ = await lead_links(conn, [r for r in rows if r.get("podio_item_id")])
        if not rows:
            break
        yield "".join(csv_line(csv_row(r, roster, titles)) for r in rows)
        sent += len(rows)
        if len(rows) < EXPORT_CHUNK:
            break


@router.get("/api/calls/history/export.csv")
async def export_csv(
    date_from: str | None = None, date_to: str | None = None, tz: str | None = None,
    direction: str | None = None, type: str | None = None, segment: str | None = None,
    agent: str | None = None, our: str | None = None, number: str | None = None,
    outcome: str | None = None, min_duration: int | None = Query(None, ge=0),
    has_recording: bool | None = None, missed: bool = False, include_internal: bool = False,
    crm_session: str | None = Cookie(default=None),
) -> StreamingResponse:
    """The filtered log as CSV (admins only; capped at 100k rows). Carries
    recording SIDs, never playback links — a signed link is a bearer credential."""
    user = _user(crm_session)
    if not phone_admin.is_admin(user):
        raise HTTPException(403, "the call history export is restricted to phone admins")
    async with pool().acquire() as conn:
        scope = await resolve_scope(conn, user)
        roster = await load_roster(conn)
        f = make_filters(
            scope, roster, date_from=date_from, date_to=date_to, tz=tz, direction=direction,
            type=type, segment=segment, agent=agent, our=our, number=number, outcome=outcome,
            min_duration=min_duration, has_recording=has_recording, missed=missed,
            include_internal=include_internal,
        )
        cols = await table_columns(conn)
    where, args = build_where(f, scope)
    last_day = (f.end - timedelta(days=1)).date().isoformat()
    name = f"call-history_{f.start.date().isoformat()}_{last_day}.csv"
    return StreamingResponse(
        export_stream(cols, where, args, roster),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


@router.get("/api/calls/summary")
async def summary(
    date_from: str | None = None, date_to: str | None = None, tz: str | None = None,
    crm_session: str | None = Cookie(default=None),
) -> dict:
    """Per-agent totals for the date range. Admins get every agent plus an
    'Unattributed' bucket (rows the phone system recorded without an agent);
    an agent gets one row — their own activity plus unattributed traffic on
    their assigned numbers."""
    user = _user(crm_session)
    async with pool().acquire() as conn:
        scope = await resolve_scope(conn, user)
        roster = await load_roster(conn)
        start, end = parse_range(date_from, date_to, tz)
        cols = await table_columns(conn)
        where, args = build_where(Filters(start=start, end=end), scope)
        recs = await conn.fetch(summary_sql(cols, where), *args)
    return {
        "agents": merge_summary([dict(r) for r in recs], roster, scope, user),
        "range": {"from": start.isoformat(), "to": end.isoformat()},
        "is_admin": scope.admin,
    }


_METRICS = ("calls_made", "answered", "talk_secs", "inbound_answered", "inbound_missed",
            "texts_sent", "texts_received")


def merge_summary(rows: list[dict], roster: dict[str, dict], scope: Scope, user: dict) -> list[dict]:
    """Fold the per-spelling buckets ('agent_tony' / 'tony reyes' / email) into one
    row per person. A non-admin never receives another agent's bucket."""
    out: dict[str, dict] = {}
    me = {"email": scope.email or None, "name": user.get("name") or scope.email}
    mine = set(scope.keys) | ({scope.email} if scope.email else set())
    for r in rows:
        key, em = r.get("agent_key"), r.get("agent_email")
        unattributed = not key and not em
        if scope.admin:
            who = resolve_agent(roster, key, em) or {"email": None, "name": "Unattributed"}
        elif unattributed or (key in mine) or (em and em in mine):
            who = me
        else:
            continue  # someone else's calls on a shared line — not this agent's totals
        bucket = out.setdefault(
            who.get("email") or f"name:{who.get('name')}",
            {"email": who.get("email"), "name": who.get("name"), "unattributed": False,
             **{m: 0 for m in _METRICS}},
        )
        if scope.admin and unattributed:
            bucket["unattributed"] = True
        for m in _METRICS:
            bucket[m] += int(r.get(m) or 0)
    return sorted(out.values(), key=lambda b: (b["unattributed"], -(b["calls_made"] + b["inbound_answered"]),
                                                (b["name"] or "").lower()))


# ---- one call, every leg ---------------------------------------------------

def _leg_visible(leg: dict, scope: Scope) -> bool:
    if scope.admin:
        return True
    if (leg.get("agent") or "").lower() in scope.keys:
        return True
    leg_email = (leg.get("agent_email") or "").strip().lower()
    if scope.email and leg_email and (
        leg_email == scope.email or _local_part(leg_email) == _local_part(scope.email)
    ):
        return True
    return any(
        phone_digits(leg.get(k)) in scope.numbers10
        for k in ("from_phone", "to_phone") if leg.get(k) and not str(leg[k]).startswith("client:")
    )


def build_timeline(legs: list[dict], voicemails: list[dict]) -> list[dict]:
    """What can be reconstructed today: crm.call_logs keeps only each leg's FIRST
    seen time and LATEST status (every callback overwrites the previous one), so
    this is two points per leg, not the full ringing→answered→completed history."""
    ev: list[dict] = []
    for leg in legs:
        label = leg.get("direction") or "leg"
        if leg.get("created_at"):
            ev.append({"at": leg["created_at"], "event": "started", "leg": leg["call_sid"], "detail": label})
        if leg.get("updated_at") and leg.get("updated_at") != leg.get("created_at"):
            bits = [leg.get("status") or "updated"]
            if leg.get("answered_by"):
                bits.append(f"answered by {leg['answered_by']}")
            if leg.get("pd_outcome"):
                bits.append(f"dialer: {leg['pd_outcome']}")
            ev.append({"at": leg["updated_at"], "event": "last update", "leg": leg["call_sid"],
                       "detail": " · ".join(bits)})
    for v in voicemails:
        if v.get("created_at"):
            ev.append({"at": v["created_at"], "event": "voicemail left", "leg": v.get("call_sid"),
                       "detail": f"{v.get('duration_secs') or 0}s"})
    ev.sort(key=lambda e: e["at"])
    for e in ev:
        if isinstance(e["at"], datetime):
            e["at"] = e["at"].isoformat()
    return ev


def shape_leg(leg: dict, roster: dict[str, dict]) -> dict:
    out = {
        k: leg.get(k) for k in (
            "call_sid", "parent_sid", "direction", "from_phone", "to_phone", "status",
            "duration_secs", "answered_by", "podio_item_id", "notes", "disposition",
            "recording_duration", "pd_outcome", "transcript_status",
        )
    }
    out["agent"] = resolve_agent(roster, leg.get("agent"), leg.get("agent_email"))
    out["created_at"] = leg["created_at"].isoformat() if isinstance(leg.get("created_at"), datetime) else leg.get("created_at")
    out["updated_at"] = leg["updated_at"].isoformat() if isinstance(leg.get("updated_at"), datetime) else leg.get("updated_at")
    out["has_recording"] = bool(leg.get("recording_sid"))
    return out


@router.get("/api/calls/{sid}/detail")
async def call_detail(sid: str, crm_session: str | None = Cookie(default=None)) -> dict:
    """Everything recorded about one call: every leg sharing its call / parent sid,
    the reconstructable timeline, recording (signed proxy link), transcript, AI notes
    and any voicemail it left."""
    user = _user(crm_session)
    if not re.fullmatch(r"[A-Za-z0-9_\-]{2,64}", sid):
        raise HTTPException(400, "bad call sid")
    async with pool().acquire() as conn:
        scope = await resolve_scope(conn, user)
        roster = await load_roster(conn)
        anchor = await conn.fetchrow("SELECT call_sid, parent_sid FROM crm.call_logs WHERE call_sid = $1", sid)
        root = (anchor["parent_sid"] if anchor and anchor["parent_sid"] else sid)
        legs = [dict(r) for r in await conn.fetch(
            "SELECT * FROM crm.call_logs "
            "WHERE call_sid = $1 OR parent_sid = $1 OR call_sid = $2 OR parent_sid = $2 "
            "ORDER BY created_at ASC",
            root, sid,
        )]
        sids = sorted({sid, root} | {leg["call_sid"] for leg in legs})
        vms = [dict(r) for r in await conn.fetch(
            "SELECT id, call_sid, from_phone, to_phone, recording_sid, duration_secs, transcription, created_at "
            "FROM crm.inbound_voicemails WHERE call_sid = ANY($1::text[]) ORDER BY created_at ASC",
            sids,
        )]
        if not legs and not vms:
            raise HTTPException(404, "no such call")
        if not (any(_leg_visible(leg, scope) for leg in legs) or any(_leg_visible(v, scope) for v in vms)):
            # same answer as a missing call: don't confirm the sid exists
            raise HTTPException(404, "no such call")
        item_id = next((leg["podio_item_id"] for leg in legs if leg.get("podio_item_id")), None)
        lead = None
        if item_id:
            try:
                title = await conn.fetchval("SELECT title FROM crm.items WHERE podio_item_id = $1", int(item_id))
            except Exception:  # noqa: BLE001
                title = None
            lead = {"podio_item_id": int(item_id), "title": title}

    def first(key: str):
        return next((leg[key] for leg in legs if leg.get(key)), None)

    rec_sid = first("recording_sid") or next((v["recording_sid"] for v in vms if v.get("recording_sid")), None)
    return {
        "sid": sid,
        "root_sid": root,
        "legs": [shape_leg(leg, roster) for leg in legs],
        "timeline": build_timeline(legs, vms),
        # only first-seen + latest status per leg are stored (see build_timeline)
        "timeline_complete": False,
        "lead": lead,
        "notes": first("notes"),
        "disposition": first("disposition"),
        "recording_url": sign_recording(rec_sid),
        "has_recording": bool(rec_sid),
        "recording_duration": first("recording_duration"),
        "transcript": first("transcript"),
        "transcript_status": first("transcript_status"),
        "ai_notes": first("ai_notes"),
        "voicemails": [
            {
                "id": v["id"], "from_phone": v.get("from_phone"), "to_phone": v.get("to_phone"),
                "duration_secs": v.get("duration_secs"), "transcription": v.get("transcription"),
                "recording_url": sign_recording(v.get("recording_sid")),
                "created_at": v["created_at"].isoformat() if isinstance(v.get("created_at"), datetime) else v.get("created_at"),
            }
            for v in vms
        ],
    }
