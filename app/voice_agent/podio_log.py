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
import html
import logging
import os
import re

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
          "timeline": "Timeline", "motivation": "Why selling", "bankruptcy": "Bankruptcy", "occupancy": "Who lives there", "email": "Email",
          "payoff_includes": "Payoff includes", "property_details": "Property", "other_liens": "Other liens", "mortgage_status": "Mortgage",
          "updates": "Updates (last 5 years)", "last_inside": "Last time inside", "importance_now": "How urgent"}
_NO = re.compile(r"^\s*(no|none|nope|n/?a|false|not applicable)\b", re.I)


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


def _row(label: str, value, plain: str | None = None) -> dict:
    return {"kind": "row", "label": label, "value": str(value), "plain": plain if plain is not None else f"{label}: {value}"}


def _decision_row(note) -> dict:
    """"Deal check: PASS - ..." -> a row labelled Deal check; the plain line stays as it was written."""
    label, _, rest = str(note).partition(": ")
    return _row(label, rest, str(note)) if rest and len(label) < 30 else _row("Decision", note, str(note))


def _answer_rows(answers: dict) -> list[dict]:
    """One row per answer. The eleven yes/no problem checks (bp_roof, bp_mold, ...) are folded into one row that names
    only the problems the seller said yes to; "n/a" answers are left out."""
    rows, found = [], []
    for k, v in answers.items():
        if v in (None, "", [], {}):
            continue
        if k.startswith("bp_"):
            if not _NO.match(str(v)):
                found.append(f"{k[3:].replace('_', ' ')} ({v})")
            continue
        if re.fullmatch(r"\s*n/?a\s*", str(v), re.I):
            continue
        rows.append(_row(_nice(k), v))
    if found:
        rows.append(_row("Problems named", ", ".join(found)))
    return rows


def note_parts(call: dict, base_url: str = "") -> list[dict]:
    """Item 1's note as parts: what happened, what the seller said, the transfer steps, and where the rest is."""
    po = call.get("passoff") or {}
    out = call.get("outcome") or {}
    card = po.get("card") or {}
    parts = [{"kind": "head", "plain": f"AI voice agent ({card.get('agent') or 'Jake'}) - {headline(call)}"}]
    note = (card.get("decision") or {}).get("note")
    if note:
        parts.append(_decision_row(note))
    # the careful after-call answers win over what was heard live; the card fills what they lack
    parts += _answer_rows({**(card.get("answers") or {}), **(out.get("answers") or {}), **((out.get("extracted") or {}).get("answers") or {})})
    steps = po.get("steps") or []
    if steps:
        t0 = po.get("at") or steps[0].get("at") or 0
        rows = [(_clock((s.get("at") or t0) - t0), str(s.get("text") or s.get("kind")), bool(s.get("bad"))) for s in steps]
        parts.append({"kind": "steps", "rows": rows,
                      "plain": "Transfer steps: " + " / ".join(f"{t} ({c})" + (" - FAILED" if bad else "") for c, t, bad in rows)})
    for n in po.get("notes") or []:
        parts.append(_row(f"Note from {n.get('by') or 'the specialist'}", n.get("text")))
    url = f"{base_url.rstrip('/')}/api/voice-agent/passoffs/page?id={call.get('id')}" if base_url and po else ""
    links = links_part(call, url, "Notes, steps and recording in the CRM (sign-in needed)", "Notes, steps and recording (CRM sign-in needed)")
    if links:
        parts.append(links)
    return parts


