"""Concurrent power-dialer orchestration — the "first answer bridges, drop VM on the rest"
policy over smrtPhone's run3 campaign engine.

WHAT'S NATIVE vs WHAT THIS DOES
-------------------------------
smrtPhone's engine dials `linesNr` lines at once, runs answer/machine detection, and
bridges the first answered human to the agent's Device leg. That part is theirs. This
module owns the DECISION for every OTHER line:
  * a line answered by a MACHINE          -> drop the campaign voicemail, hang up
  * a line answered by a HUMAN while the
    operator is already on a call (surplus
    concurrent answer)                     -> drop the voicemail, hang up
  * the connected line hangs up            -> operator is free again for the next answer

It is EVENT-DRIVEN: feed it normalized line events (from smrtPhone's Pusher feed, a
capture harness, or the frontend) via `on_event`; it fires `push_voicemail` +
`terminate_line` through the puppet client and keeps a per-line snapshot for the board.

THE ONE UNVERIFIED SEAM: `normalize_event` — mapping a raw smrtPhone line event to
(lead_id, phase). The policy engine below is fully implemented and unit-tested with
synthetic events; only the field names in `normalize_event` need calibrating against a
live run3 capture. Until then, callers may post ALREADY-normalized events ({lead_id,
phase}) and the policy runs unchanged.

COMPLIANCE: dropping a VM on a surplus LIVE answer is the FTC/TCPA abandoned-call path;
`abandon_governor` is a stub hook (off by default) for the <3% rate limiter — wire it
before any non-test run. Test runs are gated by CRM_DIAL_TEST_NUMBERS upstream (/run).
"""
from __future__ import annotations

from app import smrtdialer_campaign

# Line phases (normalized). RINGING/HUMAN/MACHINE come from smrtPhone answer detection;
# CONNECTED = our model of the line the engine bridged to the operator; VM_DROPPED / DEAD
# are terminal for our purposes.
RINGING = "ringing"
HUMAN = "human"
MACHINE = "machine"
CONNECTED = "connected"
VM_DROPPED = "vm_dropped"
DEAD = "dead"

# Raw-event key/value guesses for the normalize seam (calibrate on live capture).
_LEAD_KEYS = ("lead_id", "leadId", "lead", "call", "callId", "line", "lineId")
_PHASE_KEYS = ("phase", "status", "state", "event", "type")
_HUMAN_HINTS = ("human", "answered", "connected", "bridged", "live")
_MACHINE_HINTS = ("machine", "voicemail", "amd", "answering", "vm")
_RINGING_HINTS = ("ring", "dialing", "initiated", "calling")
_DEAD_HINTS = ("dead", "hangup", "hung", "completed", "terminated", "ended", "failed", "noanswer", "no-answer")


def normalize_event(raw: dict) -> tuple[str, str] | None:
    """Map a raw smrtPhone line event -> (lead_id, phase), or None if unrecognized.

    Accepts an ALREADY-normalized event ({lead_id/leadId, phase}) directly, else best-effort
    infers the phase from common status/answeredBy fields. UNVERIFIED against live shapes —
    this is the single seam to fix with a run3 capture."""  # TODO(capture)
    if not isinstance(raw, dict):
        return None
    lead_id = None
    for k in _LEAD_KEYS:
        if raw.get(k) not in (None, ""):
            lead_id = str(raw[k])
            break
    if lead_id is None:
        return None

    # Explicit normalized phase wins.
    ph = raw.get("phase")
    if isinstance(ph, str) and ph in (RINGING, HUMAN, MACHINE, CONNECTED, VM_DROPPED, DEAD):
        return lead_id, ph

    # Otherwise sniff a status-ish string, and any "answeredBy" hint (human vs machine).
    blob = " ".join(
        str(raw.get(k)) for k in (*_PHASE_KEYS, "answeredBy", "answered_by", "amdResult", "outcome") if raw.get(k)
    ).lower()
    if not blob:
        return None
    if any(h in blob for h in _MACHINE_HINTS):
        return lead_id, MACHINE
    if any(h in blob for h in _DEAD_HINTS):
        return lead_id, DEAD
    if any(h in blob for h in _HUMAN_HINTS):
        return lead_id, HUMAN
    if any(h in blob for h in _RINGING_HINTS):
        return lead_id, RINGING
    return None


