"""HTTP + WebSocket surface for our own voice agent.

POST /api/voice-agent/test-call      admin only; dials ONLY numbers in VOICE_AGENT_TEST_NUMBERS
WS   /api/voice-agent/media           Twilio <Connect><Stream> media socket
POST /api/voice-agent/status          Twilio call status callback (signature-checked)
GET  /api/voice-agent/calls[/{id}]    admin: transcript, turn timings, outcome
GET  /api/voice-agent/calls/{id}/recording   admin: stereo WAV (left seller, right Sam)
+ the /agents page endpoints (live view, voice tuning): see agents_api.py

Nothing here is wired to real sellers: the allowlist is the only way in, and the hosted
ElevenAgents Sam is untouched (side-by-side rollout).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from xml.sax.saxutils import quoteattr

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app import db
from app import twilio_telephony as tw
from app.config import get_settings
from app.phone_admin import require_admin

from . import jake as jk, live, podio_log, postcall, transfer as xfer
from .realtime import RealtimeCallSession, is_realtime
from .session import MAX_CALL_SECS, CallSession, Lead

log = logging.getLogger("voice_agent.routes")
router = APIRouter()

SESSIONS: dict[str, CallSession] = {}
REC_DIR = Path(os.environ.get("VOICE_AGENT_RECORDINGS_DIR") or (Path.home() / "crm-voice-recordings"))

DDL = """
CREATE SCHEMA IF NOT EXISTS crm;
CREATE TABLE IF NOT EXISTS crm.voice_agent_calls (
    id            text PRIMARY KEY,
    call_sid      text,
    to_number     text,
    started_at    timestamptz NOT NULL DEFAULT now(),
    ended_at      timestamptz,
    outcome       jsonb,
    events        jsonb,
    metrics       jsonb,
    recording     text,
    created_by    text
);
"""
_ddl_done = False


async def _ensure_table() -> None:
    global _ddl_done
    if not _ddl_done:
        async with db.pool().acquire() as c:
            await c.execute(DDL)
        _ddl_done = True


def _us_e164(raw: str | None) -> str | None:
    """Strict: only a US/Canada number, written as 10 digits, 1+10 digits or +1 and 10
    digits. Anything else (a foreign number, an extension, a 10-digit number with a
    non-+1 plus sign) is refused, never "normalised" into some other US number."""
    t = (raw or "").strip()
    d = re.sub(r"\D", "", t)
    if t.startswith("+"):
        return "+" + d if len(d) == 11 and d.startswith("1") else None
    if len(d) == 10:
        return "+1" + d
    if len(d) == 11 and d.startswith("1"):
        return "+" + d
    return None


def _test_e164(raw: str | None) -> str | None:
    """A number for the test list: a US/Canada number in any usual form, or a foreign one only
    when written out in full as + and 8 to 15 digits. A foreign number is never guessed at: it
    can be called only if that exact number is on the list."""
    us = _us_e164(raw)
    if us:
        return us
    t = (raw or "").strip()
    return t if re.fullmatch(r"\+[2-9]\d{7,14}", t) else None


def _allowlist() -> set[str]:
    raw = os.environ.get("VOICE_AGENT_TEST_NUMBERS", "")
    return {n for n in (_test_e164(x) for x in raw.split(",")) if n}


_bg: set[asyncio.Task] = set()   # keep references so background tasks aren't collected


def _spawn(coro) -> None:
    t = asyncio.create_task(coro)
    _bg.add(t)
    t.add_done_callback(_bg.discard)


async def _reap(sess: CallSession, after: float = 90.0) -> None:
    """A call that never connects (dial failed later, no status callback) must not sit
    in memory forever with a warm voice socket."""
    await asyncio.sleep(after)
    if sess.id in SESSIONS and not sess.playout and not sess.ended.is_set():
        sess.outcome = sess.outcome or {"outcome": "no_answer", "reason": "never connected"}
        await sess._shutdown("never_connected")
        await _finalize(sess)


class TestCallIn(BaseModel):
    to: str
    seller_first_name: str = "Linda"
    street: str = "Maple Street"
    lead_type: str = ""
    lead_channel: str = "got our letter"
    beds: str = "3"
    baths: str = "2"
    sqft: str = "1,400"
    listed: str = "No"
    marketing_offer: str = ""
    propstream_owed: str = ""
    hbs_name: str = "Mike"
    tone: str = ""   # "on" = tone tags with the eased step-down; blank/"off" = steady voice
    voice: str = ""  # blank = the default voice (the Erikson clone); "will" = the previous default; "trevor" = ElevenLabs Trevor; "nick" = ElevenLabs Nick; "patrick" = ElevenLabs Boston Patrick; an ElevenLabs voice id; "bland" = Bland's voice
    # --- Jake (AI Bot Call Script v13) is the default script. script="sam" = the older Sam (FUS v5.3) path
    script: str = ""
    opener: str = ""          # "appointment" (default), "call_now", "inbound"
    seller_type: str = ""     # "auction" / "no_auction"; blank = auction when sale_date is given
    sale_date: str = ""       # the sale date on our record, if any
    address: str = ""         # full address for the transfer introduction (else the street)
    zillow_value: str = ""    # house value on the lead: feeds the pass-off / dead-deal decision
    realtor_value: str = ""
    propstream_value: str = ""
    market_pending: str = ""  # market condition: Zillow pending rate in % (e.g. "16"), and days on market
    market_dom: str = ""
    sold_30: str = ""         # market velocity: homes sold in the last 30 / 90 / 180 days
    sold_90: str = ""
    sold_180: str = ""
    hbs_number: str = ""      # the specialist's callback number said in ending B (blank = the number Jake calls from)
    slot_a: str = ""          # the two times offered in ending B (blank = worked out from the clock)
    slot_b: str = ""
    transfer_to: str = ""     # ending A: the specialist's phone. Must be in VOICE_AGENT_TEST_NUMBERS in this build
    force_ending: str = ""    # test calls: "A".."E" makes the decision land on that ending
    podio_item_id: str = ""   # the seller lead in Podio this call is about, so its Communications item lands on the lead (blank = matched by phone)
    podio_log: str = ""       # "1" = write this call to the Podio Communications app (needs VOICE_AGENT_PODIO_LOG on the server)
    quick: str = ""           # test calls: "1" = the short call (condition and payoff only, then the pass-off), to test the transfer cheaply
    mode: str = ""   # "free" = goal-led; blank/"script" = the script in order; "realtime" / "realtime-script" = speech-to-speech model


@router.post("/api/voice-agent/test-call")
async def test_call(body: TestCallIn, user: dict = Depends(require_admin)) -> dict:
    to = _test_e164(body.to)
    if not to or to not in _allowlist():
        raise HTTPException(403, "number is not in VOICE_AGENT_TEST_NUMBERS (test-only build)")
    if SESSIONS:
        raise HTTPException(409, "a voice-agent call is already in progress (one at a time on this box)")
    if not os.environ.get("ELEVENLABS_API_KEY"):
        raise HTTPException(503, "ELEVENLABS_API_KEY not set")
    s = get_settings()
    from_ = os.environ.get("VOICE_AGENT_FROM") or s.twilio_from
    if not from_:
        raise HTTPException(503, "VOICE_AGENT_FROM / TWILIO_FROM not set")
    await _ensure_table()
    vars_ = body.model_dump(exclude={"to"})
    if jk.jake_mode(vars_):
        if str(vars_.get("transfer_to") or "").strip().lower() == "extension":
            vars_["transfer_to"], vars_["transfer_from"] = "extension", from_     # the team's Chrome extension
        elif vars_.get("transfer_to"):
            xto = _us_e164(vars_["transfer_to"])
            if not xto or xto not in _allowlist() or xto == to:
                raise HTTPException(403, "transfer_to must be a different number from VOICE_AGENT_TEST_NUMBERS (test-only build)")
            vars_["transfer_to"], vars_["transfer_from"] = xto, from_
        vars_.update(_jake_defaults(vars_, from_))
    from .agents_api import apply_saved   # the voice saved on the /agents page (a voice named here wins)
    vars_ = await apply_saved(vars_)
    sess = (RealtimeCallSession if is_realtime(vars_) else CallSession)(Lead(to=to, vars=vars_))
    sess.created_by = user.get("email")
    sess.from_number, sess.podio_item_id = from_, (body.podio_item_id or "").strip()      # for the call's Podio Communications item
    SESSIONS[sess.id] = sess
    sess.prepare()  # cache warm + pre-rendered lines while it rings

    path = f"/api/voice-agent/media/{sess.id}"
    signed = tw.sign_path(path, ttl_secs=600)
    exp = signed.split("exp=")[1].split("&")[0]
    sig = signed.split("sig=")[1]
    wss = tw.public_url("/api/voice-agent/media").replace("https://", "wss://").replace("http://", "ws://")
    twiml = (
        "<Response><Connect>"
        f"<Stream url={quoteattr(wss)}>"
        f"<Parameter name=\"sid\" value={quoteattr(sess.id)}/>"
        f"<Parameter name=\"exp\" value={quoteattr(exp)}/>"
        f"<Parameter name=\"sig\" value={quoteattr(sig)}/>"
        "</Stream></Connect></Response>"
    )
    try:
        call = await tw._rest("POST", "/Calls.json", {
            "To": to, "From": from_, "Twiml": twiml,
            "StatusCallback": tw.public_url("/api/voice-agent/status"),
            "StatusCallbackEvent": ["completed"],
            "Timeout": 30,
            "TimeLimit": int(MAX_CALL_SECS) + 30,  # Twilio hangs up even if we don't
        })
        sess.call_sid = call.get("sid")
        async with db.pool().acquire() as c:
            await c.execute(
                "INSERT INTO crm.voice_agent_calls (id, call_sid, to_number, created_by) VALUES ($1,$2,$3,$4)",
                sess.id, sess.call_sid, to, sess.created_by)
        await podio_log.save_context(sess.id, from_, sess.podio_item_id, on=str(body.podio_log or "").strip() == "1")      # our number and the lead, for the call's Podio items
    except Exception:
        SESSIONS.pop(sess.id, None)
        await sess._shutdown("dial_failed")
        if sess.call_sid:
            try:
                await tw.hangup_call(sess.call_sid)
            except Exception:  # noqa: BLE001
                pass
        raise
    _spawn(_reap(sess))
    return {"id": sess.id, "call_sid": sess.call_sid, "to": to, "from": from_}


def _say_phone(e164: str) -> str:
    d = re.sub(r"\D", "", e164)[-10:]
    if len(d) != 10:
        return e164
    w = "zero one two three four five six seven eight nine".split()
    return "… ".join(" ".join(w[int(c)] for c in g) for g in (d[:3], d[3:6], d[6:]))   # digits one by one, a pause between groups


def _jake_defaults(v: dict, from_: str, now: float | None = None) -> dict:
    """Ending B needs two times and the specialist's number. On a test call they come from the clock
    (US Eastern) and the number Jake calls from, unless the caller of this endpoint gave them."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    t = dt.datetime.fromtimestamp(now or time.time(), ZoneInfo("America/New_York"))
    out = {}
    if not v.get("slot_a") or not v.get("slot_b"):
        if t.hour < 14:
            a, b = "today at 4 PM", "tomorrow at 10 AM"
        else:
            a, b = "tomorrow at 10 AM", "tomorrow at 2 PM"
        out["slot_a"], out["slot_b"] = v.get("slot_a") or a, v.get("slot_b") or b
    if not v.get("hbs_number"):
        out["hbs_number"] = _say_phone(from_)
    return out


