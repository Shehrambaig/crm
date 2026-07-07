"""Team presence: who has the CRM open, their punch status, and since when.

Connection-scoped — /api/stream registers the session when the SSE socket opens
and clears it when the socket dies, so "online" means an actually-open CRM tab
(no heartbeat cadence to tune). Punch status (Available / Break / Lunch /
On-Call) rides on top via /api/desk/status and survives short reconnects.

In-memory and single-worker by design, exactly like realtime.Broadcaster — the
box runs one uvicorn worker. Every change is pushed to all browsers as a
{"event": "presence"} SSE message, so presence walls update live.
"""
from __future__ import annotations

import time

from app.realtime import broadcaster

_conns: dict[str, int] = {}    # email -> count of open /api/stream sockets
_status: dict[str, dict] = {}  # email -> {name, status, since}


def _key(email: str | None) -> str:
    return (email or "").strip().lower()


def agent_view(k: str) -> dict:
    st = _status.get(k) or {}
    return {
        "email": k,
        "name": st.get("name") or k.split("@")[0].title(),
        "status": st.get("status") or "Available",
        "since": st.get("since"),
        "online": _conns.get(k, 0) > 0,
    }


def _publish(k: str) -> None:
    broadcaster.publish({"event": "presence", "agent": agent_view(k)})


def connect(email: str | None, name: str | None) -> None:
    k = _key(email)
    if not k:
        return
    _conns[k] = _conns.get(k, 0) + 1
    st = _status.setdefault(k, {"name": name or "", "status": "Available", "since": time.time()})
    if name:
        st["name"] = name
    _publish(k)


def disconnect(email: str | None) -> None:
    k = _key(email)
    if not k:
        return
    left = _conns.get(k, 0) - 1
    if left <= 0:
        _conns.pop(k, None)
    else:
        _conns[k] = left
    _publish(k)


def set_status(email: str | None, name: str | None, status: str) -> None:
    k = _key(email)
    if not k:
        return
    st = _status.get(k)
    if st is None or st.get("status") != status:
        _status[k] = {
            "name": name or (st or {}).get("name") or "",
            "status": status,
            "since": time.time(),
        }
    elif name:
        st["name"] = name
    _publish(k)


def snapshot() -> dict[str, dict]:
    """Every agent we know anything about (connected now, or punched this uptime)."""
    return {k: agent_view(k) for k in set(_conns) | set(_status)}
