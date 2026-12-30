"""Role-play test of the voice agent with NO phone call: a simulated seller talks to Sam.

    .venv/bin/python scripts/voice_agent_roleplay.py --persona foreclosure [--secs 240] [--out DIR]

The seller's lines are written by Claude Haiku from a persona, spoken by ElevenLabs as phone
audio (mu-law 8 kHz) and fed into a real CallSession: real Scribe, Sonnet and voice, with a
stand-in for Twilio's media socket. The seller speaks after Sam finishes a line (plus persona
quirks), so this tests script-following, saved answers, pass-off and tone, not talk-over.
Each run costs roughly 20-40 cents of Claude and ElevenLabs usage.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env", override=True)

from anthropic import AsyncAnthropic  # noqa: E402

from app.voice_agent.routes import _jake_defaults  # noqa: E402
from app.voice_agent.session import CallSession, Lead  # noqa: E402
from voice_agent_dryrun import FRAME, FakeTwilio  # noqa: E402

SELLER_VOICE = os.environ.get("ROLEPLAY_SELLER_VOICE", "xKhbyU7E3bC6T89Kn26c")  # any voice works for the transcriber
SELLER_TTS_MODEL = "eleven_flash_v2_5"
SELLER_MODEL = "claude-haiku-5-5"

BASE = ("You are role-playing a HOME SELLER on a phone call, to test a sales rep called Sam. Speak ONLY the seller's "
        "next spoken line: plain words, no stage directions, no quotes, usually 3-20 words, natural and a little "
        "messy (\"uh\", restarts). Answer what Sam asks from your facts; invent small consistent details if needed. "
        "Never mention being an AI or a test. If the call has reached a natural end, or your persona would hang up, "
        "reply with exactly [HANGUP].\n\nYour name is Linda. The house is on Maple Street: 3 bed, 2 bath, about 1,400 "
        "square feet. You got a letter from Auction-Proof and reached out.\n\nPERSONA:\n")
PERSONAS = {
    "foreclosure": "Cooperative but stressed. A foreclosure sale is set for January 22nd. You owe about $118,000 on one "
                   "loan, 5 months behind, no other liens, no bankruptcy. You live there. Condition about a 6: roof is "
                   "old, kitchen dated. You'd take around $150,000. Email linda.baker@gmail.com. You alone are on title.",
    "rambler": "Friendly and VERY talkative. You are only thinking about selling, no rush. Whenever Sam asks why you "
               "reached out, go on a long off-topic story (60+ words) about your neighbour, your cat and a trip, and keep "
               "drifting off-topic for two more turns before answering. House is a 7, you owe nothing, want $240,000.",
    "money_refuser": "Guarded. Motivated: divorce, want it sold within 60 days. You REFUSE to say what you owe (\"that's "
                     "private\") the first two times you're asked; if Sam gives a good reason and asks for a rough range, "
                     "say \"under a hundred\". Ask twice what Sam's offer will be. Condition 5.",
    "grieving": "Quiet, sad. The house was your mother's; she died two months ago and it's in probate, you are the "
                "executor. You tear up when talking about her and take the conversation slowly. House is vacant, "
                "condition 4, no mortgage. No rush but your brother wants it settled.",
    # Built from the 2026-12-29 call with the acquisitions lead: every habit here broke something on that call.
    "difficult": "IGNORE the letter: you were TEXTING with someone called Zack about selling, and a call was set up for now. "
                 "You are wary and a bit short, but you stay on the line and answer in the end. Your habits, each used once "
                 "at the natural moment: (1) Early on, instead of answering, ask \"sorry, what was your name?\" and then "
                 "\"what's this about?\". (2) Asked if you own it: \"I'm the owner, it's me and my wife.\" (3) Asked if it is "
                 "occupied: \"we moved out, my son lives there now.\" If asked who lives there after that, say \"like I "
                 "said, my son lives there.\" You were last inside two weeks ago. (4) Asked the condition number: "
                 "\"um, I'd say about a fi- about a seven.\" It needs paint. No big problems except an old roof; the water "
                 "heater is new. (5) Asked what you owe: \"why do you even need that?\" and after his answer still refuse "
                 "(\"I'd rather not say\"). (6) Then ask about \"the text Zack sent with an offer of two fifty-five\". "
                 "(7) Months behind: \"I can't remember.\" (8) No bankruptcy. The sale date is January 12th. You can take "
                 "a call tomorrow at 10. Your email is linda dot baker at gmail dot com. Read the callback number back to "
                 "him with ONE digit wrong the first time.",
    "hostile": "Irritated. You think this is a scam. Answer two questions curtly, ask \"are you a robot?\" once, then "
               "tell Sam to take you off the list and hang up.",
}


async def seller_line(client: AsyncAnthropic, persona: str, convo: list[dict]) -> str:
    r = await client.messages.create(
        model=SELLER_MODEL, max_tokens=200, system=BASE + PERSONAS[persona],
        thinking={"type": "disabled"}, output_config={"effort": "low"}, messages=convo)
    return "".join(b.text for b in r.content if getattr(b, "type", "") == "text").strip()


async def speak(http: httpx.AsyncClient, text: str) -> bytes:
    r = await http.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{SELLER_VOICE}", params={"output_format": "ulaw_8000"},
        headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
        json={"text": text, "model_id": SELLER_TTS_MODEL})
    r.raise_for_status()
    return _tighten(r.content)


def _tighten(ulaw: bytes, longest: float = 0.25, over: float = 0.35) -> bytes:
    """Shorten the dead-silent pauses inside the seller's line. A person's pause has breath in it; the voice model's
    is digital silence, which the agent took for the end of the turn (8 scrapped replies in 16 on 2026-12-30)."""
    quiet = lambda b: ((~b) >> 4) & 7 <= 1  # noqa: E731 - the two lowest mu-law segments
    out, run = bytearray(), bytearray()
    for b in ulaw:
        if quiet(b):
            run.append(b)
            continue
        out += run[:int(longest * 8000)] if len(run) > over * 8000 else run
        run = bytearray()
        out.append(b)
    return bytes(out + run[:800])


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--persona", default="foreclosure")
    ap.add_argument("--secs", type=float, default=240)
    ap.add_argument("--out", default="")
    ap.add_argument("--interrupts", type=int, default=-1, help="short sounds said over the agent mid-line (default: 3 for difficult, else 0)")
    ap.add_argument("--scenario-file", default="", help="JSON list of {id, persona, slow}")
    ap.add_argument("--scenario", default="", help="id of one scenario in --scenario-file")
    a = ap.parse_args()
    slow = False
    if a.scenario:
        sc = next(x for x in json.loads(Path(a.scenario_file).read_text()) if x["id"] == a.scenario)
        PERSONAS[sc["id"]] = sc["persona"]
        a.persona, slow = sc["id"], bool(sc.get("slow"))
    jake_call = a.persona == "difficult" or bool(a.scenario)
    for k in ("ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY"):
        if not os.environ.get(k):
            sys.exit(f"{k} is not set")

    sess = CallSession(Lead(to="+15555550100", vars={
        "seller_first_name": "Linda", "street": "Maple Street", "lead_channel": "got our letter",
        "beds": "3", "baths": "2", "sqft": "1,400", "listed": "No", "hbs_name": "Mike", "call_direction": "outbound",
        **({"opener": "appointment", "sale_date": "January 12, 2027", "zillow_value": "200000",
            **_jake_defaults({}, "+15555550199")} if jake_call else {})}))
    cuts = a.interrupts if a.interrupts >= 0 else (3 if a.persona == "difficult" else 2 if a.scenario else 0)
    if slow:
        # Fallback test: THREE replies in the call are held back, 3.5 s, then 6 s, then 9 s (past the 7 s give-up),
        # one after every fourth spoken reply. (The first version counted drafts too and fired about thirty times.)
        real, waits, last_at = sess.brain.stream_reply, [3.5, 6.0, 9.0], [0]

        async def held_back(pending_user, state_note, result):
            spoken = sum(1 for e in sess.events if e["kind"] == "sam")
            if waits and spoken - last_at[0] >= 4:
                last_at[0] = spoken
                secs = waits.pop(0)
                sess._ev("test_slow_writer", secs=secs)
                await asyncio.sleep(secs)
            async for d in real(pending_user, state_note, result):
                yield d

        sess.brain.stream_reply = held_back
    tw = FakeTwilio(sess)
    client, http = AsyncAnthropic(max_retries=1, timeout=20.0), httpx.AsyncClient(timeout=30.0)
    sess.prepare()
    await asyncio.sleep(3.0)
    await sess.on_start("MZroleplay", "CAroleplay", tw.send_json)

    queue = bytearray(await speak(http, "Hello?"))   # the seller picks up
    cut_clips = [await speak(http, t) for t in ("Hello?", "So, uh-", "Wait-")][:cuts]   # said OVER the agent, leading nowhere
    talking_since, cut_log = 0.0, []
    convo: list[dict] = []                            # from the seller's side: Sam = user, seller = assistant
    seller_lines = ["Hello?"]
    seen_sam, pending, quiet_since, hung_up = 0, None, 0.0, False
    start, i = time.monotonic(), 0
    while not sess.ended.is_set() and time.monotonic() - start < a.secs:
        frame = bytes(queue[:FRAME]).ljust(FRAME, b"\xff")
        del queue[:FRAME]
        await sess.on_media(base64.b64encode(frame).decode(), i * 20)
        tw.pump()
        i += 1
        now = time.monotonic()
        sam_busy = (sess.reply_task and not sess.reply_task.done()) or bool(sess.playout and sess.playout.speaking)
        speaking = bool(sess.playout and sess.playout.speaking)
        talking_since = (talking_since or now) if speaking else 0.0
        n_said = sum(1 for e in sess.events if e["kind"] == "sam")
        if cut_clips and speaking and not queue and now - talking_since >= 2.5 and n_said >= 3 + 3 * len(cut_log):
            queue += cut_clips.pop(0)                 # a short sound over his line, then silence
            cut_log.append(round(now - start, 1))
            talking_since = 0.0
        if sam_busy or queue or pending:
            quiet_since = 0.0
        elif not quiet_since:
            quiet_since = now
        sams = [e for e in sess.events if e["kind"] == "sam" and (e.get("text") or "").strip()]
        if (pending is None and not queue and not hung_up and quiet_since and now - quiet_since >= 0.5
                and len(sams) > seen_sam):
            said = " ".join(e["text"] for e in sams[seen_sam:])
            seen_sam = len(sams)
            if not convo:
                convo.append({"role": "user", "content": "(you answered the phone: \"Hello?\")\nSam: " + said})
            else:
                convo.append({"role": "user", "content": "Sam: " + said})

            async def gen():
                line = await seller_line(client, a.persona, convo)
                return line, (b"" if "[HANGUP]" in line else await speak(http, line))

            pending = asyncio.create_task(gen())
        if pending is not None and pending.done():
            try:
                line, audio = pending.result()
            except Exception as e:  # noqa: BLE001
                print("seller failed:", type(e).__name__, str(e)[:200]); break
            pending = None
            convo.append({"role": "assistant", "content": line})
            seller_lines.append(line)
            if "[HANGUP]" in line:
                hung_up = True
                break
            queue += audio
        delay = start + i * 0.02 - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
    await asyncio.sleep(2.0)
    await sess.on_stop()
    await http.aclose()

    print(f"=== role-play: {a.persona} ({time.monotonic() - start:.0f}s) ===")
    for e in sess.events:
        if e["kind"] in ("sam", "seller", "answers", "barge_in", "silence_nudge", "ack_followup", "reply_error",
                         "reply_restarted", "under_sam_dropped", "paused", "interrupt_recovered", "open_question_again",
                         "pickup_noise", "lead_in_followup", "script_step", "test_slow_writer", "typing", "filler",
                         "reply_given_up", "reply_gave_up", "talked_through", "resumed", "first_audio"):
            extra = {k: v for k, v in e.items() if k in ("saved", "tools", "fixed", "why", "pre_audio", "secs", "ms", "clip")}
            print(f"{e['t']:7.2f} {e['kind']:<16} {(e.get('text') or '')[:150]} {json.dumps(extra) if extra else ''}"[:330])
    print("\n--- what the simulated seller actually said ---")
    for s_ in seller_lines:
        print("  •", s_[:200])
    fa = sorted(e["ms"] for e in sess.events if e["kind"] == "first_audio" and e.get("ms") is not None)
    print("\n=== summary ===")
    print("sounds said over the agent at (s):", cut_log)
    print("seller turns heard:", sum(e["kind"] == "seller" for e in sess.events), "of", len(seller_lines), "spoken",
          "| sam replies:", sum(e["kind"] == "sam" for e in sess.events),
          "| barge-ins:", sum(e["kind"] == "barge_in" for e in sess.events),
          "| nudges:", sum(e["kind"] == "silence_nudge" for e in sess.events),
          "| errors:", sum(e["kind"] in ("reply_error", "stt_reconnect") for e in sess.events))
    if fa:
        print(f"first audio after turn end (ms): median {fa[len(fa) // 2]}, max {fa[-1]}")
    print("answers saved:", json.dumps(sess.checklist.slots)[:900])
    print("outcome:", json.dumps(sess.outcome)[:500], "| seller hung up:", hung_up)
    if a.out:
        out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
        if sess.playout:
            print("recording:", sess.playout.write_recording(str(out / f"roleplay_{a.persona}.wav")))
        (out / f"roleplay_{a.persona}.json").write_text(json.dumps({"events": sess.events, "seller": seller_lines}, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