@router.get("/api/voice-agent/audio/{name}")
async def transfer_audio(name: str):
    """Jake's transfer introduction, fetched by Twilio. The name is a one-time random token."""
    hit = xfer.AUDIO.get(name.removesuffix(".wav"))
    if not hit or hit[0] < time.time():
        raise HTTPException(404, "not found")
    return Response(hit[1], media_type="audio/wav")


@router.api_route("/api/voice-agent/announce/{token}", methods=["GET", "POST"])
async def transfer_announce(token: str):
    if token not in xfer.AUDIO:
        raise HTTPException(404, "not found")
    return Response(xfer.announce_twiml(token), media_type="text/xml")


@router.post("/api/voice-agent/status")
async def status_cb(request: Request) -> dict:
    form = {k: str(v) for k, v in (await request.form()).items()}
    if not tw.validate_signature("/api/voice-agent/status", form, request.headers.get("x-twilio-signature")):
        raise HTTPException(403, "bad signature")
    sid = form.get("CallSid")
    if "AnsweredBy" in form:                  # who answered a specialist's phone, told to us while the summary plays
        xfer.amd_result(sid or "", form.get("AnsweredBy") or "")
        return {"ok": True}
    for sess in list(SESSIONS.values()):
        if sess.call_sid == sid and not sess.ended.is_set():
            if not sess.playout:  # never answered / never streamed
                sess.outcome = {"outcome": form.get("CallStatus", "completed"), "reason": "no media"}
            await sess._shutdown(f"twilio_{form.get('CallStatus')}")
            _spawn(_finalize(sess))
    return {"ok": True}


