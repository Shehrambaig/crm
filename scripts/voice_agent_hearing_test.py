"""Hearing test: play a REAL seller's side of a recorded call to Sam's ears, as it happened.

    .venv/bin/python scripts/voice_agent_hearing_test.py COMM_ID [--secs 600] [--set DIR]

Sam never speaks: only his live transcriber and end-of-turn logic run (real Scribe, the local
voice detector and Smart Turn; no Claude, no voice, no judge). The seller's channel is fed in
real time from the start of the recording. What Sam heard and when he decided the seller had
finished are compared with the careful transcript (AssemblyAI, word timings) and with when the
human rep really started talking.
Writes DIR/hearing/COMM_ID.json. Costs only the live transcription, a few cents per call.
"""
from __future__ import annotations

import argparse
import array
import asyncio
import base64
import json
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
os.environ["VOICE_AGENT_JUDGE_SHADOW"] = "0"

from app.voice_agent import g711  # noqa: E402
from app.voice_agent import session as S  # noqa: E402
from app.voice_agent.session import CallSession, Lead  # noqa: E402
from voice_agent_dryrun import FRAME, FakeTwilio  # noqa: E402

REP_HINT = re.compile(r"360|home ?buy|specialist|my associate|this is \w+ with|calling (you )?(back|about)|on a scale", re.I)


class Ears(CallSession):
    """A CallSession that only listens."""
    feed_start = 0.0

    def _ev(self, kind, **kw):
        super()._ev(kind, **kw)
        self.events[-1]["a"] = round(time.monotonic() - self.feed_start, 3) if self.feed_start else 0.0

    async def _reply(self, spec, note_extra):
        self.idle_since = 0.0

    def _start_spec(self, text):
        return None

    async def _nudge(self):
        self.idle_since = 0.0

    async def _watch_monologue(self, now, floor, text):
        return None

    async def _play_fixed(self, key):
        return None

    def _shadow(self, about, questions, seller_text):
        return None


def load(set_dir: Path, comm: str, secs: float):
    """Seller audio (mu-law) plus word timings for each side, from the per-channel transcript."""
    t = json.loads((set_dir / "transcripts_mc" / f"{comm}.json").read_text())
    w = wave.open(str(set_dir / "audio" / f"{comm}.wav"))
    d = array.array("h"); d.frombytes(w.readframes(w.getnframes()))
    chans = (d[0::2], d[1::2])
    score = {"1": 0.0, "2": 0.0}
    for u in t.get("utterances") or []:
        score[str(u["channel"])] += 3 * len(REP_HINT.findall(u["text"])) + u["text"].count("?")
    rep = max(score, key=score.get)
    sc = 1 if rep == "1" else 0   # wav index of the seller's channel
    seller, repw = [], []
    for x in t.get("words") or []:
        if x["start"] / 1000 > secs:
            continue
        (repw if str(x["channel"]) == rep else seller).append({"s": x["start"] / 1000, "e": x["end"] / 1000, "w": x["text"]})
    seller.sort(key=lambda x: x["s"]); repw.sort(key=lambda x: x["s"])
    n = min(len(chans[sc]), int(secs * 8000))
    sel, other = array.array("h", chans[sc][:n]), chans[1 - sc]
    # The rep's voice leaks faintly into the seller's channel on these recordings. Sam never hears
    # that on a live call, so mute the seller's channel wherever the rep is clearly the one talking.
    muted = 0
    for i in range(0, n - 160, 160):
        es = sum(v * v for v in sel[i:i + 160:2]); er = sum(v * v for v in other[i:i + 160:2])
        if er > 80 * 300 * 300 and er > 16 * es:
            sel[i:i + 160] = array.array("h", [0] * 160); muted += 1
    print(f"muted {muted * 0.02:.0f} s of rep bleed in the seller channel", file=sys.stderr)
    return g711.pcm_to_ulaw(sel), seller, repw


def wer(ref: list[str], hyp: list[str]) -> tuple[float, int]:
    if not ref:
        return 0.0, 0
    prev = list(range(len(hyp) + 1))
    for i, x in enumerate(ref, 1):
        cur = [i]
        for j, y in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1] / len(ref), prev[-1]


