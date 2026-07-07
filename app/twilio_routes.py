"""HTTP surface for the CRM-owned Twilio account.

Two kinds of endpoints live here:

  * /api/twilio/hooks/* — webhooks Twilio itself calls (TwiML for outbound and
    inbound calls, status/recording callbacks, inbound SMS, the power dialer's
    answer/status hooks, and signed public clip URLs). These are exempt from the
    session cookie (main.py _OPEN_PREFIX) and authenticated with
    X-Twilio-Signature instead — unlike the old smrtPhone /api/sms/inbound
    receiver, nothing here is unauthenticated.

  * /api/twilio/pd/* and /api/twilio/numbers — the agent-facing control API for
    the multi-line power dialer (app/twilio_dialer.py). Cookie-gated like every
    other /api route.

Every webhook that logs does so best-effort: a DB hiccup must never 500 a
webhook, because Twilio would retry-then-give-up mid-call.
"""
from __future__ import annotations

import hmac
import json
import re
import time

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from app import auth, compliance, live_calls, phone_settings, podio_comms, transcribe, twilio_dialer, twilio_telephony as tw
from app.config import get_settings
from app.db import pool

router = APIRouter()

_TEST_REASON = "test mode: only allowlisted test numbers may be contacted"

# Twilio <Play> decodes these; browser-recorded clips are webm/opus, which it can't.
PLAYABLE_MIMES = {"audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav", "audio/wave", "audio/aiff", "audio/basic"}


def _xml(twiml_body: str) -> Response:
    return Response(content=twiml_body, media_type="text/xml")


def _path_qs(request: Request) -> str:
    q = request.url.query
    return request.url.path + (f"?{q}" if q else "")


async def _verified_form(request: Request) -> dict[str, str]:
    """Parse + authenticate a Twilio webhook. Twilio signs the URL it requested
    (the PUBLIC one) plus the sorted POST params with the account's auth token."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    sig = request.headers.get("X-Twilio-Signature")
    try:
        ok = tw.validate_signature(_path_qs(request), form, sig)
    except tw.TwilioNotConfigured as e:
        raise HTTPException(503, str(e))
    if not ok:
        raise HTTPException(403, "invalid Twilio signature")
    return form


async def _log_call(
    call_sid: str,
    *,
    parent_sid: str | None = None,
    direction: str | None = None,
    from_phone: str | None = None,
    to_phone: str | None = None,
    status: str | None = None,
    duration_secs: int | None = None,
    answered_by: str | None = None,
    agent: str | None = None,
    podio_item_id: int | None = None,
) -> None:
    """Upsert the CRM's own first-party call record (crm.call_logs). COALESCE keeps
    earlier-known values when later callbacks omit them."""
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO crm.call_logs
                    (call_sid, parent_sid, direction, from_phone, to_phone, status,
                     duration_secs, answered_by, agent, podio_item_id)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                ON CONFLICT (call_sid) DO UPDATE SET
                    parent_sid    = COALESCE(EXCLUDED.parent_sid, crm.call_logs.parent_sid),
                    direction     = COALESCE(EXCLUDED.direction, crm.call_logs.direction),
                    from_phone    = COALESCE(EXCLUDED.from_phone, crm.call_logs.from_phone),
                    to_phone      = COALESCE(EXCLUDED.to_phone, crm.call_logs.to_phone),
                    status        = COALESCE(EXCLUDED.status, crm.call_logs.status),
                    duration_secs = COALESCE(EXCLUDED.duration_secs, crm.call_logs.duration_secs),
                    answered_by   = COALESCE(EXCLUDED.answered_by, crm.call_logs.answered_by),
                    agent         = COALESCE(EXCLUDED.agent, crm.call_logs.agent),
                    podio_item_id = COALESCE(EXCLUDED.podio_item_id, crm.call_logs.podio_item_id),
                    updated_at    = now()
                """,
                call_sid, parent_sid, direction, from_phone, to_phone, status,
                duration_secs, answered_by, agent, podio_item_id,
            )
    except Exception:  # noqa: BLE001 — logging must never break a live call
        pass


def _int(v: str | None) -> int | None:
    try:
        return int(v) if v not in (None, "") else None
    except ValueError:
        return None


# Twilio call lifecycle statuses after which a call is over (podio_comms mirrors on these)
_TERMINAL = ("completed", "busy", "failed", "no-answer", "canceled")


# ---------------------------------------------------------------------------
# TwiML app entry: every browser Device.connect() lands here
# ---------------------------------------------------------------------------

