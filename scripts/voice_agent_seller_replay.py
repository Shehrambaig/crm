"""Replay a REAL seller's recorded lines to Sam, with no phone call, and score the conversation.

    .venv/bin/python scripts/voice_agent_seller_replay.py COMM_ID [--secs 420] [--set DIR]

DIR (default docs/ai-voice-research/accuracy-test/passoff-set, git-ignored: real sellers' voices)
holds audio/COMM_ID.wav (8 kHz, rep and seller on separate channels) and transcripts/COMM_ID.json
(AssemblyAI, with speaker labels). The seller's side is cut into clips, one per thing they said.
After each line Sam speaks, a small model picks the unused clip that best answers it and that
real audio is played to Sam: real Scribe, Sonnet and voice, stand-in for Twilio's socket.

The recorded seller cannot react to Sam, so this tests hearing, turn-taking, tone, wording and
saved answers on a real voice and line, not a truly free conversation.
Writes DIR/runs/COMM_ID-N/: call.wav (both sides), transcript.md, events.json, score.json.
Costs roughly 30-70 cents of Claude, ElevenLabs and OpenAI usage per run.
"""
from __future__ import annotations

import argparse
import array
import asyncio
import base64
import json
import math
import os
import re
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env", override=True)

from anthropic import AsyncAnthropic  # noqa: E402

from app.voice_agent import g711  # noqa: E402
from app.voice_agent import session as S  # noqa: E402
from app.voice_agent.session import CallSession, Lead  # noqa: E402
from voice_agent_dryrun import FRAME, FakeTwilio  # noqa: E402

PICK_MODEL = "claude-haiku-5-5"
GRADE_MODEL = "claude-sonnet-5-5"
MACHINE = re.compile(r"your call has been|leave (a|your) message|not available|voice ?mail|at the tone|is being recorded", re.I)
REP_HINT = re.compile(r"360|home ?buy|specialist|my associate|this is \w+ with|calling (you )?(back|about)|on a scale", re.I)


# ----------------------------------------------------------------------------- seller clips
def load_clips(set_dir: Path, comm: str) -> tuple[list[dict], str]:
    t = json.loads((set_dir / "transcripts" / f"{comm}.json").read_text())
    w = wave.open(str(set_dir / "audio" / f"{comm}.wav"))
    assert w.getframerate() == 8000 and w.getnchannels() == 2, "need 8 kHz stereo"
    d = array.array("h"); d.frombytes(w.readframes(w.getnframes()))
    chans = (d[0::2], d[1::2])
    utts = t.get("utterances") or []

    def energy(ch, a_ms, b_ms):
        a, b = int(a_ms * 8), min(len(ch), int(b_ms * 8))
        return sum(v * v for v in ch[a:b:4]) if b > a else 0

    # Which speaker label is the rep: the one who names the company / asks the questions.
    score: dict[str, float] = {}
    for u in utts:
        s = u["speaker"]
        score[s] = score.get(s, 0) + 3 * len(REP_HINT.findall(u["text"])) + u["text"].count("?")
    rep = max(score, key=score.get)
    # Which channel carries the seller: where the non-rep speakers' energy sits.
    e = [0, 0]
    for u in utts:
        if u["speaker"] != rep:
            for c in (0, 1):
                e[c] += energy(chans[c], u["start"], u["end"])
    seller_ch = 0 if e[0] >= e[1] else 1
    clips: list[dict] = []
    for u in utts:
        if u["speaker"] == rep:
            continue
        a, b = u["start"], u["end"]
        # Keep only utterances that really sit on the seller's channel (labels are imperfect).
        es, er = energy(chans[seller_ch], a, b), energy(chans[1 - seller_ch], a, b)
        if es < er * 1.5 or b - a < 250 or MACHINE.search(u["text"]):
            continue
        if clips and a - clips[-1]["end"] < 700:
            clips[-1]["end"] = b
            clips[-1]["text"] += " " + u["text"]
        else:
            clips.append({"start": a, "end": b, "text": u["text"]})
    for i, c in enumerate(clips):
        a, b = max(0, int((c["start"] - 150) * 8)), min(len(chans[seller_ch]), int((c["end"] + 200) * 8))
        c["i"] = i
        c["ulaw"] = g711.pcm_to_ulaw(chans[seller_ch][a:b])
        c["secs"] = round((b - a) / 8000, 1)
    rep_text = " ".join(u["text"] for u in utts if u["speaker"] == rep)[:6000]
    return clips, rep_text


