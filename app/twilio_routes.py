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

import asyncio
import hmac
import logging
import re
import time

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from app import auth, compliance, handoff, live_calls, phone_settings, podio_comms, presence, transcribe, twilio_dialer, twilio_telephony as tw
from app import inbound_rules
from app.config import get_settings
from app.db import pool

log = logging.getLogger("crm.twilio_routes")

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
    pd_outcome: str | None = None,
    agent_email: str | None = None,
    transferred_by: str | None = None,
    transferred_to: str | None = None,
    transfer_outcome: str | None = None,
) -> None:
    """Upsert the CRM's own first-party call record (crm.call_logs). COALESCE keeps
    earlier-known values when later callbacks omit them.

    Attribution: `agent_email` (lowercased) is the stable key and belongs on every
    leg we can attribute; `agent` (display name) goes ONLY on the customer-facing
    leg — the one row per call the dashboards count (app/team.py groups by it).
    Setting it on browser/helper legs too would double-count dials."""
    if not call_sid:
        return
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO crm.call_logs
                    (call_sid, parent_sid, direction, from_phone, to_phone, status,
                     duration_secs, answered_by, agent, podio_item_id, pd_outcome,
                     agent_email, transferred_by, transferred_to, transfer_outcome,
                     transferred_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,
                        CASE WHEN $14::text IS NOT NULL THEN now() END)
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
                    pd_outcome    = COALESCE(EXCLUDED.pd_outcome, crm.call_logs.pd_outcome),
                    agent_email   = COALESCE(EXCLUDED.agent_email, crm.call_logs.agent_email),
                    transferred_by   = COALESCE(EXCLUDED.transferred_by, crm.call_logs.transferred_by),
                    transferred_to   = COALESCE(EXCLUDED.transferred_to, crm.call_logs.transferred_to),
                    transfer_outcome = COALESCE(EXCLUDED.transfer_outcome, crm.call_logs.transfer_outcome),
                    transferred_at   = COALESCE(EXCLUDED.transferred_at, crm.call_logs.transferred_at),
                    updated_at    = now()
                """,
                call_sid, parent_sid, direction, from_phone, to_phone, status,
                duration_secs, answered_by, agent, podio_item_id, pd_outcome,
                (agent_email or "").strip().lower() or None,
                transferred_by, transferred_to, transfer_outcome,
            )
    except Exception:  # noqa: BLE001 — logging must never break a live call
        # ...but never silently: a lost row is a lost CDR (and a miscounted attempt)
        log.exception("call_logs upsert failed (call_sid=%s status=%s)", call_sid, status)


def _int(v: str | None) -> int | None:
    try:
        return int(v) if v not in (None, "") else None
    except ValueError:
        return None


# Twilio Client identity -> (display name, lowercased email). Webhooks only ever
# see the identity (`client:agent_jdoe`); call_logs wants the person.
_agent_dir: dict[str, tuple[str | None, str]] = {}
_agent_dir_at = 0.0
_AGENT_DIR_TTL = 300.0


async def _load_agent_dir() -> dict[str, tuple[str | None, str]]:
    out: dict[str, tuple[str | None, str]] = {}
    async with pool().acquire() as conn:
        # employees first, team_members last: the dashboard roster (team_members)
        # names win, because app/team.py readers match on that display name
        for sql in (
            "SELECT name, email FROM employees WHERE COALESCE(email,'') <> ''",
            "SELECT name, email FROM crm.team_members WHERE COALESCE(email,'') <> ''",
        ):
            try:
                rows = await conn.fetch(sql)
            except Exception:  # noqa: BLE001 — one roster missing must not hide the other
                log.exception("agent directory query failed")
                continue
            for r in rows:
                ident = tw.identity_for_email(r["email"])
                if ident:
                    out[ident] = ((r["name"] or "").strip() or None, r["email"].strip().lower())
    return out


async def agent_ref(identity: str | None) -> tuple[str | None, str | None]:
    """(display name, email) for a Twilio Client identity; (None, None) when it
    can't be resolved. Cached roster lookup, presence as the DB-less fallback."""
    global _agent_dir, _agent_dir_at
    ident = (identity or "").removeprefix("client:").strip()
    if not ident:
        return None, None
    age = time.time() - _agent_dir_at
    if age > _AGENT_DIR_TTL or (ident not in _agent_dir and age > 30):
        _agent_dir_at = time.time()  # also rate-limits retries when the DB is down
        try:
            _agent_dir = await _load_agent_dir() or _agent_dir
        except Exception:  # noqa: BLE001 — attribution must never break a live call
            pass
    if ident in _agent_dir:
        return _agent_dir[ident]
    for email, p in presence.snapshot().items():
        if tw.identity_for_email(email) == ident:
            return (p.get("name") or None), email.strip().lower()
    return None, None


def owns_call(rows: list, user: dict) -> bool:
    """May `user` write to the call whose crm.call_logs family rows (each with
    `agent`, `agent_email`) are `rows`? The agent on the call only — admin
    override is the caller's job. Rows nobody is attributed to yet (webhook not
    in, legacy rows) are claimable: the first writer becomes the owner."""
    email = str(user.get("email") or "").strip().lower()
    name = str(user.get("name") or "").strip().lower()
    ident = tw.identity_for(user) if (email or user.get("employee_id")) else ""
    owners: set[str] = set()
    for r in rows:
        for v in (r["agent"], r["agent_email"]):
            if v and str(v).strip():
                owners.add(str(v).strip().lower())
        # the row holds the ROSTER's email/name, the session the LOGIN's: the same
        # person under another domain (same local part) is the same Twilio identity
        stored_ident = tw.identity_for_email(str(r["agent_email"] or "").strip())
        if stored_ident:
            owners.add(stored_ident.lower())
    if not owners:
        return True
    return any(k and k.lower() in owners for k in (email, name, ident))


async def require_call_owner(conn, call_sid: str, user: dict, *, admin: bool = False) -> None:
    """403 unless `user` is the agent on this call (any leg of its family) or an
    admin. Guards the post-call notes/disposition write (main.call_log)."""
    if admin:
        return
    rows = await conn.fetch(
        """
        SELECT agent, agent_email FROM crm.call_logs
         WHERE call_sid = $1 OR parent_sid = $1
            OR call_sid = (SELECT parent_sid FROM crm.call_logs WHERE call_sid = $1)
        """,
        call_sid,
    )
    if not owns_call(rows, user):
        raise HTTPException(403, "that call belongs to another agent")


# Twilio call lifecycle statuses after which a call is over (podio_comms mirrors on these)
_TERMINAL = ("completed", "busy", "failed", "no-answer", "canceled")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

async def _cfg() -> dict:
    """Effective phone settings; code defaults if the DB is unreachable."""
    try:
        async with pool().acquire() as conn:
            return await phone_settings.get_cached(conn)
    except Exception:  # noqa: BLE001
        log.exception("phone settings read failed — using defaults")
        return phone_settings._defaults()