@router.post("/api/twilio/hooks/voice")
async def hooks_voice(request: Request) -> Response:
    form = await _verified_form(request)
    s = get_settings()

    # Power dialer: the agent's leg parks in the session conference. Their leg
    # ends the conference on exit, so hanging up the softphone ends the session.
    if form.get("Mode") == "pd":
        session_id = form.get("Session") or ""
        sess = await twilio_dialer.agent_joined(session_id, form.get("CallSid"))
        if not sess:
            return _xml(tw.twiml(tw.verb_say("Unknown dialer session."), tw.verb_hangup()))
        return _xml(tw.twiml(
            tw.verb_conference(twilio_dialer.conference_name(session_id),
                               start_on_enter=True, end_on_exit=True)
        ))

    # Live-monitoring coach leg: an admin's Device joins a call's conference to
    # listen (muted), whisper (only the coached agent leg hears them) or barge.
    # The connect params are minted by the admin-gated POST /api/monitor/coach and
    # CRM-signed — the Twilio signature alone doesn't prove the CALLER is an admin.
    if form.get("Mode") == "coach":
        params = {k: form.get(k, "") for k in ("Conf", "Role", "Coach", "exp", "sig")}
        if not tw.verify_signed_query("coach", params):
            return _xml(tw.twiml(tw.verb_say("Monitoring authorization failed."), tw.verb_hangup()))
        role = params.get("Role") or "listen"
        return _xml(tw.twiml(tw.verb_conference(
            params["Conf"],
            start_on_enter=False, end_on_exit=False, beep=False,
            muted=True if role == "listen" else None,
            coach_call_sid=params.get("Coach") if role == "whisper" else None,
        )))

    # Manual click-to-dial. The agent's leg parks in a per-call conference on a
    # ringback loop and the lead's leg is REST-originated into it — same machinery
    # as the power dialer. A plain <Dial> bridge would be simpler, but a conference
    # is the only thing a monitoring coach leg can join, and the user chose to make
    # every call monitorable.
    to = form.get("To")
    if to:
        # The browser is NOT the trust boundary — re-run the hard gates here even
        # though /api/dialer/token already gated (params are client-controlled).
        if compliance.test_blocked(to):
            return _xml(tw.twiml(tw.verb_say("Blocked. " + _TEST_REASON), tw.verb_hangup()))
        try:
            async with pool().acquire() as conn:
                if await compliance.is_suppressed(conn, [to]):
                    return _xml(tw.twiml(
                        tw.verb_say("Blocked. This number is on the do not call list."),
                        tw.verb_hangup(),
                    ))
        except Exception:  # noqa: BLE001 — DB down shouldn't hard-fail dialing
            pass
        try:
            caller = await tw.allowed_caller_id(form.get("CallerId"))
        except tw.TwilioError:
            return _xml(tw.twiml(tw.verb_say("That caller I D is not owned by this account."), tw.verb_hangup()))
        try:
            async with pool().acquire() as conn:
                cfg = await phone_settings.get_cached(conn)
        except Exception:  # noqa: BLE001
            cfg = {"record_calls": s.twilio_record_calls, "outbound_ring_secs": 30}
        agent_sid = form.get("CallSid", "")
        ident = (form.get("From") or "").removeprefix("client:")
        conf = f"call-{agent_sid}"
        await _log_call(
            agent_sid, direction="outbound-client",
            from_phone=caller, to_phone=tw.normalize_e164(to), status="in-progress",
            agent=ident or None, podio_item_id=_int(form.get("PodioItemId")),
        )
        live_calls.upsert(live_calls.LiveCall(
            key=conf, kind="manual", conference=conf,
            agent=ident or None, agent_call_sid=agent_sid,
            lead_phone=tw.normalize_e164(to), caller_id=caller,
            podio_item_id=_int(form.get("PodioItemId")), status="dialing",
        ))
        try:
            out = await tw.originate_call(
                to, caller,
                url=tw.public_url(f"/api/twilio/hooks/manual-answer?agent={agent_sid}"),
                status_callback=tw.public_url(f"/api/twilio/hooks/manual-status?agent={agent_sid}"),
                timeout_secs=min(30, int(cfg.get("outbound_ring_secs") or 30)),  # 30s = company policy cap
            )
            live_calls.update(conf, lead_call_sid=out.get("sid"))
            await _log_call(
                out.get("sid", ""), parent_sid=agent_sid, direction="outbound-conf",
                from_phone=caller, to_phone=tw.normalize_e164(to), status="initiated",
                podio_item_id=_int(form.get("PodioItemId")),
            )
        except tw.TwilioError:
            live_calls.remove(conf)
            return _xml(tw.twiml(tw.verb_say("The call could not be started."), tw.verb_hangup()))
        record = bool(cfg.get("record_calls"))
        return _xml(tw.twiml(tw.verb_conference(
            conf,
            start_on_enter=False,   # the lead's leg starts it — until then the agent hears ringback
            end_on_exit=True,       # agent hangs up -> everything ends
            beep=False,
            wait_url=tw.public_url("/api/twilio/hooks/ringback"),
            record="record-from-start" if record else None,
            recording_callback=tw.public_url(f"/api/twilio/hooks/manual-recording?agent={agent_sid}") if record else None,
        )))

    return _xml(tw.twiml(tw.verb_say("The C R M dialer did not recognize this call."), tw.verb_hangup()))


