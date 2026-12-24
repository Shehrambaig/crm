"""Server-side multi-line power dialer on the CRM's own Twilio account.

This replaces the smrtDialer campaign puppet (app/smrtdialer_campaign.py +
app/powerdialer_runner.py) with the real thing: the CRM originates the legs, so
there is no reverse-engineered protocol, no audio-bridge seam, and no per-seat
smrtDialer fee. Operator policy:

  1. The agent's browser Device connects with {Mode:"pd", Session:<id>} and is
     parked in conference "pd-<id>" (their leg ends the conference on exit).
  2. The engine REST-originates up to `lines` lead calls at once with the
     company's 30s ring cap. Every lead passes the per-dial compliance `gate`
     (DNC + calling window + state per-day caps) at ORIGINATE time, not just at
     session start — a long queue must not dial past 8/9pm.
  3. Answering-machine detection runs ASYNC by default (AsyncAmd): the answer
     webhook fires the instant a person picks up and they are bridged straight
     to the operator — no AMD dead air (FCC 64.1200(a)(7): a live agent within 2s
     of the greeting). The AMD verdict arrives later at handle_amd(); a machine
     is pulled out of the bridge and gets the VM clip at the beep. Sync mode
     (verdict before the answer TwiML) is still supported.
  4. A human who answers while the operator is busy/away is an ABANDONED call:
     they always get the identification message (company + callback number)
     with a press-9 do-not-call opt-out — never a silent hangup, never the
     sales VM clip.
  5. Abandonment governor: abandoned / live answers, over this session PLUS the
     trailing 30 days (seeded by the routes from crm.call_logs), must stay
     ≤3%; above it the session ratchets to single-line.
  6. Caller IDs are STICKY per lead (same area code when the pool has one, else a
     stable hash) — rotating numbers per dial is a spam-label pattern.

Sessions live in process memory (single-worker uvicorn) but are snapshotted
through the injected `persist` hook so a restart can restore() them instead of
hanging up on whoever answers next. The engine never touches the DB or HTTP
directly beyond the injected `tw` module and hooks — tests swap them for fakes.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
import zlib
from dataclasses import asdict, dataclass, field
from typing import Awaitable, Callable
from xml.sax.saxutils import quoteattr

from app import twilio_telephony as tw_real

log = logging.getLogger("crm.twilio_dialer")

# Indirection for tests: monkeypatch twilio_dialer.tw with a fake REST layer.
tw = tw_real

# Leg phases a tile can be in (terminal ones free the line).
ACTIVE_PHASES = {"dialing", "ringing", "answered", "bridged", "vm_dropping"}
TERMINAL_PHASES = {"done", "no_answer", "failed", "vm_dropped", "abandoned", "canceled", "passed_off", "skipped"}

ABANDON_LIMIT = 0.03  # FCC 64.1200(a)(7) / FTC TSR: ≤3% of live answers, per 30 days

# Dead-man switch: how long a session survives with its agent leg gone before it
# auto-stops. Long enough for a hard refresh / brief network blip to rejoin
# (the board reattaches via /pd/active on mount), short enough that a closed
# browser can't burn through a queue calling real people into an empty room.
AGENT_GONE_GRACE_SECS = 120.0

# Finished sessions are dropped from memory after this long.
DONE_TTL_SECS = 12 * 3600

# --- hooks the HTTP layer injects (None in unit tests) ---------------------------
# gate(lead) -> list of block reasons ([] = OK to dial). Raising = blocked.
gate: Callable[["Lead"], Awaitable[list[str]]] | None = None
# persist(serialized session dict) — best-effort snapshot for restart recovery.
persist: Callable[[dict], Awaitable[None]] | None = None
# Spoken in the abandonment message (the routes set it from phone settings).
company_name: str = "360 Home Offers"


@dataclass
class Lead:
    lead_id: str
    phone: str
    name: str = ""
    state: str | None = None  # property state — calling-window / state-rule fallback


@dataclass
class Leg:
    lead: Lead
    call_sid: str | None = None
    phase: str = "dialing"
    answered_by: str | None = None
    caller: str = ""                 # the caller ID this leg went out on
    amd_pending: bool = False        # async AMD verdict not in yet
    rec_api: bool = False            # a REST-started leg recording is running (notice was played first)
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None


@dataclass
class PDSession:
    id: str
    agent_identity: str
    caller_id: str
    lines: int
    queue: list[Lead]
    caller_pool: list[str] = field(default_factory=list)  # E.164s; each lead sticks to one
    dials: int = 0
    vm_clip_id: int | None = None
    surplus_clip_id: int | None = None  # custom operator-busy identification clip (never the VM clip)
    surplus_policy: str = "message"     # kept for API compat — abandonment ALWAYS gets the message
    async_amd: bool = True              # AsyncAmd: bridge humans instantly, AMD verdict later
    record_calls: bool = False          # phone setting at session start: record bridged calls
    recording_notice: bool = True       # ...and announce the consent notice into the bridge
    dial_after: float = 0.0             # don't originate before this (text-first grace period)
    state: str = "waiting_agent"        # waiting_agent | running | passing_off | stopping | done
    effective_lines: int = 0
    operator_call_sid: str | None = None
    agent_call_sid: str | None = None   # the agent's parked leg — what a whisper coaches
    agent_epoch: int = 0                # bumps on every agent (re)join — stale dead-man watchdogs no-op
    legs: dict[str, Leg] = field(default_factory=dict)          # by call_sid
    pending: list[Leg] = field(default_factory=list)            # reserved, originate in flight
    humans_bridged: int = 0
    humans_abandoned: int = 0
    prior_bridged: int = 0              # trailing-30-day account history (abandonment rate)
    prior_abandoned: int = 0
    vm_dropped: int = 0
    skipped: int = 0                    # blocked by the per-dial compliance gate
    texted: int = 0                     # text-first SMS actually sent (pre-dial blast)
    completed: int = 0
    actions: list[dict] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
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


def _prune() -> None:
    now = time.time()
    for sid in [k for k, v in _sessions.items() if v.state == "done" and now - v.updated_at > DONE_TTL_SECS]:
        _sessions.pop(sid, None)


def _digits(phone: str | None) -> str:
    return re.sub(r"\D", "", phone or "")[-10:]


def caller_for(s: PDSession, lead: Lead) -> str:
    """Sticky caller ID: a lead always sees the same number from this pool —
    a local one (same area code) when the pool has it, else a stable hash pick.
    Round-robin rotation per dial is the pattern carriers' analytics flag."""
    pool = s.caller_pool
    if not pool:
        return s.caller_id
    d = _digits(lead.phone)
    local = [n for n in pool if _digits(n)[:3] == d[:3]] if len(d) == 10 else []
    cands = local or pool
    return cands[zlib.crc32(d.encode()) % len(cands)]