async def _request_user(request: Request) -> dict:
    """JWT for identity, DB for authorization (is_manager inside a days-old JWT can
    be stale — same rule as main._session_user)."""
    user = auth.verify_jwt(request.cookies.get("crm_session"))
    if not user:
        return {}
    try:
        async with pool().acquire() as conn:
            fresh = await auth.map_employee(conn, user.get("podio_user_id"), user.get("email"), user.get("name"))
        if fresh:
            return fresh
    except Exception:  # noqa: BLE001
        pass
    return user


async def _require_pd_owner(request: Request, session_id: str) -> twilio_dialer.PDSession:
    """A PD session is controlled by the agent who started it (or a manager) —
    never by any logged-in user who learns its id."""
    sess = twilio_dialer.get_session(session_id)
    if not sess:
        raise HTTPException(404, "no such session")
    user = await _request_user(request)
    token_user = auth.verify_jwt(request.cookies.get("crm_session")) or {}
    # pd_start derives the identity from the JWT payload; accept either source so
    # a fresh DB row with a different email/employee_id can't lock the owner out
    mine = sess.agent_identity in {tw.identity_for(user), tw.identity_for(token_user)}
    if not (user.get("is_manager") or mine):
        raise HTTPException(403, "not your dialer session")
    return sess


async def compliance_gate(phone: str, state: str | None) -> list[str]:
    """Per-dial hard gate shared by manual and PD dialing: test allowlist, DNC,
    calling window (all zones + state rules), state per-day attempt caps.
    Returns block reasons ([] = callable). Raises if the DB is unreachable —
    callers treat that as BLOCKED (a compliance check that can't run fails closed)."""
    if compliance.test_blocked(phone):
        return [_TEST_REASON]
    async with pool().acquire() as conn:
        verdict = await compliance.gate(conn, phone, state)
    return [] if verdict["callable"] else list(verdict["reasons"])


async def _pd_gate(lead: twilio_dialer.Lead) -> list[str]:
    return await compliance_gate(lead.phone, lead.state)


async def _pd_persist(data: dict) -> None:
    import json

    async with pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO crm.pd_sessions(id, state, data, updated_at) VALUES ($1, $2, $3::jsonb, now())
            ON CONFLICT (id) DO UPDATE SET state = EXCLUDED.state, data = EXCLUDED.data, updated_at = now()
            """,
            data["id"], data["state"], json.dumps(data, default=str),
        )


async def pd_startup() -> None:
    """Wire the engine's hooks and restore sessions a restart interrupted."""
    import json

    twilio_dialer.gate = _pd_gate
    twilio_dialer.persist = _pd_persist
    cfg = await _cfg()
    twilio_dialer.company_name = str(cfg.get("company_name") or twilio_dialer.company_name)
    try:
        async with pool().acquire() as conn:
            await conn.execute("DELETE FROM crm.pd_sessions WHERE updated_at < now() - interval '2 days'")
            rows = await conn.fetch(
                "SELECT data FROM crm.pd_sessions WHERE state NOT IN ('done') "
                "AND updated_at > now() - interval '6 hours'"
            )
    except Exception:  # noqa: BLE001
        log.exception("PD session restore query failed")
        return
    for r in rows:
        try:
            data = r["data"] if isinstance(r["data"], dict) else json.loads(r["data"])
            sess = twilio_dialer.restore(data)
            log.info("restored PD session %s (state=%s)", sess.id, sess.state)
            asyncio.get_running_loop().create_task(twilio_dialer.recover(sess))
        except Exception:  # noqa: BLE001
            log.exception("PD session restore failed")


async def pd_shutdown() -> None:
    """Flush every live session's snapshot synchronously before the process exits."""
    for sess in twilio_dialer.all_sessions():
        if sess.state != "done" or time.time() - sess.updated_at < 60:
            try:
                await _pd_persist(twilio_dialer.serialize(sess))
            except Exception:  # noqa: BLE001
                log.exception("PD session flush failed (%s)", sess.id)


