"""Auto-dial strategies — the data layer behind the "Set Strategy" UI.

A strategy is a named rule set: how many times to auto-call a lead, the random
retry-delay window between attempts, and which smrtPhone inbox template to text
when every call goes unanswered. The dial *loop* runs in the agent's browser
(see web/src auto-dialer); this module only persists/serves the rules and
classifies a smrtPhone call disposition into the loop's decision states.

Schema (`crm.dial_strategies`) lives in crm_store.DDL and self-applies on startup.
"""
from __future__ import annotations

import json

import asyncpg

from app.twilio_telephony import normalize_e164

# Sane bounds so the UI can't persist a runaway dialer.
MAX_ATTEMPTS_CAP = 10
DELAY_CAP_SEC = 60.0
PARALLEL_LINES_CAP = 4  # matches the Power Dialer board's 4-line ceiling
CALLER_POOL_CAP = 20


def classify_disposition(disposition: str | None) -> str:
    """Map a smrtPhone call disposition to the auto-dialer's decision state.

    Returns one of: ``answered`` (stop, hand to the agent), ``no_answer`` (retry
    or fall through to SMS), ``failed`` (carrier/network — retry), or ``pending``
    (not resolved yet — keep polling). Order matters: "No Answer" contains the
    substring "answer", so the no-answer/busy checks run BEFORE the answered check.
    """
    d = (disposition or "").strip().lower()
    if not d:
        return "pending"
    if any(k in d for k in ("no answer", "no-answer", "busy", "voicemail", "unanswered", "missed", "declined")):
        return "no_answer"
    if any(k in d for k in ("fail", "cancel", "error", "rejected", "congestion")):
        return "failed"
    if any(k in d for k in ("answer", "complete", "connected", "in-progress", "in progress")):
        return "answered"
    return "pending"


def _clean(data: dict) -> dict:
    """Clamp/normalize incoming strategy fields to safe ranges."""
    out = dict(data)
    out["name"] = (out.get("name") or "").strip()
    ma = out.get("max_attempts")
    out["max_attempts"] = max(1, min(MAX_ATTEMPTS_CAP, int(ma) if ma not in (None, "") else 3))
    dmin = max(0.0, min(DELAY_CAP_SEC, float(out.get("delay_min_sec") or 0)))
    dmax = max(0.0, min(DELAY_CAP_SEC, float(out.get("delay_max_sec") or 0)))
    if dmax < dmin:
        dmin, dmax = dmax, dmin  # keep min <= max
    out["delay_min_sec"], out["delay_max_sec"] = dmin, dmax
    out["sms_enabled"] = bool(out.get("sms_enabled", True))
    tid = out.get("sms_template_id")
    out["sms_template_id"] = int(tid) if tid not in (None, "") else None
    out["sms_template_title"] = out.get("sms_template_title") or None
    out["is_default"] = bool(out.get("is_default", False))
    # text-before-call + auto VM-drop clip
    out["sms_before_call"] = bool(out.get("sms_before_call", False))
    sd = out.get("sms_before_delay_sec")
    out["sms_before_delay_sec"] = max(0, min(120, int(sd) if sd not in (None, "") else 10))
    vid = out.get("vm_recording_id")
    out["vm_recording_id"] = int(vid) if vid not in (None, "") else None
    # parallel dialing: 1 = off (sequential); 2..4 = concurrent PD lines
    pl = out.get("parallel_lines")
    out["parallel_lines"] = max(1, min(PARALLEL_LINES_CAP, int(pl) if pl not in (None, "") else 1))
    # outbound caller-ID pool (E.164, deduped, order kept — calls rotate through it).
    # Ownership is enforced per call at dial time (allowed_caller_id); empty = the
    # normal fallback chain (browser pick → agent assignment → TWILIO_FROM).
    raw = out.get("caller_numbers")
    pool: list[str] = []
    if isinstance(raw, list):
        for n in raw:
            e = normalize_e164(str(n or ""))
            if len(e) >= 8 and e.startswith("+") and e not in pool:
                pool.append(e)
    out["caller_numbers"] = pool[:CALLER_POOL_CAP]
    return out


