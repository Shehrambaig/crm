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

BLIND (cold) transfer — blind_transfer(), behind POST /api/calls/transfer — is
the same machinery with nobody left to press the buttons:

  1. The call is put in (or already is in) a conference: manual as-is, inbound
     through the same bridge→conference upgrade, power dialer by lifting the
     seller into `xfer-<id>` (the operator stays in the session, still dialing).
  2. The seller is held and the target — a teammate's browser, or a phone
     number — is dialed in. Only once that ring is placed is the transferring
     agent's leg released (EndConferenceOnExit flipped off first), so any
     failure up to that point leaves the original call exactly as it was.
  3. Target answers → the seller is taken off hold automatically and the call
     carries on, still recording. Target does NOT answer → the original agent's
     browser is rung back; if that isn't answered either (or it was a power-
     dialer call, whose operator is busy dialing) the seller is sent to
     voicemail, filed in the Inbox like any other. Never a silent drop.

Every control endpoint is restricted to the people on the call (the operator,
a teammate rung/joined into it) or a phone admin (CRM_ADMIN_EMAILS).
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from app import auth, compliance, live_calls, phone_admin, phone_settings, presence, twilio_dialer
from app import twilio_telephony as tw
from app.db import pool

log = logging.getLogger("crm.handoff")

router = APIRouter()

STALE_SECS = 4 * 3600  # safety net: drop handoffs whose end webhook never arrived

# Blind transfer timings
TRANSFER_RING_SECS = 25        # how long the target (and the ring-back) rings
SELLER_JOIN_WAIT_SECS = 8.0    # inbound upgrade / PD lift-out: wait for the seller's leg
TRANSFER_SETTLE_SECS = 1.0     # after the ring is placed: catch an instant failure/answer
                               # BEFORE the transferring agent is released
AGENT_END_WAIT_SECS = 6.0      # ring-back: wait for the original agent's leg to really end
RINGBACK_GRACE_SECS = 0.5      # ...and for their browser to go idle after it
VM_REDIRECT_RETRY_SECS = 0.5
FINISHED_TTL_SECS = 900        # how long a finished transfer's late callbacks are ignored

_ENDED = ("completed", "busy", "failed", "no-answer", "canceled")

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
    returned: bool = False          # blind transfer: the ring BACK to the original agent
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
    blind: bool = False                 # blind transfer: nobody is driving — the engine merges/falls back
    releasing: bool = False             # blind transfer, agent NOT yet released: a ring that fails
                                        # now is blind_transfer()'s to handle (abort), not the fallback's
    operator_ended: bool = False        # the operator's leg reported a terminal status
    operator_email: str | None = None
    notice: str | None = None           # operator-facing message (e.g. nobody answered)
    members: list[Member] = field(default_factory=list)
    tried: dict[str, set] = field(default_factory=dict)  # department -> emails already rung
    actions: list[dict] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    def log(self, msg: str) -> None:
        self.actions.append({"t": time.time(), "msg": msg})
        del self.actions[:-100]


_handoffs: dict[str, Handoff] = {}
# conference -> when its blind transfer finished (voicemail / call over). A leg we
# hang up on the way out reports `canceled` AFTER the handoff is forgotten; without
# this its callback looks like a restart orphan and re-redirects the seller.
_finished: dict[str, float] = {}


def get(conference: str) -> Handoff | None:
    return _handoffs.get(conference)


def _forget(conference: str) -> None:
    """Drop a handoff that has run its course, remembering it briefly so late
    status callbacks for its legs are ignored (see _finished)."""
    if _handoffs.pop(conference, None) is not None:
        _finished[conference] = time.time()


def _recently_finished(conference: str) -> bool:
    t = _finished.get(conference)
    return t is not None and time.time() - t < FINISHED_TTL_SECS


def _sweep() -> None:
    now = time.time()
    for k in [k for k, h in _handoffs.items() if now - h.created_at > STALE_SECS]:
        _handoffs.pop(k, None)
    for k in [k for k, t in _finished.items() if now - t > FINISHED_TTL_SECS]:
        _finished.pop(k, None)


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
        if not h.operator_left:  # an operator who left/transferred is free again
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


