"""A pass-off's note page and what Jake tells the specialist before the seller joins.

Every live transfer (ending A) leaves one record here, whoever it rings: a teammate's Chrome
extension or a phone. The record holds what the specialist sees (the "card": seller, house, what
Jake collected, the deal check), who it was passed to, a timeline of the transfer itself (rang,
answered, briefed, seller joined, introduction played, or why it stopped) and the notes saved on it.
The Chrome extension and the CRM both read it from here, so the note page is the same in both.

It is kept in memory for speed and written to crm.voice_agent_calls.passoff, so a restart of the
service does not lose the page for a call that is still going on. A failure to write never
touches the call: it is logged and the transfer carries on.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

from pathlib import Path

from fastapi import APIRouter, Cookie, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from app import auth
from app import twilio_telephony as tw

log = logging.getLogger("crm.voice_agent.passoff")
router = APIRouter()
TTL = 4 * 3600                 # how long a page stays in memory
LIVE_SECS = 45 * 60            # how long a pass-off is offered as "yours right now"
NOTE_MAX = 4000
STORE: dict[str, dict] = {}    # call id -> record
_writes: set[asyncio.Task] = set()

DDL = "ALTER TABLE crm.voice_agent_calls ADD COLUMN IF NOT EXISTS passoff jsonb"
_ddl_done = False

# What each step of the transfer is called on the note page.
STEP_TEXT = {
    "transfer_extension": "Ringing {agent}'s extension",
    "transfer_extension_nobody": "No teammate's extension was free",
    "transfer_dialing": "Ringing the specialist",
    "transfer_dial_failed": "The call to the specialist could not be placed",
    "transfer_answered": "The specialist answered",
    "transfer_voicemail": "A voicemail answered, so the seller was kept with Jake",
    "transfer_no_answer": "The specialist did not answer",
    "transfer_brief_started": "Jake is giving the specialist the summary",
    "transfer_brief_done": "Summary finished",
    "transfer_brief_skipped": "No spoken summary on this call ({why})",
    "transfer_brief_timeout": "The summary took too long, so the seller was brought on anyway",
    "transfer_seller_checked": "Jake checked the seller was still on the line: {answer}",
    "transfer_specialist_left": "The specialist hung up before the seller joined",
    "transfer_seller_left": "The seller hung up before the hand-over; the specialist was told and their call was ended",
    "transfer_joined": "The seller joined the specialist",
    "transfer_move_failed": "The seller could not be moved onto the call",
    "transfer_intro_played": "Jake introduced them to each other and left the call",
    "transfer_intro_skipped": "The introduction was not played ({why})",
    "transfer_intro_failed": "The introduction could not be played",
    "transfer_error": "The transfer stopped on an error",
}
BAD_STEPS = {"transfer_dial_failed", "transfer_voicemail", "transfer_no_answer", "transfer_specialist_left", "transfer_seller_left",
             "transfer_move_failed", "transfer_intro_failed", "transfer_error", "transfer_extension_nobody"}


# ---------------------------------------------------------------------------- the spoken summary
_BRIEF_FIELDS = [                  # (answer, how it is said): only what the specialist needs before saying hello;
    ("decision_maker", "Decision maker: {v}."),          # everything else is on the note page
    ("on_title", "On title: {v}."),
    ("condition_1_10", "Condition: {v} out of 10."),
    ("big_problems", "Big problems: {v}."),
    ("total_owed", "Owes {v}."),
    ("months_behind", "Months behind: {v}."),
    ("sale_date", "Sale date: {v}."),
]
_BAND_LINE = {"pass": "The numbers qualify.", "borderline": "It is a thin deal, so go carefully on price.",
              "stop": "The numbers do not leave room."}


def _clean(v, limit: int = 70) -> str:
    """One answer, safe to read aloud: one line, no brackets (a bracket is a voice instruction), not too long."""
    s = re.sub(r"\s+", " ", str(v if v is not None else "")).strip()
    s = re.sub(r"[\[\]<>{}]", "", s).strip(" .;,")
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0]


def _money(v: str) -> str:
    """A bare amount ("148000", "148,000", "148k") written as money, so the voice says it as money."""
    t = v.strip().lower().replace(",", "").replace("$", "")
    m = re.fullmatch(r"(?:about |around |roughly )?(\d+(?:\.\d+)?)\s*(k|thousand)?", t)
    if not m:
        return v
    n = float(m.group(1)) * (1000 if m.group(2) else 1)
    return f"${n:,.0f}" if n >= 1000 else v


def brief_text(card: dict, hbs: str = "") -> str:
    """What Jake says to the specialist alone, before the seller is brought on. Built by code from
    the recorded answers (never written by the model), so it can only repeat what was collected."""
    seller = _clean(card.get("seller"), 40) or "the homeowner"
    who = _clean(hbs, 40)
    parts = [(f"{who}, " if who else "") + f"it's {_clean(card.get('agent'), 20) or 'Jake'} with a quick summary on {seller}."]
    where = _clean(card.get("address"), 90)
    if where:
        parts.append(f"{where}.")
    answers = dict(card.get("answers") or {})
    if card.get("sale_date") and not answers.get("sale_date"):
        answers["sale_date"] = card["sale_date"]
    for key, line in _BRIEF_FIELDS:
        v = _clean(answers.get(key))
        if not v:
            continue
        if key == "total_owed":
            v = _money(v)
        if key == "condition_1_10" and not re.fullmatch(r"\d+(\.\d+)?", v):
            line = "Condition: {v}."
        parts.append(line.format(v=v))
    band = ((card.get("decision") or {}).get("band") or "").lower()
    if band in _BAND_LINE:
        parts.append(_BAND_LINE[band])
    parts.append(f"The rest is on your screen. One moment while I bring {seller} on.")
    return " ".join(parts)


# ---------------------------------------------------------------------------- the record
def _prune(now: float) -> None:
    for k in [k for k, r in STORE.items() if r.get("at", 0) + TTL < now]:
        STORE.pop(k, None)


def save(call_id: str, card: dict, *, to: str = "", agent: str = "", started_by: str = "", hbs: str = "") -> dict:
    """Start (or refresh) the record for one pass-off. `agent` is the extension identity it rings,
    `to` a phone number when it rings a phone, `started_by` the email of whoever started the call."""
    now = time.time()
    _prune(now)
    rec = STORE.get(call_id) or {"id": call_id, "at": now, "steps": [], "notes": []}
    rec.update(card=dict(card), agent=agent or "", to_phone=_last4(to) if to and not agent else "",
               started_by=(started_by or "").lower(), hbs=hbs or "", state=rec.get("state") or "ringing")
    STORE[call_id] = rec
    _persist(call_id)
    return rec


def _last4(number: str) -> str:
    d = re.sub(r"\D", "", number or "")
    return "…" + d[-4:] if len(d) >= 4 else ""


def step(call_id: str, kind: str, **kw) -> None:
    """One line on the transfer's timeline. Unknown call ids are ignored: a missing page must
    never break a call."""
    rec = STORE.get(call_id)
    if not rec or not kind.startswith("transfer_"):
        return
    try:
        text = STEP_TEXT.get(kind, kind.replace("_", " ")).format(**{"agent": "", "why": "", **{k: _clean(v, 80) for k, v in kw.items()}})
    except Exception:  # noqa: BLE001
        text = STEP_TEXT.get(kind, kind)
    rec["steps"].append({"at": round(time.time(), 1), "kind": kind, "text": text.replace("  ", " ").replace(" ()", "").strip(),
                         "bad": kind in BAD_STEPS, **({"error": _clean(kw["error"], 160)} if kw.get("error") else {})})
    if kind == "transfer_joined":
        rec["state"] = "joined"
    elif kind in ("transfer_no_answer", "transfer_voicemail", "transfer_dial_failed", "transfer_move_failed",
                  "transfer_specialist_left", "transfer_seller_left", "transfer_extension_nobody", "transfer_error") and rec.get("state") != "joined":
        rec["state"] = "not_connected"
    elif kind == "transfer_brief_started":
        rec["state"] = "briefing"
    if kind in BAD_STEPS:
        log.warning("pass-off %s: %s %s", call_id, kind, {k: str(v)[:160] for k, v in kw.items()})
    else:
        log.info("pass-off %s: %s", call_id, kind)
    _persist(call_id)


def _persist(call_id: str) -> None:
    """Write the record to the call's row, in the background. Never raises."""
    rec = STORE.get(call_id)
    if not rec:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    t = loop.create_task(_write(call_id, _public(rec, full=True)))
    _writes.add(t)                       # keep a reference: a task nobody holds can be dropped mid-flight
    t.add_done_callback(_writes.discard)


