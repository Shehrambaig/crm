"""Server-side multi-line power dialer on the CRM's own Twilio account.

This replaces the smrtDialer campaign puppet (app/smrtdialer_campaign.py +
app/powerdialer_runner.py) with the real thing: the CRM originates the legs, so
there is no reverse-engineered protocol, no audio-bridge seam, and no per-seat
smrtDialer fee. Same operator policy as the puppet build, now enforceable:

  1. The agent's browser Device connects with {Mode:"pd", Session:<id>} and is
     parked in conference "pd-<id>" (their leg ends the conference on exit).
  2. pump() REST-originates up to `lines` lead calls at once, with answering-
     machine detection (DetectMessageEnd) and the company's 30s ring cap.
  3. Answer webhook → policy:
       * human + operator free  → bridge into the agent's conference
       * human + operator busy  → surplus policy: play the identification clip
         or hang up — either way it counts as an ABANDONED call
       * machine_end_*          → <Play> the VM clip (fires at greeting end ≈
         the beep — a true server-side voicemail drop) and hang up
  4. 'completed' status events free lines/the operator → pump() refills.
  5. Abandonment governor (FTC TSR safe harbor): once abandoned humans exceed
     3% of human answers, the session ratchets to single-line for its remainder.

The engine holds sessions in process memory (matches the single-worker uvicorn
deployment) and never touches the DB or HTTP directly beyond the injected `tw`
module — tests swap `tw` for a fake and drive the policy synchronously.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field

from app import twilio_telephony as tw_real

# Indirection for tests: monkeypatch twilio_dialer.tw with a fake REST layer.
tw = tw_real

# Leg phases a tile can be in (terminal ones free the line).
ACTIVE_PHASES = {"dialing", "ringing", "answered", "bridged", "vm_dropping"}
TERMINAL_PHASES = {"done", "no_answer", "failed", "vm_dropped", "abandoned", "canceled"}

ABANDON_LIMIT = 0.03  # FTC TSR safe harbor: <3% of live human answers abandoned


@dataclass
class Lead:
    lead_id: str
    phone: str
    name: str = ""


@dataclass
class Leg:
    lead: Lead
    call_sid: str | None = None
    phase: str = "dialing"
    answered_by: str | None = None
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None


@dataclass
class PDSession:
    id: str
    agent_identity: str
    caller_id: str
    lines: int
    queue: list[Lead]
    vm_clip_id: int | None = None
    surplus_clip_id: int | None = None  # operator-busy message (falls back to vm_clip_id)
    surplus_policy: str = "hangup"  # "hangup" | "message" (play the id clip first)
    dial_after: float = 0.0         # don't originate before this (text-first grace period)
    state: str = "waiting_agent"    # waiting_agent | running | stopping | done
    effective_lines: int = 0
    operator_call_sid: str | None = None
    agent_call_sid: str | None = None   # the agent's parked leg — what a whisper coaches
    legs: dict[str, Leg] = field(default_factory=dict)          # by call_sid
    pending: list[Leg] = field(default_factory=list)            # originate failed to return a sid yet
    humans_bridged: int = 0
    humans_abandoned: int = 0
    vm_dropped: int = 0
    completed: int = 0
    actions: list[dict] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def log(self, msg: str) -> None:
        self.actions.append({"t": time.time(), "msg": msg})
        del self.actions[:-200]  # keep the tail


_sessions: dict[str, PDSession] = {}


def conference_name(session_id: str) -> str:
    return f"pd-{session_id}"


def get_session(session_id: str) -> PDSession | None:
    return _sessions.get(session_id)


def all_sessions() -> list[PDSession]:
    return list(_sessions.values())


def start_session(
    *,
    agent_identity: str,
    caller_id: str,
    leads: list[Lead],
    lines: int,
    vm_clip_id: int | None,
    surplus_policy: str = "hangup",
    surplus_clip_id: int | None = None,
    dial_delay_secs: int = 0,
) -> PDSession:
    s = PDSession(
        id=uuid.uuid4().hex[:12],
        agent_identity=agent_identity,
        caller_id=caller_id,
        lines=max(1, lines),
        effective_lines=max(1, lines),
        queue=list(leads),
        vm_clip_id=vm_clip_id,
        surplus_clip_id=surplus_clip_id,
        surplus_policy=surplus_policy,
        dial_after=time.time() + max(0, dial_delay_secs),
    )
    _sessions[s.id] = s
    s.log(f"session created: {len(leads)} leads, {s.lines} lines, caller {caller_id}")
    if dial_delay_secs > 0:
        s.log(f"dialing holds for {dial_delay_secs}s (text-first grace period)")
    return s


def _active_legs(s: PDSession) -> list[Leg]:
    live = [l for l in s.legs.values() if l.phase in ACTIVE_PHASES]
    return live + [l for l in s.pending if l.phase in ACTIVE_PHASES]


def _abandon_rate(s: PDSession) -> float:
    total = s.humans_bridged + s.humans_abandoned
    return (s.humans_abandoned / total) if total else 0.0


def _signed_clip(clip_id: int | None) -> str | None:
    if not clip_id:
        return None
    return tw.public_url(tw.sign_path(f"/api/twilio/hooks/vm-clip/{clip_id}"))


def _clip_url(s: PDSession) -> str | None:
    return _signed_clip(s.vm_clip_id)


def _surplus_clip_url(s: PDSession) -> str | None:
    """The operator-busy abandonment message — its own clip when armed, else the
    machine-VM clip (better an identification message than dead air)."""
    return _signed_clip(s.surplus_clip_id) or _signed_clip(s.vm_clip_id)


async def agent_joined(session_id: str, agent_call_sid: str | None = None) -> PDSession | None:
    """The agent's Device leg reached the conference TwiML — start dialing."""
    s = _sessions.get(session_id)
    if not s:
        return None
    async with s.lock:
        if agent_call_sid:
            s.agent_call_sid = agent_call_sid
        if s.state == "waiting_agent":
            s.state = "running"
            s.log("agent joined — dialing begins")
            _schedule_delayed_pump(s)  # no-op unless a text-first hold is active
        await _pump_locked(s)
    return s


