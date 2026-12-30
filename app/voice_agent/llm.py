"""Sam's brain: Claude Sonnet 5.5, streamed, with a cached static prompt.

Design (from the latency research):
- ONE frozen system prompt = persona/rules + the full FUS script + every procedure +
  condensed NEPQ. Cached with an explicit breakpoint and pre-warmed at dial time, so
  no procedure is ever "loaded" mid-call (the 2.5-3 s spikes on ElevenAgents).
- Per-turn CALL STATE (missing script fields, contradictions, monologue cut-ins) goes
  in as an appended {"role": "system"} message, never by editing `system`, so the
  cached prefix survives the whole call.
- thinking {"type": "between_tools"} = no thinking pause before the first word.
- History is append-only. An interrupted reply is stored as only the words the
  seller actually heard, appended once at the end of the turn.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator

import contextvars
import importlib.util

import httpx
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient

from app.config import get_settings

from .checklist import SLOT_DESCRIPTIONS

log = logging.getLogger("voice_agent.llm")

MODEL = "claude-sonnet-5-5"
PROMPT_DIR = Path(__file__).parent / "prompts"
NEPQ_PATH = Path(__file__).resolve().parents[1] / "nepq_handbook.md"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Thinking is off (between_tools); effort mostly sets how terse Sam is. Tune on real calls.
EFFORT = os.environ.get("VOICE_AGENT_EFFORT", "medium")

# --- one connection to Claude for the whole process -------------------------------------
# A new client per call meant the first reply of every call opened a brand-new connection
# (and a cancelled draft on HTTP/1.1 closes its connection, so the reply that was kept
# opened another). The server drops about 6% of first connection packets, each costing
# 1 s or 3 s. One long-lived HTTP/2 connection removes both: a cancel only resets a stream.
_TRACE: contextvars.ContextVar = contextvars.ContextVar("voice_claude_trace", default=None)
_CLIENT: tuple | None = None           # (event loop, key, client)
KEEPWARM_SECS = float(os.environ.get("VOICE_AGENT_CLAUDE_KEEPWARM", "12"))   # 0 = off


async def _on_request(request: httpx.Request) -> None:
    sink = _TRACE.get()
    if sink is None:
        return
    t0 = time.perf_counter()
    sink["attempts"] = sink.get("attempts", 0) + 1

    async def trace(name: str, info: dict) -> None:
        ms = round((time.perf_counter() - t0) * 1000)
        if name == "connection.connect_tcp.started":
            sink["new_conn"] = True
        elif name == "connection.connect_tcp.complete":
            sink["connect_ms"] = ms
        elif name == "connection.start_tls.complete":
            sink["tls_ms"] = ms
        elif name.endswith("send_request_headers.started"):
            sink["sent_ms"] = ms
            sink["http"] = "2" if name.startswith("http2") else "1.1"
        elif name.endswith("receive_response_headers.complete"):
            sink["headers_ms"] = ms

    request.extensions["trace"] = trace


def shared_client(key: str) -> AsyncAnthropic:
    """The process-wide Claude client (one per event loop and key)."""
    global _CLIENT
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:      # built outside a running loop (tests, scripts)
        loop = None
    if _CLIENT and _CLIENT[0] is loop and _CLIENT[1] == key:
        return _CLIENT[2]
    http = DefaultAsyncHttpxClient(
        http2=bool(importlib.util.find_spec("h2")),
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=120),
        event_hooks={"request": [_on_request]},
    )
    client = AsyncAnthropic(api_key=key, max_retries=2, http_client=http,
                            timeout=httpx.Timeout(15.0, connect=2.0))
    _CLIENT = (loop, key, client)
    return client


TOOLS = [
    {
        "name": "record_answers",
        "description": (
            "Save facts the seller just gave, AFTER you have spoken your line in this same reply. "
            "Only include fields with NEW or CORRECTED information, in the seller's own terms "
            "(e.g. condition_1_10: \"6\"). Write money amounts in digits (total_owed: \"150000\", "
            "other_liens: \"20000 HELOC, on top of the total\"). Use \"declined\" if they refused, "
            "\"n/a\" if it doesn't apply. Never mention this tool or say that you're noting things down."),
        "input_schema": {
            "type": "object",
            "properties": {k: {"type": "string", "description": d} for k, d in SLOT_DESCRIPTIONS.items()},
            "additionalProperties": False,
        },
    },
    {
        "name": "end_call",
        "description": "Hang up after your final goodbye line. Say the goodbye in the same turn, before calling this.",
        "input_schema": {
            "type": "object",
            "properties": {
                "outcome": {
                    "type": "string",
                    "enum": ["pass_off", "not_qualified", "callback", "stop_request", "wrong_person", "other"],
                },
                "reason": {"type": "string", "description": "One short line for the CRM."},
                "temperature": {"type": "string", "enum": ["ULTRA", "HOT", "WARM", "COLD"],
                                "description": "Lead temperature from the facts (see the rules)."},
                "not_qualified_reasons": {"type": "array", "items": {"type": "string"},
                                          "description": "Why it is not a pass-off, if it isn't."},
                "follow_up_when": {"type": "string", "description": "Callback / check-back time the seller agreed to, if any."},
            },
            "required": ["outcome", "reason"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "voicemail_detected",
        "description": "Call ONLY when the audio is clearly a voicemail greeting, an automated message, or a phone's call-screening assistant asking who is calling. Never for a real person. Say nothing when you call it.",
        "input_schema": {
            "type": "object",
            "properties": {"kind": {"type": "string", "enum": ["voicemail", "automated", "call_screening"]}},
            "required": ["kind"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


def _nepq_knowledge() -> str:
    """The same NEPQ knowledge the hosted Sam has in its knowledge base (confidential).
    The hosted agent retrieves pieces of it per turn; here the whole text sits in the
    cached prompt, so nothing is ever fetched mid-call."""
    for path in (PROMPT_DIR / "nepq_kb_voice.md", NEPQ_PATH):
        try:
            return path.read_text()
        except OSError:
            continue
    return ""


LEAD_FIELDS = [
    ("seller_first_name", "First name"), ("street", "Street"), ("lead_type", "Lead type"),
    ("lead_channel", "How they found us"), ("beds", "Beds on file"), ("baths", "Baths on file"),
    ("sqft", "Square feet on file"), ("listed", "Listed on Zillow"),
    ("marketing_offer", "Marketing offer we sent (never confirm it)"),
    ("propstream_owed", "Estimated owed (PropStream; never say it)"),
    ("hbs_name", "Home Buying Specialist"), ("call_direction", "Call direction"),
]


def internal_test_mode() -> bool:
    """This build only dials the team's test numbers, and the comparison with human reps
    needs Sam to stay in character, so the team-test line is ON unless switched off
    (VOICE_AGENT_INTERNAL_TEST=0)."""
    return os.environ.get("VOICE_AGENT_INTERNAL_TEST", "1").strip().lower() not in ("0", "false", "no")


def free_mode(lead: dict | None = None) -> bool:
    """Goal-led conversation instead of the script in order. Per call (lead "mode": "free" / "script"),
    else VOICE_AGENT_MODE. Default: script."""
    m = str((lead or {}).get("mode") or os.environ.get("VOICE_AGENT_MODE", "")).strip().lower()
    return m == "free"


def expressive_mode(lead: dict | None = None) -> bool:
    """Tone tags with the eased step-down (tone.py). Per call (lead "tone": "on" / "off"), else
    VOICE_AGENT_EXPRESSIVE. Default OFF: the steady voice (user, 2026-12-18: the sudden tone
    changes and breath sounds on call 10 were off-putting)."""
    t = str((lead or {}).get("tone") or "").strip().lower()
    if t in ("on", "1", "true", "yes", "expressive"):
        return True
    if t in ("off", "0", "false", "no", "steady"):
        return False
    from .jake import jake_mode
    if jake_mode(lead):
        return True          # Jake's script carries a tone on every part: on unless switched off
    return os.environ.get("VOICE_AGENT_EXPRESSIVE", "0").strip().lower() not in ("0", "false", "no")


def build_system(lead: dict, *, text_actions: bool | None = None) -> list[dict]:
    """Two blocks. (1) Static: rules + procedures + script + NEPQ, identical for every
    call, with the cache breakpoint, so calls close together share one cache entry.
    (2) Small per-lead block after it (lead info; the team-test line when enabled)."""
    from . import jake
    if jake.jake_mode(lead):
        # Jake v13: every spoken word is in the two documents, so no NEPQ reference and no procedures.
        parts = [(PROMPT_DIR / "jake_system.md").read_text()]
        if expressive_mode(lead):
            parts.append((PROMPT_DIR / "jake_tones.md").read_text())
        parts.append("# " + (PROMPT_DIR / "jake_script_v13.md").read_text().lstrip("# "))
        parts.append("# " + (PROMPT_DIR / "jake_objections_v13.md").read_text().lstrip("# "))
        parts.append(_actions_prompt(jake=True))
        return [{"type": "text", "text": "\n\n".join(parts), "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": jake.lead_block(lead)}]
    sam = (PROMPT_DIR / "sam_system.md").read_text()
    procedures = (PROMPT_DIR / "procedures.md").read_text()
    script = (PROMPT_DIR / "fus_script_v5_3.md").read_text()
    nepq = _nepq_knowledge()
    if expressive_mode(lead):
        sam += "\n\n" + (PROMPT_DIR / "expressive.md").read_text()
    free = free_mode(lead)
    if free:
        sam += "\n\n" + (PROMPT_DIR / "free.md").read_text()
    static = (
        f"{sam}\n\n{procedures}\n\n"
        + ("# FUS Call Script v5.3 (BACKGROUND ONLY on this call, never recite its lines; ▸ lines and tone notes are never spoken)\n" if free else
           "# FUS Call Script v5.3 (your path; ▸ lines and tone notes are never spoken)\n") + f"{script}\n\n"
        + (f"# NEPQ reference (how to ask, not what to say; never quote it)\n{nepq}\n" if nepq else "")
        + (("\n" + _actions_prompt()) if (TEXT_ACTIONS and BG_TRACKER if text_actions is None else text_actions) else "")
    )
    info = " · ".join(f"{label}: {str(lead.get(k) or '').strip() or '(blank)'}" for k, label in LEAD_FIELDS)
    lead_block = ("# Lead info for THIS call (may be blank)\n" + info +
                  "\nIf beds/baths/square feet are blank, use the script's \"(If nothing shows on your end:)\" line.")
    if internal_test_mode():
        lead_block += "\n\n" + (PROMPT_DIR / "internal_test.md").read_text()
    return [{"type": "text", "text": static, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": lead_block}]


ACTION_NAMES = ("end_call", "voicemail_detected", "transfer")


def _strip_partial_action(text: str) -> str:
    """Drop an action tag that was still being written at a speech boundary ("Thanks. <end_ca")."""
    m = re.search(r"<\s*/?\s*([A-Za-z_]+)$", text)
    if m and any(n.startswith(m.group(1).lower()) for n in ACTION_NAMES):
        return text[:m.start()]
    return text


class SayGate:
    """Only what the model writes inside <say>...</say> is spoken. Anything outside (a note to
    itself, a plan) is kept out of the voice by construction, whatever its wording. If a reply
    has no <say> at all, its text is released at the end so the caller is never left in silence
    (the session's note filter still screens it).
    Action tags: one written inside <say> ends the speech there; once one has started, nothing
    after it is ever speech (a "<say>" inside its JSON is not an opening)."""
    OPEN, CLOSE = "<say>", "</say>"
    _ACTION_OPENS = tuple(pre + n for n in ACTION_NAMES for pre in ("<", "</"))

    def __init__(self):
        self.inside, self.seen, self.pend, self.outside = False, False, "", ""
        self.locked = False                   # an action tag has started: the spoken part is over

    def feed(self, d: str) -> str:
        self.pend += d
        out = ""
        while True:
            if self.locked:
                self.outside += self.pend
                self.pend = ""
                return out
            tag = self.CLOSE if self.inside else self.OPEN
            low = self.pend.lower()
            i = low.find(tag)                     # <SAY> is <say>
            k = min((x for x in (low.find(t) for t in self._ACTION_OPENS) if x >= 0), default=-1)
            if k >= 0 and (i < 0 or k < i):       # an action tag comes first: speech stops for good
                if self.inside:
                    out += _strip_partial_action(self.pend[:k]) + " "
                    self.outside += "\n"
                else:
                    self.outside += self.pend[:k]
                self.pend = self.pend[k:]
                self.inside, self.locked = False, True
                continue
            if i >= 0:
                if self.inside:
                    out += _strip_partial_action(self.pend[:i]) + " "
                    self.outside += "\n"              # what follows </say> starts its own line
                else:
                    self.outside += self.pend[:i]
                self.pend = self.pend[i + len(tag):]
                self.inside, self.seen = not self.inside, True
                continue
            tags = (tag,) + self._ACTION_OPENS
            keep = next((k for k in range(min(max(map(len, tags)) - 1, len(self.pend)), 0, -1)
                         if any(t.startswith(self.pend[-k:].lower()) for t in tags)), 0)
            body, self.pend = self.pend[:len(self.pend) - keep], self.pend[len(self.pend) - keep:]
            if self.inside:
                if self.pend.startswith("<"):         # "…<end_ca" followed by another tag: never speech
                    body = _strip_partial_action(body)
                out += body
            else:
                self.outside += body
            return out

    def finish(self) -> str:
        """Text still owed when the stream ends."""
        if self.inside:                      # <say> never closed: the rest is speech
            out, self.pend = self.pend, ""
            if out.startswith("<"):          # a tag that was still being written ("<end_ca"): never speech
                self.outside += out
                return ""
            return out
        self.outside += self.pend
        self.pend = ""
        if not self.seen:                    # no <say> at all: release it (screened downstream)
            out, self.outside = _strip_partial_action(self.outside), ""
            return out
        return ""


# Answers are tracked in the background (user decision 2026-12-18). Saving them through a tool
# inside the spoken reply left Sam silent when the model wrote only the tool call (5.5 s on
# call 18) and made the reply after each save 0.3-0.5 s slower to start. 0 = old behaviour.
BG_TRACKER = os.environ.get("VOICE_AGENT_BG_TRACKER", "1") != "0"
REPLY_TOOLS = [t for t in TOOLS if t["name"] != "record_answers"]
# Timing test on the live server, 2026-12-19 (same request, one thing changed, 6-8 runs each): with the two
# actions attached Claude's first word took 1.12-1.28 s; with one, 0.61-0.86 s; with none, 0.40-0.47 s.
# Strict or not made no difference, nor did prompt size (4k / 16k / 38k), effort, the fallback option or the
# reply length limit. So normal replies carry NO tools: Sam writes an action as a short tag after </say>,
# which is never spoken, and the code reads it. VOICE_AGENT_REPLY_TOOLS=1 puts the tools back.
TEXT_ACTIONS = os.environ.get("VOICE_AGENT_REPLY_TOOLS", "0").strip().lower() in ("0", "false", "no", "")
# Review 2026-12-19: the first pattern matched only <name>{json}</name>. A missing closing tag, a
# self-closing tag or plain text inside meant no hang-up, and with no <say> the raw tag was spoken.
ACTION_RX = re.compile(r"<(end_call|voicemail_detected|transfer)\b[^>]*?(?:/>|>(.*?)(</\1\s*>|\Z))", re.S | re.I)
ACTION_SCRAP_RX = re.compile(r"<\s*/?\s*(?:end_call|voicemail_detected|transfer)\b[^>]*>?", re.I)
END_CALL_KEYS = ("outcome", "reason", "temperature", "not_qualified_reasons", "follow_up_when", "model_outcome",
                 "ending", "email")
OUTCOMES = ("pass_off", "not_qualified", "callback", "stop_request", "wrong_person", "other")


def _actions_prompt(jake: bool = False) -> str:
    if jake:
        return (
            "# Actions\n"
            "You have no tools. An action is a short tag written AFTER </say>, in the same reply. It is never spoken.\n"
            "- End the call: <say>the script's last line</say><end_call>{\"outcome\": \"callback\", \"ending\": \"D\", "
            "\"reason\": \"check back Friday\"}</end_call>. \"outcome\" is one of pass_off (ending B), not_qualified (ending C), "
            "callback (ending D, a set callback, or back to Zack by text), stop_request (ending E), wrong_person, other. "
            "\"ending\" is A, B, C, D or E when one was used. \"reason\": one short line for the CRM. "
            "Add \"follow_up_when\" with the day and time the seller agreed to, and \"email\" when they gave one.\n"
            "- Live transfer (ending A only, and only when the CALL STATE note says ending A): "
            "<say>[calm] Perfect. Stay right here with me, I'm getting him on the line for you now.</say><transfer>{\"email\": \"the email they gave\"}</transfer>. "
            "The system dials the specialist. If he joins, the system introduces him and you are done. If he does not, the system tells you, "
            "and you go on with ending B.\n"
            "- Voicemail greeting, an automated message, or a call-screening assistant: write only "
            "<voicemail_detected>{\"kind\": \"voicemail\"}</voicemail_detected> with no <say> at all. Jake never leaves a message.\n"
            "Never write a tag on an ordinary reply, and never inside <say>.\n")
    end = next(t for t in REPLY_TOOLS if t["name"] == "end_call")
    vm = next(t for t in REPLY_TOOLS if t["name"] == "voicemail_detected")
    props = end["input_schema"]["properties"]
    fields = "; ".join(
        f'"{k}"' + (f' (one of {", ".join(v["enum"])})' if "enum" in v else "")
        + (f': {v["description"]}' if v.get("description") else "") for k, v in props.items())
    return (
        "# Actions (how to \"call\" `end_call` and `voicemail_detected`)\n"
        "You have no tools on this call. Wherever these rules say to call `end_call` or `voicemail_detected`, "
        "write the action as a tag AFTER </say>, on the same reply. It is never spoken and the seller never sees it.\n"
        f"- `end_call`: {end['description']} Write: <say>your goodbye line</say><end_call>{{\"outcome\": \"callback\", "
        f"\"reason\": \"asked to be called Friday\"}}</end_call>. JSON fields: {fields}. \"outcome\" and \"reason\" are required.\n"
        f"- `voicemail_detected`: {vm['description']} Write only: <voicemail_detected>{{\"kind\": \"voicemail\"}}</voicemail_detected> "
        "(kind is one of voicemail, automated, call_screening) with no <say> at all.\n"
        "Never write either tag on an ordinary reply, and never inside <say>.\n"
    )


def take_actions(outside: str, spoken: str | None = None) -> tuple[list, str]:
    """Pull action tags out of the unspoken part of a reply -> ([(id, name, input)], what is left).
    Recognising a tag and acting on it are separate (outside review, 2026-12-19):
    - every tag-shaped piece is REMOVED, whatever its shape, so none of it can reach the voice;
    - an action is ACTED ON only when it stands alone: one tag, and no other prose outside <say>.
      "I should not write <end_call>{...}</end_call> yet" is a note, not a hang-up. A missed hang-up
      leaves the call open; a wrong one cuts a seller off, so when in doubt it is not an action.
    - a tag with no closing tag counts only if it holds nothing, or exactly one JSON object: anything
      else after it is a note that ran on ("<end_call> is not right here…").
    - one exception to "stands alone": a note BEFORE a closed tag with valid JSON, at the very end, in a
      reply whose spoken line asks nothing (`spoken` has no "?"). That is a goodbye with a stray note,
      which otherwise leaves the seller on an open line; a mid-call reply always ends on a question."""
    found = []
    rest = ACTION_SCRAP_RX.sub("", ACTION_RX.sub("", outside))
    tags = list(ACTION_RX.finditer(outside))
    if len(tags) != 1:
        return found, rest
    m = tags[0]
    name, body = m.group(1).lower(), (m.group(2) or "")
    self_closing, closed = m.group(2) is None, bool(m.group(3))
    core = re.sub(r"```(?:json)?", "", body).strip()               # code-fence marks are not prose
    whole_json = False
    if core.startswith("{"):
        try:
            whole_json = isinstance(json.loads(core), dict)
        except ValueError:
            whole_json = False
    if not (self_closing or closed) and core and not whole_json:
        return found, rest                                          # an unclosed tag that ran on into a note
    beside = re.sub(r"</?say>|```(?:json)?", "", rest, flags=re.I).strip()   # a stray </say> or fence is not prose
    if beside:
        # A note elsewhere (usually before <say>) does not cancel a complete tag that closes the reply:
        # a pass-off line ends on a question, and a voicemail flag has no spoken line at all.
        at_end = not re.sub(r"</?say>|```", "", outside[m.end():], flags=re.I).strip()
        own_line = not re.sub(r"</?say>|```(?:json)?", "", outside[:m.start()].rsplit("\n", 1)[-1], flags=re.I).strip()
        goodbye = bool(name == "end_call" and spoken and spoken.strip() and "?" not in spoken)
        if not (closed and whole_json and at_end and (own_line or goodbye)):   # "I should not write <end_call>…" is a note
            return found, rest
    inp = {}
    j = re.search(r"\{.*\}", body, re.S)
    if j:
        try:
            inp = json.loads(j.group(0))
        except ValueError:
            inp = {}
        if not isinstance(inp, dict):
            inp = {}
    if name == "end_call":
        raw = str(inp.get("outcome") or "other")
        norm = re.sub(r"[\s-]+", "_", raw.strip().lower())
        norm = {"passoff": "pass_off", "stop": "stop_request"}.get(norm, norm)
        if norm not in OUTCOMES:      # the strict tool used to guarantee this
            inp["model_outcome"], norm = raw, "other"
        inp["outcome"] = norm
        inp.setdefault("reason", body.strip()[:160] if not j else "")
        inp = {k: v for k, v in inp.items() if k in END_CALL_KEYS}     # nothing the old schema did not allow
        if inp.get("temperature") not in ("ULTRA", "HOT", "WARM", "COLD"):
            inp.pop("temperature", None)
        r = inp.get("not_qualified_reasons")
        if not (isinstance(r, list) and all(isinstance(x, str) for x in r)):
            inp.pop("not_qualified_reasons", None)
        if "follow_up_when" in inp:
            inp["follow_up_when"] = str(inp["follow_up_when"])[:120]
        if str(inp.get("ending", "")).strip().upper() in ("A", "B", "C", "D", "E"):
            inp["ending"] = str(inp["ending"]).strip().upper()
        else:
            inp.pop("ending", None)
        if "email" in inp:
            inp["email"] = str(inp["email"])[:120]
        inp["reason"] = str(inp.get("reason") or "")[:300]
    elif name == "transfer":
        inp = {"email": str(inp.get("email") or "")[:120]}
    else:
        kind = inp.get("kind")
        inp = {"kind": kind if kind in ("voicemail", "automated", "call_screening") else "voicemail"}
    found.append(("txt_0", name, inp))
    return found, rest


# A list of (field, value) pairs, not one optional property per field: structured outputs cap
# the number of optional properties, and there are more script fields than that.
TRACK_SCHEMA = {
    "type": "object",
    "properties": {"answers": {"type": "array", "items": {
        "type": "object",
        "properties": {"field": {"type": "string", "enum": list(SLOT_DESCRIPTIONS)}, "value": {"type": "string"}},
        "required": ["field", "value"], "additionalProperties": False}}},
    "required": ["answers"], "additionalProperties": False,
}
FIELD_GUIDE = "\n".join(f"- {k}: {d}" for k, d in SLOT_DESCRIPTIONS.items())
_TRACK_HEAD = (
    "You keep the notes for a phone call between a rep and a home seller. You get the rep's last line, what the "
    "seller just said, and the notes so far. Return ONLY the fields the seller stated or corrected in what they "
    "just said, in the seller's own terms and as short as possible (condition_1_10: \"6\"). Money in digits "
    "(total_owed: \"150000\"). For the question the rep just asked: \"declined\" if they refused to answer it, "
    "\"unknown\" if they said they do not know or cannot remember, \"n/a\" if it plainly does not apply. Anger, an "
    "insult, a complaint or a question back to the rep answers nothing and declines nothing. Never guess, "
    "never copy a value that is already in the notes unchanged, never take a fact from the rep's line unless the "
    "seller confirmed it. A number is noted only when the seller SAID that number in this turn: never work one out "
    "from a description, and never pick one of the numbers the rep offered. A word cut off with a dash (\"a fi- a "
    "seven\") is a false start: note what follows it. If the seller gave two different values for one field and did "
    "not settle on one (\"five or seven\"), write \"ambiguous: 5 or 7\". A day or time they chose for a later call "
    "answers none of these fields. A new detail on a field never erases who it was about (\"wife filed 2 years ago\" "
    "then \"it was dismissed\" -> \"wife filed 2 years ago; dismissed\"). If nothing new was said, return an empty "
    "list.\n\n"
    "Fields:\n")
TRACK_SYSTEM = _TRACK_HEAD + FIELD_GUIDE


def _track_spec(fields: dict | None) -> tuple[str, dict]:
    if not fields:
        return TRACK_SYSTEM, TRACK_SCHEMA
    schema = json.loads(json.dumps(TRACK_SCHEMA))
    schema["properties"]["answers"]["items"]["properties"]["field"]["enum"] = list(fields)
    return _TRACK_HEAD + "\n".join(f"- {k}: {d}" for k, d in fields.items()), schema


async def track_answers(client: AsyncAnthropic, model: str, last_sam: str, seller: str, known: dict,
                        timeout: float = 8.0, fields: dict | None = None) -> dict | None:
    """New or corrected answers in the seller's last turn, or None on timeout/error.
    `fields` = this call's own field list (Jake); default is Sam's."""
    system, schema = _track_spec(fields)
    allowed = fields or SLOT_DESCRIPTIONS
    try:
        r = await asyncio.wait_for(client.messages.create(
            model=model,
            max_tokens=900 if fields else 600,
            thinking={"type": "disabled"},
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
            system=system,
            messages=[{"role": "user", "content":
                       f"Notes so far: {json.dumps(known) if known else '(none)'}\n\n"
                       f"Rep's last line: {last_sam or '(none)'}\n\nSeller just said: {seller[-3000:]}"}],
        ), timeout=timeout)
        if r.stop_reason != "end_turn":
            return None
        out = json.loads(next((b.text for b in r.content if b.type == "text"), "") or "{}")
        return {a["field"]: str(a["value"]).strip() for a in out.get("answers", [])
                if a.get("field") in allowed and str(a.get("value", "")).strip()}
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - a missed note is caught by the after-call extraction
        log.warning("answer tracking failed: %s", e)
        return None



@dataclass
class TurnResult:
    unspoken: str = ""   # what the model wrote outside <say>: never voiced, logged
    say_done: bool = False   # </say> has arrived: everything Sam will say is known
    action_ignored: str = ""  # tag-shaped text that was removed but not acted on
    text: str = ""
    tools: list = field(default_factory=list)  # [(id, name, input)]
    first_token_ms: float | None = None
    cache_read: int = 0
    cache_write: int = 0
    stop_reason: str | None = None
    net: dict = field(default_factory=dict)   # connection timing of this request (see _on_request)
    request_id: str | None = None
    model: str | None = None


class Brain:
    """One per call. Owns the message history."""

    def __init__(self, lead: dict, *, model: str = MODEL):
        s = get_settings()
        # Sam's own key first (so other projects on the shared key cannot use up his rate limit),
        # the shared one as a fallback.
        key = (os.environ.get("anthropic_voice") or "").strip() or s.anthropic_api_key
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        self.client = shared_client(key)
        self.model = model
        self.system = build_system(lead)
        self.messages: list[dict] = []

    def _params(self, messages: list[dict], max_tokens: int) -> dict:
        p = dict(
            model=self.model,
            max_tokens=max_tokens,
            system=self.system,
            tools=self.reply_tools(),
            messages=messages,
            thinking={"type": "between_tools"},
            output_config={"effort": EFFORT},
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        if not p["tools"]:
            del p["tools"]
        return p

    def reply_tools(self) -> list:
        if TEXT_ACTIONS and BG_TRACKER:
            return []          # actions are written as text tags: see TEXT_ACTIONS
        return REPLY_TOOLS if BG_TRACKER else TOOLS

    async def keep_warm(self) -> None:
        """Keep the connection to Claude open for the whole call with a free request every
        few seconds, so no reply ever has to open one. Cancel it when the call ends."""
        if KEEPWARM_SECS <= 0:
            return
        while True:
            try:
                await self.client.models.list(limit=1)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.info("claude keep-warm failed: %s", e)
            await asyncio.sleep(KEEPWARM_SECS)

    async def prewarm(self) -> None:
        """Write the prompt cache while the phone is ringing (max_tokens=0: no output billed)."""
        t = time.perf_counter()
        try:
            r = await self.client.beta.messages.create(
                **self._params([{"role": "user", "content": "[SYSTEM: call is ringing]"}], 0)
            )
            log.info("prewarm %.0fms cache_write=%s", (time.perf_counter() - t) * 1000,
                     getattr(r.usage, "cache_creation_input_tokens", None))
        except Exception as e:  # noqa: BLE001 - a cold first turn is slower, never fatal
            log.warning("prewarm failed: %s", e)

    # -- history -----------------------------------------------------------------
    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_assistant(self, text: str, tools: list | None = None) -> None:
        """Append Sam's turn (text he actually said + any tool calls) and the tool results.
        Append-only: never edited later (keeps the prompt cache valid)."""
        content: list[dict] = []
        if text.strip():
            content.append({"type": "text", "text": f"<say>{text.strip()}</say>"})  # the format Sam must keep using
        written = [t for t in tools or [] if str(t[0]).startswith("txt_")]
        tools = [t for t in tools or [] if not str(t[0]).startswith("txt_")]
        if written:      # no tool_use block without tools on the request: keep the tag as the text it was
            tags = "".join(f"<{name}>{json.dumps(inp)}</{name}>" for _, name, inp in written)
            if content:
                content[0]["text"] += tags
            else:
                content.append({"type": "text", "text": tags})
        for tid, name, inp in tools or []:
            content.append({"type": "tool_use", "id": tid, "name": name, "input": inp})
        if not content:
            return
        self.messages.append({"role": "assistant", "content": content})
        if tools:
            self.messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": "saved" if name == "record_answers" else "ok"}
                for tid, name, _ in tools]})

    # -- one reply ---------------------------------------------------------------
    async def stream_reply(self, pending_user: str | None, state_note: str | None,
                           result: TurnResult) -> AsyncIterator[str]:
        """Yield text deltas of Sam's reply to `pending_user` (NOT yet in history, so a
        speculative draft can be thrown away). Fills `result` (tool call, timings, usage).
        Cancel the consuming task to stop generation (barge-in)."""
        msgs = list(self.messages)
        if pending_user:
            msgs.append({"role": "user", "content": pending_user})
        if not msgs or msgs[-1]["role"] != "user":
            msgs.append({"role": "user", "content": "[SYSTEM: (no new speech)]"})
        # Cache breakpoint on the last real message: the conversation so far is read from
        # cache next turn. The CALL STATE note comes after it and is never stored.
        last = dict(msgs[-1])
        c = last["content"]
        blocks = [{"type": "text", "text": c}] if isinstance(c, str) else [dict(b) for b in c]
        blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
        last["content"] = blocks
        msgs[-1] = last
        if state_note:
            msgs.append({"role": "system", "content": state_note})
        t0 = time.perf_counter()
        gate = SayGate()
        _TRACE.set(result.net)
        async with self.client.beta.messages.stream(**self._params(msgs, 600)) as stream:
            result.net["stream_open_ms"] = round((time.perf_counter() - t0) * 1000)
            resp = getattr(stream, "response", None)
            if resp is not None:
                result.request_id = resp.headers.get("request-id")
            async for ev in stream:
                if getattr(ev, "type", "") == "content_block_delta" and ev.delta.type == "text_delta" and ev.delta.text:
                    if result.first_token_ms is None:
                        result.first_token_ms = (time.perf_counter() - t0) * 1000
                    spoken = gate.feed(ev.delta.text)
                    if spoken:
                        result.text += spoken
                        yield spoken
                    if gate.seen and not gate.inside and not result.say_done:
                        result.say_done = True
                        yield ""          # wake the caller: the spoken part is complete
            final = await stream.get_final_message()
        text_actions: list = []
        if not gate.inside:
            raw_out = gate.outside + gate.pend
            acts, rest = take_actions(raw_out, result.text)
            if rest != raw_out:                   # tag-shaped text was there: it is gone, acted on or not
                gate.outside, gate.pend = rest, ""
                gate.seen = True                  # and nothing written beside it is ever spoken
                if acts and TEXT_ACTIONS and BG_TRACKER:
                    text_actions = acts           # only in the mode whose prompt asks for tags
                else:
                    result.action_ignored = raw_out.strip()[:200]
        tail = gate.finish()
        if tail:
            result.text += tail
            yield tail
        result.unspoken = gate.outside.strip()
        result.stop_reason = final.stop_reason
        u = final.usage
        result.cache_read = getattr(u, "cache_read_input_tokens", 0) or 0
        result.cache_write = getattr(u, "cache_creation_input_tokens", 0) or 0
        result.model = getattr(final, "model", None)
        if final.stop_reason in ("refusal", "max_tokens"):
            log.warning("reply stopped with %s: tools not run", final.stop_reason)
            return  # never run a declined or truncated turn's tools
        if not result.text.strip() and any(getattr(b, "type", "") == "thinking" for b in final.content):
            log.warning("reply came back as a thinking block: nothing to speak")
        for b in final.content:
            if getattr(b, "type", "") == "tool_use":
                inp = b.input if isinstance(b.input, dict) else {}
                result.tools.append((b.id, b.name, inp))
        result.tools.extend(text_actions)


# -----------------------------------------------------------------------------
# Rant check: ONE small decision after the seller has held the floor a long time
# -----------------------------------------------------------------------------

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "interrupt": {"type": "boolean"},
        "sensitive": {"type": "boolean"},
        "on_topic": {"type": "boolean"},
        "gist": {"type": "string"},
        "reason": {"type": "string", "enum": ["scale", "condition", "offtopic", "none"]},
    },
    "required": ["interrupt", "sensitive", "on_topic", "gist", "reason"],
    "additionalProperties": False,
}

JUDGE_SYSTEM = (
    "You decide whether a phone rep should politely cut in on a seller who has been talking "
    "nonstop. The rep is qualifying a house sale (owner, condition, repairs, motivation, "
    "timeline, money owed, asking price).\n"
    "on_topic = the seller is still answering the rep's last question or giving facts about the "
    "house, their reason to sell, money, or timing.\n"
    "sensitive = they are talking about a death, illness, divorce, foreclosure or losing the house.\n"
    "interrupt = true, and never when sensitive, in exactly these cases:\n"
    "  reason 'scale': the rep's last line asked for a 1-to-10 condition number and the seller is describing "
    "the house (repairs, floors, stories) without having given a number.\n"
    "  reason 'condition': the rep's last line was NOT about the house's condition, problems or updates, and the "
    "seller has gone into detail about condition, repairs or renovations.\n"
    "  reason 'offtopic': stories, tangents or repeating themselves, AND they have talked at least the stated "
    "number of seconds for plain off-topic talk.\n"
    "Otherwise interrupt = false and reason 'none'. If the rep asked about problems, damage or updates, long "
    "condition detail IS the answer: do not interrupt. When unsure, false.\n"
    "gist = at most 8 words naming the useful thing they said (e.g. 'roof leaks, wants out fast'), "
    "or '' if nothing useful."
)


async def judge_monologue(client: AsyncAnthropic, model: str, last_sam: str, monologue: str,
                          timeout: float = 4.0, *, elapsed: float = 0.0, general_after: float = 30.0) -> dict | None:
    """Returns {interrupt, sensitive, on_topic, gist} or None on timeout/error."""
    try:
        r = await asyncio.wait_for(client.messages.create(
            model=model,
            max_tokens=512,
            thinking={"type": "disabled"},
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
            system=JUDGE_SYSTEM,
            messages=[{"role": "user", "content":
                       f"Rep's last line: {last_sam or '(none)'}\n\nThe seller has been talking for {int(elapsed)} seconds. "
                       f"Plain off-topic talk may be interrupted from {int(general_after)} seconds.\n\n"
                       f"Seller (still talking): {monologue[-4000:]}"}],
        ), timeout=timeout)
        if r.stop_reason != "end_turn":
            return None
        txt = next((b.text for b in r.content if b.type == "text"), "")
        return json.loads(txt)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - no verdict = don't interrupt
        log.warning("rant check failed: %s", e)
        return None