async def _ring(h: Handoff, *, name: str, target: str, email: str | None, department: str | None,
                blind: bool = False, returned: bool = False) -> Member:
    """Dial one teammate into the conference (auto-holding the seller first).

    blind=True marks the leg's status callback so a CRM restart mid-transfer can
    still finish the job statelessly (hooks_handoff_status), and arms a watchdog
    for a status callback that never arrives — nobody is on the call to notice."""
    sid = await _conference_sid(h)
    if not h.seller_held:
        try:
            await _hold_seller(h, True)
        except tw.TwilioError as e:  # hold is UX, not a hard dependency of the add
            h.log(f"auto-hold failed: {str(e)[:120]}")
    is_client = target.startswith("client:")
    callback = f"/api/twilio/hooks/handoff-status?conf={h.conference}"
    if blind:
        callback += f"&blind=1&seller={h.seller_call_sid}"
    part = await tw.add_participant(
        sid,
        f"client:{h.operator_identity}" if is_client else h.caller_id,
        target,
        label=name[:64] or None,
        timeout_secs=TRANSFER_RING_SECS,
        end_conference_on_exit=False,
        beep="false",
        status_callback=tw.public_url(callback),
    )
    m = Member(call_sid=part.get("call_sid") or "", name=name, target=target,
               email=email, department=department, returned=returned)
    h.members.append(m)
    h.notice = None
    h.log(f"ringing {name} ({'browser' if is_client else target})")
    # helper leg: agent_email only — `agent` stays on the call's primary row so a
    # pass-off isn't counted as a second dial on the team dashboard
    await _log_call(m.call_sid, direction="handoff-member", from_phone=h.caller_id,
                    to_phone=None if is_client else target, status="initiated",
                    agent_email=email, podio_item_id=h.podio_item_id)
    if blind:
        asyncio.get_running_loop().create_task(_ring_watchdog(h.conference, m.call_sid))
    return m


async def _ring_watchdog(conference: str, call_sid: str) -> None:
    """A blind-transfer ring whose status callback was lost must still fall back."""
    await asyncio.sleep(TRANSFER_RING_SECS + 15)
    h = _handoffs.get(conference)
    m = next((m for m in h.members if m.call_sid == call_sid), None) if h else None
    if not m or m.phase != RINGING:
        return
    h.log(f"no status callback for {m.name} — treating the ring as unanswered")
    await _safe_hangup(call_sid)
    await member_status(h, call_sid, "no-answer")


async def _safe_hangup(call_sid: str) -> None:
    try:
        await tw.hangup_call(call_sid)
    except tw.TwilioError:
        pass  # already over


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