def start_session(
    *,
    agent_identity: str,
    caller_id: str,
    leads: list[Lead],
    lines: int,
    vm_clip_id: int | None,
    surplus_policy: str = "message",
    surplus_clip_id: int | None = None,
    dial_delay_secs: int = 0,
    caller_pool: list[str] | None = None,
    async_amd: bool = True,
    prior_bridged: int = 0,
    prior_abandoned: int = 0,
    record_calls: bool = False,
    recording_notice: bool = True,
) -> PDSession:
    _prune()
    s = PDSession(
        id=uuid.uuid4().hex[:12],
        agent_identity=agent_identity,
        caller_id=caller_id,
        lines=max(1, lines),
        effective_lines=max(1, lines),
        queue=list(leads),
        caller_pool=list(caller_pool or []),
        vm_clip_id=vm_clip_id,
        surplus_clip_id=surplus_clip_id,
        surplus_policy="message",
        async_amd=async_amd,
        record_calls=bool(record_calls),
        recording_notice=bool(recording_notice),
        prior_bridged=max(0, prior_bridged),
        prior_abandoned=max(0, prior_abandoned),
        dial_after=time.time() + max(0, dial_delay_secs),
    )
    _sessions[s.id] = s
    s.log(
        f"session created: {len(leads)} leads, {s.lines} lines, "
        + (f"caller pool {', '.join(s.caller_pool)} (sticky per lead)" if s.caller_pool else f"caller {caller_id}")
        + (", async AMD" if async_amd else ", sync AMD")
    )
    if surplus_policy == "hangup":
        s.log("surplus policy 'hangup' ignored — abandoned humans always get the identification message")
    if s.lines > 1 and _abandon_rate(s) > ABANDON_LIMIT:
        s.effective_lines = 1
        s.log(
            f"abandonment governor: trailing-30-day rate {_abandon_rate(s):.1%} > {ABANDON_LIMIT:.0%} "
            "— starting single-line"
        )
    if dial_delay_secs > 0:
        s.log(f"dialing holds for {dial_delay_secs}s (text-first grace period)")
    _mark_dirty(s)
    return s


