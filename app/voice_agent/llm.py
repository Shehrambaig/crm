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

from anthropic import AsyncAnthropic

from app.config import get_settings

from .checklist import SLOT_DESCRIPTIONS

log = logging.getLogger("voice_agent.llm")

MODEL = "claude-sonnet-5-5"
PROMPT_DIR = Path(__file__).parent / "prompts"
NEPQ_PATH = Path(__file__).resolve().parents[1] / "nepq_handbook.md"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Thinking is off (between_tools); effort mostly sets how terse Sam is. Tune on real calls.
EFFORT = os.environ.get("VOICE_AGENT_EFFORT", "medium")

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
    return os.environ.get("VOICE_AGENT_EXPRESSIVE", "0").strip().lower() not in ("0", "false", "no")


def build_system(lead: dict) -> list[dict]:
    """Two blocks. (1) Static: rules + procedures + script + NEPQ, identical for every
    call, with the cache breakpoint, so calls close together share one cache entry.
    (2) Small per-lead block after it (lead info; the team-test line when enabled)."""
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
    )
    info = " · ".join(f"{label}: {str(lead.get(k) or '').strip() or '(blank)'}" for k, label in LEAD_FIELDS)
    lead_block = ("# Lead info for THIS call (may be blank)\n" + info +
                  "\nIf beds/baths/square feet are blank, use the script's \"(If nothing shows on your end:)\" line.")
    if internal_test_mode():
        lead_block += "\n\n" + (PROMPT_DIR / "internal_test.md").read_text()
    return [{"type": "text", "text": static, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": lead_block}]


class SayGate:
    """Only what the model writes inside <say>...</say> is spoken. Anything outside (a note to
    itself, a plan) is kept out of the voice by construction, whatever its wording. If a reply
    has no <say> at all, its text is released at the end so the caller is never left in silence
    (the session's note filter still screens it)."""
    OPEN, CLOSE = "<say>", "</say>"

    def __init__(self):
        self.inside, self.seen, self.pend, self.outside = False, False, "", ""

    def feed(self, d: str) -> str:
        self.pend += d
        out = ""
        while True:
            tag = self.CLOSE if self.inside else self.OPEN
            i = self.pend.find(tag)
            if i >= 0:
                if self.inside:
                    out += self.pend[:i] + " "
                else:
                    self.outside += self.pend[:i]
                self.pend = self.pend[i + len(tag):]
                self.inside, self.seen = not self.inside, True
                continue
            keep = next((k for k in range(min(len(tag) - 1, len(self.pend)), 0, -1) if tag.startswith(self.pend[-k:])), 0)
            body, self.pend = self.pend[:len(self.pend) - keep], self.pend[len(self.pend) - keep:]
            if self.inside:
                out += body
            else:
                self.outside += body
            return out

    def finish(self) -> str:
        """Text still owed when the stream ends."""
        if self.inside:                      # <say> never closed: the rest is speech
            out, self.pend = self.pend, ""
            return out
        self.outside += self.pend
        self.pend = ""
        if not self.seen:                    # no <say> at all: release it (screened downstream)
            out, self.outside = self.outside, ""
            return out
        return ""


@dataclass
class TurnResult:
    unspoken: str = ""   # what the model wrote outside <say>: never voiced, logged
    say_done: bool = False   # </say> has arrived: everything Sam will say is known
    text: str = ""
    tools: list = field(default_factory=list)  # [(id, name, input)]
    first_token_ms: float | None = None
    cache_read: int = 0
    cache_write: int = 0
    stop_reason: str | None = None


class Brain:
    """One per call. Owns the message history."""

    def __init__(self, lead: dict, *, model: str = MODEL):
        s = get_settings()
        # Sam's own key first (so other projects on the shared key cannot use up his rate limit),
        # the shared one as a fallback.
        key = (os.environ.get("anthropic_voice") or "").strip() or s.anthropic_api_key
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        self.client = AsyncAnthropic(api_key=key, max_retries=1, timeout=15.0)
        self.model = model
        self.system = build_system(lead)
        self.messages: list[dict] = []

    def _params(self, messages: list[dict], max_tokens: int) -> dict:
        return dict(
            model=self.model,
            max_tokens=max_tokens,
            system=self.system,
            tools=TOOLS,
            messages=messages,
            thinking={"type": "between_tools"},
            output_config={"effort": EFFORT},
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )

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
        async with self.client.beta.messages.stream(**self._params(msgs, 600)) as stream:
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
        tail = gate.finish()
        if tail:
            result.text += tail
            yield tail
        result.unspoken = gate.outside.strip()
        result.stop_reason = final.stop_reason
        u = final.usage
        result.cache_read = getattr(u, "cache_read_input_tokens", 0) or 0
        result.cache_write = getattr(u, "cache_creation_input_tokens", 0) or 0
        if final.stop_reason in ("refusal", "max_tokens"):
            log.warning("reply stopped with %s: tools not run", final.stop_reason)
            return  # never run a declined or truncated turn's tools
        if not result.text.strip() and any(getattr(b, "type", "") == "thinking" for b in final.content):
            log.warning("reply came back as a thinking block: nothing to speak")
        for b in final.content:
            if getattr(b, "type", "") == "tool_use":
                inp = b.input if isinstance(b.input, dict) else {}
                result.tools.append((b.id, b.name, inp))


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