async def _note_passoff(h: Handoff, joined: list[str], verb: str = "Passed off") -> None:
    """Best-effort 'AN - Passed off to …' Podio comment (Oscar's prefix system);
    a blind transfer notes 'AN - Transferred to …' once the target has answered."""
    try:
        from app.podio import service as podio_service

        who = ", ".join(joined) or "a teammate"
        await podio_service.add_comment(
            h.podio_item_id, f"AN - {verb} to {who} — {h.operator_name or h.operator_identity}"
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
    _forget(h.conference)


def on_call_ended(call_sid: str) -> None:
    """Terminal status for any leg we track ends/updates the handoff (called from
    the manual/pd/generic status hooks in twilio_routes)."""
    for conf, h in list(_handoffs.items()):
        if h.seller_call_sid == call_sid:
            h.log("seller hung up — call over")
            _forget(conf)
            # nobody may be left to cancel a teammate/target who is still ringing
            ringing = [m.call_sid for m in h.members if m.phase == RINGING and m.call_sid]
            if ringing:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    continue
                for sid in ringing:
                    loop.create_task(_safe_hangup(sid))
        elif h.operator_call_sid == call_sid:
            h.operator_ended = True  # a ring-back may be waiting on this
            if not h.operator_left:
                # operator vanished without clicking Leave: their EOE=true tore the
                # conference down (safe default) — just forget the handoff
                _forget(conf)


def seller_leg_for_hangup(agent_sid: str) -> str | None:
    """The bridged seller leg that ending the agent's manual leg `agent_sid` should
    also end (main.dialer_hangup) — None once the call has been handed on (blind
    transfer / pass-off + Leave): the `call-<agentSid>` entry still names the
    seller, but they are no longer this agent's to hang up."""
    conf = f"call-{agent_sid}"
    entry = live_calls.get(conf)
    if not entry or not entry.lead_call_sid:
        return None
    h = _handoffs.get(conf)
    if (h and h.operator_left) or _recently_finished(conf):
        return None
    if entry.agent_call_sid != agent_sid:  # re-keyed to the transfer target (or cleared)
        return None
    return entry.lead_call_sid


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


def _ident(user: dict) -> str:
    """The user's Twilio Client identity, or "" for a session with no email or
    employee id (identity_for would give every such session the shared
    "crm_agent" identity — which must never count as owning a call)."""
    if not (user.get("email") or user.get("employee_id")):
        return ""
    return tw.identity_for(user)


def _email(user: dict) -> str | None:
    return str(user.get("email") or "").strip().lower() or None


def _require_owner(user: dict, owner_identity: str | None) -> None:
    """Only the agent on the call (or a phone admin) may take control of it. A
    call with no known agent identity can't be attributed, so it isn't locked."""
    if not owner_identity or phone_admin.is_admin(user):
        return
    if _ident(user) != owner_identity.removeprefix("client:"):
        raise HTTPException(403, "that is not your call")


def _may_control(h: Handoff, user: dict, *, members: bool = True) -> bool:
    if phone_admin.is_admin(user):
        return True
    ident = _ident(user)
    if not ident:
        return False
    if ident == h.operator_identity:
        return True
    # a teammate who was rung into / is on the call may work it too (they are the
    # only one left after the operator leaves) — but never `leave` for the operator
    return members and any(
        m.target == f"client:{ident}" and m.phase in (RINGING, JOINED) for m in h.members
    )


def _controlled(conference: str, request: Request, *, members: bool = True) -> Handoff:
    h = _handoffs.get(conference)
    if not h:
        raise HTTPException(404, "no pass-off in progress for this conference")
    if not _may_control(h, _user(request), members=members):
        raise HTTPException(403, "that is not your call")
    return h


def _begin_manual(call_sid: str, user: dict, *, seller_name: str | None = None,
                  podio_item_id: int | None = None) -> Handoff:
    """A manual call already runs in conference call-<agentSid> — register it."""
    conf = f"call-{call_sid}"
    entry = live_calls.get(conf)
    if not entry or not entry.lead_call_sid:
        raise HTTPException(404, "no live manual call found for this leg")
    _require_owner(user, entry.agent)
    if entry.status != "live":
        raise HTTPException(409, "wait until the seller answers")
    mine = not entry.agent or entry.agent == _ident(user)
    h = _handoffs.get(conf) or Handoff(
        conference=conf, kind="manual",
        seller_call_sid=entry.lead_call_sid, seller_phone=entry.lead_phone or "",
        seller_name=seller_name or entry.lead_name or "",
        podio_item_id=podio_item_id or entry.podio_item_id,
        operator_identity=entry.agent or _ident(user),
        operator_name=str(user.get("name") or "") if mine else "",
        operator_email=_email(user) if mine else None,
        caller_id=entry.caller_id or "", operator_call_sid=entry.agent_call_sid,
    )
    _handoffs[conf] = h
    return h


async def _begin_inbound(call_sid: str, user: dict, *, seller_name: str | None = None,
                         podio_item_id: int | None = None) -> Handoff:
    """Upgrade an answered inbound <Dial><Client> bridge to conference inb-<parent>:
    the agent's leg is redirected in, which ends the caller's <Dial>, whose action
    (hooks_inbound_done) sees the pending upgrade and sends the caller in too."""
    # the browser leg is the CHILD of the caller's leg — the conference is
    # named after the parent so the Dial action can find the pending upgrade
    try:
        leg = await tw.fetch_call(call_sid)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    parent = leg.get("parent_call_sid")
    if not parent:
        raise HTTPException(409, "this doesn't look like an answered inbound leg")
    answered_by = str(leg.get("to") or "")
    _require_owner(user, answered_by if answered_by.startswith("client:") else None)
    conf = f"inb-{parent}"
    if conf in _handoffs:
        return _handoffs[conf]
    entry = live_calls.get(parent)
    mine = not answered_by.startswith("client:") or answered_by.removeprefix("client:") == _ident(user)
    h = Handoff(
        conference=conf, kind="inbound",
        seller_call_sid=parent,
        seller_phone=(entry.lead_phone if entry else "") or leg.get("from") or "",
        seller_name=seller_name or "",
        podio_item_id=podio_item_id,
        operator_identity=answered_by.removeprefix("client:") if answered_by.startswith("client:") else _ident(user),
        operator_name=str(user.get("name") or "") if mine else "",
        operator_email=_email(user) if mine else None,
        caller_id=(entry.caller_id if entry else "") or leg.get("to") or "",
        operator_call_sid=call_sid,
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
        # the conference recording is filed under the CALLER's row (the bridge
        # recording is already there, so this piece becomes a linked segment) —
        # the browser leg has no call_logs row of its own to hold it
        "agent": parent,
    }))
    try:
        await tw.redirect_call(call_sid, url)
    except tw.TwilioError as e:
        _handoffs.pop(conf, None)
        raise HTTPException(502, f"could not upgrade the call: {str(e)[:150]}")
    live_calls.update(parent, conference=conf)  # the Monitoring page can now coach it
    h.log("inbound call upgraded to a conference")
    # the upgrade consumes the <Dial> action that normally marks the call answered
    # and attributes it — do both here, now that we know who took it
    name, email = (h.operator_name or None, h.operator_email) if mine else (None, None)
    await _log_call(parent, answered_by="agent", agent=name or h.operator_identity or None,
                    agent_email=email)
    return h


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
        h = _begin_manual(body.call_sid, user, seller_name=body.seller_name,
                          podio_item_id=body.podio_item_id)
        return {"ok": True, "state": serialize(h)}

    if body.kind == "pd":
        if not body.session_id:
            raise HTTPException(400, "session_id is required for a power-dialer pass-off")
        owner = twilio_dialer.get_session(body.session_id)
        if owner:  # checked BEFORE the lift-out moves anyone
            _require_owner(user, owner.agent_identity)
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
            operator_identity=ident, operator_name=name, operator_email=_email(user),
            caller_id=out.get("caller") or (sess.caller_id if sess else ""),
        )
        _handoffs[conf] = h
        # the browser hops conferences with these (hooks_voice Mode=handoff verifies)
        signed = tw.sign_query("handoff", {"Conf": conf})
        params = dict(parse_qsl(signed.split("?", 1)[1], keep_blank_values=True))
        params["Mode"] = "handoff"
        return {"ok": True, "state": serialize(h), "connect_params": params}

    if body.kind == "inbound":
        h = await _begin_inbound(body.call_sid, user, seller_name=body.seller_name,
                                 podio_item_id=body.podio_item_id)
        return {"ok": True, "state": serialize(h)}

    raise HTTPException(400, "kind must be manual, pd or inbound")