def _active_legs(s: PDSession) -> list[Leg]:
    live = [l for l in s.legs.values() if l.phase in ACTIVE_PHASES]
    return live + [l for l in s.pending if l.phase in ACTIVE_PHASES]


def _abandon_rate(s: PDSession) -> float:
    ab = s.humans_abandoned + s.prior_abandoned
    total = s.humans_bridged + s.prior_bridged + ab
    return (ab / total) if total else 0.0


def _signed_clip(clip_id: int | None) -> str | None:
    if not clip_id:
        return None
    return tw.public_url(tw.sign_path(f"/api/twilio/hooks/vm-clip/{clip_id}"))


def _clip_url(s: PDSession) -> str | None:
    return _signed_clip(s.vm_clip_id)


def _spoken_number(e164: str | None) -> str:
    d = _digits(e164)
    if len(d) != 10:
        return ""
    return ", ".join(" ".join(g) for g in (d[:3], d[3:6], d[6:]))


def abandon_twiml(callback: str | None, clip_url: str | None = None) -> str:
    """The abandoned-call message (FCC 64.1200(a)(7)(i)): identifies the caller and
    a callback number, no sales pitch, and offers an automated key-press opt-out.
    A custom identification clip may replace the spoken intro; the opt-out prompt
    is always appended."""
    number = _spoken_number(callback)
    intro = (
        tw.verb_play(clip_url) if clip_url else tw.verb_say(
            f"Hello, this is {company_name}. We were calling about your property, but no one "
            "is available to take your call right now."
            + (f" Please call us back at {number}." if number else "")
        )
    )
    optout = tw.verb_say("To be placed on our do not call list, press 9 now.")
    return tw.twiml(
        tw.verb_gather(tw.public_url("/api/twilio/hooks/pd/optout"), intro + optout),
        tw.verb_hangup(),
    )


async def stop_leg_recording(s: "PDSession", call_sid: str) -> bool:
    """Stop a REST-started recording on a lead leg (machine detected / lifted out).
    Best-effort; True when a recording was running and the stop went through."""
    leg = s.legs.get(call_sid)
    if not leg or not leg.rec_api:
        return False
    leg.rec_api = False
    try:
        await tw.stop_call_recording(call_sid)
        return True
    except tw_real.TwilioError as e:  # already over
        s.log(f"could not stop the recording on {leg.lead.name or leg.lead.phone}: {str(e)[:80]}")
        return False


def is_machine_leg(call_sid: str | None) -> bool:
    """A power-dialer leg that answering-machine detection classified as a machine
    or fax — nothing on it is worth transcribing."""
    if not call_sid:
        return False
    for s in _sessions.values():
        leg = s.legs.get(call_sid)
        if leg is not None:
            ab = leg.answered_by or ""
            return ab.startswith("machine") or ab == "fax"
    return False


def _record_leg(conference_twiml: str, callback_url: str) -> str:
    """Record ONE lead's leg of the session conference (their voice + what they
    hear), from the moment they are bridged until they leave the bridge.

    The session conference outlives every call in it, so a <Conference record>
    would be one file per SESSION. `record` on the wrapping <Dial> is per call:
    it starts when this leg joins and stops when it hangs up or is redirected
    away (async-AMD machine → VM clip, pass-off/transfer lift-out), and its
    callback URL carries the leg's own sid so it lands on that crm.call_logs row."""
    return conference_twiml.replace(
        "<Dial>",
        f'<Dial record="record-from-answer" recordingStatusCallback={quoteattr(callback_url)}'
        ' recordingStatusCallbackMethod="POST">',
        1,
    )


