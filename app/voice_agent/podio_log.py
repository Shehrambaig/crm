"""A voice-agent call, written to the Podio Communications app.

Ordinary calls are logged there by app/podio_comms.py from crm.call_logs. The voice agent's calls
never reach that table, so nothing of them showed in Podio: not the call, not what the seller
said, not who it was passed to. This writes one Communications item per finished call, in the
same shape as an ordinary outgoing call, with the story of the call in its note:

    AI voice agent (Jake) - Passed to Ali, the seller joined at 0:33
    Deal check: PASS - ...
    Owner / decision maker: owner
    ...
    Transfer steps: Ringing the specialist (0:10) / The specialist answered (0:16) / ...
    Notes, steps and recording: https://crm.../api/voice-agent/passoffs/page?id=...

Off unless VOICE_AGENT_PODIO_LOG=1 AND the CRM's own CRM_PODIO_COMM_LOG is on, so nothing is
written to production Podio until both say so. One item per call: crm.voice_agent_calls.podio_item
is claimed (0) before the write and holds the item id after it, so a second run only updates.
"""
from __future__ import annotations

import asyncio
import logging
import os

from app import db
from app import podio_comms as pc
from app import twilio_telephony as tw
from app.config import get_settings

log = logging.getLogger("voice_agent.podio_log")

DDL = "ALTER TABLE crm.voice_agent_calls ADD COLUMN IF NOT EXISTS podio_item bigint"
_ddl_done = False
_tasks: set = set()

# outcome of the call, as written in the first line of the note
OUTCOME_TEXT = {"voicemail": "Reached voicemail, no message left", "no_answer": "No answer", "busy": "Line busy", "failed": "The call failed",
                "canceled": "Canceled before it was answered", "no_response": "Answered, then nobody spoke", "time_limit": "Ended at the time limit",
                "error": "Ended on a system error", "dial_failed": "The call could not be placed"}
NOT_ANSWERED = {"voicemail", "no_answer", "busy", "failed", "canceled", "dial_failed", "no-answer"}
LABELS = {"decision_maker": "Owner / decision maker", "on_title": "On title", "condition_1_10": "Condition (1-10)", "big_problems": "Big problems",
          "total_owed": "Owes in total", "months_behind": "Months behind", "sale_date": "Sale date", "asking_price": "Asking price",
          "timeline": "Timeline", "motivation": "Why selling", "bankruptcy": "Bankruptcy", "occupancy": "Who lives there", "email": "Email"}


def enabled() -> bool:
    s = get_settings()
    return os.environ.get("VOICE_AGENT_PODIO_LOG", "0") == "1" and bool(s.crm_podio_comm_log and s.podio_communications_app_token)


def _clock(secs: float) -> str:
    secs = max(0, int(secs))
    return f"{secs // 60}:{secs % 60:02d}"


def _nice(key: str) -> str:
    return LABELS.get(key) or key.replace("_", " ").capitalize()


def headline(call: dict) -> str:
    """One line: how the call ended, and for a pass-off who it went to and whether it connected."""
    po = call.get("passoff") or {}
    out = call.get("outcome") or {}
    kind = str(out.get("outcome") or out.get("kind") or "").lower()
    who = po.get("hbs") or "the specialist"
    if po:
        t0 = po.get("at") or 0
        joined = next((s for s in po.get("steps") or [] if s.get("kind") == "transfer_joined"), None)
        if po.get("state") == "joined" or joined:
            at = f", the seller joined at {_clock((joined or {}).get('at', t0) - t0)} into the transfer" if joined and t0 else ""
            return f"Passed to {who}{at}"
        bad = next((s for s in reversed(po.get("steps") or []) if s.get("bad")), None)
        return f"Pass-off to {who} did not connect" + (f": {bad.get('text')}" if bad and bad.get("text") else "")
    return OUTCOME_TEXT.get(kind) or ("Call completed" + (f" ({kind.replace('_', ' ')})" if kind and kind not in ("completed", "other") else ""))