class AddIn(BaseModel):
    conference: str
    department: str | None = None   # round-robin among available members
    email: str | None = None        # specific person (senior pull-in)
    number: str | None = None       # raw PSTN escape hatch
    name: str | None = None         # display name for `number`


@router.post("/api/calls/handoff/add")
async def handoff_add(body: AddIn, request: Request) -> dict:
    h = _controlled(body.conference, request)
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
async def handoff_hold(body: HoldIn, request: Request) -> dict:
    h = _controlled(body.conference, request)
    try:
        await _hold_seller(h, body.hold)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    return {"ok": True, "state": serialize(h)}


class DropIn(ConfIn):
    call_sid: str


@router.post("/api/calls/handoff/drop")
async def handoff_drop(body: DropIn, request: Request) -> dict:
    h = _controlled(body.conference, request)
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
async def handoff_leave(body: ConfIn, request: Request) -> dict:
    # `leave` hangs up the OPERATOR's leg — theirs (or an admin's) alone to press
    h = _controlled(body.conference, request, members=False)
    try:
        await leave(h)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e)[:200])
    return {"ok": True, "state": serialize(h)}


@router.get("/api/calls/handoff/state")
async def handoff_state(conference: str, request: Request) -> dict:
    h = _controlled(conference, request)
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
                operator = h.operator_name or h.operator_identity
                if m.returned:  # their own blind transfer coming back unanswered
                    tried = next((x.name for x in h.members if not x.returned), "the transfer target")
                    operator = f"Unanswered transfer to {tried} — the caller is back with you"
                return {"found": True, "operator": operator,
                        "seller_name": h.seller_name, "seller_phone": h.seller_phone,
                        "podio_item_id": h.podio_item_id, "conference": h.conference,
                        "transfer": h.blind, "returned": m.returned}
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
        if m.phase == JOINED:
            return  # duplicate callback
        m.phase = JOINED
        h.log(f"{m.name} joined the call")
        if h.blind:
            await _transfer_connected(h, m)
    elif status in ("completed", "busy", "failed", "no-answer", "canceled"):
        if m.phase in (NO_ANSWER, LEFT):
            return  # duplicate callback / the watchdog already handled it
        was_ringing = m.phase == RINGING
        m.phase = NO_ANSWER if was_ringing else LEFT
        h.log(f"{m.name} {'did not answer' if was_ringing else 'left the call'}")
        if was_ringing and h.blind:
            if h.releasing:
                # the transferring agent is still on the call: blind_transfer() sees
                # the dead ring at its checkpoint and aborts — no fallback to run
                return
            # nobody is on the call to react — ring the original agent back, else voicemail
            await _transfer_unanswered(h, m)
            return
        if was_ringing and m.department and not h.operator_left:
            await _advance_round_robin(h, m)
        await _maybe_end_conference(h)


@router.post("/api/twilio/hooks/handoff-status")
async def hooks_handoff_status(request: Request, conf: str, blind: str | None = None,
                               seller: str | None = None) -> Response:
    form = await _verified_form(request)
    call_sid, status = form.get("CallSid", ""), form.get("CallStatus", "")
    await _log_call(call_sid, direction="handoff-member", status=status,
                    duration_secs=int(form["CallDuration"]) if form.get("CallDuration", "").isdigit() else None)
    h = _handoffs.get(conf)
    if h:
        await member_status(h, call_sid, status)
    elif blind == "1" and seller:
        await _orphan_transfer_status(conf, seller, status)
    return Response(status_code=204)


async def _orphan_transfer_status(conf: str, seller_sid: str, status: str) -> None:
    """A blind-transfer leg reported in but the CRM no longer holds the transfer
    (it restarted mid-ring, or the call is already over). The seller is on hold
    with nobody driving, so finish the job from the callback alone — the
    Twilio-signed URL carries everything needed. All best-effort: when the call
    has simply ended these lookups find nothing."""
    if _recently_finished(conf):
        return  # this process already finished that transfer (voicemail / call over):
        #         a leg it hung up is just reporting `canceled` — do NOT redirect again
    try:
        if status == "in-progress":          # target answered -> merge them
            c = await tw.conference_by_name(conf)
            if c:
                await tw.update_participant(c["sid"], seller_sid, hold=False)
        elif status == "completed":          # target hung up -> don't strand the seller
            c = await tw.conference_by_name(conf)
            if c:
                await tw.end_conference(c["sid"])
        elif status in ("busy", "failed", "no-answer", "canceled"):
            await tw.redirect_call(seller_sid, tw.public_url("/api/twilio/hooks/transfer-vm"))
            await _log_call(seller_sid, transfer_outcome="voicemail")
    except tw.TwilioError:
        pass


