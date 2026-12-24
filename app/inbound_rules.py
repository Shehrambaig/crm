"""Inbound-call rules that sit between the Twilio webhooks and the Inbox.

Pure decisions (unit-tested without a DB):
  * business hours  — is the office open right now, in the configured timezone
  * availability    — which of the roster should actually ring
  * greetings       — which voicemail greeting (text or uploaded clip) applies
  * MMS parsing     — NumMedia / MediaUrlN / MediaContentTypeN → a media list

Plus the missed-call log: every inbound call nobody answered becomes a durable
crm.missed_calls row and a {"event": "missed_call"} push on the existing SSE
broadcaster (the same stream chat, presence and bell notifications ride).

Fail-safe rule for everything here: an error must never cost a caller their
call. Hours that can't be evaluated count as OPEN, an availability lookup that
fails rings everyone, a greeting clip that can't be played falls back to speech.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app import twilio_telephony as tw
from app.db import pool
from app.realtime import broadcaster

log = logging.getLogger("crm.inbound_rules")

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_VM_GREETING = "We're sorry we missed your call. Please leave a message after the tone."
DEFAULT_AFTER_HOURS_GREETING = (
    "Thank you for calling. Our office is currently closed. "
    "Please leave a message after the tone and we will return your call."
)
# Formats Twilio <Play> decodes (browser-recorded webm/opus clips are not playable).
PLAYABLE_MIMES = {"audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav", "audio/wave", "audio/aiff", "audio/basic"}
# Presence punch states that mean "don't ring me" when the availability filter is on.
AWAY_STATUSES = {"break", "lunch"}

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_P10 = r"right(regexp_replace(%s, '\D', '', 'g'), 10)"


# ---------------------------------------------------------------------------
# Business hours
# ---------------------------------------------------------------------------

def default_hours() -> dict[str, Any]:
    """Mon–Fri 9–6, weekends closed. Only consulted once an admin enables hours."""
    week = {d: {"open": "09:00", "close": "18:00"} for d in DAYS[:5]}
    week.update({"sat": None, "sun": None})
    return week


def normalize_hours(value: Any) -> dict[str, Any]:
    """Validate the admin-edited weekly schedule. Each weekday is null (closed) or
    {"open": "HH:MM", "close": "HH:MM"} in 24h time. close earlier than open means
    the window runs past midnight; open == close means open all day."""
    if not isinstance(value, dict):
        raise ValueError("business_hours must be an object keyed by weekday")
    out: dict[str, Any] = {}
    for day in DAYS:
        w = value.get(day)
        if w in (None, False, ""):
            out[day] = None
            continue
        if not isinstance(w, dict):
            raise ValueError(f"business_hours.{day} must be null or {{open, close}}")
        o, c = str(w.get("open") or ""), str(w.get("close") or "")
        if not _HHMM.match(o) or not _HHMM.match(c):
            raise ValueError(f"business_hours.{day} needs open and close as HH:MM (24h)")
        out[day] = {"open": o, "close": c}
    extra = set(value) - set(DAYS)
    if extra:
        raise ValueError(f"business_hours has unknown day(s): {', '.join(sorted(extra))}")
    return out


def _mins(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def is_open(hours: dict[str, Any], tz_name: str, now: datetime | None = None) -> bool:
    """True when `now` falls inside the weekly schedule, evaluated on the wall
    clock of `tz_name` (so daylight-saving shifts need no handling here). A window
    that spans midnight belongs to the day it OPENS on and covers the early hours
    of the next day."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local = now.astimezone(ZoneInfo(tz_name))
    t = local.hour * 60 + local.minute
    today = hours.get(DAYS[local.weekday()])
    if today:
        o, c = _mins(today["open"]), _mins(today["close"])
        if o == c or (o < c and o <= t < c) or (o > c and t >= o):
            return True
    yesterday = hours.get(DAYS[(local.weekday() - 1) % 7])
    if yesterday:
        o, c = _mins(yesterday["open"]), _mins(yesterday["close"])
        if o > c and t < c:
            return True
    return False


def after_hours(cfg: dict, now: datetime | None = None) -> bool:
    """Should this call skip ringing and go straight to the after-hours voicemail?
    False unless an admin enabled business hours; False on ANY evaluation problem
    (bad timezone, malformed schedule) — never strand a caller on a config typo."""
    try:
        if cfg.get("business_hours_enabled") is not True:
            return False
        hours = normalize_hours(cfg.get("business_hours") or {})
        return not is_open(hours, str(cfg.get("business_hours_tz") or "America/New_York"), now)
    except Exception:  # noqa: BLE001
        log.exception("business-hours evaluation failed — treating the office as open")
        return False