class PowerDialerRunner:
    """Per-session orchestration state + the bridge/VM/hang-up policy."""

    def __init__(self, campaign_id: str, session_id: str, *, vm_recording_id: str | None = None):
        self.campaign_id = str(campaign_id)
        self.session_id = str(session_id)
        self.vm_recording_id = vm_recording_id
        self.lines: dict[str, dict] = {}          # lead_id -> {phase, vm_dropped}
        self.connected_lead: str | None = None     # our model of the operator's live line
        self.actions: list[dict] = []              # append-only audit for the board
        self.abandon_governor = None               # optional callable() -> bool ("allow VM?"); None = allow

    # --- policy -----------------------------------------------------------
    async def on_event(self, lead_id: str, phase: str) -> dict | None:
        """Apply one line event. Returns the action taken ({action, lead_id, ...}) or None.
        Idempotent per line: a line already VM-dropped is never re-dropped."""
        lead_id = str(lead_id)
        cur = self.lines.setdefault(lead_id, {"phase": None, "vm_dropped": False})
        prev = cur["phase"]
        cur["phase"] = phase

        if cur["vm_dropped"]:
            return None  # already handled this line

        if phase == HUMAN:
            if self.connected_lead is None:
                # First human answer — the engine bridges this to the operator. We just
                # record it so subsequent answers are treated as surplus.
                self.connected_lead = lead_id
                cur["phase"] = CONNECTED
                return self._log("bridged", lead_id)
            if lead_id == self.connected_lead:
                cur["phase"] = CONNECTED
                return None
            # Surplus live answer with the operator busy -> abandoned; drop VM + hang up.
            return await self._drop_vm(lead_id, reason="surplus_answer")

        if phase == MACHINE:
            return await self._drop_vm(lead_id, reason="machine")

        if phase in (DEAD,):
            if lead_id == self.connected_lead:
                self.connected_lead = None  # operator freed for the next answer
                return self._log("operator_freed", lead_id)
            return None

        # RINGING / CONNECTED echoes — no action.
        _ = prev
        return None

    async def _drop_vm(self, lead_id: str, *, reason: str) -> dict:
        # <3% abandonment governor hook (off by default; compliance deferred for test runs).
        if reason == "surplus_answer" and self.abandon_governor is not None and not self.abandon_governor():
            return self._log("abandon_suppressed", lead_id, reason=reason)
        self.lines.setdefault(lead_id, {"phase": None, "vm_dropped": False})
        try:
            await smrtdialer_campaign.push_voicemail(
                self.campaign_id, lead_id, recording_id=self.vm_recording_id
            )
            # hang up after the drop (both variants, as the run3 UI does)
            await smrtdialer_campaign.terminate_line(self.campaign_id, lead_id, twilio=True)
            await smrtdialer_campaign.terminate_line(self.campaign_id, lead_id)
            self.lines[lead_id]["vm_dropped"] = True
            self.lines[lead_id]["phase"] = VM_DROPPED
            return self._log("vm_dropped", lead_id, reason=reason)
        except smrtdialer_campaign.SmrtDialerError as e:
            return self._log("vm_error", lead_id, reason=reason, error=str(e)[:200])

    def _log(self, action: str, lead_id: str, **extra) -> dict:
        rec = {"action": action, "lead_id": lead_id, **extra}
        self.actions.append(rec)
        return rec

    def snapshot(self) -> dict:
        return {
            "campaign_id": self.campaign_id,
            "session_id": self.session_id,
            "connected_lead": self.connected_lead,
            "lines": [{"lead_id": k, **v} for k, v in self.lines.items()],
            "actions": self.actions[-50:],
            "vm_dropped": sum(1 for v in self.lines.values() if v["vm_dropped"]),
        }


# --- process-local registry (single-process; one runner per active session) ----------
_runners: dict[str, PowerDialerRunner] = {}


def start_runner(campaign_id: str, session_id: str, *, vm_recording_id: str | None = None) -> PowerDialerRunner:
    r = PowerDialerRunner(campaign_id, session_id, vm_recording_id=vm_recording_id)
    _runners[str(session_id)] = r
    return r


def get_runner(session_id: str) -> PowerDialerRunner | None:
    return _runners.get(str(session_id))


def stop_runner(session_id: str) -> bool:
    return _runners.pop(str(session_id), None) is not None