@router.post("/api/voice-agent/recording/{cid}")
async def recording_cb(cid: str, request: Request, exp: str | None = None, sig: str | None = None) -> dict:
    """Twilio: the recording of a specialist's line (summary + conversation with the seller) is ready.
    The link was signed by us when the specialist was rung, so only Twilio's call for that call gets in."""
    if not cid.isalnum() or not tw.verify_signed_path(f"/api/voice-agent/recording/{cid}", exp, sig):
        raise HTTPException(403, "bad or expired signature")
    form = {k: str(v) for k, v in (await request.form()).items()}
    rec_sid, status = form.get("RecordingSid") or "", (form.get("RecordingStatus") or "").lower()
    if status != "completed" or not re.fullmatch(r"RE[0-9a-fA-F]{32}", rec_sid):
        log.warning("pass-off recording for %s not usable: status=%s", cid, status or "?")
        return {"ok": True}
    try:
        secs = int(float(form.get("RecordingDuration") or 0))
    except ValueError:
        secs = 0
    await podio_log.save_passoff_recording(cid, {"sid": rec_sid, "secs": secs, "call_sid": form.get("CallSid") or ""})
    log.info("pass-off recording for %s ready: %s (%ss)", cid, rec_sid, secs)
    podio_log.start(cid)
    return {"ok": True}