async def _write(call_id: str, rec: dict) -> None:
    global _ddl_done
    try:
        from app import db
        async with db.pool().acquire() as c:
            if not _ddl_done:
                await c.execute(DDL)
                _ddl_done = True
            await c.execute("UPDATE crm.voice_agent_calls SET passoff=$2 WHERE id=$1", call_id, rec)
    except Exception as e:  # noqa: BLE001
        log.warning("pass-off %s: the note page was not saved (%s)", call_id, str(e)[:160])


def _public(rec: dict, full: bool = False) -> dict:
    out = {"id": rec["id"], "at": rec.get("at"), "state": rec.get("state"), "card": rec.get("card") or {}, "steps": rec.get("steps") or [],
           "notes": rec.get("notes") or [], "agent": rec.get("agent") or "", "to_phone": rec.get("to_phone") or "", "hbs": rec.get("hbs") or ""}
    if full:
        out["started_by"] = rec.get("started_by") or ""
    return out


def _is_mine(rec: dict, user: dict) -> bool:
    """Passed to me: it rang my extension, or it rang a phone on a call I started."""
    if rec.get("agent"):
        return rec["agent"] == tw.identity_for(user)
    return bool(rec.get("started_by")) and rec["started_by"] == str(user.get("email") or "").lower()


async def _load(call_id: str) -> dict | None:
    """From memory, else from the call's row (after a restart)."""
    rec = STORE.get(call_id)
    if rec:
        return rec
    if not re.fullmatch(r"[A-Za-z0-9]{6,40}", call_id or ""):
        return None
    try:
        from app import db
        async with db.pool().acquire() as c:
            row = await c.fetchrow("SELECT passoff FROM crm.voice_agent_calls WHERE id=$1", call_id)
    except Exception as e:  # noqa: BLE001
        log.warning("pass-off %s: could not be read (%s)", call_id, str(e)[:160])
        return None
    d = row["passoff"] if row else None
    if isinstance(d, str):
        import json
        try:
            d = json.loads(d)
        except ValueError:
            d = None
    if not isinstance(d, dict) or not d.get("id"):
        return None
    d.setdefault("steps", [])
    d.setdefault("notes", [])
    STORE[call_id] = d
    return d


