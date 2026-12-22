"""Ending A: bring the Home Buying Specialist onto the seller's call.

Jake stays live with the seller while the specialist's phone rings. Only when a person has
answered is the seller moved into a conference with him, and Jake's introduction (rendered in
his own voice before the call) is played to both. If nobody answers, the seller never leaves
Jake, who carries on with ending B.

A voicemail on the specialist's side is treated as "no answer" (Twilio's answering-machine check),
so a seller is never dropped into a mailbox.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import struct
import time

from .. import twilio_telephony as tw

log = logging.getLogger("voice_agent.transfer")
AUDIO: dict[str, tuple[float, bytes]] = {}      # token -> (expires, wav bytes); served to Twilio only
RING_SECS = 25
DEAD = ("busy", "failed", "no-answer", "canceled", "completed")


def ulaw_wav(ulaw: bytes) -> bytes:
    """A playable WAV around raw 8 kHz mu-law (what Twilio's <Play> accepts)."""
    n = len(ulaw)
    return (b"RIFF" + struct.pack("<I", 50 + n) + b"WAVEfmt " + struct.pack("<IHHIIHHH", 18, 7, 1, 8000, 8000, 1, 8, 0)
            + b"fact" + struct.pack("<II", 4, n) + b"data" + struct.pack("<I", n) + ulaw)


def host_audio(ulaw: bytes, ttl: float = 600.0) -> str:
    now = time.time()
    for k in [k for k, (exp, _) in AUDIO.items() if exp < now]:
        AUDIO.pop(k, None)
    token = secrets.token_urlsafe(24)
    AUDIO[token] = (now + ttl, ulaw_wav(ulaw))
    return token


def conference_twiml(name: str) -> str:
    return ("<Response><Dial><Conference beep=\"false\" startConferenceOnEnter=\"true\" endConferenceOnExit=\"true\">"
            f"{name}</Conference></Dial></Response>")


async def warm_transfer(*, seller_call_sid: str, to: str, from_: str, room: str, intro_ulaw: bytes | None,
                        on_event=lambda *a, **k: None, before_move=None, poll: float = 1.0) -> bool:
    """True once the seller and the specialist are in the conference. False = nobody answered;
    the seller's call was not touched."""
    browser = to.startswith("client:")       # the team's Chrome extension: no voicemail to detect
    try:
        params = {"To": to, "From": from_, "Twiml": conference_twiml(room), "Timeout": RING_SECS}
        if not browser:
            params["MachineDetection"] = "Enable"
        call = await tw._rest("POST", "/Calls.json", params)
    except Exception as e:  # noqa: BLE001
        on_event("transfer_dial_failed", error=str(e)[:160])
        return False
    sid = call.get("sid")
    on_event("transfer_dialing", call_sid=sid)
    answered_at, ok = None, False
    deadline = time.monotonic() + RING_SECS + 12
    while time.monotonic() < deadline:
        await asyncio.sleep(poll)
        try:
            c = await tw._rest("GET", f"/Calls/{sid}.json")
        except Exception:  # noqa: BLE001
            continue
        st, by = c.get("status"), (c.get("answered_by") or "")
        if st in DEAD:
            break
        if st == "in-progress":
            answered_at = answered_at or time.monotonic()
            if by.startswith("machine") or by == "fax":
                on_event("transfer_voicemail", answered_by=by)
                break
            if browser or by in ("human", "unknown") or time.monotonic() - answered_at > 6:
                ok = True
                break
    if not ok:
        on_event("transfer_no_answer")
        try:
            await tw.hangup_call(sid)
        except Exception:  # noqa: BLE001
            pass
        return False
    if before_move:
        await before_move()
    try:
        await tw._rest("POST", f"/Calls/{seller_call_sid}.json", {"Twiml": conference_twiml(room)})
    except Exception as e:  # noqa: BLE001
        on_event("transfer_move_failed", error=str(e)[:160])
        try:
            await tw.hangup_call(sid)
        except Exception:  # noqa: BLE001
            pass
        return False
    on_event("transfer_joined", specialist_call=sid)
    if intro_ulaw:
        asyncio.create_task(_announce(room, intro_ulaw, on_event, poll))
    return True


async def _announce(room: str, intro_ulaw: bytes, on_event, poll: float) -> None:
    """Play Jake's introduction to everyone once both are in the room."""
    try:
        token = host_audio(intro_ulaw)
        for _ in range(10):
            await asyncio.sleep(poll)
            found = (await tw._rest("GET", f"/Conferences.json?FriendlyName={room}&Status=in-progress")).get("conferences") or []
            if not found:
                continue
            csid = found[0]["sid"]
            people = (await tw._rest("GET", f"/Conferences/{csid}/Participants.json")).get("participants") or []
            if len(people) >= 2:
                await tw._rest("POST", f"/Conferences/{csid}.json", {
                    "AnnounceUrl": tw.public_url(f"/api/voice-agent/announce/{token}"), "AnnounceMethod": "GET"})
                on_event("transfer_intro_played")
                return
        on_event("transfer_intro_skipped", why="conference not found in time")
    except Exception as e:  # noqa: BLE001
        on_event("transfer_intro_failed", error=str(e)[:160])


def announce_twiml(token: str) -> str:
    return f"<Response><Play>{tw.public_url('/api/voice-agent/audio/' + token + '.wav')}</Play></Response>"