@router.post("/api/twilio/hooks/manual-answer")
async def hooks_manual_answer(request: Request, agent: str) -> Response:
    """The lead answered a manual call — drop them into the agent's conference.
    Their leg ends the conference on exit so the agent's browser sees a clean
    disconnect (-> post-call card) when the lead hangs up first."""
    form = await _verified_form(request)
    conf = f"call-{agent}"
    live_calls.update(conf, status="live", lead_call_sid=form.get("CallSid"), answered_at=time.time())
    await _log_call(form.get("CallSid", ""), parent_sid=agent, status="in-progress",
                    answered_by=form.get("AnsweredBy"))
    return _xml(tw.twiml(tw.verb_conference(conf, start_on_enter=True, end_on_exit=True, beep=False)))


@router.post("/api/twilio/hooks/manual-status")
async def hooks_manual_status(request: Request, agent: str) -> Response:
    """Lifecycle callbacks for the REST-originated lead leg of a manual call. On a
    terminal status the registry entry is dropped and the agent's parked leg is
    hung up if the conference never started (no-answer/busy — otherwise they'd sit
    on hold forever)."""
    form = await _verified_form(request)
    status = form.get("CallStatus", "")
    conf = f"call-{agent}"
    await _log_call(
        form.get("CallSid", ""), parent_sid=agent, direction="outbound-conf",
        from_phone=form.get("From"), to_phone=form.get("To"), status=status,
        duration_secs=_int(form.get("CallDuration")), answered_by=form.get("AnsweredBy"),
    )
    if status == "ringing":
        live_calls.update(conf, status="ringing")
    elif status in _TERMINAL:
        entry = live_calls.get(conf)
        live_calls.remove(conf)
        if entry and status != "completed":
            try:  # the agent leg is still parked on ringback — release it
                await tw.hangup_call(agent)
            except tw.TwilioError:
                pass
        # mirror the finished call into the Podio Communications app (gated, once per call)
        podio_comms.log_call_bg(form.get("CallSid", ""))
    return Response(status_code=204)


@router.post("/api/twilio/hooks/manual-recording")
async def hooks_manual_recording(request: Request, agent: str) -> Response:
    """Conference recordings carry a ConferenceSid, not a CallSid — the agent-leg
    sid rides in the URL instead so the recording lands on the right call_logs row."""
    form = await _verified_form(request)
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                """
                UPDATE crm.call_logs
                   SET recording_sid = $2, recording_url = $3,
                       recording_duration = $4, updated_at = now()
                 WHERE call_sid = $1
                """,
                agent, form.get("RecordingSid"), form.get("RecordingUrl"),
                _int(form.get("RecordingDuration")),
            )
    except Exception:  # noqa: BLE001
        pass
    # recording is ready -> transcribe + AI notes (gated, fire-and-forget)
    transcribe.maybe_transcribe_bg(form.get("RecordingSid", ""))
    return Response(status_code=204)


@router.get("/api/twilio/hooks/rec-play/{recording_sid}")
async def hooks_rec_play(recording_sid: str, exp: str | None = None, sig: str | None = None) -> Response:
    """Public playback proxy for Twilio recordings — the links written into Podio
    land here (raw Twilio recording URLs require account auth). Long-lived CRM
    signature instead of the session cookie."""
    if not re.fullmatch(r"RE[0-9a-fA-F]{32}", recording_sid) or not tw.verify_signed_path(
        f"/api/twilio/hooks/rec-play/{recording_sid}", exp, sig
    ):
        raise HTTPException(403, "bad or expired signature")
    s = get_settings()
    url = f"https://api.twilio.com/2010-04-01/Accounts/{s.twilio_account_sid}/Recordings/{recording_sid}.mp3"
    async with httpx.AsyncClient(timeout=120.0) as http:
        r = await http.get(url, auth=(s.twilio_account_sid or "", s.twilio_auth_token or ""),
                           follow_redirects=True)
    if r.status_code != 200:
        raise HTTPException(404, "recording not available")
    return Response(content=r.content, media_type="audio/mpeg")