# ---------------------------------------------------------------------------- endpoints
def _user(crm_session: str | None) -> dict:
    user = auth.verify_jwt(crm_session) or {}
    if not (user.get("email") or user.get("employee_id")):
        raise HTTPException(401, "sign in to the CRM first")
    return user


@router.get("/api/voice-agent/passoffs/current")
async def current(crm_session: str | None = Cookie(default=None)) -> dict:
    """The newest pass-off that was passed to the signed-in person in the last 45 minutes, if any.
    The CRM and the extension ask this every few seconds to pop the note page open."""
    user = _user(crm_session)
    now = time.time()
    mine = [r for r in STORE.values() if now - r.get("at", 0) < LIVE_SECS and _is_mine(r, user)]
    mine.sort(key=lambda r: r.get("at", 0), reverse=True)
    return {"passoff": _public(mine[0]) if mine else None}


@router.get("/api/voice-agent/passoffs")
async def recent(crm_session: str | None = Cookie(default=None)) -> dict:
    """The last pass-offs, newest first, for the list in the CRM. Any signed-in teammate may read
    them: the specialist who answers on a phone has to be able to find the page."""
    user = _user(crm_session)
    rows: dict[str, dict] = {}
    try:
        from app import db
        async with db.pool().acquire() as c:
            for r in await c.fetch("SELECT id, passoff FROM crm.voice_agent_calls WHERE passoff IS NOT NULL "
                                   "ORDER BY started_at DESC LIMIT 25"):
                d = r["passoff"]
                if isinstance(d, str):
                    import json
                    try:
                        d = json.loads(d)
                    except ValueError:
                        continue
                if isinstance(d, dict) and d.get("id"):
                    rows[d["id"]] = d
    except Exception as e:  # noqa: BLE001
        log.warning("pass-off list: the saved pages could not be read (%s)", str(e)[:160])
    rows.update({k: v for k, v in STORE.items()})            # memory is newer than the row
    out = sorted(rows.values(), key=lambda r: r.get("at", 0), reverse=True)[:25]
    return {"passoffs": [{**_public(r), "mine": _is_mine(r, user)} for r in out]}


