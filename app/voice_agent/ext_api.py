"""The team's Chrome extension: who can take a pass-off, and what they see when it rings.

The extension keeps a Twilio Device registered for the signed-in agent (the same identity the CRM
tab uses, token from /api/dialer/config) and tells us every 30 s whether that agent is taking
pass-offs. Jake's live transfer (ending A) with transfer_to="extension" rings the agent who has
waited longest; the ringing call carries a card id, and the extension reads the card here.

Everything is in memory: a restart only means the extensions re-announce within 30 s.
"""
from __future__ import annotations

import logging
import time
from collections import deque

import re

from fastapi import APIRouter, Cookie, Depends, HTTPException
from pydantic import BaseModel

from app import auth
from app import twilio_telephony as tw
from app.phone_admin import require_admin as _admin

log = logging.getLogger("crm.voice_agent.ext")
router = APIRouter()
FRESH_SECS = 75            # two missed heartbeats = gone
CARD_TTL = 4 * 3600
AGENTS: dict[str, dict] = {}        # identity -> {email, name, available, seen, last_rung}
CARDS: dict[str, tuple[float, dict]] = {}
ROOMS: dict[str, tuple[float, dict]] = {}        # card id -> {room, seller_call_sid, agent, from_}: a pass-off's conference


def _user(crm_session: str | None) -> dict:
    user = auth.verify_jwt(crm_session) or {}
    if not (user.get("email") or user.get("employee_id")):
        raise HTTPException(401, "sign in to the CRM first")
    return user


# ---------------------------------------------------------------------------- problem reports
PROBLEMS: "deque[dict]" = deque(maxlen=500)      # newest last; also written to the service log, which is what is kept


class ProblemIn(BaseModel):
    where: str = ""
    message: str = ""
    page: str = ""
    version: str = ""
    stack: str = ""
    extra: str = ""
    at: str = ""