@router.get("/api/voice-agent/rec-play/{cid}")
async def rec_play(cid: str, request: Request, exp: str | None = None, sig: str | None = None):
    """Plays the recording of the voice agent's own part of a call (seller and Jake). The links written into
    Podio land here: a long-lived link we signed, in place of a CRM sign-in, the same as for other recordings."""
    sig = sig or request.query_params.get("amp;sig")   # a link Podio stored with its "&" escaped arrives as "&amp;sig="
    if not cid.isalnum() or not tw.verify_signed_path(f"/api/voice-agent/rec-play/{cid}", exp, sig):
        raise HTTPException(403, "bad or expired signature")
    p = REC_DIR / f"{cid}.wav"
    if not p.exists():
        raise HTTPException(404, "recording not available")
    return FileResponse(p, media_type="audio/wav")


@router.websocket("/api/voice-agent/media")
async def media(ws: WebSocket) -> None:
    await ws.accept()
    lock = asyncio.Lock()
    sess: CallSession | None = None

    async def send_json(obj: dict) -> None:
        async with lock:
            await ws.send_text(json.dumps(obj))

    async def watch_end():
        await sess.ended.wait()
        await asyncio.sleep(0.5)
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass

    watcher = None
    try:
        while True:
            if sess is None:  # an idle socket that never sends a valid `start` is dropped
                raw = await asyncio.wait_for(ws.receive_text(), 5.0)
            else:
                raw = await ws.receive_text()
            msg = json.loads(raw)
            ev = msg.get("event")
            if ev == "media" and sess:
                m = msg["media"]
                ts = m.get("timestamp")
                await sess.on_media(m["payload"], int(ts) if ts is not None else None)
            elif ev == "mark" and sess:
                sess.on_mark(msg.get("mark", {}).get("name", ""))
            elif ev == "start":
                st = msg["start"]
                p = st.get("customParameters") or {}
                sid = p.get("sid", "")
                if not tw.verify_signed_path(f"/api/voice-agent/media/{sid}", p.get("exp"), p.get("sig")) \
                        or sid not in SESSIONS:
                    log.warning("rejected media stream for %s", sid)
                    await ws.close(code=4403)
                    return
                cand = SESSIONS[sid]
                # one stream per call, and it must be the call we dialled
                if sess is not None or cand.playout is not None or (
                        cand.call_sid and st.get("callSid") and st["callSid"] != cand.call_sid):
                    log.warning("rejected duplicate/mismatched media stream for %s", sid)
                    await ws.close(code=4403)
                    return
                sess = cand
                await sess.on_start(st["streamSid"], st.get("callSid", ""), send_json)
                watcher = asyncio.create_task(watch_end())
            elif ev == "stop":
                break
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    except Exception:  # noqa: BLE001
        log.exception("media socket error")
    finally:
        if watcher:
            watcher.cancel()
        if sess:
            await sess.on_stop()
            if sess.call_sid and not getattr(sess, "moved", False):   # a seller handed to the specialist stays on
                try:
                    await tw.hangup_call(sess.call_sid)
                except Exception:  # noqa: BLE001 - already gone
                    pass
            await _finalize(sess)


