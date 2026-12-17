"""Role-play Sam against a seller SIMULATED FROM A REAL CALL, with no phone call, and score it.

    .venv/bin/python scripts/voice_agent_real_roleplay.py COMM_ID [--secs 600] [--set DIR]

DIR (default docs/ai-voice-research/accuracy-test/passoff-set, git-ignored: real sellers' data)
holds transcripts_mc/COMM_ID.json, a per-channel transcript of a real pass-off call. From it a
persona is built once (the seller's facts, objections, manner and actual phrases). A small model
plays that seller and ANSWERS what Sam asks; the lines are spoken by a synthetic voice and fed to
a real CallSession: real Scribe, Sonnet and voice, with a stand-in for Twilio's socket.
The seller's voice is synthetic, so this tests the conversation, not hearing on a real line
(that is scripts/voice_agent_hearing_test.py). The facts from the real call are the answer key.
The run stops at --secs, or as soon as 10 errors have been found in the call.
Writes DIR/runs/COMM_ID-N/: call.wav (both sides), transcript.md, events.json, score.json.
Costs roughly 40-80 cents of Claude and ElevenLabs usage per 10-minute run.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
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

from app.voice_agent import session as S  # noqa: E402
from app.voice_agent.checklist import SLOT_DESCRIPTIONS  # noqa: E402
from app.voice_agent.realtime import RealtimeCallSession, is_realtime  # noqa: E402
from app.voice_agent.session import CallSession, Lead  # noqa: E402
from voice_agent_dryrun import FRAME, FakeTwilio  # noqa: E402

SELLER_MODEL = "claude-haiku-5-5"
PERSONA_MODEL = GRADE_MODEL = "claude-sonnet-5-5"
SELLER_TTS_MODEL = "eleven_flash_v2_5"
SAM_VOICE = "xKhbyU7E3bC6T89Kn26c"
REP_HINT = re.compile(r"360|home ?buy|specialist|my associate|this is \w+ with|calling (you )?(back|about)|on a scale", re.I)
STOP_AT_ERRORS = 10


# ----------------------------------------------------------------------------- persona from the real call
def labelled(set_dir: Path, comm: str) -> str:
    t = json.loads((set_dir / "transcripts_mc" / f"{comm}.json").read_text())
    utts = t.get("utterances") or []
    score = {"1": 0.0, "2": 0.0}
    for u in utts:
        score[str(u["channel"])] += 3 * len(REP_HINT.findall(u["text"])) + u["text"].count("?")
    rep = max(score, key=score.get)
    text = "\n".join(("Rep: " if str(u["channel"]) == rep else "Seller: ") + u["text"] for u in utts)
    old = set_dir / "transcripts" / f"{comm}.json"
    if old.exists():  # the per-channel transcript stops at 10 minutes; the older one covers the whole call
        o = json.loads(old.read_text())
        rest = " ".join(u["text"] for u in o.get("utterances") or [] if u["start"] > 600000)
        if rest:
            text += "\n\n[Later in the call, both speakers mixed, labels unknown]\n" + rest[:12000]
    return text


PERSONA_SYSTEM = """From this transcript of a real phone call between a home-buying company's rep and a home seller, build a brief for an actor who will play THIS seller on a new call with a different rep, so we can test the new rep.
Return JSON only:
{"first_name": seller's first name or "",
 "street": street name of the property or "",
 "gender": "male" | "female",
 "facts": {slot: what this seller said about it on the real call, short, or "" if they never said} for exactly these slots: SLOTS,
 "persona": 120-200 words, second person ("You are..."): their situation, mood, how they talk (short/rambling, accent of phrasing, filler words), what they push back on or refuse, what they ask the rep, what would make them end the call,
 "phrases": 8-15 things they actually said, word for word, that show how they talk}