def _one_line(v: str, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


@router.post("/api/voice-agent/ext/log")
async def ext_log(body: ProblemIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """A problem the extension hit: an uncaught error, a server error from the CRM, the phone line
    failing. One log line each (search the service log for "extension problem"), and the last 500
    are listed for admins at /api/voice-agent/ext/problems."""
    user = _user(crm_session)
    item = {"at": time.time(), "who": user.get("email") or str(user.get("employee_id") or ""), "where": _one_line(body.where, 60),
            "message": _one_line(body.message, 300), "page": _one_line(body.page, 40), "version": _one_line(body.version, 20),
            "stack": str(body.stack or "")[:1200], "extra": _one_line(body.extra, 400)}
    PROBLEMS.append(item)
    log.warning("extension problem | %s | v%s %s | %s | %s%s", item["who"], item["version"] or "?", item["page"], item["where"], item["message"],
                f" | {item['extra']}" if item["extra"] else "")
    return {"ok": True}


@router.get("/api/voice-agent/ext/problems")
async def ext_problems(user: dict = Depends(_admin)) -> dict:
    return {"problems": list(reversed(PROBLEMS))[:200]}


class BeatIn(BaseModel):
    available: bool = False
    registered: bool = False       # the extension's phone connection is up
    version: str = ""              # extension version, so we can tell an old copy is still loaded
    line_error: str = ""           # why the phone line is down, in Twilio's words


@router.post("/api/voice-agent/ext/heartbeat")
async def heartbeat(body: BeatIn, crm_session: str | None = Cookie(default=None)) -> dict:
    user = _user(crm_session)
    ident = tw.identity_for(user)
    a = AGENTS.setdefault(ident, {"last_rung": 0.0})
    a.update(email=user.get("email"), name=user.get("name") or user.get("email") or ident,
             available=bool(body.available and body.registered), seen=time.time())
    report = (body.version[:20], bool(body.registered), body.line_error[:300])
    if a.get("report") != report:              # log on change only, not every 30 s
        a["report"] = report
        log.info("extension %s v%s line %s%s", ident, report[0] or "?", "UP" if report[1] else "DOWN",
                 f": {report[2]}" if report[2] else "")
    return {"identity": ident, "name": a["name"], "available": a["available"]}


def available(now: float | None = None) -> list[str]:
    """Identities taking pass-offs right now, the one who has waited longest first."""
    now = now or time.time()
    live = [(a.get("last_rung", 0.0), i) for i, a in AGENTS.items() if a.get("available") and now - a.get("seen", 0) < FRESH_SECS]
    return [i for _, i in sorted(live)]


def pick() -> str | None:
    ids = available()
    if not ids:
        return None
    AGENTS[ids[0]]["last_rung"] = time.time()
    return ids[0]


def save_card(card_id: str, card: dict) -> None:
    now = time.time()
    for k in [k for k, (exp, _) in CARDS.items() if exp < now]:
        CARDS.pop(k, None)
    CARDS[card_id] = (now + CARD_TTL, card)


@router.get("/api/voice-agent/ext/card/{card_id}")
async def card(card_id: str, crm_session: str | None = Cookie(default=None)) -> dict:
    _user(crm_session)
    hit = CARDS.get(card_id)
    if hit and hit[0] >= time.time():
        return hit[1]
    from . import passoff                    # after a restart the card is read back from the call's row
    rec = await passoff._load(card_id)
    if not rec or not rec.get("card"):
        raise HTTPException(404, "no card for this call")
    return rec["card"]


@router.get("/api/voice-agent/ext/status")
async def status(crm_session: str | None = Cookie(default=None)) -> dict:
    """For the extension's popup: who am I, and who else is taking pass-offs."""
    user = _user(crm_session)
    now = time.time()
    return {"identity": tw.identity_for(user), "name": user.get("name") or user.get("email"),
            "available": [{"name": AGENTS[i]["name"], "identity": i} for i in available(now)]}


# ---------------------------------------------------------------------------
# In-call controls for a pass-off. Jake builds his own conference (jake-<call id>), which the
# CRM's hand-off engine (app/handoff.py) does not know about, so hold / add a teammate / leave
# for that one call type live here. Every other call type uses /api/calls/handoff/*.
# ---------------------------------------------------------------------------

def save_room(card_id: str, *, room: str, seller_call_sid: str, agent: str, from_: str) -> None:
    now = time.time()
    for k in [k for k, (exp, _) in ROOMS.items() if exp < now]:
        ROOMS.pop(k, None)
    ROOMS[card_id] = (now + CARD_TTL, {"room": room, "seller_call_sid": seller_call_sid, "agent": agent, "agents": {agent}, "from_": from_})


def _room(card_id: str, user: dict) -> dict:
    """The pass-off's room, only for the agents it rang (the first one, and anyone they added)."""
    hit = ROOMS.get(card_id)
    if not hit or hit[0] < time.time():
        raise HTTPException(404, "that call is no longer live")
    if tw.identity_for(user) not in hit[1]["agents"]:
        raise HTTPException(403, "that call was passed to someone else")
    return hit[1]


async def _conference(room: str) -> tuple[str, list[dict]]:
    found = (await tw._rest("GET", f"/Conferences.json?FriendlyName={room}&Status=in-progress")).get("conferences") or []
    if not found:
        raise HTTPException(409, "the call has ended")
    csid = found[0]["sid"]
    people = (await tw._rest("GET", f"/Conferences/{csid}/Participants.json")).get("participants") or []
    return csid, people


class HoldIn(BaseModel):
    card: str
    hold: bool = True


@router.post("/api/voice-agent/ext/hold")
async def hold(body: HoldIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """Put the seller on hold (music) or bring them back. Only the seller's leg is held."""
    r = _room(body.card, _user(crm_session))
    try:
        csid, _ = await _conference(r["room"])
        await tw._rest("POST", f"/Conferences/{csid}/Participants/{r['seller_call_sid']}.json", {"Hold": "true" if body.hold else "false"})
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    return {"ok": True, "held": bool(body.hold)}


class AddIn(BaseModel):
    card: str
    identity: str          # a teammate's extension identity, from /ext/status


@router.post("/api/voice-agent/ext/add")
async def add(body: AddIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """Ring a teammate's extension into the pass-off. Teammates only: an outside number would
    skip the calling rules that every other outbound call goes through."""
    r = _room(body.card, _user(crm_session))
    a = AGENTS.get(body.identity)
    if not a or time.time() - a.get("seen", 0) > FRESH_SECS:
        raise HTTPException(409, "that teammate's extension is not online")
    if body.identity in r["agents"]:
        raise HTTPException(400, "they are already on this call")
    twiml = ("<Response><Dial><Conference beep=\"true\" startConferenceOnEnter=\"true\" endConferenceOnExit=\"false\">"
             f"{r['room']}</Conference></Dial></Response>")
    try:
        call = await tw._rest("POST", "/Calls.json", {"To": f"client:{body.identity}?card={body.card}", "From": r["from_"], "Twiml": twiml, "Timeout": 25})
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    r["agents"].add(body.identity)
    log.info("pass-off %s: adding %s", body.card, body.identity)
    return {"ok": True, "call_sid": call.get("sid"), "name": a.get("name")}


class LeaveIn(BaseModel):
    card: str
    call_sid: str          # the leaving agent's own leg


@router.post("/api/voice-agent/ext/leave")
async def leave(body: LeaveIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """Leave without ending the call for the others. Refused while the agent is the only one
    with the seller, because that would strand the seller in an empty room."""
    r = _room(body.card, _user(crm_session))
    try:
        csid, people = await _conference(r["room"])
        if not any(p.get("call_sid") == body.call_sid for p in people):
            raise HTTPException(409, "you are not on that call")
        if len(people) < 3:
            raise HTTPException(409, "nobody else has joined yet; hang up to end the call instead")
        await tw._rest("POST", f"/Conferences/{csid}/Participants/{body.call_sid}.json", {"EndConferenceOnExit": "false"})
        await tw._rest("POST", f"/Conferences/{csid}/Participants/{r['seller_call_sid']}.json", {"Hold": "false"})
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    return {"ok": True}


class DncIn(BaseModel):
    phone: str
    reason: str = ""


@router.post("/api/voice-agent/ext/dnc")
async def dnc(body: DncIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """Any signed-in agent may ADD a number to the do-not-call list (the safe direction).
    Removing one stays an admin action in the CRM."""
    user = _user(crm_session)
    digits = re.sub(r"\D", "", body.phone or "")[-10:]
    if len(digits) != 10:
        raise HTTPException(400, "need a 10-digit US number")
    from app import compliance
    from app.db import pool
    async with pool().acquire() as conn:
        await compliance.add_suppression(conn, digits, (body.reason or "Added from CRM Phone")[:200], user.get("email"))
    log.info("do-not-call: %s added ...%s", user.get("email"), digits[-4:])
    return {"ok": True, "phone": digits}