async def _abandon_history_30d() -> tuple[int, int]:
    """(bridged, abandoned) power-dialer answers over the trailing 30 days — the
    FCC 64.1200(a)(7) measurement window. Treats the whole account as one campaign
    (conservative)."""
    try:
        async with pool().acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT count(*) FILTER (WHERE pd_outcome = 'bridged')   AS bridged,
                       count(*) FILTER (WHERE pd_outcome = 'abandoned') AS abandoned
                  FROM crm.call_logs
                 WHERE pd_outcome IS NOT NULL AND created_at > now() - interval '30 days'
                """
            )
        return int(row["bridged"] or 0), int(row["abandoned"] or 0)
    except Exception:  # noqa: BLE001
        log.exception("30-day abandonment history query failed")
        return 0, 0


def _notice_twiml(cfg: dict) -> str:
    return tw.verb_say(str(cfg.get("recording_notice_text") or "This call may be recorded."))


ANNOUNCE_DELAY_SECS = 1.5  # let the joining leg actually enter the conference


async def _announce_recording(conf_name: str) -> bool:
    """Play the recording notice to everyone in a conference. True only when
    Twilio accepted the announce — callers that record on the back of it must
    not record otherwise."""
    try:
        await asyncio.sleep(ANNOUNCE_DELAY_SECS)
        conf = await tw.conference_by_name(conf_name)
        if not conf:
            log.warning("recording notice not announced: conference %s is not live", conf_name)
            return False
        await tw.announce_conference(conf["sid"], tw.public_url("/api/twilio/hooks/rec-notice"))
        return True
    except Exception:  # noqa: BLE001
        log.exception("recording notice announce failed (%s)", conf_name)
        return False


def _announce_recording_bg(conf_name: str) -> None:
    """Play the recording notice to everyone in a conference without delaying the
    connect (PD lift-outs / pass-offs that start recording mid-call)."""
    asyncio.get_running_loop().create_task(_announce_recording(conf_name))


async def _pd_notice_then_record(session_id: str, call_sid: str) -> bool:
    """Power-dialer bridge with the consent notice ON: announce the notice into
    the bridge and start recording the lead's leg ONLY once that announce went
    through (all-party-consent states — FL — need the notice before the tape).
    A failed announce means the call is NOT recorded. True when recording started."""
    if not await _announce_recording(twilio_dialer.conference_name(session_id)):
        log.warning("PD call %s is NOT being recorded: the recording notice could not be announced", call_sid)
        return False
    sess = twilio_dialer.get_session(session_id)
    leg = sess.legs.get(call_sid) if sess else None
    if not leg or leg.phase != "bridged" or twilio_dialer.is_machine_leg(call_sid):
        return False  # already over, lifted out, or re-classified as a machine meanwhile
    try:
        await tw.start_call_recording(call_sid, tw.public_url(f"/api/twilio/hooks/recording?leg={call_sid}"))
    except Exception:  # noqa: BLE001 — recording must never break the live call
        log.warning("PD call %s is NOT being recorded: starting the recording failed", call_sid, exc_info=True)
        return False
    leg.rec_api = True
    if leg.phase != "bridged":  # it moved on while Twilio was answering us
        await twilio_dialer.stop_leg_recording(sess, call_sid)
        return False
    return True


def _pd_notice_then_record_bg(session_id: str, call_sid: str) -> None:
    asyncio.get_running_loop().create_task(_pd_notice_then_record(session_id, call_sid))


@router.post("/api/twilio/hooks/rec-notice")
async def hooks_rec_notice(request: Request) -> Response:
    """Conference AnnounceUrl: the recording notice."""
    await _verified_form(request)
    return _xml(tw.twiml(_notice_twiml(await _cfg())))


# ---------------------------------------------------------------------------
# TwiML app entry: every browser Device.connect() lands here
# ---------------------------------------------------------------------------

@router.post("/api/twilio/hooks/voice")
async def hooks_voice(request: Request) -> Response:
    form = await _verified_form(request)
    s = get_settings()

    # Power dialer: the agent's leg parks in the session conference. Their leg
    # ends the conference on exit, and the conference status callback (attached
    # here — the agent's leg creates the conference, so its attributes stick)
    # trips the engine's dead-man switch when that leg vanishes: dialing pauses,
    # in-flight legs are canceled, and the session auto-stops unless the agent
    # rejoins within the grace window.
    # No `record` here on purpose: a conference-level recording would be ONE file
    # for the whole session (every seller, plus the waits between them) reported
    # with a ConferenceSid no call_logs row matches. Recording is per answered
    # lead leg instead — twilio_dialer.handle_answer.
    if form.get("Mode") == "pd":
        session_id = form.get("Session") or ""
        sess = await twilio_dialer.agent_joined(session_id, form.get("CallSid"))
        if not sess:
            return _xml(tw.twiml(tw.verb_say("Unknown dialer session."), tw.verb_hangup()))
        return _xml(tw.twiml(
            tw.verb_conference(twilio_dialer.conference_name(session_id),
                               start_on_enter=True, end_on_exit=True,
                               status_callback=tw.public_url(f"/api/twilio/hooks/pd/conf-status?session={session_id}"))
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

    # Pass-off hop: the operator's Device joins a handoff-* conference (a PD call
    # lifted out of its session). CRM-signed params, same trust model as coach.
    if form.get("Mode") == "handoff":
        params = {k: form.get(k, "") for k in ("Conf", "exp", "sig")}
        if not tw.verify_signed_query("handoff", params):
            return _xml(tw.twiml(tw.verb_say("Pass off authorization failed."), tw.verb_hangup()))
        conf = params["Conf"]
        sid = form.get("CallSid", "")
        handoff.operator_joined(conf, sid)
        ident = (form.get("From") or "").removeprefix("client:")
        # helper leg: agent_email only (`agent` stays on the call's primary row)
        await _log_call(sid, direction="handoff-agent", status="in-progress",
                        agent_email=(await agent_ref(ident))[1])
        cfg = await _cfg()
        record = bool(cfg.get("record_calls"))
        if record and cfg.get("recording_notice"):
            # a PD seller lifted into a pass-off had NOT been recorded until now
            _announce_recording_bg(conf)
        return _xml(tw.twiml(tw.verb_conference(
            conf,
            start_on_enter=True,   # the seller is parked on hold music waiting for us
            end_on_exit=True,      # leaving without the Leave button still ends cleanly
            beep=False,
            record="record-from-start" if record else None,
            recording_callback=tw.public_url(f"/api/twilio/hooks/manual-recording?agent={sid}") if record else None,
        )))

    # Manual click-to-dial. The agent's leg parks in a per-call conference on a
    # ringback loop and the lead's leg is REST-originated into it — same machinery
    # as the power dialer. A plain <Dial> bridge would be simpler, but a conference
    # is the only thing a monitoring coach leg can join, and the user chose to make
    # every call monitorable.
    to = form.get("To")
    if to:
        # The browser is NOT the trust boundary — re-run the FULL gate here (DNC,
        # calling window, state rules, per-day caps) even though /api/dialer/token
        # already ran it: connect params are client-controlled. Fails CLOSED — a
        # compliance check that can't run must not let the call through.
        try:
            reasons = await compliance_gate(to, form.get("LeadState") or None)
        except Exception:  # noqa: BLE001
            log.exception("manual-dial compliance gate failed — blocking the call")
            reasons = ["the compliance check is unavailable"]
        if reasons:
            return _xml(tw.twiml(tw.verb_say("Blocked. " + "; ".join(reasons)), tw.verb_hangup()))
        try:
            caller = await tw.allowed_caller_id(form.get("CallerId"))
        except tw.TwilioError:
            return _xml(tw.twiml(tw.verb_say("That caller I D is not owned by this account."), tw.verb_hangup()))
        cfg = await _cfg()
        agent_sid = form.get("CallSid", "")
        ident = (form.get("From") or "").removeprefix("client:")
        conf = f"call-{agent_sid}"
        # Attribution: agent_email on both legs; `agent` (display name — the raw
        # identity only when the roster can't resolve it) on the LEAD leg alone.
        # That is the row dashboards count: one per dial, and its duration is real
        # talk time (the browser leg's also includes the ringing).
        agent_name, agent_email = await agent_ref(ident)
        await _log_call(
            agent_sid, direction="outbound-client",
            from_phone=caller, to_phone=tw.normalize_e164(to), status="in-progress",
            agent_email=agent_email, podio_item_id=_int(form.get("PodioItemId")),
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
                agent=agent_name or ident or None, agent_email=agent_email,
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
    disconnect (-> post-call card) when the lead hangs up first.

    The agent may have hung up while it rang (the REST-originated lead leg is NOT
    a child of the agent's leg, so nothing tore it down). Bridging then would put
    the seller alone in a silent conference — an abandoned call — so verify the
    agent is still there first."""
    form = await _verified_form(request)
    conf = f"call-{agent}"
    entry = live_calls.get(conf)
    agent_alive = entry is not None and not getattr(entry, "agent_gone", False)
    if agent_alive:
        try:
            call = await tw.fetch_call(agent)
            agent_alive = call.get("status") in ("in-progress", "ringing", "queued")
        except tw.TwilioError:
            pass  # can't tell — bridge (the conference still ends if they're gone)
    if not agent_alive:
        live_calls.remove(conf)
        await _log_call(form.get("CallSid", ""), parent_sid=agent, status="completed",
                        answered_by=form.get("AnsweredBy"))
        log.warning("manual call %s answered after the agent left — not bridged", form.get("CallSid"))
        return _xml(tw.twiml(
            tw.verb_say("Sorry, we were just trying to reach you about your property. "
                        "We'll try you again soon. Goodbye."),
            tw.verb_hangup(),
        ))
    live_calls.update(conf, status="live", lead_call_sid=form.get("CallSid"), answered_at=time.time())
    await _log_call(form.get("CallSid", ""), parent_sid=agent, status="in-progress",
                    answered_by=form.get("AnsweredBy"))
    cfg = await _cfg()
    notice = _notice_twiml(cfg) if cfg.get("record_calls") and cfg.get("recording_notice") else ""
    return _xml(tw.twiml(notice, tw.verb_conference(conf, start_on_enter=True, end_on_exit=True, beep=False)))