def _surplus_twiml(s: PDSession, leg: Leg) -> str:
    return abandon_twiml(leg.caller or s.caller_id, _signed_clip(s.surplus_clip_id))


# ---------------------------------------------------------------------------
# Persistence (restart recovery)
# ---------------------------------------------------------------------------

_flush_pending: set[str] = set()


def _mark_dirty(s: PDSession) -> None:
    s.updated_at = time.time()
    if persist is None or s.id in _flush_pending:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _flush_pending.add(s.id)
    loop.create_task(_flush(s.id))


async def _flush(session_id: str) -> None:
    await asyncio.sleep(0.25)  # coalesce bursts of webhook updates
    _flush_pending.discard(session_id)
    s = _sessions.get(session_id)
    if s is None or persist is None:
        return
    try:
        await persist(serialize(s))
    except Exception:  # noqa: BLE001 — persistence must never break a live call
        log.exception("PD session persist failed (%s)", session_id)


def serialize(s: PDSession) -> dict:
    d = {k: v for k, v in asdict(s).items() if k not in ("lock", "pending")}
    return d


def restore(data: dict) -> PDSession:
    """Rebuild a session from serialize() output (after a process restart).
    In-flight reservations are gone; legs, counters and state come back so the
    next webhook for this session behaves exactly as before the restart."""
    d = dict(data)
    d["queue"] = [Lead(**l) for l in d.get("queue") or []]
    d["legs"] = {k: Leg(**{**v, "lead": Lead(**v["lead"])}) for k, v in (d.get("legs") or {}).items()}
    d.pop("lock", None)
    d.pop("pending", None)
    known = set(PDSession.__dataclass_fields__)
    s = PDSession(**{k: v for k, v in d.items() if k in known})
    _sessions[s.id] = s
    s.log("session restored after a CRM restart")
    return s


async def recover(s: PDSession) -> None:
    """After restore(): if the agent's leg died while the CRM was down (its
    conference-leave webhook was lost), trip the dead-man switch now."""
    if s.state not in ("running", "waiting_agent") or not s.agent_call_sid:
        return
    try:
        call = await tw.fetch_call(s.agent_call_sid)
        alive = call.get("status") in ("in-progress", "ringing", "queued")
    except tw_real.TwilioError:
        alive = True  # can't tell — the conf-status webhook still guards it
    if not alive and s.state == "running":
        await agent_left(s.id, s.agent_call_sid)
    elif alive and s.state == "running":
        await _fill(s)
    elif s.state == "waiting_agent" and s.agent_epoch:
        asyncio.get_running_loop().create_task(_agent_gone_watchdog(s.id, s.agent_epoch))


# ---------------------------------------------------------------------------
# Agent lifecycle
# ---------------------------------------------------------------------------

async def agent_joined(session_id: str, agent_call_sid: str | None = None) -> PDSession | None:
    """The agent's Device leg reached the conference TwiML — start dialing."""
    s = _sessions.get(session_id)
    if not s:
        return None
    async with s.lock:
        if agent_call_sid:
            s.agent_call_sid = agent_call_sid
        s.agent_epoch += 1  # any armed dead-man watchdog is now stale
        if s.state == "waiting_agent":
            s.state = "running"
            if s.agent_epoch == 1:
                s.log("agent joined — dialing begins")
                _schedule_delayed_pump(s)  # no-op unless a text-first hold is active
            else:
                s.log("agent rejoined — dialing resumes")
        elif s.state == "passing_off":
            # the operator's Device is back from the pass-off conference
            s.state = "running"
            s.log("agent back from pass-off — dialing resumes")
        _mark_dirty(s)
    await _fill(s)
    return s