async def pick_clip(client: AsyncAnthropic, sam_line: str, clips: list[dict], used: set[int], history: list[str]) -> int | None:
    """The unused clip that best answers Sam's line; else the earliest unused one. None = nothing left."""
    left = [c for c in clips if c["i"] not in used]
    if not left:
        return None
    window = left[:40]
    listing = "\n".join(f"{c['i']}: {c['text'][:220]}" for c in window)
    try:
        r = await client.messages.create(
            model=PICK_MODEL, max_tokens=20, thinking={"type": "disabled"}, output_config={"effort": "low"},
            system=("You are staging a test. A phone rep just spoke. Below are numbered recordings of things the real "
                    "seller said on a real call, in the order they said them. Reply with ONLY the number of the recording "
                    "that best answers or most naturally follows what the rep just said. Prefer a direct answer; prefer "
                    "earlier numbers on a tie. Avoid a recording where the seller says they have no time, asks to be called "
                    "back or says goodbye, unless the rep is closing the call or nothing else is left. If none really "
                    "fits, give the lowest number. Number only."),
            messages=[{"role": "user", "content": "Conversation so far:\n" + "\n".join(history[-8:])
                       + f"\n\nRep just said: {sam_line}\n\nSeller recordings:\n{listing}"}])
        m = re.search(r"\d+", "".join(b.text for b in r.content if getattr(b, "type", "") == "text"))
        if m and int(m.group()) in {c["i"] for c in window}:
            return int(m.group())
    except Exception as e:  # noqa: BLE001
        print("pick failed:", type(e).__name__, str(e)[:120])
    return left[0]["i"]


# ----------------------------------------------------------------------------- scoring
ACKS = re.compile(r"^\W*(got it|gotcha|okay|ok|alright|perfect|great|cool|understood|sure|right)\b", re.I)


def _wer(ref: str, hyp: str) -> float:
    a, b = S._words(ref), S._words(hyp)
    if not a:
        return 0.0
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1] / len(a)


