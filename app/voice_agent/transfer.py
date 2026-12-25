"""Ending A: bring the Home Buying Specialist onto the seller's call.

Jake stays live with the seller while the specialist's phone rings. Only when a person has
answered is the seller moved into a conference with him, and Jake's introduction (rendered in
his own voice before the call) is played to both. If nobody answers, the seller never leaves
Jake, who carries on with ending B.

A voicemail on the specialist's side is treated as "no answer" (Twilio's answering-machine check),
so a seller is never dropped into a mailbox.

The order of a pass-off, when a spoken summary was rendered for it:
  1. the specialist's phone or extension rings; Jake stays with the seller
  2. the specialist answers and hears the summary alone (the seller does not hear it)
  3. the summary ends and the specialist lands in the conference room
  4. only then is the seller moved into the room
  5. Jake's introduction is played to both, and the call is theirs
If the summary could not be rendered, steps 2 and 3 are skipped and the rest is unchanged.
"""
from __future__ import annotations

import os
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
BRIEF_LEAD_SECS = 0           # the summary starts the moment the specialist answers (8 s of silence on call 41 was the old wait)
AMD: dict[str, tuple[float, str]] = {}     # specialist call -> (when, who answered), told to us by Twilio while the summary plays
BRIEF_SLACK_SECS = 12         # how long past the summary's own length the specialist may take to land in the room
_tasks: set[asyncio.Task] = set()     # the introduction runs after warm_transfer returns: hold it, or it can be dropped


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


# What the seller hears if the specialist's call drops after they were joined. It makes no promise of a
# call back (user decision 2026-12-25). {who} is the specialist's first name.
DROPPED_TEXT = ("Sorry about that, it looks like the call with {who} got disconnected. "
                "Everything you told us is saved, so you won't have to repeat any of it. Thank you for your patience.")


def seller_twiml(name: str, specialist: str = "") -> str:
    """The seller's side of the room. If the specialist's call drops (after two words or after twenty
    minutes), the room closes; the seller is then NOT cut off in silence: Twilio carries on to the next
    line here and tells them what happened. A seller who hangs up never hears it."""
    from xml.sax.saxutils import escape
    who = escape(" ".join(str(specialist or "").split())[:40]) or "Our specialist"
    return ("<Response><Dial><Conference beep=\"false\" startConferenceOnEnter=\"true\" endConferenceOnExit=\"true\">"
            f"{name}</Conference></Dial>"
            f"<Pause length=\"1\"/><Say voice=\"Polly.Matthew-Neural\">{escape(DROPPED_TEXT).replace('{who}', who)}</Say>"
            "<Pause length=\"1\"/><Hangup/></Response>")


def amd_result(call_sid: str, answered_by: str) -> None:
    """Twilio's verdict on who answered a specialist's phone (human, machine_start, fax, unknown). It
    arrives a few seconds into the call, so the summary does not have to wait for it."""
    now = time.time()
    for k in [k for k, (at, _) in AMD.items() if now - at > 900]:
        AMD.pop(k, None)
    if call_sid:
        AMD[call_sid] = (now, (answered_by or "").lower())


def _answered_by(sid: str, call: dict) -> str:
    return (AMD.get(sid) or (0, ""))[1] or (call.get("answered_by") or "")


def specialist_twiml(room: str, brief_token: str | None = None, lead_secs: int = 0) -> str:
    """What the specialist's leg does once answered: the summary (if any), then the room."""
    if not brief_token:
        return conference_twiml(room)
    pause = f"<Pause length=\"{int(lead_secs)}\"/>" if lead_secs else ""
    return ("<Response>" + pause + f"<Play>{tw.public_url('/api/voice-agent/audio/' + brief_token + '.wav')}</Play>"
            "<Dial><Conference beep=\"false\" startConferenceOnEnter=\"true\" endConferenceOnExit=\"true\">"
            f"{room}</Conference></Dial></Response>")


async def _in_room(room: str, call_sid: str) -> bool:
    """Is that call a participant of the room right now?"""
    found = (await tw._rest("GET", f"/Conferences.json?FriendlyName={room}&Status=in-progress")).get("conferences") or []
    for conf in found:
        people = (await tw._rest("GET", f"/Conferences/{conf['sid']}/Participants.json")).get("participants") or []
        if any(p.get("call_sid") == call_sid for p in people):
            return True
    return False


RECORD_PASSOFF = os.environ.get("VOICE_AGENT_RECORD_PASSOFF", "1") != "0"