async def cancel_manual_lead_leg(agent_sid: str) -> str | None:
    """The agent's leg of a manual call ended: if the seller's leg hasn't been
    bridged yet, cancel it so it stops ringing. Returns the canceled sid."""
    conf = f"call-{agent_sid}"
    entry = live_calls.get(conf)
    if not entry:
        return None
    entry.agent_gone = True  # manual-answer must not bridge into the empty room
    if entry.status == "live" or not entry.lead_call_sid:
        return None  # bridged: the conference (endConferenceOnExit) tears it down
    try:
        await tw.hangup_call(entry.lead_call_sid)
    except tw.TwilioError:
        pass
    return entry.lead_call_sid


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
        handoff.on_call_ended(form.get("CallSid", ""))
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


async def _attach_recording(sid: str, form: dict, *, family: bool = False) -> None:
    """Land a finished recording on the crm.call_logs row for `sid` (family=True:
    that row and its child legs).

    A row keeps the FIRST recording it was given: a call that is recorded in more
    than one piece (a power-dialer call lifted into a pass-off/transfer
    conference, an inbound bridge upgraded to a conference) used to have the
    earlier piece silently overwritten. Later pieces — and recordings whose row
    doesn't exist — get their own `recording-segment` row keyed by the
    RecordingSid, linked through parent_sid, with no phone/agent columns so they
    are never counted as a dial or an attempt."""
    rec = form.get("RecordingSid") or ""
    if not sid or not rec:
        return
    args = (sid, rec, form.get("RecordingUrl"), _int(form.get("RecordingDuration")))
    where = "(call_sid = $1 OR parent_sid = $1)" if family else "call_sid = $1"
    try:
        async with pool().acquire() as conn:
            done = await conn.execute(
                f"""
                UPDATE crm.call_logs
                   SET recording_sid = $2, recording_url = $3,
                       recording_duration = $4, updated_at = now()
                 WHERE {where} AND (recording_sid IS NULL OR recording_sid = $2)
                """,
                *args,
            )
            if str(done).split()[-1] == "0":
                await conn.execute(
                    """
                    INSERT INTO crm.call_logs
                        (call_sid, parent_sid, direction, status, recording_sid,
                         recording_url, recording_duration, podio_item_id, agent_email)
                    SELECT $2, $1, 'recording-segment', 'completed', $2, $3, $4,
                           (SELECT podio_item_id FROM crm.call_logs WHERE call_sid = $1),
                           (SELECT agent_email FROM crm.call_logs WHERE call_sid = $1)
                    ON CONFLICT (call_sid) DO UPDATE SET
                        recording_url = EXCLUDED.recording_url,
                        recording_duration = EXCLUDED.recording_duration,
                        updated_at = now()
                    """,
                    *args,
                )
    except Exception:  # noqa: BLE001 — never 500 a webhook, but never lose it silently
        log.exception("recording attach failed (sid=%s recording=%s)", sid, rec)


@router.post("/api/twilio/hooks/manual-recording")
async def hooks_manual_recording(request: Request, agent: str) -> Response:
    """Conference recordings carry a ConferenceSid, not a CallSid — the agent-leg
    sid rides in the URL instead so the recording lands on the right call_logs row."""
    form = await _verified_form(request)
    await _attach_recording(agent, form)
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
        r = await http.get(url, auth=tw._auth(), follow_redirects=True)  # API key OR auth token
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

async def attribute_inbound(parent_sid: str) -> str | None:
    """Stamp a finished inbound call with the agent who answered it. The simul-ring
    <Dial> knows who won but its action callback doesn't say, so read the child
    legs: the one browser leg that completed with talk time is the answerer.
    Returns the agent's email (or identity) when one was found."""
    if not parent_sid:
        return None
    try:
        kids = await tw.child_calls(parent_sid)
    except tw.TwilioError:
        return None
    for k in kids:
        to = str(k.get("to") or "")
        if to.startswith("client:") and k.get("status") == "completed" and (_int(str(k.get("duration") or "")) or 0) > 0:
            ident = to.removeprefix("client:")
            name, email = await agent_ref(ident)
            await _log_call(parent_sid, agent=name or ident, agent_email=email)
            return email or ident
    return None


def _attribute_inbound_bg(parent_sid: str) -> None:
    async def run() -> None:
        try:
            await attribute_inbound(parent_sid)
        except Exception:  # noqa: BLE001
            log.exception("inbound attribution failed (%s)", parent_sid)
    asyncio.get_running_loop().create_task(run())


MISSED_CHECK_DELAY_SECS = 1.0  # let the child legs' final state reach Twilio's API


async def _inbound_was_answered(parent_sid: str) -> bool:
    """Did anyone (a browser or a forward) actually talk to this inbound caller?
    Read off the <Dial> child legs — independent of our own action callback."""
    try:
        kids = await tw.child_calls(parent_sid)
    except tw.TwilioError:
        return False
    return any(
        k.get("status") in ("completed", "in-progress") and (_int(str(k.get("duration") or "")) or 0) > 0
        for k in kids
    )


def _missed_if_unanswered_bg(form: dict) -> None:
    """An INBOUND caller's call is over. Twilio does not promise to request the
    <Dial> action when the CALLER hangs up while our agents are still ringing —
    the call just ends (status no-answer) — so that missed call would never be
    recorded. If agents were rung and the action never reported back, record it
    here. Idempotent with the action path: one row per call sid (ON CONFLICT DO
    NOTHING), whichever gets there first."""
    sid = form.get("CallSid", "")
    if not sid or form.get("ParentCallSid"):
        return
    entry = live_calls.get(sid)
    ringing = entry is not None and entry.kind == "inbound"
    if not (inbound_rules.ring_pending(sid) or ringing):
        return  # the action already ran (it files answered/missed), or nobody was rung
    # an answered call upgraded to a conference (pass-off / transfer) never gets a
    # normal action callback either — it was answered, not missed
    upgraded = handoff.get(f"inb-{sid}") is not None or bool(entry and entry.conference)
    rang, owner = inbound_rules.pop_ring(sid)
    live_calls.remove(sid)
    if upgraded:
        return
    frm, to = form.get("From"), form.get("To")

    async def run() -> None:
        try:
            if MISSED_CHECK_DELAY_SECS:
                await asyncio.sleep(MISSED_CHECK_DELAY_SECS)
            if await _inbound_was_answered(sid):
                return  # answered; the status callback merely beat the action callback
            inbound_rules.record_missed_bg(sid, frm, to, "abandoned", rang=rang, assigned_to=owner)
        except Exception:  # noqa: BLE001
            log.exception("missed-call check failed (%s)", sid)

    asyncio.get_running_loop().create_task(run())