# ---------------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------------

_BOOT = time.monotonic()
_PRESENCE_WARMUP_SECS = 60.0


def presence_warm() -> bool:
    """Presence is in-memory: right after a restart every agent looks offline until
    their browser's stream reconnects. Until then the online filter is skipped."""
    return time.monotonic() - _BOOT > _PRESENCE_WARMUP_SECS


def available_emails(
    emails: list[str], pres: dict, away: set[str], *,
    require_online: bool, presence_warm: bool = True,
) -> list[str]:
    """The roster members who should ring. Agents who set themselves Away never
    ring. With require_online (the admin's "ring available agents only" switch) an
    agent must also have the CRM open — which is what registers their softphone —
    and not be punched to Break/Lunch."""
    out: list[str] = []
    for e in emails:
        k = (e or "").strip().lower()
        if not k or k in away:
            continue
        if require_online and presence_warm:
            p = pres.get(k) or {}
            if not p.get("online") or str(p.get("status") or "").strip().lower() in AWAY_STATUSES:
                continue
        out.append(e)
    return out


async def away_set(conn) -> set[str]:
    """Emails of agents who toggled themselves Away. Empty on any error (ring them)."""
    try:
        rows = await conn.fetch("SELECT lower(email) AS email FROM crm.agent_availability WHERE away")
        return {r["email"] for r in rows if r["email"]}
    except Exception:  # noqa: BLE001
        log.exception("away lookup failed — treating everyone as available")
        return set()


def assigned_agent(assign) -> str | None:
    """The agent a number is dedicated to (crm.number_assignments kind='agent')."""
    try:
        if assign and assign["kind"] == "agent" and (assign["target"] or "").strip():
            return assign["target"].strip().lower()
    except Exception:  # noqa: BLE001
        pass
    return None


# ---------------------------------------------------------------------------
# Voicemail greeting
# ---------------------------------------------------------------------------