def recording_params(room: str) -> dict:
    """Record the specialist's line from the moment they answer until they hang up: the summary Jake gives
    them, then their conversation with the seller. One mixed track, like the CRM's other call recordings.
    Twilio tells us when the file is ready at a link we signed ourselves (it carries the call's id), and the
    recording then goes on the call's Podio item. Without a public address there is nowhere to be told, so
    the call is still recorded but nothing is linked."""
    if not RECORD_PASSOFF:
        return {}
    out = {"Record": "true", "RecordingChannels": "mono"}
    try:
        call_id = room[5:] if room.startswith("jake-") else room
        out["RecordingStatusCallback"] = tw.public_url(tw.sign_path(f"/api/voice-agent/recording/{call_id}", ttl_secs=86400))
        out["RecordingStatusCallbackMethod"] = "POST"
        out["RecordingStatusCallbackEvent"] = "completed"
    except Exception:  # noqa: BLE001
        pass
    return out


async def warm_transfer(*, seller_call_sid: str, to: str, from_: str, room: str, intro_ulaw: bytes | None,
                        on_event=lambda *a, **k: None, before_move=None, poll: float = 1.0,
                        brief_ulaw: bytes | None = None, on_answered=None, on_landed=None, specialist_name: str = "") -> bool:
    """True once the seller and the specialist are in the conference. False = nobody answered (or the
    specialist left before the seller joined); the seller's call was not touched.

    `brief_ulaw` is the spoken summary for the specialist alone. `on_answered` is awaited once a
    person has answered, before the seller is moved (Jake uses it to tell the seller what the wait is).
    `on_landed` is awaited when the summary is over and the specialist is in the room, just before the
    seller is moved (Jake uses it to check the seller is still on the line)."""
    browser = to.startswith("client:")       # the team's Chrome extension: no voicemail to detect
    brief_token = None
    if brief_ulaw:
        try:
            brief_token = host_audio(brief_ulaw)
        except Exception as e:  # noqa: BLE001
            on_event("transfer_brief_skipped", why="could not be hosted", error=str(e)[:160])
    brief_secs = len(brief_ulaw) / 8000.0 if brief_token else 0.0
    lead = 0 if browser else BRIEF_LEAD_SECS
    try:
        params = {"To": to, "From": from_, "Twiml": specialist_twiml(room, brief_token, lead), "Timeout": RING_SECS}
        if not browser:
            params["MachineDetection"] = "Enable"
            if brief_token:
                # Do not hold the call while Twilio decides who answered: the summary starts at once and
                # the verdict is sent to us a few seconds later. A voicemail is hung up on when it arrives.
                params["AsyncAmd"] = "true"
                params["AsyncAmdStatusCallback"] = tw.public_url("/api/voice-agent/status")
                params["AsyncAmdStatusCallbackMethod"] = "POST"
                # Call 44: a person who answered and said more than a short "hello" (2.4 s is Twilio's default
                # limit) was taken for a voicemail four seconds in, and the pass-off was dropped. 6 s is the most
                # Twilio allows: only a long, unbroken greeting counts as a machine now.
                params["MachineDetectionSpeechThreshold"] = "6000"
        params.update(recording_params(room))
        call = await tw._rest("POST", "/Calls.json", params)
    except Exception as e:  # noqa: BLE001
        on_event("transfer_dial_failed", error=str(e)[:160])
        return False
    sid = call.get("sid")
    on_event("transfer_dialing", call_sid=sid)
    try:
        return await _after_dial(sid=sid, seller_call_sid=seller_call_sid, room=room, intro_ulaw=intro_ulaw, on_event=on_event,
                                 before_move=before_move, poll=poll, browser=browser, brief_token=brief_token, brief_secs=brief_secs,
                                 lead=lead, on_answered=on_answered, on_landed=on_landed, specialist_name=specialist_name)
    except asyncio.CancelledError:
        # The seller hung up while the specialist was ringing or hearing the summary (call 48: the specialist
        # was left in an empty room with hold music, long after the seller had gone). Tell them and end their call.
        t = asyncio.create_task(_seller_left(sid, on_event))
        _tasks.add(t)
        t.add_done_callback(_tasks.discard)
        raise


SELLER_LEFT_TWIML = ("<Response><Say>The seller hung up before I could bring them on. Sorry about that. "
                     "Their details are saved on your pass-off notes. Goodbye.</Say><Hangup/></Response>")


