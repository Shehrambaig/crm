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

from fastapi import APIRouter, Cookie, HTTPException
from pydantic import BaseModel

from app import auth
from app import twilio_telephony as tw

log = logging.getLogger("crm.voice_agent.ext")
router = APIRouter()
FRESH_SECS = 75            # two missed heartbeats = gone
CARD_TTL = 4 * 3600
AGENTS: dict[str, dict] = {}        # identity -> {email, name, available, seen, last_rung}
CARDS: dict[str, tuple[float, dict]] = {}


def _user(crm_session: str | None) -> dict:
    user = auth.verify_jwt(crm_session) or {}
    if not (user.get("email") or user.get("employee_id")):
        raise HTTPException(401, "sign in to the CRM first")
    return user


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
    if not hit or hit[0] < time.time():
        raise HTTPException(404, "no card for this call")
    return hit[1]


@router.get("/api/voice-agent/ext/status")
async def status(crm_session: str | None = Cookie(default=None)) -> dict:
    """For the extension's popup: who am I, and who else is taking pass-offs."""
    user = _user(crm_session)
    now = time.time()
    return {"identity": tw.identity_for(user), "name": user.get("name") or user.get("email"),
            "available": [{"name": AGENTS[i]["name"], "identity": i} for i in available(now)]}