async def pump(session_id: str) -> None:
    s = _sessions.get(session_id)
    if not s:
        return
    async with s.lock:
        await _pump_locked(s)


async def _delayed_pump(session_id: str, delay: float) -> None:
    await asyncio.sleep(max(0.0, delay))
    await pump(session_id)


def _schedule_delayed_pump(s: PDSession) -> None:
    remaining = s.dial_after - time.time()
    if remaining > 0:
        asyncio.get_running_loop().create_task(_delayed_pump(s.id, remaining + 0.1))


async def _pump_locked(s: PDSession) -> None:
    """Fill free lines from the queue. Callers hold s.lock."""
    if s.state != "running":
        return
    if time.time() < s.dial_after:  # text-first grace period — a timer re-pumps
        return
    while len(_active_legs(s)) < s.effective_lines and s.queue:
        lead = s.queue.pop(0)
        leg = Leg(lead=lead)
        s.pending.append(leg)
        try:
            out = await tw.originate_call(
                lead.phone,
                s.caller_id,
                url=tw.public_url(f"/api/twilio/hooks/pd/answer?session={s.id}&lead={lead.lead_id}"),
                status_callback=tw.public_url(f"/api/twilio/hooks/pd/status?session={s.id}&lead={lead.lead_id}"),
                machine_detection="DetectMessageEnd",
                machine_detection_timeout=30,
                timeout_secs=30,
            )
            leg.call_sid = out.get("sid")
            s.legs[leg.call_sid] = leg
            s.log(f"dialing {lead.name or lead.phone} ({leg.call_sid})")
        except tw_real.TwilioError as e:
            leg.phase = "failed"
            leg.ended_at = time.time()
            s.log(f"originate failed for {lead.phone}: {e}")
        finally:
            if leg in s.pending:
                s.pending.remove(leg)
    if not s.queue and not _active_legs(s):
        s.state = "done"
        s.log("queue drained — session done")


async def handle_answer(session_id: str, lead_id: str, call_sid: str, answered_by: str | None) -> str:
    """Answer webhook → the TwiML this leg should execute, per policy."""
    s = _sessions.get(session_id)
    if not s:
        return tw.twiml(tw.verb_hangup())
    async with s.lock:
        leg = s.legs.get(call_sid)
        if leg is None:  # webhook raced originate's HTTP response — adopt the leg
            leg = Leg(lead=Lead(lead_id=lead_id, phone=""), call_sid=call_sid)
            s.legs[call_sid] = leg
        leg.answered_by = answered_by
        who = leg.lead.name or leg.lead.phone or lead_id

        if s.state in ("stopping", "done"):
            leg.phase = "canceled"
            leg.ended_at = time.time()
            return tw.twiml(tw.verb_hangup())

        if answered_by and answered_by.startswith("machine"):
            clip = _clip_url(s)
            if clip:
                # DetectMessageEnd fires at greeting end ≈ the beep; a short pause
                # lets recording start so the message is captured in full.
                leg.phase = "vm_dropped"
                leg.ended_at = time.time()
                s.vm_dropped += 1
                s.log(f"machine on {who} — VM clip dropped")
                return tw.twiml(tw.verb_pause(1), tw.verb_play(clip), tw.verb_hangup())
            leg.phase = "done"
            leg.ended_at = time.time()
            s.log(f"machine on {who} — no clip armed, hung up")
            return tw.twiml(tw.verb_hangup())

        if answered_by == "fax":
            leg.phase = "failed"
            leg.ended_at = time.time()
            return tw.twiml(tw.verb_hangup())

        # human (or unknown — treat as human, never risk hanging up on a person silently)
        if s.operator_call_sid is None:
            s.operator_call_sid = call_sid
            leg.phase = "bridged"
            s.humans_bridged += 1
            s.log(f"HUMAN on {who} — bridged to operator")
            return tw.twiml(
                tw.verb_conference(conference_name(s.id), start_on_enter=True, end_on_exit=False)
            )

        # surplus human while the operator is busy — an abandoned call by TSR rules
        leg.phase = "abandoned"
        leg.ended_at = time.time()
        s.humans_abandoned += 1
        s.log(f"surplus HUMAN on {who} while operator busy — abandoned ({_abandon_rate(s):.0%})")
        if _abandon_rate(s) > ABANDON_LIMIT and s.effective_lines > 1:
            s.effective_lines = 1
            s.log(f"abandonment governor: rate {_abandon_rate(s):.0%} > {ABANDON_LIMIT:.0%} — single-line for the rest of this session")
        clip = _surplus_clip_url(s)
        if s.surplus_policy == "message" and clip:
            # TSR abandonment message: identify the caller + callback number, no pitch.
            return tw.twiml(tw.verb_play(clip), tw.verb_hangup())
        return tw.twiml(tw.verb_hangup())