@router.post("/api/assembly/hook")
async def assembly_hook(request: Request) -> Response:
    """AssemblyAI transcript-status webhook (app/transcribe.py registers it per
    job). Not a Twilio hook — authenticated by the static X-CRM-Token header the
    job creation supplied, cookie-exempt via main.py _OPEN_PREFIX."""
    if not hmac.compare_digest(request.headers.get("X-CRM-Token", ""), transcribe.webhook_token()):
        raise HTTPException(403, "bad token")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "bad payload")
    transcribe.handle_webhook_bg(str(body.get("transcript_id") or ""), str(body.get("status") or ""))
    return Response(status_code=204)


_RINGBACK_WAV: bytes | None = None


def _ringback_wav() -> bytes:
    """US ringback tone (440+480 Hz, 2s on / 4s off), generated once. Twilio loops
    the waitUrl audio while the agent's leg waits for the lead to answer, restoring
    the ring feedback a direct <Dial> used to provide."""
    global _RINGBACK_WAV
    if _RINGBACK_WAV is None:
        import io
        import math
        import struct
        import wave

        rate = 8000
        frames = bytearray()
        for i in range(rate * 6):
            t = i / rate
            if t < 2.0:
                v = 0.35 * (math.sin(2 * math.pi * 440 * t) + math.sin(2 * math.pi * 480 * t)) / 2
            else:
                v = 0.0
            frames += struct.pack("<h", int(v * 32767))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(frames))
        _RINGBACK_WAV = buf.getvalue()
    return _RINGBACK_WAV


@router.get("/api/twilio/hooks/ringback")
@router.post("/api/twilio/hooks/ringback")
async def hooks_ringback() -> Response:
    return Response(content=_ringback_wav(), media_type="audio/wav")


@router.post("/api/twilio/hooks/sms-status")
async def hooks_sms_status(request: Request) -> Response:
    """Delivery receipts for first-party outbound SMS -> crm.outbound_sms.status."""
    form = await _verified_form(request)
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                "UPDATE crm.outbound_sms SET status=$2, error_code=$3, updated_at=now() WHERE message_sid=$1",
                form.get("MessageSid"), form.get("MessageStatus"), form.get("ErrorCode"),
            )
    except Exception:  # noqa: BLE001
        pass
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Status + recording callbacks → crm.call_logs
# ---------------------------------------------------------------------------

@router.post("/api/twilio/hooks/status")
async def hooks_status(request: Request) -> Response:
    form = await _verified_form(request)
    await _log_call(
        form.get("CallSid", ""),
        parent_sid=form.get("ParentCallSid"),
        direction=form.get("Direction"),
        from_phone=form.get("From"),
        to_phone=form.get("To"),
        status=form.get("CallStatus"),
        duration_secs=_int(form.get("CallDuration")),
        answered_by=form.get("AnsweredBy"),
    )
    # mirror finished PSTN legs into Podio Communications (agent browser legs are
    # client-originated — those never represent the customer-facing call)
    if form.get("CallStatus") in _TERMINAL and not (form.get("From") or "").startswith("client:"):
        podio_comms.log_call_bg(form.get("CallSid", ""))
    return Response(status_code=204)


@router.post("/api/twilio/hooks/recording")
async def hooks_recording(request: Request) -> Response:
    form = await _verified_form(request)
    sid = form.get("CallSid", "")
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                """
                UPDATE crm.call_logs
                   SET recording_sid = $2, recording_url = $3,
                       recording_duration = $4, updated_at = now()
                 WHERE call_sid = $1 OR parent_sid = $1
                """,
                sid, form.get("RecordingSid"), form.get("RecordingUrl"),
                _int(form.get("RecordingDuration")),
            )
    except Exception:  # noqa: BLE001
        pass
    # recording is ready -> transcribe + AI notes (gated, fire-and-forget)
    transcribe.maybe_transcribe_bg(form.get("RecordingSid", ""))
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Inbound voice: simul-ring the agents' browser Devices (+ optional PSTN
# forwards) → voicemail. The routing logic smrtPhone's closed applet set could
# never host — this is why the CRM owns the numbers now.
# ---------------------------------------------------------------------------