def _row(r: asyncpg.Record) -> dict:
    # jsonb decodes to a Python list via the pool codec; a raw test conn hands back str
    cn = r["caller_numbers"]
    if isinstance(cn, str):
        cn = json.loads(cn or "[]")
    return {
        "id": r["id"],
        "name": r["name"],
        "max_attempts": r["max_attempts"],
        "delay_min_sec": float(r["delay_min_sec"]),
        "delay_max_sec": float(r["delay_max_sec"]),
        "sms_enabled": r["sms_enabled"],
        "sms_template_id": r["sms_template_id"],
        "sms_template_title": r["sms_template_title"],
        "is_default": r["is_default"],
        "sms_before_call": r["sms_before_call"],
        "sms_before_delay_sec": r["sms_before_delay_sec"],
        "vm_recording_id": r["vm_recording_id"],
        "parallel_lines": r["parallel_lines"],
        "caller_numbers": list(cn or []),
    }


async def list_strategies(conn: asyncpg.Connection) -> list[dict]:
    rows = await conn.fetch(
        "SELECT * FROM crm.dial_strategies ORDER BY is_default DESC, lower(name)"
    )
    return [_row(r) for r in rows]


async def _clear_default(conn: asyncpg.Connection) -> None:
    await conn.execute("UPDATE crm.dial_strategies SET is_default = false WHERE is_default")


async def create_strategy(conn: asyncpg.Connection, data: dict) -> dict:
    d = _clean(data)
    if not d["name"]:
        raise ValueError("strategy name is required")
    async with conn.transaction():
        if d["is_default"]:
            await _clear_default(conn)
        r = await conn.fetchrow(
            "INSERT INTO crm.dial_strategies "
            "(name, max_attempts, delay_min_sec, delay_max_sec, sms_enabled, "
            " sms_template_id, sms_template_title, is_default, "
            " sms_before_call, sms_before_delay_sec, vm_recording_id, "
            " parallel_lines, caller_numbers) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13) RETURNING *",
            d["name"], d["max_attempts"], d["delay_min_sec"], d["delay_max_sec"],
            d["sms_enabled"], d["sms_template_id"], d["sms_template_title"], d["is_default"],
            d["sms_before_call"], d["sms_before_delay_sec"], d["vm_recording_id"],
            d["parallel_lines"], d["caller_numbers"],
        )
    return _row(r)


async def update_strategy(conn: asyncpg.Connection, sid: int, data: dict) -> dict | None:
    d = _clean(data)
    if not d["name"]:
        raise ValueError("strategy name is required")
    async with conn.transaction():
        if d["is_default"]:
            await _clear_default(conn)
        r = await conn.fetchrow(
            "UPDATE crm.dial_strategies SET "
            "name=$2, max_attempts=$3, delay_min_sec=$4, delay_max_sec=$5, sms_enabled=$6, "
            "sms_template_id=$7, sms_template_title=$8, is_default=$9, "
            "sms_before_call=$10, sms_before_delay_sec=$11, vm_recording_id=$12, "
            "parallel_lines=$13, caller_numbers=$14, updated_at=now() "
            "WHERE id=$1 RETURNING *",
            sid, d["name"], d["max_attempts"], d["delay_min_sec"], d["delay_max_sec"],
            d["sms_enabled"], d["sms_template_id"], d["sms_template_title"], d["is_default"],
            d["sms_before_call"], d["sms_before_delay_sec"], d["vm_recording_id"],
            d["parallel_lines"], d["caller_numbers"],
        )
    return _row(r) if r else None


async def delete_strategy(conn: asyncpg.Connection, sid: int) -> bool:
    res = await conn.execute("DELETE FROM crm.dial_strategies WHERE id=$1", sid)
    return res.endswith(" 1")
