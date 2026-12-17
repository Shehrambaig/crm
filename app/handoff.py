"""Pass-off (warm transfer) engine — the acquisitions → other-department handover.

The operator flow this implements, on top of the conference every call already
runs in (or is upgraded into):

  1. "+ Add call": the seller's leg is auto-HELD (they hear hold music, nobody
     else does), and a teammate is dialed straight into the conference via the
     Participants API — by DEPARTMENT (availability-checked round-robin over
     presence) or as a specific person/number for the pull-in-a-senior edge case.
  2. The operator briefs the teammate privately, unholds the seller to merge,
     and can add more people the same way (a conference holds 250).
  3. "Leave call": the operator's EndConferenceOnExit flag is flipped OFF and
     their leg hung up — the call stays live seller↔teammate(s), recording to
     the end; an "AN - Passed off to …" note lands on the Podio item.

Availability = an open CRM tab (presence) + punched Available + not on a call.
When a whole department is unavailable the add FAILS with a clear message — by
design, no cell-phone fallback: the planned Android/iOS apps will make phones
ring for logged-in agents (TODO(mobile-apps)).

Per-call-type entry (POST /api/calls/handoff/begin):
  * manual  — the per-call conference (call-<agentSid>) is used as-is.
  * pd      — the seller's leg is lifted OUT of the session conference into
    handoff-<id> (twilio_dialer.begin_handoff pauses the session); the
    operator's Device hops over with the returned Mode=handoff params.
  * inbound — the <Dial><Client> bridge is upgraded: the agent leg is
    redirected into inb-<parentSid>, and the parent's Dial action
    (hooks_inbound_done) sees the pending upgrade and sends the seller there
    instead of to voicemail.

In-memory and single-worker by design, like live_calls and the PD engine.
Teammate legs are internal calls: no DNC/suppression gate (test-mode allowlist
and owned-caller-ID still apply), and they are never mirrored to Podio comms.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from app import auth, compliance, live_calls, phone_settings, presence, twilio_dialer
from app import twilio_telephony as tw
from app.db import pool

router = APIRouter()

STALE_SECS = 4 * 3600  # safety net: drop handoffs whose end webhook never arrived

# Member/leg phases
RINGING, JOINED, LEFT, NO_ANSWER = "ringing", "joined", "left", "no_answer"


@dataclass
class Member:
    call_sid: str
    name: str
    target: str                 # client:identity or E.164 actually dialed
    email: str | None = None
    department: str | None = None   # set when picked by department round-robin
    phase: str = RINGING
    added_at: float = field(default_factory=time.time)


@dataclass
class Handoff:
    conference: str             # friendly name: call-*/handoff-*/inb-*
    kind: str                   # manual | pd | inbound
    seller_call_sid: str
    seller_phone: str
    operator_identity: str
    operator_name: str
    caller_id: str              # our owned number — From for PSTN teammate legs
    seller_name: str = ""
    podio_item_id: int | None = None
    conference_sid: str | None = None   # resolved lazily, then cached
    operator_call_sid: str | None = None
    seller_held: bool = False
    operator_left: bool = False
    upgrade_pending: bool = False       # inbound only: Dial action must conference the seller
    notice: str | None = None           # operator-facing message (e.g. nobody answered)
    members: list[Member] = field(default_factory=list)
    tried: dict[str, set] = field(default_factory=dict)  # department -> emails already rung
    actions: list[dict] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    def log(self, msg: str) -> None:
        self.actions.append({"t": time.time(), "msg": msg})
        del self.actions[:-100]


_handoffs: dict[str, Handoff] = {}


def get(conference: str) -> Handoff | None:
    return _handoffs.get(conference)


def _sweep() -> None:
    now = time.time()
    for k in [k for k, h in _handoffs.items() if now - h.created_at > STALE_SECS]:
        _handoffs.pop(k, None)


def _xml(body: str) -> Response:
    return Response(content=body, media_type="text/xml")


async def _verified_form(request: Request) -> dict[str, str]:
    """Twilio-signature-authenticated webhook form (same contract as
    twilio_routes._verified_form — duplicated to keep the import one-way)."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    q = request.url.query
    path_qs = request.url.path + (f"?{q}" if q else "")
    sig = request.headers.get("X-Twilio-Signature")
    try:
        ok = tw.validate_signature(path_qs, form, sig)
    except tw.TwilioNotConfigured as e:
        raise HTTPException(503, str(e))
    if not ok:
        raise HTTPException(403, "invalid Twilio signature")
    return form