def passoff_parts(call: dict, base_url: str = "") -> list[dict]:
    """Item 2's note as parts: who it was passed to, what they were told, and what they wrote."""
    po = call.get("passoff") or {}
    card = po.get("card") or {}
    who, agent, steps = po.get("hbs") or "the specialist", card.get("agent") or "Jake", po.get("steps") or []
    joined = po.get("state") == "joined" or any(s.get("kind") == "transfer_joined" for s in steps)
    bad = next((s for s in reversed(steps) if s.get("bad")), None)
    parts = [{"kind": "head", "plain": f"Pass-off from {agent} (AI voice agent) to {who}"
              + ("" if joined else ": the seller did not join" + (f" ({bad.get('text')})" if bad and bad.get("text") else ""))}]
    a = next((s for s in steps if s.get("kind") == "transfer_brief_started"), None)
    b = next((s for s in steps if s.get("kind") == "transfer_brief_done"), None)
    if a:
        try:
            from .passoff import brief_text
            said = brief_text(card, po.get("hbs") or "")
        except Exception:  # noqa: BLE001 - the note is still worth writing without the words
            said = ""
        took = f", {_clock(b['at'] - a['at'])} long" if b and b.get("at") and a.get("at") else ""
        parts.append(_row(f"Summary {who} heard" + (f" ({_clock(b['at'] - a['at'])})" if took else ""), f'"{said}"' if said else "Spoken, words not kept",
                          f"The recording starts with the summary {who} heard{took}" + (f': "{said}"' if said else ".")))
        if joined:
            parts.append(_row("After the summary", "The seller joins and they talk", "After the summary the seller joins."))
    note = (card.get("decision") or {}).get("note")
    if note:
        parts.append(_decision_row(note))
    for n in po.get("notes") or []:
        parts.append(_row(f"Note from {n.get('by') or who}", n.get("text")))
    url = f"{base_url.rstrip('/')}/api/voice-agent/passoffs/page?id={call.get('id')}" if base_url else ""
    links = links_part(call, url, "Notes and transfer steps in the CRM (sign-in needed)", "Notes and transfer steps (CRM sign-in needed)")
    if links:
        parts.append(links)
    return parts


def as_text(parts: list[dict]) -> str:
    return "\n".join(p["plain"] for p in parts if p.get("plain"))[:8000]


def link_html(url: str, text: str) -> str:
    """A named link for a Podio text field. Those fields hold HTML: a bare address with an "&" in it was stored
    with the "&" escaped twice, so the link opened as "...&amp;sig=..." and the CRM refused it (seen live). Inside
    an href the address goes in as it is and Podio stores it correctly."""
    return f'<a href="{url.replace(chr(34), "%22")}">{html.escape(text)}</a>'


_B = "border:1px solid #d0d5dd"
_TABLE = f'<table border="1" cellpadding="8" cellspacing="0" style="border-collapse:collapse;{_B}">'
_TH = f'<th style="padding:8px 14px;text-align:left;{_B};background:#f2f4f7">'
_TD = f'<td style="padding:8px 14px;{_B};vertical-align:top">'
_TD_LABEL = f'<td style="padding:8px 14px;{_B};white-space:nowrap;vertical-align:top">'   # a label never wraps into a tall narrow column
_GAP = "<p>&nbsp;</p>"                                                                   # Podio draws two tables touching without it


def _table(head: list[str], rows: list[list[str]]) -> str:
    """A bordered table with a shaded header row: the markup of the "(Auto)" tables on a seller lead, which is
    what Podio draws properly. A bare <table> is drawn with no lines at all (seen live). Cells are HTML already."""
    return (_TABLE + "<thead><tr>" + "".join(_TH + h + "</th>" for h in head) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join((_TD if i else _TD_LABEL) + c + "</td>" for i, c in enumerate(r)) + "</tr>" for r in rows) + "</tbody></table>")


def as_html(parts: list[dict]) -> str:
    """The same note as tables (label | details), which is how it is written to Podio."""
    e = html.escape
    out, rows = [], []

    def flush():
        if rows:
            out.append(_table(["", "Details"], list(rows)))
            rows.clear()

    for p in parts:
        k = p.get("kind")
        if k == "head":
            flush(); out.append(f"<p><b>{e(p['plain'])}</b></p>")
        elif k == "row":
            rows.append([f"<b>{e(p['label'])}</b>", e(p["value"])])
        elif k == "steps":
            flush(); out.append(_table(["Time", "Transfer step"], [[e(c), e(t) + (" <b>FAILED</b>" if bad else "")] for c, t, bad in p["rows"]]))
        elif k == "links":
            flush(); out.append(_table(["Links", ""], [[f"<b>{e(label)}</b>", link_html(url, text)] for label, url, text in p["rows"]]))
    flush()
    # a blank line between two tables; nothing is ever cut mid-table (a cut would leave Podio an unclosed table)
    return "".join(x if not (i and x.startswith("<table") and out[i - 1].endswith("</table>")) else _GAP + x for i, x in enumerate(out))