async def agent_left(session_id: str, call_sid: str) -> None:
    """Dead-man switch: the agent's conference leg dropped (softphone hangup, page
    reload/close, browser crash). Dialing pauses immediately, in-flight legs are
    canceled so no human answers into an operator-less conference, and a grace
    timer auto-stops the session unless the agent's leg comes back (the board
    reattaches on mount via /pd/active)."""
    s = _sessions.get(session_id)
    if not s or not call_sid or call_sid != s.agent_call_sid:
        return
    async with s.lock:
        if s.state != "running":  # pass-off leaves on purpose; stopping/done is already over
            return
        s.state = "waiting_agent"
        epoch = s.agent_epoch
        s.operator_call_sid = None  # a bridged human died with the conference
        live = [l for l in s.legs.values() if l.phase in ("dialing", "ringing", "answered") and l.call_sid]
        s.log(
            f"agent leg dropped — dialing paused, canceling {len(live)} in-flight call(s); "
            f"auto-stop in {int(AGENT_GONE_GRACE_SECS)}s unless the agent rejoins"
        )
        _mark_dirty(s)
    for leg in live:
        try:
            await tw.hangup_call(leg.call_sid)
        except tw_real.TwilioError:
            pass
    asyncio.get_running_loop().create_task(_agent_gone_watchdog(s.id, epoch))


async def _agent_gone_watchdog(session_id: str, epoch: int) -> None:
    await asyncio.sleep(AGENT_GONE_GRACE_SECS)
    s = _sessions.get(session_id)
    if not s or s.state != "waiting_agent" or s.agent_epoch != epoch:
        return  # stopped, rejoined, or a later drop armed a fresh watchdog
    s.log(f"agent gone {int(AGENT_GONE_GRACE_SECS)}s with no rejoin — session auto-stopped")
    await stop_session(session_id)


# ---------------------------------------------------------------------------
# Line filling — reservations under the lock, network I/O OUTSIDE it, so an
# answered human's webhook never queues behind a batch of originate calls.
# ---------------------------------------------------------------------------

async def pump(session_id: str) -> None:
    s = _sessions.get(session_id)
    if s:
        await _fill(s)


async def _delayed_pump(session_id: str, delay: float) -> None:
    await asyncio.sleep(max(0.0, delay))
    await pump(session_id)


def _schedule_delayed_pump(s: PDSession) -> None:
    remaining = s.dial_after - time.time()
    if remaining > 0:
        asyncio.get_running_loop().create_task(_delayed_pump(s.id, remaining + 0.1))


def _schedule_pump(s: PDSession) -> None:
    """Refill freed lines right after the current handler returns its TwiML.

    Terminal answer-webhook outcomes (machine→VM-drop, fax, surplus→abandon) free
    a line MID-cycle, but the leg's `completed` status callback only fires after
    the whole clip finishes (~15-30s). Scheduling the refill keeps every line
    calling the next lead in queue."""
    asyncio.get_running_loop().create_task(pump(s.id))


def _maybe_done_locked(s: PDSession) -> None:
    if s.state == "running" and not s.queue and not _active_legs(s):
        s.state = "done"
        s.log("queue drained — session done")


def _reserve_locked(s: PDSession) -> list[Leg]:
    """Claim free lines: pop leads into `pending` legs. Caller holds s.lock."""
    if s.state != "running" or time.time() < s.dial_after:
        return []
    batch: list[Leg] = []
    while len(_active_legs(s)) < s.effective_lines and s.queue:
        lead = s.queue.pop(0)
        leg = Leg(lead=lead, caller=caller_for(s, lead))
        s.pending.append(leg)
        s.dials += 1
        batch.append(leg)
    return batch