def analyse(events: list[dict], seller: list[dict], repw: list[dict]) -> dict:
    turns = [e for e in events if e["kind"] in ("seller", "pickup_speech") and (e.get("text") or "").strip()]
    out = {"sam_turns": len(turns), "cut_offs": [], "restarts": [], "phantoms": [], "slow": [], "delays": [], "rep_gaps": []}
    for e in turns:
        T = e["a"]
        before = [x for x in seller if x["e"] <= T + 0.3]
        if not before or T - before[-1]["e"] > 6.0:
            near_rep = [x for x in repw if T - 6.0 <= x["e"] <= T + 0.3]
            out["phantoms"].append({"t": T, "heard": e["text"][:100], "rep_was_talking": bool(near_rep)})
            continue
        le = before[-1]["e"]
        ns = next((x["s"] for x in seller if x["s"] > le + 0.05), None)
        nr = next((x["s"] for x in repw if x["s"] > le), None)
        delay = round(T - le, 2)
        resumed = ns is not None and (nr is None or ns < nr) and ns - le <= 3.0
        if resumed:
            said = " ".join(x["w"] for x in seller if le - 4 <= x["e"] <= le + 0.01)
            more = " ".join(x["w"] for x in seller if ns <= x["s"] <= ns + 3)
            item = {"t": T, "pause": round(ns - le, 2), "after": said[-90:], "then": more[:70]}
            (out["cut_offs"] if ns - T >= 1.0 else out["restarts"]).append(item)
        elif nr is not None and nr < T:
            out["rep_first"] = out.get("rep_first", 0) + 1   # the human rep answered before Sam decided: fine, not timed
        else:
            out["delays"].append(delay)
            if nr is not None and nr - le < 8:
                out["rep_gaps"].append(round(nr - le, 2))
            if delay > 2.0:
                out["slow"].append({"t": T, "delay": delay, "heard": e["text"][-80:]})
    # Seller turns Sam never closed: a stretch of seller words, then the rep talks, with no Sam turn-end in between.
    missed, i = [], 0
    ends = sorted(e["a"] for e in turns)
    while i < len(seller):
        j = i
        while j + 1 < len(seller) and not any(seller[j]["e"] < r["s"] < seller[j + 1]["s"] for r in repw):
            j += 1
        a, b = seller[i]["s"], seller[j]["e"]
        nxt = seller[j + 1]["s"] if j + 1 < len(seller) else b + 15
        if not any(a < x <= nxt + 0.5 for x in ends) and j - i >= 2:
            missed.append({"t": round(a, 1), "said": " ".join(x["w"] for x in seller[i:j + 1])[:110]})
        i = j + 1
    out["missed_turns"] = missed
    ref = S._words(" ".join(x["w"] for x in seller))
    hyp = S._words(" ".join(e["text"] for e in turns))
    rate, edits = wer(ref, hyp)
    out.update(ref_words=len(ref), heard_words=len(hyp), word_error_rate=round(rate, 3))
    hs = set(hyp)
    miss: dict[str, int] = {}
    for x in ref:
        if len(x) >= 5 and x not in hs:
            miss[x] = miss.get(x, 0) + 1
    out["never_heard"] = sorted(miss.items(), key=lambda z: -z[1])[:25]
    ds = sorted(out["delays"]); rg = sorted(out["rep_gaps"])
    out["turn_end_delay_median"] = ds[len(ds) // 2] if ds else None
    out["turn_end_delay_p90"] = ds[int(len(ds) * .9)] if ds else None
    out["rep_gap_median"] = rg[len(rg) // 2] if rg else None
    return out


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("comm")
    ap.add_argument("--secs", type=float, default=600)
    ap.add_argument("--set", default=str(ROOT / "docs/ai-voice-research/accuracy-test/passoff-set"))
    a = ap.parse_args()
    set_dir = Path(a.set)
    ulaw, seller, repw = load(set_dir, a.comm, a.secs)
    sess = Ears(Lead(to="+15555550100", vars={"call_direction": "outbound"}))
    sess.opener_text = ""
    tw = FakeTwilio(sess)
    await sess.on_start("MZhear", "CAhear", tw.send_json)
    sess.phase = "talk"
    start = sess.feed_start = time.monotonic()
    n = len(ulaw) // FRAME
    for i in range(n):
        await sess.on_media(base64.b64encode(ulaw[i * FRAME:(i + 1) * FRAME]).decode(), i * 20)
        delay = start + (i + 1) * 0.02 - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
    for i in range(150):  # 3 s of silence so the last turn closes
        await sess.on_media(base64.b64encode(b"\xff" * FRAME).decode(), (n + i) * 20)
        await asyncio.sleep(0.02)
    await sess.on_stop()
    res = analyse(sess.events, seller, repw)
    res["comm"], res["audio_secs"] = a.comm, round(n * 0.02)
    res["stt_reconnects"] = sum(e["kind"] == "stt_reconnect" for e in sess.events)
    out = set_dir / "hearing"; out.mkdir(exist_ok=True)
    (out / f"{a.comm}.json").write_text(json.dumps({**res, "events": [e for e in sess.events if e["kind"] in (
        "seller", "pickup_speech", "smart_turn", "under_sam_dropped", "stt_reconnect")]}, indent=1))
    print(json.dumps({k: v for k, v in res.items() if k not in ("delays", "rep_gaps")}, indent=1)[:5000])


if __name__ == "__main__":
    asyncio.run(main())