def _prune_recordings() -> None:
    """Recordings are kept forever (they are compared against human calls). Nothing is
    deleted unless VOICE_AGENT_RETENTION_DAYS is set on purpose."""
    raw = os.environ.get("VOICE_AGENT_RETENTION_DAYS", "").strip()
    if not raw:
        return
    days = float(raw)
    cutoff = time.time() - days * 86400
    for f in REC_DIR.glob("*.wav"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


async def _finalize(sess: CallSession) -> None:
    if getattr(sess, "_finalized", False):
        return
    sess._finalized = True
    rec = None
    if sess.playout:
        try:
            REC_DIR.mkdir(parents=True, exist_ok=True)
            os.chmod(REC_DIR, 0o700)  # recordings are personal data
            # off the event loop: the decode would freeze the whole CRM for a long call
            rec = await asyncio.to_thread(sess.playout.write_recording, str(REC_DIR / f"{sess.id}.wav"))
            if rec:
                os.chmod(rec, 0o600)
            await asyncio.to_thread(_prune_recordings)
        except Exception:  # noqa: BLE001
            log.exception("recording write failed")
    sam = [e for e in sess.events if e["kind"] == "sam" and e.get("first_token_ms")]
    fa = [e["ms"] for e in sess.events if e["kind"] == "first_audio"]
    metrics = {
        "turns": sum(1 for e in sess.events if e["kind"] == "seller"),
        "barge_ins": sum(1 for e in sess.events if e["kind"] == "barge_in"),
        "cutins": sess.cutins,
        "engine": "realtime" if isinstance(sess, RealtimeCallSession) else "chain",
        "fillers": sum(1 for e in sess.events if e["kind"] == "filler"),
        "first_audio_ms_p50": sorted(fa)[len(fa) // 2] if fa else None,
        "first_audio_ms_max": max(fa) if fa else None,
        "llm_first_token_ms_p50": sorted(e["first_token_ms"] for e in sam)[len(sam) // 2] if sam else None,
        "cache_hit_turns": sum(1 for e in sam if e.get("cache_read")),
        "duration_s": round(time.monotonic() - sess.t_start, 1),
    }
    try:
        async with db.pool().acquire() as c:
            await c.execute(
                "UPDATE crm.voice_agent_calls SET ended_at=now(), outcome=$2, events=$3, metrics=$4, recording=$5 WHERE id=$1",
                sess.id, sess.outcome or {}, sess.events, metrics, rec)
    except Exception:  # noqa: BLE001
        log.exception("persist failed for %s", sess.id)
    cid, our, lead = sess.id, getattr(sess, "from_number", ""), getattr(sess, "podio_item_id", "")
    podio_log.start(cid, our, lead)                         # the call in Podio (off unless switched on)
    postcall.start(cid, rec, metrics["duration_s"], after=lambda: podio_log.log_all(cid, our, lead))   # transcribe + extract answers in the background; then the Podio note gets them
    SESSIONS.pop(sess.id, None)
    live.ended(sess.id)


@router.get("/api/voice-agent/calls")
async def list_calls(user: dict = Depends(require_admin)) -> dict:
    await _ensure_table()
    async with db.pool().acquire() as c:
        rows = await c.fetch("SELECT id, call_sid, to_number, started_at, ended_at, outcome, metrics "
                             "FROM crm.voice_agent_calls ORDER BY started_at DESC LIMIT 50")
    return {"calls": [dict(r) for r in rows]}


@router.get("/api/voice-agent/calls/{cid}")
async def get_call(cid: str, user: dict = Depends(require_admin)) -> dict:
    await _ensure_table()
    async with db.pool().acquire() as c:
        r = await c.fetchrow("SELECT * FROM crm.voice_agent_calls WHERE id=$1", cid)
    if not r:
        raise HTTPException(404)
    d = dict(r)
    d["recording"] = bool(d.get("recording"))  # don't hand the server's file path to the browser
    return d


@router.get("/api/voice-agent/calls/{cid}/recording")
async def get_recording(cid: str, user: dict = Depends(require_admin)):
    p = REC_DIR / f"{cid}.wav"
    if not cid.isalnum() or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="audio/wav")


from . import agents_api  # noqa: E402,F401 - registers the /agents page endpoints on this router
from . import ext_api  # noqa: E402
router.include_router(ext_api.router)          # /api/voice-agent/ext/* - the team's Chrome extension
from . import passoff  # noqa: E402
router.include_router(passoff.router)          # /api/voice-agent/passoffs/* - a pass-off's note page (CRM and extension)