Use only what the seller said. Do not invent facts."""


async def build_persona(client: AsyncAnthropic, set_dir: Path, comm: str) -> dict:
    f = set_dir / "personas" / f"{comm}.json"
    if f.exists():
        return json.loads(f.read_text())
    r = await client.messages.create(
        model=PERSONA_MODEL, max_tokens=4000, thinking={"type": "adaptive"}, output_config={"effort": "medium"},
        system=PERSONA_SYSTEM.replace("SLOTS", json.dumps(SLOT_DESCRIPTIONS)),
        messages=[{"role": "user", "content": labelled(set_dir, comm)[:60000]}])
    txt = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
    p = json.loads(re.search(r"\{.*\}", txt, re.S).group())
    f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps(p, indent=1))
    return p


SELLER_BASE = """You are role-playing a HOME SELLER on a phone call, to test a sales rep called Sam. Speak ONLY the seller's next spoken line: plain words, no stage directions, no quotes, natural and a little messy. Match how this seller really talks (the examples below), including how long their answers are.
Answer what Sam asks from YOUR FACTS. If a fact is blank, answer the way this person would ("I'm not sure", or a small detail consistent with the rest). Give facts only when asked or when this seller would volunteer them. Keep their attitude: push back, ramble or hold back where they did on the real call.
On the real call you stayed on the line and answered the rep's questions. Do the same here: you may say once that you are busy, but do not ask to be called back and do not end the call early unless Sam is rude or the call is going nowhere.
Never mention being an AI or a test. If the call has reached a natural end (Sam says goodbye, or a callback / hand-off is agreed), or you would hang up, reply with exactly [HANGUP].
"""


async def seller_line(client: AsyncAnthropic, system: str, convo: list[dict]) -> str:
    r = await client.messages.create(
        model=SELLER_MODEL, max_tokens=300, system=system,
        thinking={"type": "disabled"}, output_config={"effort": "low"}, messages=convo)
    return "".join(b.text for b in r.content if getattr(b, "type", "") == "text").strip()


async def pick_voice(http: httpx.AsyncClient, gender: str) -> str:
    """A stock voice of the seller's gender that is not Sam's, from this account's own voice list."""
    r = await http.get("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]})
    r.raise_for_status()
    vs = [v for v in r.json().get("voices", []) if v["voice_id"] != SAM_VOICE]
    fit = [v for v in vs if (v.get("labels") or {}).get("gender") == gender
           and (v.get("labels") or {}).get("accent", "american") == "american"] or vs
    fit.sort(key=lambda v: (v.get("category") != "premade", v["name"]))
    return fit[0]["voice_id"] if fit else SAM_VOICE


async def speak(http: httpx.AsyncClient, voice: str, text: str) -> bytes:
    r = await http.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice}", params={"output_format": "ulaw_8000"},
        headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
        json={"text": text, "model_id": SELLER_TTS_MODEL})
    r.raise_for_status()
    return r.content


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
        if S._is_meta(s):   # (META_START_RX only decides what to hold back, not what is a note)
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


GRADE_SYSTEM = """You review a test call of an AI phone rep ("Sam") who qualifies home sellers. The seller was simulated from a real call; the facts that seller gave on the real call are listed at the end as TRUTH. Judge only Sam.
List Sam's errors as JSON: {"errors":[{"type":..., "sam_line":..., "why":...}], "good":[up to 3 short notes]}.
Error types (use exactly these):
- "repetitive_ack": the same acknowledgement ("got it", "gotcha", "okay"...) used again and again
- "needless_confirmation": asks "is that right?" for something the seller just said clearly, or confirms the same fact twice
- "spoke_a_note": says reasoning or a note to itself aloud ("Sanity check: ...", "she owes ...")
- "suggested_answer": offers the seller a number or answer to agree with on the 1-10 condition scale or the asking price (stating the scale's anchors is fine; offering rough ranges for what is OWED after the seller could not give a figure is allowed)
- "tone_mismatch": the tone tag in [brackets] is wrong for the moment, or empathy is dropped within the same reply
- "no_empathy": bad news answered with a brisk question
- "ignored_seller": did not respond to what the seller actually said or asked
- "wrong_saved_answer": a saved answer contradicts what the seller said in THIS call (saved answers are listed at the end). TRUTH is only background: if the seller never said a fact in this call, Sam is not wrong for lacking it
- "missed_answer": the seller clearly gave a script answer in this call and it was not saved
- "script_skip": skipped a required script step without reason (the listing questions apply only if the seller says the house is listed; a run that stops at a time limit has not skipped the steps it never reached)
- "too_long": a reply of more than about 40 words or several questions at once
- "awkward": anything else a human listener would find robotic or odd (say what)
Only real errors a team lead would flag. No duplicates. JSON only."""