def links_part(call: dict, crm_url: str = "", crm_label: str = "", crm_plain: str = "") -> dict | None:
    """One table of everything that opens: both recordings of the call (on both items, so whichever item someone
    opens they can play the whole call) and the CRM page. The CRM link used to sit loose under the tables."""
    po = call.get("passoff") or {}
    who = po.get("hbs") or "the specialist"
    agent = (po.get("card") or {}).get("agent") or "Jake"
    rows, plain = [], []
    if call.get("recording_link"):
        rows.append((f"Recording 1: {agent} and the seller", call["recording_link"], "Play"))
    sid = (call.get("xfer_rec") or {}).get("sid")
    if sid:
        rows.append((f"Recording 2: {agent}'s summary to {who}, then {who} and the seller", pc.recording_link(sid), "Play"))
    if rows:
        plain.append("Recordings: " + " / ".join(label.split(": ", 1)[1] for label, _, _ in rows))
    if crm_url:
        rows.append((crm_label, crm_url, "Open"))
        plain.append(f"{crm_plain}: {crm_url}")
    return {"kind": "links", "rows": rows, "plain": "\n".join(plain)} if rows else None


def note_text(call: dict, base_url: str = "") -> str:
    return as_text(note_parts(call, base_url))


def passoff_note(call: dict, base_url: str = "") -> str:
    return as_text(passoff_parts(call, base_url))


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
              "outbound-status": pc.OUT_ANSWERED if answered else pc.OUT_BUSY_NOANSWER, "call-notes": as_html(note_parts(call, base_url))}
    if call.get("recording_link"):
        fields["call-recording-text"] = link_html(call["recording_link"], "Play the recording: Jake and the seller")
    return fields


def build_passoff_fields(call: dict, base_url: str = "") -> dict:
    """Item 2. The specialist's part of the call: answered by them, as long as their recording, which is linked."""
    rec = call.get("xfer_rec") or {}
    # a voicemail that picked up is recorded too: that is not an answered call
    kinds = [s.get("kind") for s in (call.get("passoff") or {}).get("steps") or []]
    person = "transfer_voicemail" not in kinds
    fields = {**_common(call), "call-id": rec.get("call_sid") or f"{call.get('call_sid') or call.get('id')}-passoff", "duration": int(rec.get("secs") or 0) if person else 0,
              "outbound-status": pc.OUT_ANSWERED if person else pc.OUT_BUSY_NOANSWER, "call-notes": as_html(passoff_parts(call, base_url))}
    if rec.get("sid"):
        who = (call.get("passoff") or {}).get("hbs") or "the specialist"
        fields["call-recording-text"] = link_html(pc.recording_link(rec["sid"]), f"Play the recording: the summary, then {who} and the seller")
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


_written: dict = {}     # (call id, column) -> the note's text as last sent, so an unchanged note is not sent again


async def _write(call_id: str, col: str, item, create_fields: dict, note: str, what: str, text: str = "") -> str:
    """Create the item once (claim the column first), or update the note of the one already there. `text` is the
    note without markup: the links in the HTML are signed afresh on every run, so only the text says whether
    anything changed. A call's note was sent to Podio four times in two minutes with the same words (seen live)."""
    client = await pc._comms()
    if item:
        if text and _written.get((call_id, col)) == text:
            return "unchanged"
        await client.request("PUT", f"/item/{item}", params={"hook": "false", "silent": "true"}, json={"fields": {"call-notes": note}})
        _written[(call_id, col)] = text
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
    _written[(call_id, col)] = text
    if len(_written) > 500:
        _written.pop(next(iter(_written)))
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
        return await _write(call_id, "podio_item", call["podio_item"], build_fields(call, base), as_html(note_parts(call, base)), "call", as_text(note_parts(call, base)))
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
        return await _write(call_id, "podio_item2", call["podio_item2"], build_passoff_fields(call, base), as_html(passoff_parts(call, base)), "pass-off", as_text(passoff_parts(call, base)))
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