async def _dial_one(s: PDSession, leg: Leg) -> None:
    """Gate + originate one reserved leg (no lock held), then register it."""
    lead = leg.lead
    reasons: list[str] = []
    if gate is not None:
        try:
            reasons = list(await gate(lead))
        except Exception as e:  # noqa: BLE001 — a compliance check that can't run BLOCKS
            reasons = [f"compliance check failed: {str(e)[:80]}"]
    if not reasons and s.state == "running":
        try:
            out = await tw.originate_call(
                lead.phone,
                leg.caller,
                url=tw.public_url(f"/api/twilio/hooks/pd/answer?session={s.id}&lead={lead.lead_id}"),
                status_callback=tw.public_url(f"/api/twilio/hooks/pd/status?session={s.id}&lead={lead.lead_id}"),
                machine_detection="DetectMessageEnd",
                machine_detection_timeout=30,
                async_amd_callback=(
                    tw.public_url(f"/api/twilio/hooks/pd/amd?session={s.id}&lead={lead.lead_id}")
                    if s.async_amd else None
                ),
                timeout_secs=30,
            )
            leg.call_sid = out.get("sid")
        except tw_real.TwilioError as e:
            leg.phase = "failed"
            leg.ended_at = time.time()
            s.log(f"originate failed for {lead.phone}: {e}")
    elif reasons:
        leg.phase = "skipped"
        leg.ended_at = time.time()
    else:
        leg.phase = "canceled"
        leg.ended_at = time.time()

    orphan: str | None = None
    async with s.lock:
        if leg in s.pending:
            s.pending.remove(leg)
        if reasons:
            s.skipped += 1
            s.log(f"skipped {lead.name or lead.phone}: {'; '.join(reasons)}")
        if leg.call_sid:
            early = s.legs.get(leg.call_sid)
            if early is not None:  # a webhook beat originate's HTTP response — merge
                early.lead, early.caller = leg.lead, leg.caller
                leg = early
            else:
                s.legs[leg.call_sid] = leg
            s.log(f"dialing {lead.name or lead.phone} from {leg.caller} ({leg.call_sid})")
            if s.state != "running" and leg.phase in ("dialing", "ringing"):
                orphan = leg.call_sid  # stopped / agent gone while we were originating
                leg.phase = "canceled"
                leg.ended_at = time.time()
        _maybe_done_locked(s)
        _mark_dirty(s)
    if orphan:
        try:
            await tw.hangup_call(orphan)
        except tw_real.TwilioError:
            pass


async def _fill(s: PDSession) -> None:
    """Fill free lines from the queue. Blocked/failed leads free their line
    again, so keep reserving until the lines are full or the queue is empty."""
    for _ in range(500):  # hard bound — each round consumes ≥1 queued lead
        async with s.lock:
            batch = _reserve_locked(s)
            if not batch:
                _maybe_done_locked(s)
                return
        for leg in batch:
            await _dial_one(s, leg)


# ---------------------------------------------------------------------------
# Webhook policy
# ---------------------------------------------------------------------------

async def handle_answer(
    session_id: str, lead_id: str, call_sid: str, answered_by: str | None, caller: str | None = None,
) -> str:
    """Answer webhook → the TwiML this leg should execute, per policy. With async
    AMD `answered_by` is None here (the verdict comes later via handle_amd)."""
    s = _sessions.get(session_id)
    if not s:
        # unknown session (should not happen after restore) — a person may be on
        # the line: identify + offer opt-out rather than hang up in silence.
        if answered_by and answered_by.startswith("machine"):
            return tw.twiml(tw.verb_hangup())
        return abandon_twiml(caller)
    async with s.lock:
        leg = s.legs.get(call_sid)
        if leg is None:  # webhook raced originate's HTTP response — adopt the leg
            leg = Leg(lead=Lead(lead_id=lead_id, phone=""), call_sid=call_sid, caller=caller or "")
            s.legs[call_sid] = leg
        leg.answered_by = answered_by
        who = leg.lead.name or leg.lead.phone or lead_id
        _mark_dirty(s)

        if s.state in ("stopping", "done"):
            leg.phase = "canceled"
            leg.ended_at = time.time()
            if answered_by and answered_by.startswith("machine"):
                return tw.twiml(tw.verb_hangup())
            return _surplus_twiml(s, leg)  # a person picked up — never dead air

        if answered_by and answered_by.startswith("machine"):
            clip = _clip_url(s)
            if clip:
                # DetectMessageEnd fires at greeting end ≈ the beep; a short pause
                # lets recording start so the message is captured in full.
                leg.phase = "vm_dropped"
                leg.ended_at = time.time()
                s.vm_dropped += 1
                s.log(f"machine on {who} — VM clip dropped")
                _schedule_pump(s)  # free line → dial the next lead now, don't wait for the clip to finish
                return tw.twiml(tw.verb_pause(1), tw.verb_play(clip), tw.verb_hangup())
            leg.phase = "done"
            leg.ended_at = time.time()
            s.log(f"machine on {who} — no clip armed, hung up")
            _schedule_pump(s)
            return tw.twiml(tw.verb_hangup())

        if answered_by == "fax":
            leg.phase = "failed"
            leg.ended_at = time.time()
            _schedule_pump(s)
            return tw.twiml(tw.verb_hangup())

        # human, unknown, or async-pending — treat as a person. Bridge ONLY while
        # the session is running with the operator free — if the agent's leg is
        # gone (waiting_agent) or mid pass-off, a bridge would put a live person
        # alone in an empty conference.
        leg.amd_pending = answered_by is None and s.async_amd
        if s.operator_call_sid is None and s.state == "running":
            s.operator_call_sid = call_sid
            leg.phase = "bridged"
            s.humans_bridged += 1
            s.log(f"{'ANSWER' if leg.amd_pending else 'HUMAN'} on {who} — bridged to operator")
            bridge = tw.verb_conference(conference_name(s.id), start_on_enter=True, end_on_exit=False)
            # With the consent notice ON, recording must NOT start at the bridge:
            # the notice is announced into the conference a beat later, and the
            # routes start the recording through the REST API only once that
            # announce has gone through (twilio_routes._pd_notice_then_record).
            if s.record_calls and not s.recording_notice:
                bridge = _record_leg(bridge, tw.public_url(f"/api/twilio/hooks/recording?leg={call_sid}"))
            return tw.twiml(bridge)

        # surplus answer (operator busy or away) — an abandoned call
        leg.phase = "abandoned"
        leg.ended_at = time.time()
        s.humans_abandoned += 1
        s.log(
            f"surplus answer on {who} while "
            f"{'operator busy' if s.operator_call_sid else 'operator away'} — abandoned, "
            f"identification message played ({_abandon_rate(s):.0%})"
        )
        _govern_locked(s)
        _schedule_pump(s)  # replace the abandoned line immediately (respects the governor's line cap)
        return _surplus_twiml(s, leg)