async def _log_call(call_sid: str, **kw) -> None:
    from app import twilio_routes  # runtime import — twilio_routes imports this module

    await twilio_routes._log_call(call_sid, **kw)


# ---------------------------------------------------------------------------
# Availability + round-robin
# ---------------------------------------------------------------------------

_rr: dict[str, int] = {}  # department (lower) -> rotation counter


async def _roster() -> list[dict]:
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT name, email, department, COALESCE(smrtphone, phone) AS number
              FROM crm.team_members
             WHERE COALESCE(email,'') <> '' ORDER BY department, name
            """
        )
    return [dict(r) for r in rows]


def _busy_identities() -> set[str]:
    """Client identities best-effort known to be on a call right now. The ringing
    browser auto-rejects when busy anyway (dialer.ts) — this just avoids wasting
    a ring on someone we can already see is occupied."""
    busy: set[str] = set()
    for c in live_calls.snapshot():
        if c.get("agent"):
            busy.add(str(c["agent"]))
    for s in twilio_dialer.all_sessions():
        if s.state in ("waiting_agent", "running", "passing_off"):
            busy.add(s.agent_identity)
    for h in _handoffs.values():
        busy.add(h.operator_identity)
        for m in h.members:
            if m.phase in (RINGING, JOINED) and m.target.startswith("client:"):
                busy.add(m.target.removeprefix("client:"))
    return busy


def _available(members: list[dict]) -> list[dict]:
    """Roster rows that can take a pass-off RIGHT NOW: CRM tab open, punched
    Available, browser not on a call."""
    pres = presence.snapshot()
    busy = _busy_identities()
    out = []
    for m in members:
        email = (m.get("email") or "").strip().lower()
        ident = tw.identity_for_email(email)
        p = pres.get(email) or {}
        m = {**m, "online": bool(p.get("online")), "punch": p.get("status") or "Available",
             "busy": ident in busy, "identity": ident}
        if m["online"] and m["punch"] == "Available" and not m["busy"] and ident:
            out.append(m)
    return out


def _pick_round_robin(department: str, candidates: list[dict], exclude: set) -> dict | None:
    pool_ = [c for c in candidates if (c.get("email") or "").lower() not in exclude]
    if not pool_:
        return None
    key = department.strip().lower()
    idx = _rr.get(key, 0) % len(pool_)
    _rr[key] = _rr.get(key, 0) + 1
    return pool_[idx]


# ---------------------------------------------------------------------------
# Core operations
# ---------------------------------------------------------------------------

async def _conference_sid(h: Handoff) -> str:
    if h.conference_sid:
        return h.conference_sid
    conf = await tw.conference_by_name(h.conference)
    if not conf:
        raise HTTPException(409, "the conference isn't live yet — wait for the call to connect")
    h.conference_sid = conf.get("sid")
    return h.conference_sid


async def _hold_seller(h: Handoff, hold: bool) -> None:
    sid = await _conference_sid(h)
    await tw.update_participant(sid, h.seller_call_sid, hold=hold)
    h.seller_held = hold
    h.log("seller placed on hold" if hold else "seller taken off hold")


async def _ring(h: Handoff, *, name: str, target: str, email: str | None, department: str | None) -> Member:
    """Dial one teammate into the conference (auto-holding the seller first)."""
    sid = await _conference_sid(h)
    if not h.seller_held:
        try:
            await _hold_seller(h, True)
        except tw.TwilioError as e:  # hold is UX, not a hard dependency of the add
            h.log(f"auto-hold failed: {str(e)[:120]}")
    is_client = target.startswith("client:")
    part = await tw.add_participant(
        sid,
        f"client:{h.operator_identity}" if is_client else h.caller_id,
        target,
        label=name[:64] or None,
        timeout_secs=25,
        end_conference_on_exit=False,
        beep="false",
        status_callback=tw.public_url(f"/api/twilio/hooks/handoff-status?conf={h.conference}"),
    )
    m = Member(call_sid=part.get("call_sid") or "", name=name, target=target,
               email=email, department=department)
    h.members.append(m)
    h.notice = None
    h.log(f"ringing {name} ({'browser' if is_client else target})")
    await _log_call(m.call_sid, direction="handoff-member", from_phone=h.caller_id,
                    to_phone=None if is_client else target, status="initiated",
                    agent=target.removeprefix("client:") if is_client else None,
                    podio_item_id=h.podio_item_id)
    return m


async def add_department(h: Handoff, department: str) -> Member:
    roster = [r for r in await _roster()
              if (r.get("department") or "").strip().lower() == department.strip().lower()]
    if not roster:
        raise HTTPException(404, f"no team members in department {department!r}")
    avail = _available(roster)
    tried = h.tried.setdefault(department.strip().lower(), set())
    pick = _pick_round_robin(department, avail, tried)
    if not pick:
        # TODO(mobile-apps): ring the department's phones via the planned iOS/Android
        # apps when nobody has a CRM tab open. Until then this is a hard stop.
        h.notice = f"No one in {department} is available right now"
        h.log(h.notice)
        raise HTTPException(409, h.notice)
    tried.add((pick.get("email") or "").lower())
    return await _ring(h, name=pick.get("name") or pick["email"], target=f"client:{pick['identity']}",
                       email=pick.get("email"), department=department)


async def _advance_round_robin(h: Handoff, member: Member) -> None:
    """A department-mode ring went unanswered — try the next available teammate."""
    try:
        await add_department(h, member.department or "")
    except HTTPException as e:
        h.notice = str(e.detail)
    except tw.TwilioError as e:
        h.notice = f"could not ring the next teammate: {str(e)[:120]}"
        h.log(h.notice)


async def leave(h: Handoff) -> None:
    """Operator drops off; the call stays live. Their leg currently ENDS the
    conference on exit — flip that first, then hang them up."""
    if not any(m.phase == JOINED for m in h.members):
        raise HTTPException(409, "no teammate is on the call yet — add someone before leaving")
    if not h.operator_call_sid:
        raise HTTPException(409, "the operator's leg isn't known yet")
    sid = await _conference_sid(h)
    if h.seller_held:  # never leave the seller stranded on hold music
        try:
            await _hold_seller(h, False)
        except tw.TwilioError:
            pass
    await tw.update_participant(sid, h.operator_call_sid, end_conference_on_exit=False)
    await tw.hangup_call(h.operator_call_sid)
    h.operator_left = True
    joined = [m.name for m in h.members if m.phase == JOINED]
    h.log(f"operator left — call continues with {', '.join(joined)}")
    if h.podio_item_id:
        asyncio.get_running_loop().create_task(_note_passoff(h, joined))


async def _note_passoff(h: Handoff, joined: list[str]) -> None:
    """Best-effort 'AN - Passed off to …' Podio comment (Oscar's prefix system)."""
    try:
        from app.podio import service as podio_service

        who = ", ".join(joined) or "a teammate"
        await podio_service.add_comment(
            h.podio_item_id, f"AN - Passed off to {who} — {h.operator_name or h.operator_identity}"
        )
    except Exception:  # noqa: BLE001 — a note must never break the live call
        pass


async def _maybe_end_conference(h: Handoff) -> None:
    """After the operator has left, the last teammate dropping must not leave the
    seller talking to hold music — end the conference (their legs all have
    EndConferenceOnExit=false, so Twilio won't do it for us)."""
    if not h.operator_left or any(m.phase in (RINGING, JOINED) for m in h.members):
        return
    try:
        sid = await _conference_sid(h)
        await tw.end_conference(sid)
        h.log("last teammate left after pass-off — conference ended")
    except (tw.TwilioError, HTTPException):
        pass
    _handoffs.pop(h.conference, None)


def on_call_ended(call_sid: str) -> None:
    """Terminal status for any leg we track ends/updates the handoff (called from
    the manual/pd/generic status hooks in twilio_routes)."""
    for conf, h in list(_handoffs.items()):
        if h.seller_call_sid == call_sid:
            h.log("seller hung up — call over")
            _handoffs.pop(conf, None)
        elif h.operator_call_sid == call_sid and not h.operator_left:
            # operator vanished without clicking Leave: their EOE=true tore the
            # conference down (safe default) — just forget the handoff
            _handoffs.pop(conf, None)


def operator_joined(conference: str, call_sid: str) -> None:
    """The operator's Device leg reached a handoff-* conference (PD hop)."""
    h = _handoffs.get(conference)
    if h:
        h.operator_call_sid = call_sid
        h.log("operator joined the pass-off conference")


def serialize(h: Handoff) -> dict:
    return {
        "conference": h.conference,
        "kind": h.kind,
        "seller": {"call_sid": h.seller_call_sid, "name": h.seller_name,
                   "phone": h.seller_phone, "held": h.seller_held},
        "podio_item_id": h.podio_item_id,
        "operator_left": h.operator_left,
        "notice": h.notice,
        "members": [
            {"call_sid": m.call_sid, "name": m.name, "phase": m.phase,
             "department": m.department, "browser": m.target.startswith("client:")}
            for m in h.members
        ],
        "actions": h.actions[-20:],
    }


# ---------------------------------------------------------------------------
# Agent-facing control API (cookie-gated by main.py middleware)
# ---------------------------------------------------------------------------

def _user(request: Request) -> dict:
    return auth.verify_jwt(request.cookies.get("crm_session")) or {}


class BeginIn(BaseModel):
    kind: str                       # manual | pd | inbound
    call_sid: str                   # manual/inbound: the BROWSER leg; pd: the seller leg
    session_id: str | None = None   # pd only
    seller_name: str | None = None
    podio_item_id: int | None = None


@router.post("/api/calls/handoff/begin")
async def handoff_begin(body: BeginIn, request: Request) -> dict:
    """Resolve (or create) the pass-off conference for a live call and register
    the handoff. Idempotent per conference — safe to call again to re-sync."""
    _sweep()
    user = _user(request)
    ident = tw.identity_for(user)
    name = str(user.get("name") or "")

    if body.kind == "manual":
        conf = f"call-{body.call_sid}"
        entry = live_calls.get(conf)
        if not entry or not entry.lead_call_sid:
            raise HTTPException(404, "no live manual call found for this leg")
        if entry.status != "live":
            raise HTTPException(409, "wait until the seller answers")
        h = _handoffs.get(conf) or Handoff(
            conference=conf, kind="manual",
            seller_call_sid=entry.lead_call_sid, seller_phone=entry.lead_phone or "",
            seller_name=body.seller_name or entry.lead_name or "",
            podio_item_id=body.podio_item_id or entry.podio_item_id,
            operator_identity=entry.agent or ident, operator_name=name,
            caller_id=entry.caller_id or "", operator_call_sid=entry.agent_call_sid,
        )
        _handoffs[conf] = h
        return {"ok": True, "state": serialize(h)}

    if body.kind == "pd":
        if not body.session_id:
            raise HTTPException(400, "session_id is required for a power-dialer pass-off")
        out = await twilio_dialer.begin_handoff(body.session_id, body.call_sid)
        if not out:
            raise HTTPException(404, "no bridged power-dialer call to pass off")
        sess = twilio_dialer.get_session(body.session_id)
        conf = out["conference"]
        h = Handoff(
            conference=conf, kind="pd",
            seller_call_sid=body.call_sid, seller_phone=out["lead"].phone,
            seller_name=body.seller_name or out["lead"].name,
            podio_item_id=body.podio_item_id or (int(out["lead"].lead_id) if str(out["lead"].lead_id).isdigit() else None),
            operator_identity=ident, operator_name=name,
            caller_id=sess.caller_id if sess else "",
        )
        _handoffs[conf] = h
        # the browser hops conferences with these (hooks_voice Mode=handoff verifies)
        signed = tw.sign_query("handoff", {"Conf": conf})
        params = dict(parse_qsl(signed.split("?", 1)[1], keep_blank_values=True))
        params["Mode"] = "handoff"
        return {"ok": True, "state": serialize(h), "connect_params": params}

    if body.kind == "inbound":
        # the browser leg is the CHILD of the caller's leg — the conference is
        # named after the parent so the Dial action can find the pending upgrade
        try:
            leg = await tw.fetch_call(body.call_sid)
        except tw.TwilioError as e:
            raise HTTPException(502, str(e)[:200])
        parent = leg.get("parent_call_sid")
        if not parent:
            raise HTTPException(409, "this doesn't look like an answered inbound leg")
        conf = f"inb-{parent}"
        if conf in _handoffs:
            return {"ok": True, "state": serialize(_handoffs[conf])}
        entry = live_calls.get(parent)
        h = Handoff(
            conference=conf, kind="inbound",
            seller_call_sid=parent,
            seller_phone=(entry.lead_phone if entry else "") or leg.get("from") or "",
            seller_name=body.seller_name or "",
            podio_item_id=body.podio_item_id,
            operator_identity=ident, operator_name=name,
            caller_id=(entry.caller_id if entry else "") or leg.get("to") or "",
            operator_call_sid=body.call_sid,
            upgrade_pending=True,
        )
        _handoffs[conf] = h
        # redirect OUR leg into the conference; the parent's <Dial> then ends and
        # hooks_inbound_done routes the seller in (never to voicemail)
        try:
            async with pool().acquire() as conn:
                cfg = await phone_settings.get_cached(conn)
            record = bool(cfg.get("record_calls"))
        except Exception:  # noqa: BLE001
            record = False
        url = tw.public_url(tw.sign_query("/api/twilio/hooks/conf-join", {
            "conf": conf, "soe": "1", "eoe": "1", "rec": "1" if record else "0",
            "agent": body.call_sid,
        }))
        try:
            await tw.redirect_call(body.call_sid, url)
        except tw.TwilioError as e:
            _handoffs.pop(conf, None)
            raise HTTPException(502, f"could not upgrade the call: {str(e)[:150]}")
        live_calls.update(parent, conference=conf)  # the Monitoring page can now coach it
        h.log("inbound call upgraded to a conference")
        return {"ok": True, "state": serialize(h)}

    raise HTTPException(400, "kind must be manual, pd or inbound")


class AddIn(BaseModel):
    conference: str
    department: str | None = None   # round-robin among available members
    email: str | None = None        # specific person (senior pull-in)
    number: str | None = None       # raw PSTN escape hatch
    name: str | None = None         # display name for `number`


@router.post("/api/calls/handoff/add")
async def handoff_add(body: AddIn) -> dict:
    h = _handoffs.get(body.conference)
    if not h:
        raise HTTPException(404, "no pass-off in progress for this conference — call begin first")
    if h.operator_left:
        raise HTTPException(409, "the operator has already left this call")
    try:
        if body.department:
            await add_department(h, body.department)
        elif body.email:
            roster = await _roster()
            row = next((r for r in roster if (r.get("email") or "").lower() == body.email.lower()), None)
            if not row:
                raise HTTPException(404, "no such team member")
            avail = _available([row])
            if avail:
                await _ring(h, name=row.get("name") or body.email,
                            target=f"client:{avail[0]['identity']}", email=body.email, department=None)
            elif row.get("number"):
                if compliance.test_blocked(row["number"]):
                    raise HTTPException(403, "test mode: only allowlisted numbers may be called")
                await _ring(h, name=row.get("name") or body.email,
                            target=tw.normalize_e164(row["number"]), email=body.email, department=None)
            else:
                raise HTTPException(409, f"{row.get('name') or body.email} is offline and has no number on file")
        elif body.number:
            if compliance.test_blocked(body.number):
                raise HTTPException(403, "test mode: only allowlisted numbers may be called")
            await _ring(h, name=body.name or tw.normalize_e164(body.number),
                        target=tw.normalize_e164(body.number), email=None, department=None)
        else:
            raise HTTPException(400, "pass a department, an email, or a number")
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    return {"ok": True, "state": serialize(h)}


class ConfIn(BaseModel):
    conference: str


class HoldIn(ConfIn):
    hold: bool


@router.post("/api/calls/handoff/hold")
async def handoff_hold(body: HoldIn) -> dict:
    h = _handoffs.get(body.conference)
    if not h:
        raise HTTPException(404, "no pass-off in progress for this conference")
    try:
        await _hold_seller(h, body.hold)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    return {"ok": True, "state": serialize(h)}


class DropIn(ConfIn):
    call_sid: str


@router.post("/api/calls/handoff/drop")
async def handoff_drop(body: DropIn) -> dict:
    h = _handoffs.get(body.conference)
    if not h:
        raise HTTPException(404, "no pass-off in progress for this conference")
    m = next((m for m in h.members if m.call_sid == body.call_sid), None)
    if not m:
        raise HTTPException(404, "no such participant")
    try:
        await tw.hangup_call(m.call_sid)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    m.phase = LEFT
    h.log(f"{m.name} dropped from the call")
    return {"ok": True, "state": serialize(h)}


@router.post("/api/calls/handoff/leave")
async def handoff_leave(body: ConfIn) -> dict:
    h = _handoffs.get(body.conference)
    if not h:
        raise HTTPException(404, "no pass-off in progress for this conference")
    try:
        await leave(h)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    return {"ok": True, "state": serialize(h)}


@router.get("/api/calls/handoff/state")
async def handoff_state(conference: str) -> dict:
    h = _handoffs.get(conference)
    if not h:
        raise HTTPException(404, "no pass-off in progress for this conference")
    return {"ok": True, "state": serialize(h)}


@router.get("/api/calls/handoff/targets")
async def handoff_targets() -> dict:
    """The Add-call picker: departments with live availability + the full roster."""
    roster = await _roster()
    pres = presence.snapshot()
    busy = _busy_identities()
    depts: dict[str, dict] = {}
    people = []
    for r in roster:
        email = (r.get("email") or "").lower()
        ident = tw.identity_for_email(email)
        p = pres.get(email) or {}
        online = bool(p.get("online"))
        avail = online and (p.get("status") or "Available") == "Available" and ident not in busy
        dept = (r.get("department") or "Other").strip() or "Other"
        d = depts.setdefault(dept, {"department": dept, "members": 0, "available": 0})
        d["members"] += 1
        d["available"] += 1 if avail else 0
        people.append({"name": r.get("name"), "email": r.get("email"), "department": dept,
                       "online": online, "available": avail, "has_number": bool(r.get("number"))})
    return {"departments": sorted(depts.values(), key=lambda d: d["department"]), "members": people}


@router.get("/api/calls/handoff/invite")
async def handoff_invite(request: Request) -> dict:
    """Context for the ringing teammate's banner: who is pulling them in, and to
    which seller. Matched on THEIR client identity across live handoffs."""
    ident = tw.identity_for(_user(request))
    for h in _handoffs.values():
        for m in h.members:
            if m.phase == RINGING and m.target == f"client:{ident}":
                return {"found": True, "operator": h.operator_name or h.operator_identity,
                        "seller_name": h.seller_name, "seller_phone": h.seller_phone,
                        "podio_item_id": h.podio_item_id, "conference": h.conference}
    return {"found": False}


# ---------------------------------------------------------------------------
# Twilio-called hooks (cookie-exempt /api/twilio/hooks/* — signature-verified)
# ---------------------------------------------------------------------------

@router.post("/api/twilio/hooks/conf-join")
async def hooks_conf_join(request: Request) -> Response:
    """TwiML that drops a redirected leg into a pass-off conference. CRM-signed
    (like transfer-twiml): a forged param must not be able to move a live call."""
    params = dict(request.query_params)
    if not tw.verify_signed_query("/api/twilio/hooks/conf-join", params):
        raise HTTPException(403, "bad or expired conf-join signature")
    record = params.get("rec") == "1"
    agent_sid = params.get("agent") or ""
    return _xml(tw.twiml(tw.verb_conference(
        params.get("conf", ""),
        start_on_enter=params.get("soe") == "1",
        end_on_exit=params.get("eoe") == "1",
        beep=False,
        wait_silence=False,  # waiting legs (PD lift-out) hear Twilio's hold music
        record="record-from-start" if record else None,
        recording_callback=tw.public_url(f"/api/twilio/hooks/manual-recording?agent={agent_sid}")
        if record and agent_sid else None,
    )))


async def member_status(h: Handoff, call_sid: str, status: str) -> None:
    """A teammate leg moved: answered → joined; completed without an answer →
    round-robin advance; last teammate gone after the operator left → end the
    conference so the seller never sits alone."""
    m = next((m for m in h.members if m.call_sid == call_sid), None)
    if not m:
        return
    if status == "in-progress":
        m.phase = JOINED
        h.log(f"{m.name} joined the call")
    elif status in ("completed", "busy", "failed", "no-answer", "canceled"):
        was_ringing = m.phase == RINGING
        m.phase = NO_ANSWER if was_ringing else LEFT
        h.log(f"{m.name} {'did not answer' if was_ringing else 'left the call'}")
        if was_ringing and m.department and not h.operator_left:
            await _advance_round_robin(h, m)
        await _maybe_end_conference(h)


@router.post("/api/twilio/hooks/handoff-status")
async def hooks_handoff_status(request: Request, conf: str) -> Response:
    form = await _verified_form(request)
    call_sid, status = form.get("CallSid", ""), form.get("CallStatus", "")
    await _log_call(call_sid, direction="handoff-member", status=status,
                    duration_secs=int(form["CallDuration"]) if form.get("CallDuration", "").isdigit() else None)
    h = _handoffs.get(conf)
    if h:
        await member_status(h, call_sid, status)
    return Response(status_code=204)