@router.post("/api/twilio/hooks/inbound")
async def hooks_inbound(request: Request) -> Response:
    form = await _verified_form(request)
    s = get_settings()
    await _log_call(
        form.get("CallSid", ""), direction="inbound",
        from_phone=form.get("From"), to_phone=form.get("To"), status="ringing",
    )
    targets: list[dict] = []
    ring_secs = s.twilio_inbound_ring_secs
    ring_numbers = s.twilio_inbound_ring or ""
    record = bool(s.twilio_record_calls)  # same admin toggle as outbound recording
    try:
        async with pool().acquire() as conn:
            cfg = await phone_settings.get_cached(conn)
            ring_secs = int(cfg.get("inbound_ring_secs") or ring_secs)
            ring_numbers = str(cfg.get("inbound_ring_numbers") or "")
            record = bool(cfg.get("record_calls"))
            # every team member rings unless they opted out on the admin Users page;
            # agent_phone_prefs rows with inbound_ring on ring too, so people outside
            # the Podio roster (added via PUT /api/admin/users/{email}) are reachable
            rows = await conn.fetch(
                """
                SELECT tm.email FROM crm.team_members tm
                LEFT JOIN crm.agent_phone_prefs p ON lower(p.email) = lower(tm.email)
                WHERE tm.email IS NOT NULL AND tm.email <> ''
                  AND COALESCE(p.inbound_ring, true)
                UNION
                SELECT p.email FROM crm.agent_phone_prefs p
                WHERE p.inbound_ring AND p.email IS NOT NULL AND p.email <> ''
                """
            )
        seen: set[str] = set()
        for r in rows:
            ident = tw.identity_for_email(r["email"])
            if ident and ident not in seen:  # both sources can name the same person
                seen.add(ident)
                targets.append({"client": ident})
    except Exception:  # noqa: BLE001
        pass
    for n in ring_numbers.split(","):
        if n.strip():
            targets.append({"number": n.strip()})
    if not targets:
        return _xml(tw.twiml(
            tw.verb_say("Please leave a message after the tone."),
            tw.verb_record_voicemail(tw.public_url("/api/twilio/hooks/inbound-vm"),
                                     transcribe_callback=tw.public_url("/api/twilio/hooks/inbound-vm-text")),
            tw.verb_hangup(),
        ))
    live_calls.upsert(live_calls.LiveCall(
        key=form.get("CallSid", ""), kind="inbound", conference=None,
        lead_phone=form.get("From"), caller_id=form.get("To"),
        direction="inbound", status="ringing",
    ))
    return _xml(tw.twiml(tw.verb_dial_targets(
        targets,
        form.get("To") or s.twilio_from or "",
        action=tw.public_url("/api/twilio/hooks/inbound-done"),
        timeout_secs=ring_secs,
        record=record,  # answered inbound calls flow into the transcription pipeline
        recording_callback=tw.public_url("/api/twilio/hooks/recording") if record else None,
    )))


@router.post("/api/twilio/hooks/inbound-done")
async def hooks_inbound_done(request: Request) -> Response:
    form = await _verified_form(request)
    live_calls.remove(form.get("CallSid", ""))
    if form.get("DialCallStatus") == "completed":  # an agent took it
        await _log_call(form.get("CallSid", ""), status="completed",
                        duration_secs=_int(form.get("DialCallDuration")), answered_by="agent")
        podio_comms.log_call_bg(form.get("CallSid", ""))
        return _xml(tw.twiml(tw.verb_hangup()))
    greeting = "We're sorry we missed your call. Please leave a message after the tone."
    try:
        async with pool().acquire() as conn:
            cfg = await phone_settings.get_cached(conn)
        greeting = str(cfg.get("inbound_vm_greeting") or greeting)
    except Exception:  # noqa: BLE001
        pass
    return _xml(tw.twiml(
        tw.verb_say(greeting),
        tw.verb_record_voicemail(tw.public_url("/api/twilio/hooks/inbound-vm"),
                                 transcribe_callback=tw.public_url("/api/twilio/hooks/inbound-vm-text")),
        tw.verb_hangup(),
    ))