def _govern_locked(s: PDSession) -> None:
    if _abandon_rate(s) > ABANDON_LIMIT and s.effective_lines > 1:
        s.effective_lines = 1
        s.log(f"abandonment governor: rate {_abandon_rate(s):.0%} > {ABANDON_LIMIT:.0%} — single-line for the rest of this session")


async def handle_amd(session_id: str, call_sid: str, answered_by: str | None) -> str | None:
    """Async AMD verdict for an already-answered leg. A machine that was bridged
    (or got the abandonment message) is corrected: counters fixed, operator
    freed, and the leg redirected to the VM clip at the beep. Returns the leg's
    new phase when it changed (the routes persist it as pd_outcome)."""
    s = _sessions.get(session_id)
    if not s:
        return None
    is_machine = bool(answered_by) and answered_by.startswith("machine")
    is_fax = answered_by == "fax"
    action: str | None = None
    async with s.lock:
        leg = s.legs.get(call_sid)
        if leg is None or not leg.amd_pending:
            return None
        leg.amd_pending = False
        leg.answered_by = answered_by
        if not (is_machine or is_fax):
            return None  # human / unknown — stays as it is
        if leg.phase == "bridged":
            s.humans_bridged = max(0, s.humans_bridged - 1)
            if s.operator_call_sid == call_sid:
                s.operator_call_sid = None
        elif leg.phase == "abandoned":
            s.humans_abandoned = max(0, s.humans_abandoned - 1)  # it was never a person
        else:
            return None  # already over
        clip = _clip_url(s) if is_machine else None
        who = leg.lead.name or leg.lead.phone
        if clip:
            leg.phase = "vm_dropped"
            s.vm_dropped += 1
            action = "vm"
            s.log(f"AMD: machine on {who} — pulled from the bridge, VM clip dropped at the beep")
        else:
            leg.phase = "done" if is_machine else "failed"
            action = "hangup"
            s.log(f"AMD: {answered_by} on {who} — hung up")
        leg.ended_at = time.time()
        _mark_dirty(s)
        vm_id = s.vm_clip_id
        phase = leg.phase
    try:
        if action == "vm":
            await tw.redirect_call(call_sid, tw.public_url(tw.sign_path(f"/api/twilio/hooks/pd/vm-twiml/{vm_id}")))
        else:
            await tw.hangup_call(call_sid)
    except tw_real.TwilioError:
        pass  # the leg already ended
    _schedule_pump(s)
    return phase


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
            leg.amd_pending = False
            s.completed += 1
            if s.operator_call_sid == call_sid:
                s.operator_call_sid = None
                s.log("operator freed")
        _mark_dirty(s)
    await _fill(s)