@router.post("/api/twilio/hooks/status")
async def hooks_status(request: Request) -> Response:
    form = await _verified_form(request)
    from_client = (form.get("From") or "").startswith("client:")
    await _log_call(
        form.get("CallSid", ""),
        parent_sid=form.get("ParentCallSid"),
        # Twilio reports every browser-placed leg as Direction=inbound (the Device
        # calls IN to the TwiML app). Writing that here turned the agent row of a
        # manual call from outbound-client into "inbound" — dashboards then counted
        # the dial as an inbound call. hooks_voice already set the real direction.
        direction=None if from_client else form.get("Direction"),
        from_phone=form.get("From"),
        to_phone=form.get("To"),
        status=form.get("CallStatus"),
        duration_secs=_int(form.get("CallDuration")),
        answered_by=form.get("AnsweredBy"),
    )
    if form.get("CallStatus") in _TERMINAL:
        if form.get("Direction") == "inbound" and not from_client:
            _attribute_inbound_bg(form.get("CallSid", ""))  # who answered it
            _missed_if_unanswered_bg(form)  # BEFORE on_call_ended forgets an upgrade
        handoff.on_call_ended(form.get("CallSid", ""))
        # the TwiML app's status callback: an agent's manual leg ended before the
        # seller answered -> stop the seller's phone ringing
        await cancel_manual_lead_leg(form.get("CallSid", ""))
        # mirror finished PSTN legs into Podio Communications (agent browser legs are
        # client-originated — those never represent the customer-facing call)
        if not (form.get("From") or "").startswith("client:"):
            podio_comms.log_call_bg(form.get("CallSid", ""))
    return Response(status_code=204)


@router.post("/api/twilio/hooks/recording")
async def hooks_recording(request: Request, leg: str | None = None) -> Response:
    """Recording-ready callback. `leg` (in the Twilio-signed URL) names the
    call_logs row outright — the power dialer passes the lead leg's sid, so the
    recording is matched whether Twilio reports a CallSid or (conference-scoped
    recordings) only a ConferenceSid. Without it, fall back to the CallSid."""
    form = await _verified_form(request)
    await _attach_recording(leg or form.get("CallSid", ""), form, family=True)
    # recording is ready -> transcribe + AI notes (gated, fire-and-forget) — but
    # never the stub taped before AMD said "machine" on a power-dialer leg
    if not twilio_dialer.is_machine_leg(leg or form.get("CallSid")):
        transcribe.maybe_transcribe_bg(form.get("RecordingSid", ""))
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Inbound voice: simul-ring the agents' browser Devices (+ optional PSTN
# forwards) → voicemail. The routing logic smrtPhone's closed applet set could
# never host — this is why the CRM owns the numbers now.
# ---------------------------------------------------------------------------

def _assigned_emails(assign, rows) -> list[str]:
    """Which agents ring, given the dialed number's crm.number_assignments row (or
    None) and the opted-in roster rows [{email, department}]. A dedicated agent line
    rings only its owner (their pool opt-out doesn't apply to their own line); a
    department line rings that department's opted-in members; campaign labels and
    empty matches fall back to the full roster — an assignment must never dead-end
    a live caller into voicemail."""
    everyone = [r["email"] for r in rows]
    if not assign:
        return everyone
    target = (assign["target"] or "").strip()
    if assign["kind"] == "agent" and target:
        return [target]
    if assign["kind"] == "department" and target:
        dept = [r["email"] for r in rows
                if (r["department"] or "").strip().lower() == target.lower()]
        return dept or everyone
    return everyone


def _dial_list(emails: list[str], pres: dict, ring_numbers: str) -> list[dict]:
    """Fit the ring roster into Twilio's 10-destination <Dial> cap. Agents with an
    open CRM tab ring first (only a registered browser Device can answer — the
    online agents must never be the ones a roster overflow silently drops), the
    rest alphabetically as filler; PSTN forwards are always kept."""
    numbers = [n.strip() for n in ring_numbers.split(",") if n.strip()][:10]
    ordered = sorted(
        emails,
        key=lambda e: (not (pres.get(e.strip().lower()) or {}).get("online"), e.lower()),
    )
    targets: list[dict] = []
    seen: set[str] = set()
    for email in ordered:
        ident = tw.identity_for_email(email)
        if ident and ident not in seen:  # roster sources can name the same person
            seen.add(ident)
            targets.append({"client": ident})
    if len(targets) + len(numbers) > 10:
        dropped = [t["client"] for t in targets[10 - len(numbers):]]
        log.warning("inbound dial list over Twilio's 10-target cap; dropping offline tail %s", dropped)
        targets = targets[: 10 - len(numbers)]
    return targets + [{"number": n} for n in numbers]