@router.post("/api/twilio/hooks/inbound-vm")
async def hooks_inbound_vm(request: Request) -> Response:
    form = await _verified_form(request)
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO crm.inbound_voicemails
                    (call_sid, from_phone, to_phone, recording_sid, recording_url, duration_secs)
                VALUES ($1,$2,$3,$4,$5,$6)
                """,
                form.get("CallSid"), form.get("From"), form.get("To"),
                form.get("RecordingSid"), form.get("RecordingUrl"),
                _int(form.get("RecordingDuration")),
            )
    except Exception:  # noqa: BLE001
        pass
    # the VM row above is what _enrich_inbound reads — log only after it's committed
    await _log_call(form.get("CallSid", ""), status="completed",
                    duration_secs=_int(form.get("RecordingDuration")))
    podio_comms.log_call_bg(form.get("CallSid", ""))
    return _xml(tw.twiml(tw.verb_say("Thank you. Goodbye."), tw.verb_hangup()))


@router.post("/api/twilio/hooks/inbound-vm-text")
async def hooks_inbound_vm_text(request: Request) -> Response:
    form = await _verified_form(request)
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                "UPDATE crm.inbound_voicemails SET transcription=$2 WHERE recording_sid=$1",
                form.get("RecordingSid"), form.get("TranscriptionText"),
            )
    except Exception:  # noqa: BLE001
        pass
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Inbound SMS: persist-before-parse (an opt-out must never be lost), STOP →
# suppression, HELP → identification reply. Replaces the unauthenticated
# best-effort smrtPhone /api/sms/inbound parse with exact, signed fields.
# ---------------------------------------------------------------------------

@router.post("/api/twilio/hooks/sms")
async def hooks_sms(request: Request) -> Response:
    form = await _verified_form(request)
    frm = form.get("From") or ""
    body = form.get("Body") or ""
    tokens = {t.strip(".,!?:;()'\"").lower() for t in re.split(r"\s+", body) if t}
    matched_stop = bool(frm) and bool(compliance.STOP_WORDS & tokens)
    sms_id: int | None = None
    try:
        async with pool().acquire() as conn:
            sms_id = await conn.fetchval(
                "INSERT INTO crm.inbound_sms(from_phone, body, matched_stop, raw) "
                "VALUES($1,$2,$3,$4::jsonb) RETURNING id",
                compliance.last10(frm) or None, body, matched_stop, json.dumps(form),
            )
            if matched_stop:
                await compliance.add_suppression(conn, frm, "Inbound STOP (Twilio)", None)
    except Exception:  # noqa: BLE001 — Twilio should still get a valid response
        pass
    if sms_id:  # mirror the text into the Podio Communications app (gated)
        podio_comms.log_sms_bg("inbound", sms_id)
    if not matched_stop and (compliance.HELP_WORDS & tokens):
        return _xml(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?><Response><Message>"
            "360HomeOffers: we buy houses. Msg&amp;data rates may apply. Reply STOP to opt out."
            "</Message></Response>"
        )
    return _xml(tw.twiml())  # empty <Response/> — no auto-reply


# ---------------------------------------------------------------------------
# Signed public assets: VM clips Twilio <Play>s (fetched with no cookie)
# ---------------------------------------------------------------------------

@router.get("/api/twilio/hooks/vm-clip/{rec_id}")
async def hooks_vm_clip(rec_id: int, exp: str | None = None, sig: str | None = None) -> Response:
    if not tw.verify_signed_path(f"/api/twilio/hooks/vm-clip/{rec_id}", exp, sig):
        raise HTTPException(403, "bad or expired clip signature")
    async with pool().acquire() as conn:
        row = await conn.fetchrow("SELECT mime, audio FROM crm.vm_recordings WHERE id=$1", rec_id)
    if not row:
        raise HTTPException(404, "no such recording")
    return Response(content=bytes(row["audio"]), media_type=row["mime"])


@router.post("/api/twilio/hooks/transfer-twiml")
async def hooks_transfer_twiml(request: Request) -> Response:
    """TwiML for a blind transfer: the lead's live leg is redirected here and dials
    the target. Params are CRM-signed (sign_query) so they can't be forged."""
    params = dict(request.query_params)
    if not tw.verify_signed_query("/api/twilio/hooks/transfer-twiml", params):
        raise HTTPException(403, "bad or expired transfer signature")
    return _xml(tw.twiml(tw.verb_dial_number(
        params.get("to", ""), params.get("callerid", ""),
        status_callback=tw.public_url("/api/twilio/hooks/status"),
    )))


@router.post("/api/twilio/hooks/pd/vm-twiml/{rec_id}")
async def hooks_pd_vm_twiml(rec_id: int, exp: str | None = None, sig: str | None = None) -> Response:
    """TwiML for a manual mid-call VM drop (a live leg is redirected here)."""
    if not tw.verify_signed_path(f"/api/twilio/hooks/pd/vm-twiml/{rec_id}", exp, sig):
        raise HTTPException(403, "bad or expired signature")
    clip = tw.public_url(tw.sign_path(f"/api/twilio/hooks/vm-clip/{rec_id}"))
    return _xml(tw.twiml(tw.verb_pause(1), tw.verb_play(clip), tw.verb_hangup()))