async def handle_status(session_id: str, lead_id: str, call_sid: str, status: str) -> None:
    """Leg lifecycle events (initiated/ringing/answered/completed) drive the tiles
    and, on terminal events, free the line/operator and refill."""
    s = _sessions.get(session_id)
    if not s:
        return
    async with s.lock:
        leg = s.legs.get(call_sid)
        if leg is None:
            return
        if status == "ringing" and leg.phase == "dialing":
            leg.phase = "ringing"
        elif status == "answered" and leg.phase in ("dialing", "ringing"):
            leg.phase = "answered"  # the answer webhook sets the real phase next
        elif status in ("completed", "busy", "failed", "no-answer", "canceled"):
            if leg.phase not in TERMINAL_PHASES:
                leg.phase = {"completed": "done", "busy": "no_answer", "failed": "failed",
                             "no-answer": "no_answer", "canceled": "canceled"}[status]
            leg.ended_at = leg.ended_at or time.time()
            s.completed += 1
            if s.operator_call_sid == call_sid:
                s.operator_call_sid = None
                s.log("operator freed")
        await _pump_locked(s)


async def drop_vm_on_leg(session_id: str, call_sid: str) -> bool:
    """Manual VM button: live-redirect a leg to the clip + hangup."""
    s = _sessions.get(session_id)
    if not s:
        return False
    clip = _clip_url(s)
    if not clip:
        return False
    url = tw.public_url(tw.sign_path(f"/api/twilio/hooks/pd/vm-twiml/{s.vm_clip_id}"))
    await tw.redirect_call(call_sid, url)
    async with s.lock:
        leg = s.legs.get(call_sid)
        if leg:
            leg.phase = "vm_dropping"
            s.log(f"manual VM drop on {leg.lead.name or leg.lead.phone}")
    return True


async def hangup_leg(session_id: str, call_sid: str) -> None:
    await tw.hangup_call(call_sid)


async def stop_session(session_id: str) -> PDSession | None:
    s = _sessions.get(session_id)
    if not s:
        return None
    async with s.lock:
        s.state = "stopping"
        s.queue.clear()
        live = [l for l in s.legs.values() if l.phase in ACTIVE_PHASES and l.call_sid]
    for leg in live:
        try:
            await tw.hangup_call(leg.call_sid)
        except tw_real.TwilioError:
            pass
    async with s.lock:
        s.state = "done"
        s.log("session stopped by agent")
    return s


def snapshot(s: PDSession) -> dict:
    return {
        "session_id": s.id,
        "state": s.state,
        "conference": conference_name(s.id),
        "caller_id": s.caller_id,
        "lines": s.lines,
        "effective_lines": s.effective_lines,
        "queue_left": len(s.queue),
        "operator_call_sid": s.operator_call_sid,
        "counters": {
            "humans_bridged": s.humans_bridged,
            "humans_abandoned": s.humans_abandoned,
            "abandon_rate": round(_abandon_rate(s), 4),
            "vm_dropped": s.vm_dropped,
            "completed": s.completed,
        },
        "legs": [
            {
                "call_sid": l.call_sid,
                "lead_id": l.lead.lead_id,
                "name": l.lead.name,
                "phone": l.lead.phone,
                "phase": l.phase,
                "answered_by": l.answered_by,
                "secs": round((l.ended_at or time.time()) - l.started_at, 1),
            }
            for l in sorted(s.legs.values(), key=lambda x: x.started_at, reverse=True)[:24]
        ],
        "actions": [{"t": a["t"], "msg": a["msg"]} for a in s.actions[-40:]],
    }
