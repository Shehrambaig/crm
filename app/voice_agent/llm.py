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

TOOLS = [
    {
        "name": "record_answers",
        "description": (
            "Save facts the seller just gave, AFTER you have spoken your line in this same reply. "
            "Only include fields with NEW or CORRECTED information, in the seller's own terms "
            "(e.g. total_owed: \"about 150k\", condition_1_10: \"6\"). Use \"declined\" if they refused, "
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


def _render(template: str, vars: dict) -> str:
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(vars.get(m.group(1)) or ""), template)


def _nepq_condensed(max_chars: int = 14000) -> str:
    """The CRM's NEPQ handbook (confidential; already used by the live coach). Trimmed to
    keep the prefix lean: the opening principles + question types are what Sam needs."""
    try:
        text = NEPQ_PATH.read_text()
    except OSError:
        return ""
    return text[:max_chars]


def build_system(lead: dict) -> list[dict]:
    """The frozen system prompt. Lead variables are rendered in, so it is stable for the
    whole call (and identical across calls only up to the lead block, which is fine:
    each call writes its own cache once, at dial time)."""
    sam = _render((PROMPT_DIR / "sam_system.md").read_text(), lead)
    procedures = (PROMPT_DIR / "procedures.md").read_text()
    script = (PROMPT_DIR / "fus_script_v5_3.md").read_text()
    nepq = _nepq_condensed()
    text = (
        f"{sam}\n\n{procedures}\n\n"
        f"# FUS Call Script v5.3 (your path; ▸ lines and tone notes are never spoken)\n{script}\n\n"
        + (f"# NEPQ reference (how to ask, not what to say; never quote it)\n{nepq}\n" if nepq else "")
    )
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


@dataclass
class TurnResult:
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
        if not s.anthropic_api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        self.client = AsyncAnthropic(api_key=s.anthropic_api_key, max_retries=0, timeout=20.0)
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
            betas=[FALLBACK_BETA],
            extra_body={"fallbacks": "default", "cache_control": {"type": "ephemeral"}},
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
        if text:
            content.append({"type": "text", "text": text})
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
        if state_note:
            msgs.append({"role": "system", "content": state_note})
        t0 = time.perf_counter()
        async with self.client.beta.messages.stream(**self._params(msgs, 600)) as stream:
            async for ev in stream:
                if getattr(ev, "type", "") == "content_block_delta" and ev.delta.type == "text_delta" and ev.delta.text:
                    if result.first_token_ms is None:
                        result.first_token_ms = (time.perf_counter() - t0) * 1000
                    result.text += ev.delta.text
                    yield ev.delta.text
            final = await stream.get_final_message()
        result.stop_reason = final.stop_reason
        u = final.usage
        result.cache_read = getattr(u, "cache_read_input_tokens", 0) or 0
        result.cache_write = getattr(u, "cache_creation_input_tokens", 0) or 0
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
    },
    "required": ["interrupt", "sensitive", "on_topic", "gist"],
    "additionalProperties": False,
}

JUDGE_SYSTEM = (
    "You decide whether a phone rep should politely cut in on a seller who has been talking "
    "nonstop. The rep is qualifying a house sale (owner, condition, repairs, motivation, "
    "timeline, money owed, asking price).\n"
    "on_topic = the seller is still answering the rep's last question or giving facts about the "
    "house, their reason to sell, money, or timing.\n"
    "sensitive = they are talking about a death, illness, divorce, foreclosure or losing the house.\n"
    "interrupt = true ONLY if the talk is off-topic (stories, tangents, repeating themselves) and "
    "NOT sensitive. When unsure, false.\n"
    "gist = at most 8 words naming the useful thing they said (e.g. 'roof leaks, wants out fast'), "
    "or '' if nothing useful."
)


async def judge_monologue(client: AsyncAnthropic, model: str, last_sam: str, monologue: str,
                          timeout: float = 4.0) -> dict | None:
    """Returns {interrupt, sensitive, on_topic, gist} or None on timeout/error."""
    try:
        r = await asyncio.wait_for(client.messages.create(
            model=model,
            max_tokens=200,
            system=JUDGE_SYSTEM,
            messages=[{"role": "user", "content":
                       f"Rep's last line: {last_sam or '(none)'}\n\nSeller (still talking): {monologue[-4000:]}"}],
            extra_body={"output_config": {"effort": "low", "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}}},
        ), timeout=timeout)
        txt = next((b.text for b in r.content if b.type == "text"), "")
        return json.loads(txt)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - no verdict = don't interrupt
        log.warning("rant check failed: %s", e)
        return None