def _clip_id(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def normalize_number_greetings(value: Any) -> dict[str, dict]:
    """Validate the per-number greeting map: {E.164: {"text": str, "clip_id": int}}."""
    if not isinstance(value, dict):
        raise ValueError("inbound_vm_greetings_by_number must be an object keyed by phone number")
    out: dict[str, dict] = {}
    for num, g in value.items():
        e164 = tw.normalize_e164(str(num))
        if not re.fullmatch(r"\+\d{8,15}", e164):
            raise ValueError(f"{num!r} is not a phone number")
        if isinstance(g, str):
            g = {"text": g}
        if not isinstance(g, dict):
            raise ValueError(f"greeting for {num} must be {{text, clip_id}}")
        text, clip = str(g.get("text") or "").strip()[:600], _clip_id(g.get("clip_id"))
        if text or clip:  # an empty entry just means "use the global greeting"
            out[e164] = {"text": text, "clip_id": clip}
    return out


def greeting_for(cfg: dict, to_number: str | None, *, closed: bool = False) -> tuple[str, int]:
    """(text, clip_id) for the voicemail greeting. clip_id 0 = speak the text.
    After hours the after-hours greeting wins; otherwise the dialed number's own
    greeting, then the global one."""
    if closed:
        return (
            str(cfg.get("after_hours_greeting") or DEFAULT_AFTER_HOURS_GREETING),
            _clip_id(cfg.get("after_hours_greeting_clip_id")),
        )
    text = str(cfg.get("inbound_vm_greeting") or DEFAULT_VM_GREETING)
    clip = _clip_id(cfg.get("inbound_vm_greeting_clip_id"))
    per = cfg.get("inbound_vm_greetings_by_number")
    if isinstance(per, dict) and to_number:
        g = per.get(tw.normalize_e164(to_number))
        if isinstance(g, dict) and (g.get("text") or _clip_id(g.get("clip_id"))):
            # a number-level entry overrides both parts: its text is the spoken
            # fallback if its clip can't be played
            return str(g.get("text") or text), _clip_id(g.get("clip_id"))
    return text, clip


async def clip_playable(conn, clip_id: int) -> bool:
    mime = await conn.fetchval("SELECT mime FROM crm.vm_recordings WHERE id=$1", clip_id)
    return bool(mime) and mime.split(";")[0].strip().lower() in PLAYABLE_MIMES


async def greeting_verb(cfg: dict, to_number: str | None, *, closed: bool = False) -> str:
    """The TwiML verb that greets a caller before <Record>: <Play> of the chosen
    uploaded clip when it exists in a format Twilio decodes, else <Say>."""
    text, clip = DEFAULT_VM_GREETING, 0
    try:
        text, clip = greeting_for(cfg or {}, to_number, closed=closed)
        if clip:
            async with pool().acquire() as conn:
                ok = await clip_playable(conn, clip)
            if ok:
                return tw.verb_play(tw.public_url(tw.sign_path(f"/api/twilio/hooks/vm-clip/{clip}")))
            log.warning("greeting clip %s is missing or not Twilio-playable — speaking the text instead", clip)
    except Exception:  # noqa: BLE001
        log.exception("greeting lookup failed — speaking the text greeting")
    return tw.verb_say(text)


# ---------------------------------------------------------------------------
# Inbound MMS
# ---------------------------------------------------------------------------

def parse_media(form: dict) -> list[dict]:
    """Twilio's inbound-MMS fields → [{"url", "content_type"}, ...] in order."""
    try:
        n = max(0, min(20, int(str(form.get("NumMedia") or "0").strip())))
    except ValueError:
        n = 0
    out: list[dict] = []
    for i in range(n):
        url = str(form.get(f"MediaUrl{i}") or "").strip()
        if url:
            out.append({"url": url, "content_type": str(form.get(f"MediaContentType{i}") or "").strip().lower()})
    return out


def is_twilio_media_url(url: str | None) -> bool:
    """Only ever send our Twilio credentials to Twilio's own API host."""
    return bool(url) and str(url).startswith("https://api.twilio.com/")


# ---------------------------------------------------------------------------
# Missed calls
# ---------------------------------------------------------------------------

# call_sid -> (emails rung, assigned agent) between the inbound webhook and the
# <Dial> action callback. In-memory is enough: it only spans the ring itself, and
# the durable row is written when the call turns out to be missed.
_ring_ctx: dict[str, tuple[list[str], str | None]] = {}
_RING_CTX_MAX = 500


def remember_ring(call_sid: str, rang: list[str], assigned_to: str | None) -> None:
    if not call_sid:
        return
    while len(_ring_ctx) >= _RING_CTX_MAX:
        _ring_ctx.pop(next(iter(_ring_ctx)))
    _ring_ctx[call_sid] = (list(rang), assigned_to)


def pop_ring(call_sid: str) -> tuple[list[str], str | None]:
    return _ring_ctx.pop(call_sid or "", ([], None))


def ring_pending(call_sid: str | None) -> bool:
    """Agents were rung for this call and its <Dial> action has not reported back."""
    return bool(call_sid) and call_sid in _ring_ctx


def _emails(rang: list[str] | None) -> list[str]:
    return sorted({(e or "").strip().lower() for e in (rang or []) if (e or "").strip()})


def _recipients(rang: list[str], assigned_to: str | None) -> list[str]:
    return sorted(set(rang) | ({assigned_to} if assigned_to else set()))


async def leads_by_p10(conn, p10s: list[str]) -> dict[str, dict]:
    """Seller leads whose phone list contains one of these last-10 numbers."""
    p10s = [p for p in p10s if p and len(p) == 10]
    if not p10s:
        return {}
    rows = await conn.fetch(
        f"""
        SELECT DISTINCT ON (p10) p10, podio_item_id, title FROM (
            SELECT {_P10 % "(v->>'value')"} AS p10, i.podio_item_id, i.title
              FROM crm.items i, jsonb_array_elements(i.slim->'phone-numbers') v
             WHERE NOT i.deleted AND jsonb_typeof(i.slim->'phone-numbers') = 'array'
        ) m WHERE p10 = ANY($1::text[])
        """,
        p10s,
    )
    return {r["p10"]: {"podio_item_id": r["podio_item_id"], "title": r["title"]} for r in rows}


def _p10(phone: str | None) -> str:
    return re.sub(r"\D", "", phone or "")[-10:]


# last-10 -> (when looked up, lead | None). The lookup scans every item's phone
# list, and the Missed tab re-asks for the same numbers on every 20 s poll.
_lead_cache: dict[str, tuple[float, dict | None]] = {}
_LEAD_CACHE_TTL = 60.0
_LEAD_CACHE_MAX = 5000


async def leads_cached(conn, p10s: list[str]) -> dict[str, dict]:
    """leads_by_p10 behind a 60 s per-number cache — and it NEVER raises: the lead
    name is a nicety, a failed lookup must not 500 the Missed tab or cost a
    missed-call row. Numbers whose lookup failed are simply absent."""
    now = time.monotonic()
    out: dict[str, dict] = {}
    miss: list[str] = []
    for p in dict.fromkeys(p for p in p10s if p and len(p) == 10):
        hit = _lead_cache.get(p)
        if hit and now - hit[0] < _LEAD_CACHE_TTL:
            if hit[1]:
                out[p] = hit[1]
        else:
            miss.append(p)
    if miss:
        try:
            found = await leads_by_p10(conn, miss)
        except Exception:  # noqa: BLE001
            log.exception("lead lookup by phone failed (%d numbers)", len(miss))
            return out
        if len(_lead_cache) + len(miss) > _LEAD_CACHE_MAX:
            _lead_cache.clear()
        for p in miss:
            _lead_cache[p] = (now, found.get(p))
        out.update(found)
    return out


async def _lead_for(conn, phone: str | None) -> dict | None:
    return (await leads_cached(conn, [_p10(phone)])).get(_p10(phone))


def _redacted(event: dict) -> dict:
    """What people who were NOT rung get on the event stream: enough to refresh
    their own (server-scoped) Missed list, none of the caller's details."""
    return {"event": event["event"], "stage": event["stage"], "recipients": []}


def _publish(event: dict) -> None:
    broadcaster.publish(event, only_for=event["recipients"], others=_redacted(event))


def _event(stage: str, row: dict, lead: dict | None, voicemail: dict | None = None) -> dict:
    rang = list(row.get("rang") or [])
    created = row.get("created_at")
    return {
        "event": "missed_call",
        "stage": stage,  # "missed" when the call went unanswered, "voicemail" when a message landed
        "recipients": _recipients(rang, row.get("assigned_to")),
        "missed": {
            "id": row.get("id"),
            "call_sid": row.get("call_sid"),
            "from_phone": row.get("from_phone"),
            "to_phone": row.get("to_phone"),
            "reason": row.get("reason"),
            "lead": lead,
            "created_at": created.isoformat() if hasattr(created, "isoformat") else created,
            "voicemail": voicemail,
        },
    }


_INSERT_MISSED = """
    INSERT INTO crm.missed_calls(call_sid, from_phone, to_phone, reason, rang, assigned_to)
    VALUES ($1, $2, $3, $4, $5::text[], $6)
    ON CONFLICT (call_sid) DO NOTHING
    RETURNING id, call_sid, from_phone, to_phone, reason, rang, assigned_to, created_at
"""


async def record_missed(
    call_sid: str | None, from_phone: str | None, to_phone: str | None, reason: str,
    rang: list[str] | None = None, assigned_to: str | None = None,
) -> dict | None:
    """Write the missed-call row and push it to the agents who were rung (plus the
    number's assigned agent). Idempotent per call_sid — a Twilio webhook retry
    neither duplicates the row nor re-alerts. Returns the pushed event, or None."""
    try:
        async with pool().acquire() as conn:
            row = await conn.fetchrow(
                _INSERT_MISSED, call_sid or None, from_phone or None, to_phone or None,
                reason, _emails(rang), (assigned_to or "").strip().lower() or None,
            )
            if not row:
                return None
            lead = await _lead_for(conn, from_phone)
    except Exception:  # noqa: BLE001
        log.exception("missed-call insert failed (call=%s reason=%s)", call_sid, reason)
        return None
    event = _event("missed", dict(row), lead)
    _publish(event)
    return event


async def voicemail_left(
    call_sid: str | None, from_phone: str | None, to_phone: str | None,
    duration_secs: int | None = None, reason: str = "no_answer",
) -> dict | None:
    """A voicemail landed for this call: make sure its missed-call row exists (the
    static-fallback path and a lost <Dial> callback never created one) and push a
    second alert so the people who were rung know there is a message to hear."""
    if not call_sid:
        return None
    try:
        async with pool().acquire() as conn:
            await conn.fetchrow(_INSERT_MISSED, call_sid, from_phone or None, to_phone or None, reason, [], None)
            row = await conn.fetchrow(
                "SELECT id, call_sid, from_phone, to_phone, reason, rang, assigned_to, created_at "
                "FROM crm.missed_calls WHERE call_sid = $1", call_sid,
            )
            if not row:
                return None
            lead = await _lead_for(conn, row["from_phone"])
    except Exception:  # noqa: BLE001
        log.exception("voicemail alert failed (call=%s)", call_sid)
        return None
    event = _event("voicemail", dict(row), lead, {"duration_secs": duration_secs})
    _publish(event)
    return event


_bg: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    """Run off the webhook's critical path: the TwiML answer must not wait on the
    lead lookup, and nothing here may ever fail the response."""
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _bg.add(task)
    task.add_done_callback(_bg.discard)


def record_missed_bg(*args, **kwargs) -> None:
    _spawn(record_missed(*args, **kwargs))


def voicemail_left_bg(*args, **kwargs) -> None:
    _spawn(voicemail_left(*args, **kwargs))