async def begin_handoff(session_id: str, call_sid: str, *, blind: bool = False) -> dict | None:
    """Lift a bridged seller OUT of the session conference into a fresh pass-off
    conference (they wait on hold music until the operator's Device hops over —
    the session conference is about to die with the operator's leg). Dialing
    pauses until the operator returns (agent_joined flips passing_off back).

    blind=True is the cold-transfer variant (app/handoff.py blind_transfer): the
    operator does NOT follow the seller. The seller starts the `xfer-*`
    conference alone (so a transfer target can be dialed into it), recording
    carries on there when the session records, and the session keeps dialing —
    the operator's leg never left the session conference."""
    s = _sessions.get(session_id)
    if not s:
        return None
    async with s.lock:
        leg = s.legs.get(call_sid)
        if leg is None or leg.phase != "bridged":
            return None
        conf = f"{'xfer' if blind else 'handoff'}-{uuid.uuid4().hex[:10]}"
        # carry the recording on only if this call was actually being recorded:
        # with the notice ON that means the notice went through (leg.rec_api)
        rec_on = s.record_calls and (leg.rec_api or not s.recording_notice)
        url = tw.public_url(tw.sign_query(
            "/api/twilio/hooks/conf-join",
            {"conf": conf, "soe": "1", "eoe": "1", "rec": "1" if rec_on else "0", "agent": call_sid}
            if blind else
            {"conf": conf, "soe": "0", "eoe": "1", "rec": "0", "agent": ""},
        ))
        try:
            await tw.redirect_call(call_sid, url)
        except tw_real.TwilioError as e:
            s.log(f"pass-off redirect failed for {leg.lead.name or leg.lead.phone}: {e}")
            return None
        leg.phase = "passed_off"
        leg.ended_at = time.time()
        leg.amd_pending = False
        if leg.rec_api:
            # a REST-started recording survives the redirect; the pass-off/transfer
            # conference records its own piece — end this one here (as a <Dial
            # record> would have) so the call isn't recorded twice
            await stop_leg_recording(s, call_sid)
        if s.operator_call_sid == call_sid:
            s.operator_call_sid = None
        if blind:
            s.log(f"blind transfer: {leg.lead.name or leg.lead.phone} lifted out to {conf} — dialing continues")
            _schedule_pump(s)  # the operator is free again: refill the line
        else:
            s.state = "passing_off"
            s.log(f"pass-off: {leg.lead.name or leg.lead.phone} lifted out to {conf} — dialing paused")
        _mark_dirty(s)
        return {"conference": conf, "lead": leg.lead, "caller": leg.caller or s.caller_id}


def owns_leg(s: PDSession, call_sid: str) -> bool:
    return bool(call_sid) and call_sid in s.legs


async def drop_vm_on_leg(session_id: str, call_sid: str) -> bool:
    """Manual VM button: live-redirect one of THIS session's legs to the clip + hangup."""
    s = _sessions.get(session_id)
    if not s or not owns_leg(s, call_sid):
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
            leg.amd_pending = False
            if s.operator_call_sid == call_sid:
                s.operator_call_sid = None
            s.log(f"manual VM drop on {leg.lead.name or leg.lead.phone}")
            _mark_dirty(s)
    return True


async def hangup_leg(session_id: str, call_sid: str) -> bool:
    """Hang up one of THIS session's legs (never an arbitrary account call)."""
    s = _sessions.get(session_id)
    if not s or not owns_leg(s, call_sid):
        return False
    await tw.hangup_call(call_sid)
    return True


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
        _mark_dirty(s)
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
        "async_amd": s.async_amd,
        "counters": {
            "humans_bridged": s.humans_bridged,
            "humans_abandoned": s.humans_abandoned,
            "abandon_rate": round(_abandon_rate(s), 4),
            "vm_dropped": s.vm_dropped,
            "skipped": s.skipped,
            "texted": s.texted,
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
                "caller": l.caller,
                "secs": round((l.ended_at or time.time()) - l.started_at, 1),
            }
            for l in sorted(s.legs.values(), key=lambda x: x.started_at, reverse=True)[:24]
        ],
        "actions": [{"t": a["t"], "msg": a["msg"]} for a in s.actions[-40:]],
    }