# ---------------------------------------------------------------------------
# Power dialer webhooks (Twilio-called) — thin shims over app/twilio_dialer.py
# ---------------------------------------------------------------------------

@router.post("/api/twilio/hooks/pd/answer")
async def hooks_pd_answer(request: Request, session: str, lead: str) -> Response:
    form = await _verified_form(request)
    await _log_call(
        form.get("CallSid", ""), direction="outbound-pd",
        from_phone=form.get("From"), to_phone=form.get("To"),
        status="in-progress", answered_by=form.get("AnsweredBy"),
        podio_item_id=_int(lead),
    )
    body = await twilio_dialer.handle_answer(session, lead, form.get("CallSid", ""), form.get("AnsweredBy"))
    return _xml(body)


@router.post("/api/twilio/hooks/pd/status")
async def hooks_pd_status(request: Request, session: str, lead: str) -> Response:
    form = await _verified_form(request)
    await _log_call(
        form.get("CallSid", ""),
        direction="outbound-pd",
        from_phone=form.get("From"),
        to_phone=form.get("To"),
        status=form.get("CallStatus"),
        duration_secs=_int(form.get("CallDuration")),
        answered_by=form.get("AnsweredBy"),
        podio_item_id=_int(lead),
    )
    await twilio_dialer.handle_status(session, lead, form.get("CallSid", ""), form.get("CallStatus", ""))
    if form.get("CallStatus") in _TERMINAL:  # mirror the finished PD call into Podio
        podio_comms.log_call_bg(form.get("CallSid", ""))
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Agent-facing power dialer control API (cookie-gated by main.py middleware)
# ---------------------------------------------------------------------------

class PdLeadIn(BaseModel):
    lead_id: str
    phone: str
    name: str = ""
    state: str | None = None  # property state — the calling-window fallback tz


class PdStartIn(BaseModel):
    leads: list[PdLeadIn]
    lines: int | None = None
    caller_id: str | None = None
    vm_clip_id: int | None = None
    surplus_policy: str = "hangup"
    surplus_clip_id: int | None = None   # operator-busy message (separate from the VM drop)
    sms_template_id: int | None = None   # text-first: send this template, then dial
    sms_wait_secs: int = 60              # grace period between the text and the first dial


async def _require_playable_clip(clip_id: int, label: str) -> None:
    """The clip must be a format Twilio <Play> decodes (browser-recorded webm isn't)."""
    async with pool().acquire() as conn:
        mime = await conn.fetchval("SELECT mime FROM crm.vm_recordings WHERE id=$1", clip_id)
    if not mime:
        raise HTTPException(404, f"no such recording for {label}")
    if mime.split(";")[0].strip().lower() not in PLAYABLE_MIMES:
        raise HTTPException(
            400,
            f"{label} clip is {mime} — Twilio can only play MP3/WAV/AIFF. Upload one in Set "
            "Strategy (browser-recorded clips only work for the in-browser drop).",
        )


async def _pd_text_first(session_id: str, leads: list[twilio_dialer.Lead], template: str, agent: str | None) -> None:
    """Background text-first blast: one templated SMS per accepted lead, best-effort
    (an SMS failure — e.g. A2P not registered yet — must never stop the dialing)."""
    import asyncio

    from app import telephony

    sess = twilio_dialer.get_session(session_id)
    for lead in leads:
        first = (lead.name or "").split(" ")[0] or "there"
        msg = template.replace("{first_name}", first).replace("{name}", lead.name or first)
        if "stop" not in msg.lower():
            msg += " Reply STOP to opt out."
        try:
            await telephony.send_sms(lead.phone, msg, agent=agent)
            if sess:
                sess.log(f"texted {lead.name or lead.phone}")
        except telephony.TelephonyError as e:
            if sess:
                sess.log(f"SMS to {lead.name or lead.phone} failed: {str(e)[:120]}")
        await asyncio.sleep(0.4)