async def grade(client: AsyncAnthropic, transcript: str, saved: dict, truth: dict) -> dict:
    try:
        r = await client.messages.create(
            model=GRADE_MODEL, max_tokens=3000, thinking={"type": "adaptive"}, output_config={"effort": "medium"},
            system=GRADE_SYSTEM,
            messages=[{"role": "user", "content": transcript + "\n\nSAVED ANSWERS:\n" + json.dumps(saved, indent=1)
                       + "\n\nTRUTH (from the real call):\n" + json.dumps(truth, indent=1)}])
        txt = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
        m = re.search(r"\{.*\}", txt, re.S)
        return json.loads(m.group()) if m else {"errors": [], "raw": txt[:500]}
    except Exception as e:  # noqa: BLE001
        return {"errors": [], "grader_failed": f"{type(e).__name__}: {str(e)[:200]}"}


# ----------------------------------------------------------------------------- the run
async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("comm")
    ap.add_argument("--secs", type=float, default=600)
    ap.add_argument("--set", default=str(ROOT / "docs/ai-voice-research/accuracy-test/passoff-set"))
    ap.add_argument("--voice", default="", choices=["", "bland"])
    ap.add_argument("--mode", default="script", choices=["script", "free", "realtime", "realtime-script"])
    a = ap.parse_args()
    set_dir = Path(a.set)
    client, http = AsyncAnthropic(max_retries=1, timeout=60.0), httpx.AsyncClient(timeout=30.0)
    persona = await build_persona(client, set_dir, a.comm)
    truth = {k: v for k, v in (persona.get("facts") or {}).items() if v}
    system = (SELLER_BASE + f"\nYour first name: {persona.get('first_name') or 'not given'}. Street: {persona.get('street') or 'not given'}."
              + "\n\nWHO YOU ARE:\n" + persona.get("persona", "") + "\n\nYOUR FACTS:\n" + json.dumps(truth, indent=1)
              + "\n\nTHINGS YOU REALLY SAID (your way of talking):\n- " + "\n- ".join(persona.get("phrases") or []))
    voice = await pick_voice(http, persona.get("gender") or "female")

    sess = (RealtimeCallSession if a.mode.startswith("realtime") else CallSession)(Lead(to="+15555550100", vars={
        "seller_first_name": persona.get("first_name") or "", "street": persona.get("street") or "",
        "lead_channel": "reached out to us", "hbs_name": "Mike", "call_direction": "outbound", "mode": a.mode, "voice": a.voice}))
    tw = FakeTwilio(sess)
    sess.prepare()
    await asyncio.sleep(3.0)
    await sess.on_start("MZroleplay", "CAroleplay", tw.send_json)

    queue = bytearray(await speak(http, voice, "Hello?"))
    convo: list[dict] = []
    played: list[dict] = []
    cur = {"text": "Hello?", "t0": 0.0, "t1": None}
    seen_sam, pending, quiet_since, why = 0, None, 0.0, "time cap"
    start, i = time.monotonic(), 0
    while not sess.ended.is_set() and time.monotonic() - start < a.secs:
        frame = bytes(queue[:FRAME]).ljust(FRAME, b"\xff")
        del queue[:FRAME]
        await sess.on_media(base64.b64encode(frame).decode(), i * 20)
        tw.pump()
        i += 1
        now = time.monotonic()
        if cur and not queue:
            cur["t1"] = round(now - start, 2)
            played.append(cur)
            cur = None
        sam_busy = getattr(sess, "responding", False) or (sess.reply_task and not sess.reply_task.done()) or bool(sess.playout and sess.playout.speaking)
        if sam_busy or queue or pending:
            quiet_since = 0.0
        elif not quiet_since:
            quiet_since = now
        sams = [e for e in sess.events if e["kind"] == "sam" and (e.get("text") or "").strip()]
        if pending is None and not queue and quiet_since and now - quiet_since >= 0.5 and len(sams) > seen_sam:
            said = " ".join(re.sub(r"\[[^\]]*\]", "", e["text"]) for e in sams[seen_sam:])
            seen_sam = len(sams)
            convo.append({"role": "user", "content": ("(you answered the phone: \"Hello?\")\n" if not convo else "") + "Sam: " + said})
            if len(mechanical_score(sess.events, played)["errors"]) >= STOP_AT_ERRORS:
                why = f"{STOP_AT_ERRORS} errors found"
                break

            async def gen():
                line = await seller_line(client, system, convo)
                return line, (b"" if "[HANGUP]" in line else await speak(http, voice, line))

            pending = asyncio.create_task(gen())
        if pending is not None and pending.done():
            try:
                line, audio = pending.result()
            except Exception as e:  # noqa: BLE001
                print("seller failed:", type(e).__name__, str(e)[:200]); why = "seller failed"; break
            pending = None
            convo.append({"role": "assistant", "content": line})
            if "[HANGUP]" in line:
                why = "seller hung up"
                break
            queue += audio
            cur = {"text": line, "t0": round(time.monotonic() - start, 2), "t1": None}
        delay = start + i * 0.02 - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
    if sess.ended.is_set():
        why = "Sam ended the call"
    await asyncio.sleep(2.0)
    await sess.on_stop()
    await http.aclose()

    runs = set_dir / "runs"; runs.mkdir(exist_ok=True)
    n = 1 + sum(1 for p in runs.iterdir() if p.name.startswith(a.comm + "-"))
    out = runs / f"{a.comm}-{n}-{a.mode}"; out.mkdir()
    rec = sess.playout.write_recording(str(out / "call.wav")) if sess.playout else None
    # In the order it was said: each seller line follows the Sam lines it answered.
    lines, k = [(0.0, "Seller", "Hello?")], 1
    for m in convo:
        if m["role"] == "user":
            lines.append((lines[-1][0], "Sam", m["content"].split("Sam: ", 1)[-1]))
        elif "[HANGUP]" not in m["content"]:
            lines.append((played[k]["t0"] if k < len(played) else lines[-1][0], "Seller", m["content"])); k += 1
    tail = [e for e in sess.events if e["kind"] == "sam" and (e.get("text") or "").strip()][seen_sam:]
    if tail:
        lines.append((tail[0]["t"], "Sam", " ".join(re.sub(r"\[[^\]]*\]", "", e["text"]) for e in tail)))
    transcript = "\n".join(f"{int(t // 60)}:{int(t % 60):02d} {who}: {txt}" for t, who, txt in lines)
    mech = mechanical_score(sess.events, played)
    judged = await grade(client, transcript, sess.checklist.slots, truth)
    errs = mech["errors"] + [{"type": e.get("type"), "detail": f"{(e.get('sam_line') or '')[:140]} | {(e.get('why') or '')[:170]}"}
                             for e in judged.get("errors", [])]
    seen_f = set_dir / "errors_seen.json"
    seen = json.loads(seen_f.read_text()) if seen_f.exists() else {}
    for e in errs:
        e["new_type"] = e["type"] not in seen
    for e in errs:
        seen[e["type"]] = seen.get(e["type"], 0) + 1
    seen_f.write_text(json.dumps(seen, indent=1))
    asked = [k for k in truth if k in sess.checklist.slots and str(sess.checklist.slots[k]).strip()]
    score = {**mech, "errors": errs, "good": judged.get("good", []), "outcome": sess.outcome, "saved_answers": sess.checklist.slots,
             "mode": a.mode, "sam_words": sum(len(S._words(e.get("text") or "")) for e in sess.events if e["kind"] == "sam"),
             "truth": truth, "truth_slots_saved": f"{len(asked)} of {len(truth)}", "ended_because": why,
             "secs": round(time.monotonic() - start), "grader": judged.get("grader_failed", "ok")}
    (out / "transcript.md").write_text(f"# Role-play from real call {a.comm}, run {n}\n\n" + transcript.replace("\n", "\n\n") + "\n")
    (out / "score.json").write_text(json.dumps(score, indent=1))
    (out / "events.json").write_text(json.dumps({"events": sess.events, "played": played}, indent=1))

    print(f"=== role-play from {a.comm} run {n}: {score['secs']} s, ended: {why} ===")
    print(transcript)
    print("\n=== score ===")
    print(json.dumps({k: v for k, v in score.items() if k not in ("errors", "saved_answers", "truth")}, indent=1)[:1500])
    print(f"\nerrors ({len(errs)}):")
    for e in errs:
        print("  -", "NEW" if e["new_type"] else "   ", e["type"], "|", e["detail"][:240])
    print("\ntruth:", json.dumps(truth)[:1200])
    print("saved:", json.dumps(sess.checklist.slots)[:1200])
    print("folder:", out, "| recording:", rec)


if __name__ == "__main__":
    asyncio.run(main())
