"""In-memory registry of live calls — the data source for the Monitoring page.

Manual (click-to-dial) calls now run through a per-call conference (see
twilio_routes.hooks_voice), which is what makes listen/whisper/join possible at
all: a coach leg can only be added to a conference, never to a plain <Dial>
bridge. The voice/status webhooks upsert entries here; the monitor endpoint
merges this registry with the power dialer's session snapshots (those live in
app/twilio_dialer.py and are already conference-based).

Process-local by design, like twilio_dialer's sessions — matches the
single-worker uvicorn deployment. Inbound simul-ring calls are tracked for
visibility but are NOT coachable (a <Dial><Client> bridge, no conference).
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field

STALE_SECS = 4 * 3600  # safety net: drop entries whose end webhook never arrived


@dataclass
class LiveCall:
    key: str                      # registry key: conference name, or the call sid for inbound
    kind: str                     # manual | inbound
    conference: str | None        # coachable conferences only (None => no coach controls)
    agent: str | None = None      # Twilio Client identity of the agent leg
    agent_call_sid: str | None = None   # the leg a whisper coaches
    lead_call_sid: str | None = None
    lead_phone: str | None = None
    lead_name: str | None = None
    podio_item_id: int | None = None
    direction: str = "outbound"
    caller_id: str | None = None
    status: str = "dialing"       # dialing | ringing | live | done
    started_at: float = field(default_factory=time.time)
    answered_at: float | None = None
    agent_gone: bool = False      # the agent's leg ended (manual: never bridge after this)


_calls: dict[str, LiveCall] = {}


def upsert(call: LiveCall) -> None:
    _calls[call.key] = call


def get(key: str) -> LiveCall | None:
    return _calls.get(key)


def update(key: str, **fields) -> LiveCall | None:
    c = _calls.get(key)
    if not c:
        return None
    for k, v in fields.items():
        setattr(c, k, v)
    return c


def remove(key: str) -> None:
    _calls.pop(key, None)


def snapshot() -> list[dict]:
    """Active calls, newest first. Prunes entries whose teardown webhook was lost."""
    now = time.time()
    for key in [k for k, c in _calls.items() if now - c.started_at > STALE_SECS or c.status == "done"]:
        _calls.pop(key, None)
    out = []
    for c in sorted(_calls.values(), key=lambda x: x.started_at, reverse=True):
        d = asdict(c)
        d["secs"] = round(now - (c.answered_at or c.started_at), 1)
        d["coachable"] = bool(c.conference)
        out.append(d)
    return out