# ---------------------------------------------------------------------------
# Blind (cold) transfer
# ---------------------------------------------------------------------------

class TransferBlocked(Exception):
    """The transfer target failed the dialing gate (test allowlist / DNC /
    calling window / per-day cap)."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


async def _transfer_target(*, email: str | None, number: str | None, operator_identity: str) -> dict:
    """Who to ring: {name, target, email, internal}. A teammate (picked by email,
    or recognised by their number on file) rings in their CRM browser when they
    are available, else on that number; anything else is an outside number."""
    if not email and not number:
        raise HTTPException(400, "pass a teammate or a number to transfer to")
    try:
        roster = await _roster()
    except Exception:  # noqa: BLE001 — a roster blip must not block a plain number transfer
        if email:
            raise HTTPException(503, "the team roster is unavailable — try again")
        roster = []
    row = None
    if email:
        row = next((r for r in roster if (r.get("email") or "").lower() == email.strip().lower()), None)
        if not row:
            raise HTTPException(404, "no such team member")
    else:
        d = compliance.last10(number)
        row = next((r for r in roster if r.get("number") and compliance.last10(r["number"]) == d), None)
    if row:
        ident = tw.identity_for_email(row.get("email"))
        if ident and ident == operator_identity:
            raise HTTPException(400, "you can't transfer a call to yourself")
        name = row.get("name") or row.get("email") or ""
        avail = _available([row])
        if avail:
            return {"name": name, "target": f"client:{avail[0]['identity']}",
                    "email": row.get("email"), "internal": True}
        # the ROSTER's number only: a caller-supplied to_number riding along with
        # an email must never be dialed under the teammate's "internal" exemption
        # (that skips DNC / calling window / caps)
        dial = row.get("number")
        if not dial:
            raise HTTPException(409, f"{name} is not available and has no number on file")
        return {"name": name, "target": tw.normalize_e164(dial), "email": row.get("email"), "internal": True}
    e164 = tw.normalize_e164(number)
    return {"name": e164, "target": e164, "email": None, "internal": False}


async def _gate_transfer_target(t: dict) -> None:
    """A transfer dials a NEW number, so it passes the dialing gate first. An
    outside number gets the full compliance gate (test allowlist, DNC, calling
    window, per-day caps — failing closed if it can't run); a teammate's own
    number is an internal call, held only to the test-mode allowlist."""
    if t["target"].startswith("client:"):
        return
    if t["internal"]:
        if compliance.test_blocked(t["target"]):
            raise TransferBlocked(["test mode: only allowlisted test numbers may be contacted"])
        return
    from app import twilio_routes  # runtime import — twilio_routes imports this module

    try:
        reasons = await twilio_routes.compliance_gate(t["target"], None)
    except Exception:  # noqa: BLE001
        log.exception("transfer compliance gate failed — blocking the transfer")
        reasons = ["the compliance check is unavailable"]
    if reasons:
        raise TransferBlocked(list(reasons))


async def _wait_seller_in(h: Handoff) -> bool:
    """The conference is live AND the seller's leg is in it. An inbound upgrade /
    PD lift-out moves the seller asynchronously; dialing a target in (or letting
    the agent go) before the seller has landed would transfer an empty room."""
    deadline = time.time() + SELLER_JOIN_WAIT_SECS
    while True:
        try:
            sid = await _conference_sid(h)
            if any(p.get("call_sid") == h.seller_call_sid for p in await tw.list_participants(sid)):
                return True
        except (HTTPException, tw.TwilioError):
            pass
        if time.time() >= deadline:
            return False
        await asyncio.sleep(0.5)


def _pd_session_for(call_sid: str, session_id: str | None) -> tuple[twilio_dialer.PDSession | None, str | None]:
    """(session, bridged seller leg) for a power-dialer transfer. The browser only
    knows its own parked leg, so accept that, the seller's leg, or a session id."""
    for s in twilio_dialer.all_sessions():
        if s.state == "done":
            continue
        if call_sid in s.legs:
            return s, call_sid
        if s.agent_call_sid == call_sid or (session_id and s.id == session_id):
            return s, s.operator_call_sid
    return None, None


async def blind_transfer(user: dict, *, call_sid: str, to_number: str | None = None,
                         to_email: str | None = None, session_id: str | None = None) -> dict:
    """Blind (cold) transfer of the caller's live call — see the module docstring.

    `call_sid` is the sid the browser holds (its own Device leg) for every call
    type; the call type is worked out here. Raises HTTPException (403 = not your
    call) / TransferBlocked / TwilioError; whenever it raises, the original call
    is still up with the agent on it — except a power-dialer call that had
    already been lifted out, which is sent to voicemail instead."""
    _sweep()
    me = _ident(user)

    # 1. Which call is this, and is it theirs? Nothing is touched yet.
    existing = next((x for x in _handoffs.values()
                     if x.operator_call_sid == call_sid and not x.operator_left), None)
    entry = live_calls.get(f"call-{call_sid}")
    sess, pd_seller = (None, None) if (existing or entry) else _pd_session_for(call_sid, session_id)
    if existing:
        kind, owner = existing.kind, existing.operator_identity
    elif entry:
        kind, owner = "manual", entry.agent
    elif sess:
        kind, owner = "pd", sess.agent_identity
    else:
        kind, owner = "inbound", None  # _begin_inbound checks the answering leg
    _require_owner(user, owner)
    if sess and not pd_seller:
        raise HTTPException(409, "no bridged power-dialer call to transfer")
    # a PD seller we lift out here has no agent with them until the target answers
    lifted = bool(sess)

    # 2. Who to, and may we dial them? Still nothing touched.
    target = await _transfer_target(email=to_email, number=to_number, operator_identity=owner or me)
    await _gate_transfer_target(target)

    # 3. Get the seller into a conference the target can be dialed into.
    if existing:
        h = existing
    elif kind == "manual":
        h = _begin_manual(call_sid, user)
    elif sess:
        out = await twilio_dialer.begin_handoff(sess.id, pd_seller, blind=True)
        if not out:
            raise HTTPException(409, "no bridged power-dialer call to transfer")
        lead = out["lead"]
        h = Handoff(
            conference=out["conference"], kind="pd",
            seller_call_sid=pd_seller, seller_phone=lead.phone, seller_name=lead.name,
            podio_item_id=int(lead.lead_id) if str(lead.lead_id).isdigit() else None,
            operator_identity=sess.agent_identity,
            operator_name=str(user.get("name") or "") if me == sess.agent_identity else "",
            operator_email=_email(user) if me == sess.agent_identity else None,
            caller_id=out.get("caller") or sess.caller_id,
        )
        _handoffs[h.conference] = h
    else:
        h = await _begin_inbound(call_sid, user)

    by = h.operator_email or h.operator_identity
    to = target["email"] or target["target"]
    if kind != "manual" and not await _wait_seller_in(h):
        if lifted:  # already lifted out of the session — never leave them in limbo
            await _to_voicemail(h, "failed")
            raise HTTPException(502, "the transfer could not be set up — the caller was sent to voicemail")
        raise HTTPException(409, "the call could not be moved for transfer — you are still connected, try again")

    # 4. Ring the target (the seller goes on hold). The agent is still on the call.
    #    `blind` goes on BEFORE the ring: the target's status callback can land
    #    while _ring() is still awaiting, and it must take the blind path. While
    #    `releasing` is set (the agent is still on the call) a ring that dies is
    #    ours to handle below — the fallback (ring-back/voicemail) must not run.
    was_blind = h.blind
    on_call = bool(h.operator_call_sid)
    h.blind, h.releasing = True, on_call
    try:
        m = await _ring(h, name=target["name"], target=target["target"], email=target["email"],
                        department=None, blind=True)
    except (tw.TwilioError, HTTPException):
        h.blind, h.releasing = was_blind, False
        if lifted:
            await _to_voicemail(h, "failed")
        else:
            await _unhold_quietly(h)
        raise

    # 4b. Give an instant failure (softphone not registered, carrier reject) or an
    #     instant answer a moment to show up, and ask Twilio outright in case the
    #     callback beat our own bookkeeping. The agent is released ONLY while the
    #     target is ringing or connected.
    await _settle(h, m)
    h.releasing = False
    if m.phase in (NO_ANSWER, LEFT):
        if not on_call:
            # power dialer: no agent in the room — member_status already ran the
            # fallback (voicemail); tell the operator the truth
            raise HTTPException(409, f"{target['name']} could not be reached — the caller was sent to voicemail")
        h.blind = was_blind
        h.log(f"transfer to {target['name']} failed at once — the agent stays on the call")
        await _unhold_quietly(h)
        # a target that answered and dropped within the window had taken the call over
        live_calls.update(h.conference if kind == "manual" else h.seller_call_sid,
                          agent=h.operator_identity or None, agent_call_sid=h.operator_call_sid)
        raise HTTPException(409, f"{target['name']} could not be reached — you are still on the call")
    if m.phase == JOINED and h.seller_held:
        await _unhold_quietly(h)  # already connected: the seller must not stay on hold

    # 5. Release the transferring agent. EndConferenceOnExit goes off FIRST — if
    #    that fails, hanging up would end the conference and drop the seller, so
    #    the transfer is undone instead. A ring that fails from here on rings the
    #    agent back — _transfer_unanswered waits for this leg to have ended.
    if h.operator_call_sid:
        try:
            await tw.update_participant(await _conference_sid(h), h.operator_call_sid,
                                        end_conference_on_exit=False)
        except (tw.TwilioError, HTTPException) as e:
            h.blind = was_blind
            if m.phase == RINGING:
                m.phase = LEFT
                await _safe_hangup(m.call_sid)
            await _unhold_quietly(h)
            raise HTTPException(502, f"could not release your line — you are still on the call: {str(e)[:120]}")
        # BEFORE the hangup: its status webhook can land while we await Twilio, and
        # on_call_ended() forgets a handoff whose operator vanished without leaving
        h.operator_left = True
        await _safe_hangup(h.operator_call_sid)
    h.operator_left = True
    h.log(f"blind transfer to {target['name']} by {h.operator_name or h.operator_identity}")
    # Monitoring/busy: the original agent is free; the call isn't theirs any more
    # (unless the target already answered — then _transfer_connected made it theirs)
    if m.phase != JOINED:
        live_calls.update(h.conference if kind == "manual" else h.seller_call_sid,
                          agent=None, agent_call_sid=None)
    for sid in {h.seller_call_sid, h.operator_call_sid if kind == "manual" else None} - {None}:
        # the outcome only while it is still open — answered/no-answer is already on the row
        await _log_call(sid, transferred_by=by, transferred_to=to,
                        transfer_outcome="ringing" if m.phase == RINGING else None)
    return {"kind": kind, "conference": h.conference, "transferred_to": to,
            "target": target["name"], "browser": target["target"].startswith("client:")}


async def _settle(h: Handoff, m: Member) -> None:
    """Wait up to TRANSFER_SETTLE_SECS for the freshly placed ring to fail or be
    answered, then (still ringing as far as we know) ask Twilio for the leg's
    real state — a status callback that arrived before the member was registered
    was dropped. Only a terminal state is acted on; an answer arrives by callback."""
    deadline = time.time() + TRANSFER_SETTLE_SECS
    while m.phase == RINGING and time.time() < deadline:
        await asyncio.sleep(0.1)
    if m.phase != RINGING or not m.call_sid:
        return
    try:
        status = str((await tw.fetch_call(m.call_sid)).get("status") or "")
    except Exception:  # noqa: BLE001 — a failed lookup just means "still ringing"
        return
    if status in _ENDED and m.phase == RINGING:
        await member_status(h, m.call_sid, status)


async def _operator_gone(h: Handoff) -> None:
    """Hold a ring-back until the original agent's leg has actually ended: their
    browser rejects a second call while it is still on the first, which used to
    send the seller straight to voicemail while the release was in flight."""
    deadline = time.time() + AGENT_END_WAIT_SECS
    while not h.operator_ended:
        try:
            if str((await tw.fetch_call(h.operator_call_sid)).get("status") or "") in _ENDED:
                h.operator_ended = True
                break
        except Exception:  # noqa: BLE001
            pass
        if time.time() >= deadline:
            h.log("the original agent's leg did not report ending — ringing back anyway")
            return
        await asyncio.sleep(0.4)
    if RINGBACK_GRACE_SECS:
        await asyncio.sleep(RINGBACK_GRACE_SECS)


async def _unhold_quietly(h: Handoff) -> None:
    for attempt in range(3):
        try:
            await _hold_seller(h, False)
            return
        except HTTPException:
            return  # the conference is gone — nothing to unhold
        except tw.TwilioError as e:
            h.log(f"unhold failed (try {attempt + 1}): {str(e)[:100]}")
            await asyncio.sleep(0.5)


async def _transfer_connected(h: Handoff, m: Member) -> None:
    """The transfer target (or the original agent, rung back) picked up: merge
    them with the seller, who has been on hold."""
    await _unhold_quietly(h)
    outcome = "returned" if m.returned else "answered"
    h.log(f"transfer {outcome}: {m.name} is with the seller")
    key = h.conference if h.kind == "manual" else h.seller_call_sid
    live_calls.update(key, agent=m.target.removeprefix("client:") if m.target.startswith("client:") else None,
                      agent_call_sid=m.call_sid)
    for sid in {h.seller_call_sid, h.operator_call_sid if h.kind == "manual" else None} - {None}:
        await _log_call(sid, transfer_outcome=outcome)
    if not m.target.startswith("client:"):
        await _notify_recording(h)
    if h.podio_item_id and not m.returned:
        asyncio.get_running_loop().create_task(_note_passoff(h, [m.name], verb="Transferred"))


async def _notify_recording(h: Handoff) -> None:
    """An outside party just joined a call that may be recorded — they haven't
    heard the notice the seller got. Announce it into the conference."""
    try:
        from app import twilio_routes  # runtime import — twilio_routes imports this module

        cfg = await twilio_routes._cfg()
        if cfg.get("record_calls") and cfg.get("recording_notice"):
            twilio_routes._announce_recording_bg(h.conference)
    except Exception:  # noqa: BLE001 — a notice must never break the transferred call
        log.exception("recording notice after transfer failed (%s)", h.conference)


async def _transfer_unanswered(h: Handoff, m: Member) -> None:
    """The transfer target didn't pick up. Ring the original agent's browser back
    (once); if that can't be done or isn't answered either, voicemail. A power-
    dialer operator is parked in their session — their browser would auto-reject
    a second call — so a PD transfer goes straight to voicemail."""
    if not m.returned and h.operator_call_sid and h.operator_identity:
        try:
            await _operator_gone(h)
            if _handoffs.get(h.conference) is not h or not h.blind:
                return  # the call ended, or the transfer was undone, while we waited
            await _ring(h, name=h.operator_name or "the original agent",
                        target=f"client:{h.operator_identity}", email=h.operator_email,
                        department=None, blind=True, returned=True)
            for sid in {h.seller_call_sid, h.operator_call_sid if h.kind == "manual" else None} - {None}:
                await _log_call(sid, transfer_outcome="no-answer")
            return
        except Exception as e:  # noqa: BLE001 — whatever went wrong, the seller still gets voicemail
            h.log(f"could not ring the original agent back: {str(getattr(e, 'detail', e))[:120]}")
    await _to_voicemail(h, "voicemail")


async def _to_voicemail(h: Handoff, outcome: str) -> None:
    """Last resort for a transfer nobody took: the seller leaves a message
    (filed in the Inbox by hooks_transfer_vm_done) instead of being dropped."""
    _forget(h.conference)
    _finished[h.conference] = time.time()  # even when the handoff was already dropped
    h.log("transfer unanswered — seller sent to voicemail")
    for m in h.members:
        if m.phase == RINGING:
            m.phase = NO_ANSWER
            await _safe_hangup(m.call_sid)
    for attempt in (1, 2):
        try:
            await tw.redirect_call(h.seller_call_sid, tw.public_url("/api/twilio/hooks/transfer-vm"))
            break
        except tw.TwilioError as e:  # usually: the seller already hung up
            log.warning("transfer voicemail redirect failed (%s, try %d): %s", h.seller_call_sid, attempt, e)
            if attempt == 1:
                await asyncio.sleep(VM_REDIRECT_RETRY_SECS)
                continue
            # never leave the seller in a silent room / on hold music with nobody
            # coming: end the conference cleanly (a no-op when the call is over)
            outcome = "failed"
            try:
                await tw.end_conference(await _conference_sid(h))
                h.log("voicemail redirect failed twice — conference ended")
            except (tw.TwilioError, HTTPException):
                pass
    for sid in {h.seller_call_sid, h.operator_call_sid if h.kind == "manual" else None} - {None}:
        await _log_call(sid, transfer_outcome=outcome)


@router.post("/api/twilio/hooks/transfer-vm")
async def hooks_transfer_vm(request: Request) -> Response:
    """TwiML for a seller whose blind transfer went unanswered: take a message."""
    await _verified_form(request)
    return _xml(tw.twiml(
        tw.verb_say("Sorry, no one is available to take your call right now. "
                    "Please leave a message after the tone and we will call you right back."),
        tw.verb_record_voicemail(tw.public_url("/api/twilio/hooks/transfer-vm-done"),
                                 transcribe_callback=tw.public_url("/api/twilio/hooks/inbound-vm-text")),
        tw.verb_hangup(),
    ))


@router.post("/api/twilio/hooks/transfer-vm-done")
async def hooks_transfer_vm_done(request: Request) -> Response:
    """File the message like any voicemail. On a leg WE dialed (manual / power
    dialer) the seller is `To` and our line is `From` — store it the way the
    Inbox reads voicemails: from the seller, to our number."""
    form = await _verified_form(request)
    outbound = (form.get("Direction") or "").startswith("outbound")
    seller, line = (form.get("To"), form.get("From")) if outbound else (form.get("From"), form.get("To"))
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO crm.inbound_voicemails
                    (call_sid, from_phone, to_phone, recording_sid, recording_url, duration_secs)
                VALUES ($1,$2,$3,$4,$5,$6)
                """,
                form.get("CallSid"), seller, line,
                form.get("RecordingSid"), form.get("RecordingUrl"),
                int(form["RecordingDuration"]) if form.get("RecordingDuration", "").isdigit() else None,
            )
    except Exception:  # noqa: BLE001 — still say goodbye; never lose it silently
        log.exception("transfer voicemail insert failed (call=%s)", form.get("CallSid"))
    await _log_call(form.get("CallSid", ""), transfer_outcome="voicemail")
    return _xml(tw.twiml(tw.verb_say("Thank you. Goodbye."), tw.verb_hangup()))