def note_text(call: dict, base_url: str = "") -> str:
    """The call-notes field: what happened, what the seller said, the transfer steps, and where the rest is."""
    po = call.get("passoff") or {}
    out = call.get("outcome") or {}
    card = po.get("card") or {}
    lines = [f"AI voice agent ({card.get('agent') or 'Jake'}) - {headline(call)}"]
    note = (card.get("decision") or {}).get("note")
    if note:
        lines.append(str(note))
    # the careful after-call answers win over what was heard live; the card fills what they lack
    answers = {**(card.get("answers") or {}), **(out.get("answers") or {}), **((out.get("extracted") or {}).get("answers") or {})}
    for k, v in answers.items():
        if v not in (None, "", [], {}):
            lines.append(f"{_nice(k)}: {v}")
    steps = po.get("steps") or []
    if steps:
        t0 = po.get("at") or steps[0].get("at") or 0
        lines.append("Transfer steps: " + " / ".join(f"{s.get('text') or s.get('kind')} ({_clock((s.get('at') or t0) - t0)})" + (" - FAILED" if s.get("bad") else "") for s in steps))
    for n in po.get("notes") or []:
        lines.append(f"Note from {n.get('by') or 'the specialist'}: {n.get('text')}")
    if base_url and po:
        lines.append(f"Notes, steps and recording (CRM sign-in needed): {base_url.rstrip('/')}/api/voice-agent/passoffs/page?id={call.get('id')}")
    return "\n".join(lines)[:8000]


def build_fields(call: dict, base_url: str = "") -> dict:
    """crm.voice_agent_calls row (+ our number, + the lead) -> Communications fields, the same ones an ordinary outgoing call fills."""
    out = call.get("outcome") or {}
    kind = str(out.get("outcome") or out.get("kind") or "").lower()
    secs = int(float((call.get("metrics") or {}).get("duration_s") or 0))
    answered = kind not in NOT_ANSWERED and secs > 0
    fields: dict = {"call-id": call.get("call_sid") or call.get("id") or "", "type": pc.TYPE_OUTGOING_CALL, "duration": secs if answered else 0,
                    "outbound-status": pc.OUT_ANSWERED if answered else pc.OUT_BUSY_NOANSWER, "call-notes": note_text(call, base_url)}
    if call.get("from_number"):
        fields["smrtphone-number"] = call["from_number"]
    if call.get("to_number"):
        fields["contact-number"] = [{"type": "mobile", "value": call["to_number"]}]
    lead = pc._real_ref(call.get("lead_id"))
    if lead:
        fields["contact"] = [lead]
    return fields


async def _ensure() -> None:
    global _ddl_done
    if not _ddl_done:
        async with db.pool().acquire() as c:
            await c.execute(DDL)
        _ddl_done = True


async def log_call(call_id: str, from_number: str = "", lead_id=None) -> str:
    """Create the item, or update the note of the one already made. Returns what it did: off / missing / created /
    updated / busy / failed. Never raises: a Podio problem must not touch the call."""
    if not enabled():
        return "off"
    try:
        await _ensure()
        async with db.pool().acquire() as c:
            row = await c.fetchrow("SELECT id, call_sid, to_number, outcome, metrics, passoff, podio_item FROM crm.voice_agent_calls WHERE id=$1", call_id)
            if not row:
                return "missing"
            call = {**dict(row), "from_number": from_number, "lead_id": lead_id}
            if not pc._real_ref(lead_id):
                call["lead_id"] = await pc._lead_by_phone(c, call.get("to_number"))
            item = row["podio_item"]
            if item is None:      # only the writer that turns NULL into 0 creates the item
                claimed = await c.fetchval("UPDATE crm.voice_agent_calls SET podio_item=0 WHERE id=$1 AND podio_item IS NULL RETURNING id", call_id)
                if not claimed:
                    return "busy"
            elif item == 0:
                return "busy"
        try:
            base = tw.public_url("")
        except Exception:  # noqa: BLE001 - no public address set: the note just has no link
            base = ""
        client = await pc._comms()
        if item:
            await client.request("PUT", f"/item/{item}", json={"fields": {"call-notes": note_text(call, base)}})
            log.info("podio: voice call %s note updated on item %s", call_id, item)
            return "updated"
        try:
            res = await client.post(f"/item/app/{get_settings().podio_communications_app}/", json={"fields": build_fields(call, base)})
            new = (res or {}).get("item_id")
        except Exception:
            async with db.pool().acquire() as c:      # give the claim back so a later run can try again
                await c.execute("UPDATE crm.voice_agent_calls SET podio_item=NULL WHERE id=$1 AND podio_item=0", call_id)
            raise
        async with db.pool().acquire() as c:
            await c.execute("UPDATE crm.voice_agent_calls SET podio_item=$2 WHERE id=$1", call_id, new or None)
        log.info("podio: voice call %s logged as item %s (lead %s)", call_id, new, call.get("lead_id") or "none")
        return "created"
    except Exception as e:  # noqa: BLE001
        log.warning("podio: voice call %s NOT logged: %s", call_id, str(e)[:300])
        return "failed"


def start(call_id: str, from_number: str = "", lead_id=None) -> None:
    """Fire and forget, from the end of a call and again once the after-call answers are in."""
    if not enabled():
        return
    t = asyncio.get_running_loop().create_task(log_call(call_id, from_number, lead_id))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