_WIDGET = Path(__file__).with_name("passoff_widget.js")
_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pass-offs</title><link rel="icon" type="image/png" href="/favicon-360.png"><style>body{margin:0;background:#f3f4f6}</style></head>
<body><script>window.PASSOFF_PAGE = true;</script><script src="/api/voice-agent/passoffs/widget.js"></script></body></html>"""


@router.get("/api/voice-agent/passoffs/widget.js")
async def widget_js() -> Response:
    """The note panel the CRM's index.html loads. Code only, no data: it is open to a signed-out
    browser so the sign-in page does not log a failed script, and it shows nothing until signed in."""
    return Response(_WIDGET.read_text(encoding="utf-8"), media_type="application/javascript",
                    headers={"Cache-Control": "no-cache"})


@router.get("/api/voice-agent/passoffs/page")
async def page(crm_session: str | None = Cookie(default=None)) -> Response:
    """Every recent pass-off on one page (add ?id=<call> to open one). Signed-in teammates only."""
    _user(crm_session)
    return Response(_PAGE, media_type="text/html", headers={"Cache-Control": "no-store"})


@router.get("/api/voice-agent/passoffs/{call_id}")
async def one(call_id: str, crm_session: str | None = Cookie(default=None)) -> dict:
    user = _user(crm_session)
    rec = await _load(call_id)
    if not rec:
        raise HTTPException(404, "no note page for this call")
    return {**_public(rec), "mine": _is_mine(rec, user)}


class NoteIn(BaseModel):
    text: str


@router.post("/api/voice-agent/passoffs/{call_id}/note")
async def add_note(call_id: str, body: NoteIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """A note on the pass-off, saved with the call and shown on the page in the CRM and the extension."""
    user = _user(crm_session)
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(400, "the note is empty")
    if len(text) > NOTE_MAX:
        raise HTTPException(400, f"the note is too long (limit {NOTE_MAX} characters)")
    rec = await _load(call_id)
    if not rec:
        raise HTTPException(404, "no note page for this call")
    note = {"at": round(time.time(), 1), "by": user.get("name") or user.get("email") or "", "text": text}
    rec.setdefault("notes", []).append(note)
    global _ddl_done
    try:                                  # a note is the one thing that must not be lost silently
        from app import db
        async with db.pool().acquire() as c:
            if not _ddl_done:
                await c.execute(DDL)
                _ddl_done = True
            done = await c.execute("UPDATE crm.voice_agent_calls SET passoff=$2 WHERE id=$1", call_id, _public(rec, full=True))
        if str(done).endswith(" 0"):
            raise RuntimeError("the call's row was not found")
    except Exception as e:  # noqa: BLE001
        rec["notes"].remove(note)
        log.warning("pass-off %s: note not saved (%s)", call_id, str(e)[:160])
        raise HTTPException(503, "The note could not be saved. Try again.")
    try:                                  # the call's item in Podio gets the note too (off unless switched on)
        from . import podio_log
        podio_log.start(call_id)
    except Exception:  # noqa: BLE001 - the note is saved; Podio is extra
        log.exception("pass-off %s: Podio note refresh could not start", call_id)
    return {"ok": True, "note": note, "notes": rec["notes"]}