@router.post("/api/twilio/hooks/inbound")
async def hooks_inbound(request: Request) -> Response:
    form = await _verified_form(request)
    s = get_settings()
    await _log_call(
        form.get("CallSid", ""), direction="inbound",
        from_phone=form.get("From"), to_phone=form.get("To"), status="ringing",
    )
    emails: list[str] = []
    ring_secs = s.twilio_inbound_ring_secs
    ring_numbers = s.twilio_inbound_ring or ""
    record = bool(s.twilio_record_calls)  # same admin toggle as outbound recording
    notice, screen = True, True
    cfg: dict = {}          # stays empty if the DB is down -> hours/availability rules off
    assign = None
    away: set[str] = set()
    try:
        async with pool().acquire() as conn:
            cfg = await phone_settings.get_cached(conn)
            notice = bool(cfg.get("recording_notice", True))
            screen = bool(cfg.get("inbound_screen_forwards", True))
            ring_secs = int(cfg.get("inbound_ring_secs") or ring_secs)
            ring_numbers = str(cfg.get("inbound_ring_numbers") or "")
            record = bool(cfg.get("record_calls"))
            # every team member rings unless they opted out on the admin Users page;
            # agent_phone_prefs rows with inbound_ring on ring too, so people outside
            # the Podio roster (added via PUT /api/admin/users/{email}) are reachable
            rows = await conn.fetch(
                """
                SELECT tm.email, tm.department FROM crm.team_members tm
                LEFT JOIN crm.agent_phone_prefs p ON lower(p.email) = lower(tm.email)
                WHERE tm.email IS NOT NULL AND tm.email <> ''
                  AND COALESCE(p.inbound_ring, true)
                UNION
                SELECT p.email, tm2.department FROM crm.agent_phone_prefs p
                LEFT JOIN crm.team_members tm2 ON lower(tm2.email) = lower(p.email)
                WHERE p.inbound_ring AND p.email IS NOT NULL AND p.email <> ''
                """
            )
            # the admin Numbers Hub can dedicate this number to an agent/department
            assign = await conn.fetchrow(
                "SELECT kind, target FROM crm.number_assignments WHERE phone_number = $1",
                tw.normalize_e164(form.get("To") or ""),
            )
            away = await inbound_rules.away_set(conn)  # agents who switched themselves Away
        emails = _assigned_emails(assign, rows)
    except Exception:  # noqa: BLE001
        log.exception("inbound roster lookup failed — ringing PSTN forwards only")
    # Business hours (off until an admin enables them): closed -> no ring at all.
    closed = inbound_rules.after_hours(cfg)
    # Availability: Away agents never ring; with the admin switch on, neither do
    # agents without an open CRM tab or on Break/Lunch. Nobody left -> only the
    # PSTN forwards ring, and with none of those the caller goes straight to
    # voicemail instead of listening to dead browsers ring out.
    pres = presence.snapshot()
    ringable = inbound_rules.available_emails(
        emails, pres, away,
        require_online=cfg.get("inbound_ring_available_only") is True,
        presence_warm=inbound_rules.presence_warm(),
    )
    # outside the try: a DB hiccup must not cost us the env-configured PSTN forwards
    targets = [] if closed else _dial_list(ringable, pres, ring_numbers)
    owner = inbound_rules.assigned_agent(assign)
    if not targets:
        inbound_rules.record_missed_bg(
            form.get("CallSid"), form.get("From"), form.get("To"),
            "after_hours" if closed else ("nobody_available" if emails else "no_targets"),
            rang=emails, assigned_to=owner,  # nobody rang: alert who WOULD have
        )
        return _xml(tw.twiml(
            await inbound_rules.greeting_verb(cfg, form.get("To"), closed=closed),
            tw.verb_record_voicemail(tw.public_url("/api/twilio/hooks/inbound-vm"),
                                     transcribe_callback=tw.public_url("/api/twilio/hooks/inbound-vm-text")),
            tw.verb_hangup(),
        ))
    # who to alert if this goes unanswered (forwards-only ring: who would have rung)
    inbound_rules.remember_ring(form.get("CallSid", ""), ringable or emails, owner)
    live_calls.upsert(live_calls.LiveCall(
        key=form.get("CallSid", ""), kind="inbound", conference=None,
        lead_phone=form.get("From"), caller_id=form.get("To"),
        direction="inbound", status="ringing",
    ))
    cfg_now = await _cfg()
    return _xml(tw.twiml(
        # all-party-consent states (FL, CA, PA, WA, ...): say it before recording starts
        _notice_twiml(cfg_now) if record and notice else "",
        tw.verb_dial_targets(
            targets,
            form.get("To") or s.twilio_from or "",
            action=tw.public_url("/api/twilio/hooks/inbound-done"),
            timeout_secs=ring_secs,
            record=record,  # answered inbound calls flow into the transcription pipeline
            recording_callback=tw.public_url("/api/twilio/hooks/recording") if record else None,
            screen_url=tw.public_url("/api/twilio/hooks/screen") if screen else None,
        ),
    ))


@router.post("/api/twilio/hooks/screen")
async def hooks_screen(request: Request) -> Response:
    """Whisper on a PSTN forward before it's bridged: a human presses 1, a cell
    voicemail can't — so it never steals the simul-ring race. No key → this
    leg hangs up and the others keep ringing."""
    form = await _verified_form(request)
    frm = _spoken_digits(form.get("From"))
    return _xml(tw.twiml(
        tw.verb_gather(
            tw.public_url("/api/twilio/hooks/screen-accept"),
            tw.verb_say(f"Incoming 360 C R M call{(' from ' + frm) if frm else ''}. Press 1 to accept."),
            timeout_secs=8,
        ),
        tw.verb_hangup(),
    ))


@router.post("/api/twilio/hooks/screen-accept")
async def hooks_screen_accept(request: Request) -> Response:
    form = await _verified_form(request)
    if form.get("Digits") == "1":
        return _xml(tw.twiml())  # empty TwiML -> Twilio bridges this leg
    return _xml(tw.twiml(tw.verb_hangup()))


def _spoken_digits(phone: str | None) -> str:
    d = re.sub(r"\D", "", phone or "")[-10:]
    return " ".join(d) if len(d) == 10 else ""


