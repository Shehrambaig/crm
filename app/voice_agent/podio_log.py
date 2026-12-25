"""A voice-agent call, written to the Podio Communications app.

Ordinary calls are logged there by app/podio_comms.py from crm.call_logs. The voice agent's calls
never reach that table, so nothing of them showed in Podio: not the call, not what the seller
said, not who it was passed to, no recording. This writes, in the shape of an ordinary outgoing call:

  item 1, for every call: the voice agent's call to the seller. Recording = seller and Jake
          (the CRM's own file, played through a link we sign). Its note is the story of the call (below).
  item 2, when the call was passed to a specialist: the pass-off. Recording = the specialist's line
          from the moment they answered (Jake's summary first, then their talk with the seller; made by
          Twilio, played through the same link as every other recording). Created when Twilio says the
          recording is ready, which is after the specialist hangs up.

Item 1's note:

    AI voice agent (Jake) - Passed to Ali, the seller joined at 0:33
    Deal check: PASS - ...
    Owner / decision maker: owner
    ...
    Transfer steps: Ringing the specialist (0:10) / The specialist answered (0:16) / ...
    Notes, steps and recording: https://crm.../api/voice-agent/passoffs/page?id=...

Off unless VOICE_AGENT_PODIO_LOG=1 AND the CRM's own CRM_PODIO_COMM_LOG is on, so nothing is
written to production Podio until both say so. Each item is made once: its column on
crm.voice_agent_calls (podio_item, podio_item2) is claimed (0) before the write and holds the item id
after it, so a second run only updates the note.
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

DDL = ("ALTER TABLE crm.voice_agent_calls ADD COLUMN IF NOT EXISTS podio_item bigint, ADD COLUMN IF NOT EXISTS podio_item2 bigint, "
       "ADD COLUMN IF NOT EXISTS xfer_rec jsonb, ADD COLUMN IF NOT EXISTS podio_ctx jsonb")
REC_LINK_TTL = 10 * 365 * 24 * 3600      # a link in Podio must keep working, as the other recording links do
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


def _switch() -> str:
    return os.environ.get("VOICE_AGENT_PODIO_LOG", "0").strip().lower()


def enabled() -> bool:
    """VOICE_AGENT_PODIO_LOG: "all" = every voice-agent call; "1" = only a call that was started with podio_log
    set (so one person can test without everyone's test calls landing in Podio); anything else = off."""
    s = get_settings()
    return _switch() in ("1", "all") and bool(s.crm_podio_comm_log and s.podio_communications_app_token)


def _wanted(call: dict) -> bool:
    return _switch() == "all" or bool((call.get("podio_ctx") or {}).get("on"))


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


def own_recording_link(call_id: str) -> str:
    """A link that plays the voice agent's own recording of a call (seller and Jake) with no CRM sign-in."""
    return tw.public_url(tw.sign_path(f"/api/voice-agent/rec-play/{call_id}", ttl_secs=REC_LINK_TTL))


def _common(call: dict) -> dict:
    fields: dict = {"type": pc.TYPE_OUTGOING_CALL}
    if call.get("from_number"):
        fields["smrtphone-number"] = call["from_number"]
    if call.get("to_number"):
        fields["contact-number"] = [{"type": "mobile", "value": call["to_number"]}]
    lead = pc._real_ref(call.get("lead_id"))
    if lead:
        fields["contact"] = [lead]
    return fields


def build_fields(call: dict, base_url: str = "") -> dict:
    """Item 1. crm.voice_agent_calls row (+ our number, + the lead) -> Communications fields, the same ones an ordinary outgoing call fills."""
    out = call.get("outcome") or {}
    kind = str(out.get("outcome") or out.get("kind") or "").lower()
    secs = int(float((call.get("metrics") or {}).get("duration_s") or 0))
    answered = kind not in NOT_ANSWERED and secs > 0
    fields = {**_common(call), "call-id": call.get("call_sid") or call.get("id") or "", "duration": secs if answered else 0,
              "outbound-status": pc.OUT_ANSWERED if answered else pc.OUT_BUSY_NOANSWER, "call-notes": note_text(call, base_url)}
    if call.get("recording_link"):
        fields["call-recording-text"] = call["recording_link"]
    return fields


def passoff_note(call: dict, base_url: str = "") -> str:
    """Item 2's note: who it was passed to, what they were told, and what they wrote."""
    po = call.get("passoff") or {}
    card = po.get("card") or {}
    who, agent, steps = po.get("hbs") or "the specialist", card.get("agent") or "Jake", po.get("steps") or []
    joined = po.get("state") == "joined" or any(s.get("kind") == "transfer_joined" for s in steps)
    bad = next((s for s in reversed(steps) if s.get("bad")), None)
    lines = [f"Pass-off from {agent} (AI voice agent) to {who}" + ("" if joined else ": the seller did not join" + (f" ({bad.get('text')})" if bad and bad.get("text") else ""))]
    a = next((s for s in steps if s.get("kind") == "transfer_brief_started"), None)
    b = next((s for s in steps if s.get("kind") == "transfer_brief_done"), None)
    if a:
        try:
            from .passoff import brief_text
            said = brief_text(card, po.get("hbs") or "")
        except Exception:  # noqa: BLE001 - the note is still worth writing without the words
            said = ""
        took = f", {_clock(b['at'] - a['at'])} long" if b and b.get("at") and a.get("at") else ""
        lines.append(f"The recording starts with the summary {who} heard{took}" + (f': "{said}"' if said else "."))
        if joined:
            lines.append("After the summary the seller joins.")
    note = (card.get("decision") or {}).get("note")
    if note:
        lines.append(str(note))
    for n in po.get("notes") or []:
        lines.append(f"Note from {n.get('by') or who}: {n.get('text')}")
    if base_url:
        lines.append(f"Notes and transfer steps (CRM sign-in needed): {base_url.rstrip('/')}/api/voice-agent/passoffs/page?id={call.get('id')}")
    return "\n".join(x for x in lines if x)[:8000]


def build_passoff_fields(call: dict, base_url: str = "") -> dict:
    """Item 2. The specialist's part of the call: answered by them, as long as their recording, which is linked."""
    rec = call.get("xfer_rec") or {}
    # a voicemail that picked up is recorded too: that is not an answered call
    kinds = [s.get("kind") for s in (call.get("passoff") or {}).get("steps") or []]
    person = "transfer_voicemail" not in kinds
    fields = {**_common(call), "call-id": rec.get("call_sid") or f"{call.get('call_sid') or call.get('id')}-passoff", "duration": int(rec.get("secs") or 0) if person else 0,
              "outbound-status": pc.OUT_ANSWERED if person else pc.OUT_BUSY_NOANSWER, "call-notes": passoff_note(call, base_url)}
    if rec.get("sid"):
        fields["call-recording-text"] = pc.recording_link(rec["sid"])
    return fields


async def _ensure() -> None:
    global _ddl_done
    if not _ddl_done:
        async with db.pool().acquire() as c:
            await c.execute(DDL)
        _ddl_done = True


async def save_context(call_id: str, from_number: str, lead_id, on: bool = False) -> None:
    """Our number and the lead, kept with the call at its start: the pass-off item is written long after the call's own code has gone."""
    try:
        await _ensure()
        async with db.pool().acquire() as c:
            await c.execute("UPDATE crm.voice_agent_calls SET podio_ctx=$2 WHERE id=$1", call_id, {"from": from_number or "", "lead": str(lead_id or ""), "on": bool(on)})
    except Exception:  # noqa: BLE001 - never touches the call
        log.exception("podio: context not saved for %s", call_id)


async def save_passoff_recording(call_id: str, rec: dict) -> None:
    try:
        await _ensure()
        async with db.pool().acquire() as c:
            await c.execute("UPDATE crm.voice_agent_calls SET xfer_rec=$2 WHERE id=$1", call_id, rec)
    except Exception:  # noqa: BLE001
        log.exception("podio: pass-off recording not saved for %s", call_id)


async def _load(call_id: str, from_number: str = "", lead_id=None):
    async with db.pool().acquire() as c:
        row = await c.fetchrow("SELECT id, call_sid, to_number, outcome, metrics, passoff, recording, podio_item, podio_item2, xfer_rec, podio_ctx "
                               "FROM crm.voice_agent_calls WHERE id=$1", call_id)
        if not row:
            return None
        ctx = row["podio_ctx"] or {}
        call = {**dict(row), "from_number": from_number or ctx.get("from") or "", "lead_id": lead_id or ctx.get("lead") or None}
        if not pc._real_ref(call["lead_id"]):
            call["lead_id"] = await pc._lead_by_phone(c, call.get("to_number"))
    if call.get("recording") and os.path.exists(str(call["recording"])):
        try:
            call["recording_link"] = own_recording_link(call_id)
        except Exception:  # noqa: BLE001 - no public address: the item just has no recording link
            pass
    return call


async def _write(call_id: str, col: str, item, create_fields: dict, note: str, what: str) -> str:
    """Create the item once (claim the column first), or update the note of the one already there."""
    client = await pc._comms()
    if item:
        await client.request("PUT", f"/item/{item}", json={"fields": {"call-notes": note}})
        log.info("podio: voice call %s %s note updated on item %s", call_id, what, item)
        return "updated"
    if item == 0:
        return "busy"
    async with db.pool().acquire() as c:      # only the writer that turns NULL into 0 creates the item
        if not await c.fetchval(f"UPDATE crm.voice_agent_calls SET {col}=0 WHERE id=$1 AND {col} IS NULL RETURNING id", call_id):
            return "busy"
    try:
        res = await client.post(f"/item/app/{get_settings().podio_communications_app}/", json={"fields": create_fields})
        new = (res or {}).get("item_id")
    except Exception:
        async with db.pool().acquire() as c:  # give the claim back so a later run can try again
            await c.execute(f"UPDATE crm.voice_agent_calls SET {col}=NULL WHERE id=$1 AND {col}=0", call_id)
        raise
    async with db.pool().acquire() as c:
        await c.execute(f"UPDATE crm.voice_agent_calls SET {col}=$2 WHERE id=$1", call_id, new or None)
    log.info("podio: voice call %s %s logged as item %s", call_id, what, new)
    return "created"


def _base() -> str:
    try:
        return tw.public_url("")
    except Exception:  # noqa: BLE001 - no public address set: the note just has no link
        return ""


async def log_call(call_id: str, from_number: str = "", lead_id=None) -> str:
    """Item 1: create it, or update its note. Returns off / missing / created / updated / busy / failed.
    Never raises: a Podio problem must not touch the call."""
    if not enabled():
        return "off"
    try:
        await _ensure()
        call = await _load(call_id, from_number, lead_id)
        if not call:
            return "missing"
        if not _wanted(call):
            return "off"
        base = _base()
        return await _write(call_id, "podio_item", call["podio_item"], build_fields(call, base), note_text(call, base), "call")
    except Exception as e:  # noqa: BLE001
        log.warning("podio: voice call %s NOT logged: %s", call_id, str(e)[:300])
        return "failed"


async def log_passoff(call_id: str) -> str:
    """Item 2: the pass-off, once its recording is ready. "none" = this call has no pass-off recording (yet)."""
    if not enabled():
        return "off"
    try:
        await _ensure()
        call = await _load(call_id)
        if not call:
            return "missing"
        if not _wanted(call):
            return "off"
        if not (call.get("xfer_rec") or {}).get("sid"):
            return "none"
        base = _base()
        return await _write(call_id, "podio_item2", call["podio_item2"], build_passoff_fields(call, base), passoff_note(call, base), "pass-off")
    except Exception as e:  # noqa: BLE001
        log.warning("podio: voice call %s pass-off NOT logged: %s", call_id, str(e)[:300])
        return "failed"


async def log_all(call_id: str, from_number: str = "", lead_id=None) -> tuple[str, str]:
    return await log_call(call_id, from_number, lead_id), await log_passoff(call_id)


def start(call_id: str, from_number: str = "", lead_id=None) -> None:
    """Fire and forget: at the end of a call, when the after-call answers are in, when the pass-off's
    recording is ready, and when a specialist saves a note."""
    if not enabled():
        return
    t = asyncio.get_running_loop().create_task(log_all(call_id, from_number, lead_id))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
