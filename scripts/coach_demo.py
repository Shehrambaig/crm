"""Watch the live NEPQ coach stream cards against a scripted seller call — no frontend,
no phone needed. Proves the cached-handbook system prompt + Sonnet streaming end to end.

Run:  .venv/bin/python -m scripts.coach_demo
      .venv/bin/python -m scripts.coach_demo --model claude-haiku-4-5  # compare speed

Each step feeds one more SELLER turn; the gate decides whether to spend a Claude call,
and the card streams to your terminal token-by-token so you can feel the real latency.
"""
from __future__ import annotations

import argparse
import asyncio
import time

from app import coach

# A scripted acquisitions call (we only ever transcribe the seller). Builds from cold
# open → motivation → emotion → a classic price stall — to exercise the key-moment gate.
SELLER_TURNS = [
    "Yeah, hello?",
    "Oh yeah, the house on Maple. I guess I filled something out a while back.",
    "It's my mom's place, she passed last year and honestly it's just been sitting there.",
    "I'm three hours away so I can't keep driving up to deal with it, it's exhausting.",
    "There's a tenant in the back unit who hasn't paid in months, it's a whole mess.",
    "I mean what kind of number are we even talking about here?",
    "Honestly that feels a little low, my neighbor said Zillow has it way higher.",
    "I think I need to talk it over with my brother before I do anything.",
]

PROFILE = {
    "name": "Dale",
    "address": "412 Maple St (inherited, tenant-occupied rear unit)",
    "kind": "Probate / Inherited",
    "lead_status": "Working",
    "motivation": "out-of-state, tired of managing it",
}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None, help="override CRM_COACH_MODEL (e.g. claude-haiku-4-5)")
    args = ap.parse_args()

    turns: list[str] = []
    for t in SELLER_TURNS:
        turns.append(t)
        print(f"\n\033[36mSELLER:\033[0m {t}")
        if not coach.is_key_moment(t):
            print("\033[90m  · gate: not a key moment — no Claude call\033[0m")
            continue
        t0 = time.time()
        first = None
        chars = 0
        print("\033[33m  COACH:\033[0m ", end="", flush=True)
        async for chunk in coach.stream_nepq_coach(turns, PROFILE, model=args.model):
            if first is None:
                first = time.time() - t0
            chars += len(chunk)
            print(chunk, end="", flush=True)
        total = time.time() - t0
        if chars == 0:
            print("(no output)")
        ttft = f"{first*1000:.0f}ms" if first is not None else "n/a"
        print(f"\n\033[90m  · first token {ttft} · full card {total:.1f}s\033[0m")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