@router.post("/api/twilio/hooks/fallback-vm")
async def hooks_fallback_vm(request: Request) -> Response:
    """Recording callback from the STATIC fallback TwiML (web/public/twilio/
    fallback-voice.xml, served by nginx while the app restarts): file the
    voicemail like a normal one once the app is back."""
    form = await _verified_form(request)
    # recording status callbacks carry no From/To — read them off the call
    frm = to = None
    try:
        call = await tw.fetch_call(form.get("CallSid", ""))
        frm, to = call.get("from"), call.get("to")
    except tw.TwilioError:
        pass
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO crm.inbound_voicemails
                    (call_sid, from_phone, to_phone, recording_sid, recording_url, duration_secs)
                VALUES ($1,$2,$3,$4,$5,$6)
                """,
                form.get("CallSid"), frm, to,
                form.get("RecordingSid"), form.get("RecordingUrl"),
                _int(form.get("RecordingDuration")),
            )
    except Exception:  # noqa: BLE001
        log.exception("fallback voicemail insert failed (call=%s)", form.get("CallSid"))
    # the app was down when this call came in, so no missed-call row exists yet
    inbound_rules.voicemail_left_bg(form.get("CallSid"), frm, to,
                                    _int(form.get("RecordingDuration")), reason="fallback")
    await _log_call(form.get("CallSid", ""), direction="inbound", from_phone=frm, to_phone=to,
                    status="completed", duration_secs=_int(form.get("RecordingDuration")))
    return Response(status_code=204)


@router.post("/api/twilio/hooks/inbound-done")
async def hooks_inbound_done(request: Request) -> Response:
    form = await _verified_form(request)
    # A pass-off upgrade is pending: the agent's leg was just redirected into the
    # conference (which ended this Dial) — send the CALLER there too, never to VM.
    h = handoff.get(f"inb-{form.get('CallSid', '')}")
    if h and h.upgrade_pending:
        h.upgrade_pending = False
        h.log("seller moved into the conference")
        return _xml(tw.twiml(tw.verb_conference(
            h.conference, start_on_enter=True, end_on_exit=True, beep=False,
        )))
    live_calls.remove(form.get("CallSid", ""))
    rang, owner = inbound_rules.pop_ring(form.get("CallSid", ""))
    if form.get("DialCallStatus") == "completed":  # an agent took it
        await _log_call(form.get("CallSid", ""), status="completed",
                        duration_secs=_int(form.get("DialCallDuration")), answered_by="agent")
        podio_comms.log_call_bg(form.get("CallSid", ""))
        return _xml(tw.twiml(tw.verb_hangup()))
    # Nobody answered: log the missed call + alert the agents who were rung. A
    # caller who hung up while it rang (CallStatus already completed) is recorded
    # too — that is the missed call nobody would otherwise ever hear about.
    inbound_rules.record_missed_bg(
        form.get("CallSid"), form.get("From"), form.get("To"),
        "abandoned" if form.get("CallStatus") == "completed" else "no_answer",
        rang=rang, assigned_to=owner,
    )
    return _xml(tw.twiml(
        await inbound_rules.greeting_verb(await _cfg(), form.get("To")),
        tw.verb_record_voicemail(tw.public_url("/api/twilio/hooks/inbound-vm"),
                                 transcribe_callback=tw.public_url("/api/twilio/hooks/inbound-vm-text")),
        tw.verb_hangup(),
    ))


# A "voicemail" shorter than this is a caller who hung up at the beep.
MIN_VOICEMAIL_SECS = 2


@router.post("/api/twilio/hooks/inbound-vm")
async def hooks_inbound_vm(request: Request) -> Response:
    form = await _verified_form(request)
    dur = _int(form.get("RecordingDuration")) or 0
    if dur < MIN_VOICEMAIL_SECS:
        # The caller hung up at (or before) the beep: Twilio still posts a 0-1 s
        # recording. That is a missed call, not a voicemail — don't file an empty
        # message or tell agents "a message is waiting".
        await _log_call(form.get("CallSid", ""), status="no-answer", duration_secs=0)
        podio_comms.log_call_bg(form.get("CallSid", ""))
        return _xml(tw.twiml(tw.verb_hangup()))
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO crm.inbound_voicemails
                    (call_sid, from_phone, to_phone, recording_sid, recording_url, duration_secs)
                VALUES ($1,$2,$3,$4,$5,$6)
                """,
                form.get("CallSid"), form.get("From"), form.get("To"),
                form.get("RecordingSid"), form.get("RecordingUrl"), dur,
            )
    except Exception:  # noqa: BLE001
        log.exception("inbound-vm: could not file voicemail for %s", form.get("CallSid"))
    # tell the agents who were rung that a message is waiting (Inbox → Missed)
    inbound_rules.voicemail_left_bg(form.get("CallSid"), form.get("From"), form.get("To"), dur)
    # the VM row above is what _enrich_inbound reads — log only after it's committed
    await _log_call(form.get("CallSid", ""), status="completed", duration_secs=dur)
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
    matched_stop = bool(frm) and compliance.is_opt_out(body)
    matched_start = bool(frm) and not matched_stop and compliance.is_opt_in(body)
    sms_id: int | None = None
    try:
        async with pool().acquire() as conn:
            sms_id = await conn.fetchval(
                "INSERT INTO crm.inbound_sms(from_phone, to_phone, body, matched_stop, raw) "
                "VALUES($1,$2,$3,$4,$5) RETURNING id",
                compliance.last10(frm) or None, form.get("To") or None, body, matched_stop, form,
            )
            if matched_stop:
                await compliance.add_suppression(conn, frm, "Inbound STOP (Twilio)", None)
            elif matched_start:
                # carrier-level START re-subscribes them on Twilio; lift only the
                # suppression a STOP text created (an agent-marked DNC stays)
                if await compliance.remove_inbound_stop(conn, frm):
                    log.info("inbound START lifted the STOP suppression for %s", compliance.last10(frm))
            # MMS attachments — a separate best-effort write AFTER the row and the
            # opt-out are safe, so a media problem can never cost us a STOP.
            media = inbound_rules.parse_media(form)
            if sms_id and media:
                try:
                    await conn.execute("UPDATE crm.inbound_sms SET media = $2 WHERE id = $1", sms_id, media)
                except Exception:  # noqa: BLE001 — still recoverable from `raw`
                    log.exception("inbound MMS media save failed (sms id=%s)", sms_id)
    except Exception:  # noqa: BLE001 — Twilio should still get a valid response
        # Never silent: a dropped row here can lose a STOP opt-out (TCPA exposure).
        log.exception("inbound SMS persist failed (from=%s)", compliance.last10(frm) or "?")
    if sms_id:  # mirror the text into the Podio Communications app (gated)
        podio_comms.log_sms_bg("inbound", sms_id)
    # HELP/STOP/START auto-replies are sent by Twilio's Messaging Service
    # (Advanced Opt-Out) — replying here too would double-text the person.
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

async def _pd_agent(sess: twilio_dialer.PDSession | None) -> tuple[str | None, str | None]:
    """(agent, agent_email) for a power-dialer lead leg: the session's operator.
    Every PD dial is one countable row, so both columns are set (they used to be
    empty — PD calls were invisible on the team dashboard)."""
    if not sess:
        return None, None
    name, email = await agent_ref(sess.agent_identity)
    return name or sess.agent_identity or None, email


@router.post("/api/twilio/hooks/pd/answer")
async def hooks_pd_answer(request: Request, session: str, lead: str) -> Response:
    form = await _verified_form(request)
    sid = form.get("CallSid", "")
    body = await twilio_dialer.handle_answer(session, lead, sid, form.get("AnsweredBy"), form.get("From"))
    sess = twilio_dialer.get_session(session)
    leg = sess.legs.get(sid) if sess else None
    agent, agent_email = await _pd_agent(sess)
    await _log_call(
        sid, direction="outbound-pd",
        from_phone=form.get("From"), to_phone=form.get("To"),
        status="in-progress", answered_by=form.get("AnsweredBy"),
        podio_item_id=_int(lead), agent=agent, agent_email=agent_email,
        pd_outcome=leg.phase if leg and leg.phase in ("bridged", "abandoned", "vm_dropped", "canceled") else None,
    )
    if sess and leg and leg.phase == "bridged" and sess.record_calls and sess.recording_notice:
        # Same consent notice as manual/inbound calls, but announced INTO the bridge
        # a beat after it connects: a <Say> before the bridge would hold a live
        # person in dead air past the 2-second live-agent rule. The recording is
        # started only after the notice has gone through (never from the bridge).
        _pd_notice_then_record_bg(sess.id, sid)
    return _xml(body)


@router.post("/api/twilio/hooks/pd/amd")
async def hooks_pd_amd(request: Request, session: str, lead: str) -> Response:
    """AsyncAmd verdict for an already-answered PD leg."""
    form = await _verified_form(request)
    sid = form.get("CallSid", "")
    phase = await twilio_dialer.handle_amd(session, sid, form.get("AnsweredBy"))
    if phase:  # the leg was re-classified (a machine, not a person)
        sess = twilio_dialer.get_session(session)
        if sess:  # don't keep taping an answering machine / our own voicemail drop
            await twilio_dialer.stop_leg_recording(sess, sid)
        try:
            async with pool().acquire() as conn:
                await conn.execute(
                    "UPDATE crm.call_logs SET pd_outcome=$2, answered_by=$3, updated_at=now() WHERE call_sid=$1",
                    sid, phase, form.get("AnsweredBy"),
                )
        except Exception:  # noqa: BLE001
            log.exception("pd_outcome update failed (%s)", sid)
    else:
        await _log_call(sid, answered_by=form.get("AnsweredBy"))
    return Response(status_code=204)