def mechanical_score(events: list[dict], played: list[dict]) -> dict:
    sams = [re.sub(r"\[[^\]]*\]", "", e.get("text") or "").strip() for e in events if e["kind"] == "sam"]
    sams = [s for s in sams if s]
    errs: list[dict] = []

    def add(kind, detail, t=None):
        errs.append({"type": kind, "detail": detail[:220], **({"t": round(t, 1)} if t is not None else {})})

    opens = [(ACKS.match(s).group(1).lower() if ACKS.match(s) else "") for s in sams]
    gotit = sum(o in ("got it", "gotcha") for o in opens)
    if sams and gotit > max(2, len(sams) // 5):
        add("too_many_got_its", f"{gotit} of {len(sams)} replies open with got it/gotcha")
    for i in range(1, len(opens)):
        if opens[i] and opens[i] == opens[i - 1]:
            add("same_opener_twice", f"'{opens[i]}' opened two replies in a row: {sams[i][:80]}")
    conf = [s for s in sams if re.search(r"is that right\?|did i get that right|does that sound right", s, re.I)]
    if len(conf) > 3:
        add("too_many_confirmations", f"{len(conf)} 'is that right?' style checks")
    for s in sams:
        if S._is_meta(s) or S.META_START_RX.search(s):
            add("spoke_a_note", s)
        if re.search(r"\b(closer to|more like|somewhere around) an? (one|two|three|four|five|six|seven|eight|nine|ten)\b.*\bor\b", s, re.I):
            add("suggested_a_number", s)
        if len(S._words(s)) > 60:
            add("reply_too_long", f"{len(S._words(s))} words: {s[:120]}")
    for e in events:
        k = e["kind"]
        if k == "silence_nudge":
            add("dead_air", "10 s of silence: Sam had to check the seller was there", e["t"])
        if k == "reply_error":
            add("reply_error", str(e.get("text") or e)[:160], e["t"])
        if k == "first_audio" and (e.get("ms") or 0) > 2500:
            add("slow_reply", f"{e['ms']} ms from end of turn to Sam's first sound", e["t"])
    # Hearing: what Sam's transcriber heard vs the careful transcript of the clip that was playing.
    sellers = [e for e in events if e["kind"] == "seller"]
    for n_, p in enumerate(played):
        nxt = played[n_ + 1]["t0"] if n_ + 1 < len(played) else p["t1"] + 8.0
        heard = " ".join(e.get("text") or "" for e in sellers if p["t0"] <= e["t"] < max(nxt, p["t1"] + 0.3))
        p["heard"] = heard
        p["wer"] = round(_wer(p["text"], heard), 2)
        if n_ == 0:
            continue  # the pick-up "hello": consumed by Sam's opener, not logged as a turn
        if not heard.strip() and len(S._words(p["text"])) >= 2:
            add("dropped_turn", f"seller said '{p['text'][:100]}' and Sam heard nothing", p["t0"])
        elif p["wer"] > 0.5 and len(S._words(p["text"])) >= 4:
            add("misheard", f"said '{p['text'][:90]}' | heard '{heard[:90]}'", p["t0"])
        # Cut off: Sam's voice started while the clip was still playing (before its last 0.4 s).
        for e in events:
            if e["kind"] == "first_audio" and p["t0"] + 0.3 < e["t"] < p["t1"] - 0.4:
                add("cut_seller_off", f"Sam started talking {p['t1'] - e['t']:.1f} s before the seller finished: '{p['text'][:80]}'", e["t"])
                break
    fa = sorted(e["ms"] for e in events if e["kind"] == "first_audio" and e.get("ms") is not None)
    words = sum(len(S._words(p["text"])) for p in played) or 1
    wer_all = sum(p["wer"] * len(S._words(p["text"])) for p in played) / words
    return {"errors": errs, "sam_replies": len(sams), "got_it_openers": gotit, "confirmation_checks": len(conf),
            "first_audio_ms_median": fa[len(fa) // 2] if fa else None, "first_audio_ms_max": fa[-1] if fa else None,
            "word_error_rate": round(wer_all, 3), "seller_clips_played": len(played)}


GRADE_SYSTEM = """You review a test call of an AI phone rep ("Sam") who qualifies home sellers. Sam talked to REAL recorded seller lines that were chosen to fit, so the seller sometimes answers a slightly different question: never blame Sam for that. Judge only Sam.
List Sam's errors as JSON: {"errors":[{"type":..., "sam_line":..., "why":...}], "good":[up to 3 short notes]}.
Error types (use exactly these):
- "repetitive_ack": the same acknowledgement ("got it", "gotcha", "okay"...) used again and again
- "needless_confirmation": asks "is that right?" for something the seller just said clearly, or confirms the same fact twice
- "spoke_a_note": says reasoning or a note to itself aloud ("Sanity check: ...", "she owes ...")
- "suggested_answer": offers the seller a number or answer to agree with (e.g. on the 1-10 condition scale)
- "tone_mismatch": the tone tag in [brackets] is wrong for the moment, or empathy is dropped within the same reply
- "no_empathy": bad news answered with a brisk question
- "ignored_seller": did not respond to what the seller actually said or asked
- "wrong_saved_answer": a saved answer contradicts what the seller said (saved answers are listed at the end)
- "missed_answer": the seller gave a script answer that was not saved
- "script_skip": skipped a required script step without reason
- "too_long": a reply of more than about 40 words or several questions at once
- "awkward": anything else a human listener would find robotic or odd (say what)
Only real errors a team lead would flag. No duplicates. JSON only."""


async def grade(client: AsyncAnthropic, transcript: str, saved: dict) -> dict:
    try:
        r = await client.messages.create(
            model=GRADE_MODEL, max_tokens=3000, thinking={"type": "adaptive"}, output_config={"effort": "medium"},
            system=GRADE_SYSTEM,
            messages=[{"role": "user", "content": transcript + "\n\nSAVED ANSWERS:\n" + json.dumps(saved, indent=1)}])
        txt = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
        m = re.search(r"\{.*\}", txt, re.S)
        return json.loads(m.group()) if m else {"errors": [], "raw": txt[:500]}
    except Exception as e:  # noqa: BLE001
        return {"errors": [], "grader_failed": f"{type(e).__name__}: {str(e)[:200]}"}


# ----------------------------------------------------------------------------- the run
async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("comm")
    ap.add_argument("--secs", type=float, default=420)
    ap.add_argument("--set", default=str(ROOT / "docs/ai-voice-research/accuracy-test/passoff-set"))
    ap.add_argument("--name", default="")
    ap.add_argument("--street", default="")
    a = ap.parse_args()
    set_dir = Path(a.set)
    clips, rep_text = load_clips(set_dir, a.comm)
    print(f"seller clips: {len(clips)} ({sum(c['secs'] for c in clips):.0f} s of seller audio)")
    if len(clips) < 3:
        sys.exit("too few seller clips")

    sess = CallSession(Lead(to="+15555550100", vars={
        "seller_first_name": a.name, "street": a.street, "lead_channel": "reached out to us",
        "hbs_name": "Mike", "call_direction": "outbound"}))
    tw = FakeTwilio(sess)
    client = AsyncAnthropic(max_retries=1, timeout=30.0)
    sess.prepare()
    await asyncio.sleep(3.0)
    await sess.on_start("MZreplay", "CAreplay", tw.send_json)

    used: set[int] = set()
    played: list[dict] = []
    history: list[str] = []
    first = next((c for c in clips[:4] if c["secs"] <= 3.5 and re.search(r"\bhello\b|\bhi\b|\byes\b|\byeah\b|speaking", c["text"], re.I)),
                 min(clips[:3], key=lambda c: c["secs"]))
    queue = bytearray(first["ulaw"]); used.add(first["i"])
    cur = {"i": first["i"], "text": first["text"], "t0": 0.0, "t1": None}
    seen_sam, pending, quiet_since = 0, None, 0.0
    start, i, done_clips = time.monotonic(), 0, False
    while not sess.ended.is_set() and time.monotonic() - start < a.secs:
        frame = bytes(queue[:FRAME]).ljust(FRAME, b"\xff")
        del queue[:FRAME]
        await sess.on_media(base64.b64encode(frame).decode(), i * 20)
        tw.pump()
        i += 1
        now = time.monotonic()
        if cur and not queue and cur["t1"] is None:
            cur["t1"] = round(now - start, 2)
            played.append(cur)
            history.append("Seller: " + cur["text"])
            cur = None
        sam_busy = (sess.reply_task and not sess.reply_task.done()) or bool(sess.playout and sess.playout.speaking)
        if sam_busy or queue or pending:
            quiet_since = 0.0
        elif not quiet_since:
            quiet_since = now
        sams = [e for e in sess.events if e["kind"] == "sam" and (e.get("text") or "").strip()]
        if (pending is None and not queue and quiet_since and now - quiet_since >= 0.6 and len(sams) > seen_sam):
            said = " ".join(e["text"] for e in sams[seen_sam:])
            seen_sam = len(sams)
            history.append("Rep: " + re.sub(r"\[[^\]]*\]", "", said))
            pending = asyncio.create_task(pick_clip(client, said, clips, used, history))
        if pending is not None and pending.done():
            k = pending.result()
            pending = None
            if k is None:
                done_clips = True
                break
            c = clips[k]
            used.add(k)
            queue += c["ulaw"]
            cur = {"i": k, "text": c["text"], "t0": round(time.monotonic() - start, 2), "t1": None}
        delay = start + i * 0.02 - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
    await asyncio.sleep(2.0)
    await sess.on_stop()

    # ---- save everything
    runs = set_dir / "runs"; runs.mkdir(exist_ok=True)
    n = 1 + sum(1 for p in runs.iterdir() if p.name.startswith(a.comm + "-"))
    out = runs / f"{a.comm}-{n}"; out.mkdir()
    rec = sess.playout.write_recording(str(out / "call.wav")) if sess.playout else None
    lines = []
    for e in sess.events:
        if e["kind"] == "sam" and (e.get("text") or "").strip():
            lines.append((e["t"], "Sam", " ".join(e["text"].split())))
    for p in played:
        lines.append((p["t0"], "Seller (real audio)", p["text"]))
    lines.sort()
    transcript = "\n".join(f"{int(t // 60)}:{int(t % 60):02d} {who}: {txt}" for t, who, txt in lines)
    mech = mechanical_score(sess.events, played)
    judged = await grade(client, transcript, sess.checklist.slots)
    all_errs = mech["errors"] + [{"type": e.get("type"), "detail": f"{e.get('sam_line', '')[:140]} | {e.get('why', '')[:160]}"}
                                 for e in judged.get("errors", [])]
    score = {**mech, "errors": all_errs, "good": judged.get("good", []), "outcome": sess.outcome,
             "saved_answers": sess.checklist.slots, "ended_because": "clips used up" if done_clips else
             ("call ended" if sess.ended.is_set() else "time cap"), "secs": round(time.monotonic() - start)}
    (out / "transcript.md").write_text(f"# Replay of {a.comm}, run {n}\n\n" + transcript.replace("\n", "\n\n") + "\n")
    (out / "score.json").write_text(json.dumps(score, indent=1))
    (out / "events.json").write_text(json.dumps({"events": sess.events, "played": [
        {k: v for k, v in p.items()} for p in played]}, indent=1))

    print(f"=== replay {a.comm} run {n}: {score['secs']} s, ended: {score['ended_because']} ===")
    print(transcript)
    print("\n=== score ===")
    print(json.dumps({k: v for k, v in score.items() if k not in ("errors", "saved_answers")}, indent=1)[:1500])
    print(f"\nerrors ({len(all_errs)}):")
    for e in all_errs:
        print("  -", e["type"], "|", e["detail"][:230])
    print("\nsaved answers:", json.dumps(sess.checklist.slots)[:1200])
    print("folder:", out, "| recording:", rec)


if __name__ == "__main__":
    asyncio.run(main())