@router.post("/api/twilio/pd/start")
async def pd_start(body: PdStartIn, request: Request) -> dict:
    s = get_settings()
    if not tw.voice_ready():
        raise HTTPException(503, "Twilio is not configured — set the TWILIO_* keys (see scripts/twilio_provision.py)")
    try:
        caller = await tw.allowed_caller_id(body.caller_id)
    except tw.TwilioError as e:
        raise HTTPException(400, str(e))

    if body.vm_clip_id is not None:
        await _require_playable_clip(body.vm_clip_id, "VM drop")
    if body.surplus_clip_id is not None:
        await _require_playable_clip(body.surplus_clip_id, "operator-busy")

    sms_template: str | None = None
    if body.sms_template_id is not None:
        async with pool().acquire() as conn:
            sms_template = await conn.fetchval(
                "SELECT body FROM crm.sms_templates WHERE id=$1 AND enabled", body.sms_template_id
            )
        if not sms_template:
            raise HTTPException(404, "no such SMS template (or it's disabled)")

    # Per-lead compliance gate at start time, same as /api/powerdialer/run did.
    accepted: list[twilio_dialer.Lead] = []
    excluded: list[dict] = []
    async with pool().acquire() as conn:
        supp = await compliance.suppressed_set(conn)
    for lead in body.leads:
        if compliance.test_blocked(lead.phone):
            excluded.append({"lead_id": lead.lead_id, "reasons": [_TEST_REASON]})
            continue
        verdict = compliance.evaluate([lead.phone], lead.state, supp)
        if not verdict["callable"]:
            excluded.append({"lead_id": lead.lead_id, "reasons": verdict["reasons"]})
            continue
        accepted.append(twilio_dialer.Lead(lead_id=lead.lead_id, phone=lead.phone, name=lead.name))
    if not accepted:
        raise HTTPException(409, "no callable leads (all blocked by the compliance gate)")

    user = auth.verify_jwt(request.cookies.get("crm_session")) or {}
    try:
        async with pool().acquire() as conn:
            cfg = await phone_settings.get_cached(conn)
    except Exception:  # noqa: BLE001
        cfg = {}
    sess = twilio_dialer.start_session(
        agent_identity=tw.identity_for(user),
        caller_id=caller,
        leads=accepted,
        lines=body.lines or int(cfg.get("pd_lines") or s.twilio_pd_lines),
        vm_clip_id=body.vm_clip_id,
        surplus_policy=body.surplus_policy or str(cfg.get("pd_surplus_policy") or "hangup"),
        surplus_clip_id=body.surplus_clip_id,
        dial_delay_secs=max(0, min(600, body.sms_wait_secs)) if sms_template else 0,
    )
    if sms_template:
        import asyncio

        asyncio.get_running_loop().create_task(
            _pd_text_first(sess.id, accepted, sms_template, user.get("name"))
        )
    return {
        "ok": True,
        "session_id": sess.id,
        "conference": twilio_dialer.conference_name(sess.id),
        "accepted": len(accepted),
        "excluded": excluded,
        # the browser Device.connect()s with exactly these params to join the session
        "connect_params": {"Mode": "pd", "Session": sess.id},
    }


@router.get("/api/twilio/pd/{session_id}/state")
async def pd_state(session_id: str) -> dict:
    sess = twilio_dialer.get_session(session_id)
    if not sess:
        raise HTTPException(404, "no such session")
    return twilio_dialer.snapshot(sess)


@router.post("/api/twilio/pd/{session_id}/stop")
async def pd_stop(session_id: str) -> dict:
    sess = await twilio_dialer.stop_session(session_id)
    if not sess:
        raise HTTPException(404, "no such session")
    return {"ok": True, "state": sess.state}


class PdLineIn(BaseModel):
    call_sid: str


@router.post("/api/twilio/pd/{session_id}/line/vm")
async def pd_line_vm(session_id: str, body: PdLineIn) -> dict:
    ok = await twilio_dialer.drop_vm_on_leg(session_id, body.call_sid)
    if not ok:
        raise HTTPException(409, "no session or no VM clip armed for it")
    return {"ok": True}


@router.post("/api/twilio/pd/{session_id}/line/hangup")
async def pd_line_hangup(session_id: str, body: PdLineIn) -> dict:
    try:
        await twilio_dialer.hangup_leg(session_id, body.call_sid)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Small agent-facing reads
# ---------------------------------------------------------------------------

@router.get("/api/twilio/numbers")
async def twilio_numbers() -> dict:
    """The account's number inventory — the outbound caller-ID picker."""
    if not tw.rest_configured():
        raise HTTPException(503, "Twilio is not configured")
    try:
        return {"numbers": await tw.incoming_numbers()}
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))


@router.get("/api/twilio/voicemails")
async def twilio_voicemails(limit: int = 50) -> dict:
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, call_sid, from_phone, to_phone, recording_url,
                   duration_secs, transcription, created_at
              FROM crm.inbound_voicemails
             ORDER BY created_at DESC LIMIT $1
            """,
            min(limit, 200),
        )
    return {"voicemails": [dict(r) for r in rows]}