@router.post("/api/twilio/hooks/pd/optout")
async def hooks_pd_optout(request: Request) -> Response:
    """Key press on the abandonment message — 9 = add to the do-not-call list.
    On an outbound call the PERSON is the `To` number."""
    form = await _verified_form(request)
    if form.get("Digits") != "9":
        return _xml(tw.twiml(tw.verb_hangup()))
    try:
        async with pool().acquire() as conn:
            await compliance.add_suppression(conn, form.get("To") or "", "Abandoned-call opt-out (press 9)", None)
    except Exception:  # noqa: BLE001
        log.exception("press-9 opt-out persist FAILED for %s", compliance.last10(form.get("To")))
    return _xml(tw.twiml(tw.verb_say("You have been added to our do not call list. Goodbye."), tw.verb_hangup()))


@router.post("/api/twilio/hooks/pd/status")
async def hooks_pd_status(request: Request, session: str, lead: str) -> Response:
    form = await _verified_form(request)
    agent, agent_email = await _pd_agent(twilio_dialer.get_session(session))
    await _log_call(
        form.get("CallSid", ""),
        direction="outbound-pd",
        from_phone=form.get("From"),
        to_phone=form.get("To"),
        status=form.get("CallStatus"),
        duration_secs=_int(form.get("CallDuration")),
        answered_by=form.get("AnsweredBy"),
        podio_item_id=_int(lead), agent=agent, agent_email=agent_email,
    )
    await twilio_dialer.handle_status(session, lead, form.get("CallSid", ""), form.get("CallStatus", ""))
    if form.get("CallStatus") in _TERMINAL:  # mirror the finished PD call into Podio
        handoff.on_call_ended(form.get("CallSid", ""))
        podio_comms.log_call_bg(form.get("CallSid", ""))
    return Response(status_code=204)


@router.post("/api/twilio/hooks/pd/conf-status")
async def hooks_pd_conf_status(request: Request, session: str) -> Response:
    """Session-conference lifecycle events (armed by the agent's leg, the
    conference creator). A participant-leave for the AGENT's own CallSid means
    the operator vanished mid-run (softphone hangup, page close, crash) — trip
    the engine's dead-man switch. Lead participants leaving are no-ops."""
    form = await _verified_form(request)
    if form.get("StatusCallbackEvent") == "participant-leave":
        await twilio_dialer.agent_left(session, form.get("CallSid", ""))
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
    caller_numbers: list[str] | None = None  # pattern's outbound pool — dials rotate through it
    vm_clip_id: int | None = None
    surplus_policy: str = "message"      # legacy field — abandoned calls always get the message
    surplus_clip_id: int | None = None   # custom identification clip (never the VM drop clip)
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
                sess.texted += 1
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
        # the rotation pool: every number must be CRM-owned (client-controlled input)
        caller_pool = [await tw.allowed_caller_id(n) for n in (body.caller_numbers or []) if n]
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
        accepted.append(twilio_dialer.Lead(lead_id=lead.lead_id, phone=lead.phone, name=lead.name, state=lead.state))
    if not accepted:
        raise HTTPException(409, "no callable leads (all blocked by the compliance gate)")

    user = auth.verify_jwt(request.cookies.get("crm_session")) or {}
    cfg = await _cfg()
    twilio_dialer.company_name = str(cfg.get("company_name") or twilio_dialer.company_name)
    prior_bridged, prior_abandoned = await _abandon_history_30d()
    sess = twilio_dialer.start_session(
        agent_identity=tw.identity_for(user),
        caller_id=caller,
        leads=accepted,
        lines=body.lines or int(cfg.get("pd_lines") or s.twilio_pd_lines),
        vm_clip_id=body.vm_clip_id,
        surplus_policy="message",
        surplus_clip_id=body.surplus_clip_id,
        dial_delay_secs=max(0, min(600, body.sms_wait_secs)) if sms_template else 0,
        caller_pool=caller_pool,
        async_amd=str(cfg.get("pd_amd_mode") or "async") != "sync",
        prior_bridged=prior_bridged,
        prior_abandoned=prior_abandoned,
        # same admin switches as manual/inbound calls (phone settings)
        record_calls=bool(cfg.get("record_calls")),
        recording_notice=bool(cfg.get("recording_notice", True)),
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


@router.get("/api/twilio/pd/active")
async def pd_active(request: Request) -> dict:
    """The requesting agent's live PD session, if any — lets a reloaded/lost page
    REJOIN (or stop) a session that kept dialing server-side instead of blindly
    starting a duplicate one."""
    user = auth.verify_jwt(request.cookies.get("crm_session")) or {}
    ident = tw.identity_for(user)
    for s in twilio_dialer.all_sessions():
        if s.agent_identity == ident and s.state not in ("done", "stopping"):
            return {
                "session_id": s.id,
                "state": s.state,
                "queued": len(s.queue),
                "completed": s.completed,
                "connect_params": {"Mode": "pd", "Session": s.id},
            }
    return {"session_id": None}


@router.get("/api/twilio/pd/{session_id}/state")
async def pd_state(session_id: str, request: Request) -> dict:
    sess = await _require_pd_owner(request, session_id)
    return twilio_dialer.snapshot(sess)


@router.post("/api/twilio/pd/{session_id}/stop")
async def pd_stop(session_id: str, request: Request) -> dict:
    await _require_pd_owner(request, session_id)
    sess = await twilio_dialer.stop_session(session_id)
    if not sess:
        raise HTTPException(404, "no such session")
    return {"ok": True, "state": sess.state}


class PdLineIn(BaseModel):
    call_sid: str


@router.post("/api/twilio/pd/{session_id}/line/vm")
async def pd_line_vm(session_id: str, body: PdLineIn, request: Request) -> dict:
    await _require_pd_owner(request, session_id)
    ok = await twilio_dialer.drop_vm_on_leg(session_id, body.call_sid)
    if not ok:
        raise HTTPException(409, "not a line of this session, or no VM clip armed for it")
    return {"ok": True}


@router.post("/api/twilio/pd/{session_id}/line/hangup")
async def pd_line_hangup(session_id: str, body: PdLineIn, request: Request) -> dict:
    await _require_pd_owner(request, session_id)
    try:
        ok = await twilio_dialer.hangup_leg(session_id, body.call_sid)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    if not ok:
        raise HTTPException(404, "that call is not a line of this session")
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
