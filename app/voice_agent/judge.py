"""OpenAI Decisions API as a second opinion on turn-taking. SHADOW ONLY: nothing here changes what
Sam does. Each verdict is written to the call's event log next to Sam's own decision, so the two can
be compared on recordings before any of them is trusted.

POST /v1/decisions (model gpt-6-luna) takes the conversation plus yes/no questions and returns a
probability per question; any question can come back as a refusal, which we record as None.
Docs: https://developers.openai.com/api/docs/guides/decisions
"""
from __future__ import annotations

import logging
import os
import time

import httpx

log = logging.getLogger("voice_agent.judge")

URL = "https://api.openai.com/v1/decisions"
MODEL = os.environ.get("VOICE_AGENT_JUDGE_MODEL", "gpt-6-luna")
TIMEOUT = 2.0

CONTEXT = ("A phone call between Sam, who works for a company that buys houses, and a home seller. The seller's "
           "words come from a live speech transcript, so they can be cut off mid-word or slightly misheard.")

Q_FINISHED = ("Has the seller finished what they wanted to say for now, so that Sam should reply? Answer yes for "
              "a complete answer to Sam's last question, even a one-word one. Answer no if the seller's last "
              "message stops mid-sentence, trails off (\"and…\", \"it's like, uh\"), or is clearly leading into more.")
Q_INTERRUPT = ("Sam was speaking when the seller said their last message. Is the seller taking over the "
               "conversation (asking something, objecting, correcting, answering early, asking Sam to stop)? "
               "Answer no if it is only a listening noise or agreement such as \"uh-huh\", \"yeah\", \"okay\", \"right\".")
Q_OFFTOPIC = ("In their last message, has the seller drifted away from selling the house into an unrelated story, "
              "so that a polite cut-in to bring them back would be appropriate?")
Q_SENSITIVE = ("Is the seller's last message about a death, grief, serious illness, or the stress of losing their "
               "home, where cutting in would be unkind?")

_client: httpx.AsyncClient | None = None


def enabled() -> bool:
    return bool(os.environ.get("OPENAI_API_KEY")) and os.environ.get("VOICE_AGENT_JUDGE_SHADOW", "1") != "0"


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=TIMEOUT, limits=httpx.Limits(max_keepalive_connections=4))
    return _client


def conversation(sam_text: str, seller_text: str, extra: str = "") -> list[dict]:
    """Shared evidence: the situation, Sam's last line, the seller's words. Stable part first (cacheable)."""
    items = [{"role": "developer", "content": CONTEXT + (" " + extra if extra else "")}]
    if sam_text:
        items.append({"role": "assistant", "content": sam_text[-600:]})
    items.append({"role": "user", "content": seller_text[-1500:] or "(nothing yet)"})
    return items


async def ask(sam_text: str, seller_text: str, questions: dict[str, str], extra: str = "") -> dict:
    """{question name: probability or None, "ms": round trip}. Never raises."""
    t0 = time.monotonic()
    out: dict = {n: None for n in questions}
    try:
        r = await _http().post(
            URL, headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={"model": MODEL, "input": conversation(sam_text, seller_text, extra),
                  "questions": [{"type": "predicate", "name": n, "instructions": q} for n, q in questions.items()]})
        if r.status_code != 200:
            out["error"] = f"http {r.status_code}: {r.text[:120]}"
        else:
            for a in r.json().get("answers", []):
                if a.get("type") == "predicate" and a.get("name") in out:
                    out[a["name"]] = round(float(a["probability"]), 2)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:100]}"
    out["ms"] = round((time.monotonic() - t0) * 1000)
    return out