async def _seller_left(sid: str, on_event) -> None:
    """The seller is gone: the specialist hears one sentence saying so, and their call ends. If the
    sentence cannot be played (still ringing, or Twilio refuses), the call is simply ended."""
    try:
        await tw._rest("POST", f"/Calls/{sid}.json", {"Twiml": SELLER_LEFT_TWIML})
        on_event("transfer_seller_left", told=True)
    except Exception as e:  # noqa: BLE001
        try:
            await tw.hangup_call(sid)
        except Exception:  # noqa: BLE001
            pass
        on_event("transfer_seller_left", told=False, error=str(e)[:160])


async def _after_dial(*, sid, seller_call_sid, room, intro_ulaw, on_event, before_move, poll, browser, brief_token, brief_secs,
                      lead, on_answered, on_landed, specialist_name="") -> bool:
    answered_at, ok = None, False
    deadline = time.monotonic() + RING_SECS + 12
    while time.monotonic() < deadline:
        await asyncio.sleep(poll)
        try:
            c = await tw._rest("GET", f"/Calls/{sid}.json")
        except Exception:  # noqa: BLE001
            continue
        st, by = c.get("status"), _answered_by(sid, c)
        if st in DEAD:
            break
        if st == "in-progress":
            answered_at = answered_at or time.monotonic()
            if by.startswith("machine") or by == "fax":
                on_event("transfer_voicemail", answered_by=by)
                break
            if browser or brief_token or by in ("human", "unknown") or time.monotonic() - answered_at > 6:
                ok = True
                break
    if not ok:
        on_event("transfer_no_answer")
        try:
            await tw.hangup_call(sid)
        except Exception:  # noqa: BLE001
            pass
        return False
    on_event("transfer_answered")
    if on_answered:
        try:
            await on_answered()
        except Exception as e:  # noqa: BLE001 - a line to the seller must never stop the transfer
            log.warning("on_answered failed: %s", e)
    if brief_token:
        # The specialist is hearing the summary. The seller stays with Jake until the specialist has
        # landed in the room, so the seller never sits alone in an empty conference.
        on_event("transfer_brief_started", seconds=round(brief_secs, 1))
        wait_until = time.monotonic() + lead + brief_secs + BRIEF_SLACK_SECS
        landed = False
        while time.monotonic() < wait_until:
            await asyncio.sleep(poll)
            try:
                if await _in_room(room, sid):
                    landed = True
                    break
                c = await tw._rest("GET", f"/Calls/{sid}.json")
            except Exception:  # noqa: BLE001 - one failed look is not a reason to give up
                continue
            if c.get("status") in DEAD:              # hung up during the summary
                on_event("transfer_specialist_left")
                return False
            by = _answered_by(sid, c)
            if by.startswith("machine") or by == "fax":      # the voicemail verdict, a few seconds in
                on_event("transfer_voicemail", answered_by=by)
                try:
                    await tw.hangup_call(sid)
                except Exception:  # noqa: BLE001
                    pass
                return False
        on_event("transfer_brief_done" if landed else "transfer_brief_timeout")
        if on_landed:
            try:
                await on_landed()
            except Exception as e:  # noqa: BLE001 - a line to the seller must never stop the transfer
                log.warning("on_landed failed: %s", e)
        if landed:
            # The specialist may have hung up while the seller was being asked "are you still there?". The seller
            # must not be put into an empty room: they stay with Jake, who tells them and books a time (ending B).
            try:
                still = await _in_room(room, sid)
            except Exception:  # noqa: BLE001 - if Twilio cannot be asked, go on: the usual case is that he is there
                still = True
            if not still:
                on_event("transfer_specialist_left")
                return False
    if before_move:
        await before_move()
    try:
        await tw._rest("POST", f"/Calls/{seller_call_sid}.json", {"Twiml": seller_twiml(room, specialist_name)})
    except Exception as e:  # noqa: BLE001
        on_event("transfer_move_failed", error=str(e)[:160])
        await _seller_left(sid, on_event)            # the seller's call could not be moved: almost always because it is over
        return False
    on_event("transfer_joined", specialist_call=sid)
    if intro_ulaw:
        t = asyncio.create_task(_announce(room, intro_ulaw, on_event, poll))
        _tasks.add(t)                    # held until it finishes: an unreferenced task can be dropped mid-flight
        t.add_done_callback(_tasks.discard)
    else:
        on_event("transfer_intro_skipped", why="it was not rendered before the call")
    return True


async def _announce(room: str, intro_ulaw: bytes, on_event, poll: float) -> None:
    """Play Jake's introduction to everyone once both are in the room."""
    try:
        token = host_audio(intro_ulaw)
        for _ in range(20):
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
