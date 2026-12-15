"""Dry run of the voice agent with NO phone call: play a recorded caller into a real
CallSession (real Scribe, Claude and ElevenLabs voice), with a stand-in for Twilio's
media socket. Proves the three APIs accept what we send before anything is deployed.

    .venv/bin/python scripts/voice_agent_dryrun.py CALLER.ulaw [--secs 90] [--out DIR]

CALLER.ulaw is raw G.711 mu-law, 8 kHz mono (what Twilio sends). The caller talks on
their own schedule, so they will sometimes talk over Sam: that exercises barge-in.
Costs a few cents of Claude and ElevenLabs usage. Reply times measured here include this
machine's network distance, so they are slower than on the server.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env", override=True)  # the project keys, not whatever the shell exports

from app.voice_agent.session import CallSession, Lead  # noqa: E402

FRAME = 160  # 20 ms of mu-law at 8 kHz


class FakeTwilio:
    """Buffers Sam's audio like Twilio does: plays in order, echoes marks when playback
    reaches them, and drops everything on `clear`."""

    def __init__(self, sess: CallSession):
        self.sess = sess
        self.play_end = 0.0
        self.pending: list[tuple[float, str]] = []
        self.out = bytearray()
        self.sent_secs = 0.0

    async def send_json(self, obj: dict) -> None:
        now = time.monotonic()
        ev = obj.get("event")
        if ev == "media":
            raw = base64.b64decode(obj["media"]["payload"])
            self.out += raw
            self.sent_secs += len(raw) / 8000
            self.play_end = max(now, self.play_end) + len(raw) / 8000
        elif ev == "mark":
            self.pending.append((max(now, self.play_end), obj["mark"]["name"]))
        elif ev == "clear":
            self.play_end = now
            for _, name in self.pending:
                self.sess.on_mark(name)
            self.pending = []

    def pump(self) -> None:
        now = time.monotonic()
        due = [p for p in self.pending if p[0] <= now]
        self.pending = [p for p in self.pending if p[0] > now]
        for _, name in due:
            self.sess.on_mark(name)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--secs", type=float, default=90)
    ap.add_argument("--out", default="")
    ap.add_argument("--name", default="Linda")
    ap.add_argument("--street", default="Maple Street")
    a = ap.parse_args()

    for k in ("ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY"):
        if not os.environ.get(k):
            sys.exit(f"{k} is not set")
    caller = Path(a.audio).read_bytes()[: int(a.secs * 8000)]

    sess = CallSession(Lead(to="+15555550100", vars={
        "seller_first_name": a.name, "street": a.street, "lead_channel": "got our letter",
        "beds": "3", "baths": "2", "sqft": "1,400", "listed": "No", "hbs_name": "Mike",
        "call_direction": "outbound"}))
    tw = FakeTwilio(sess)
    t0 = time.monotonic()
    sess.prepare()
    await asyncio.sleep(3.0)  # the phone "rings" while the cache warms and fixed lines render
    print(f"pre-rendered lines: {sorted(sess.pre)}")
    await sess.on_start("MZdryrun", "CAdryrun", tw.send_json)

    start = time.monotonic()
    for i in range(0, len(caller), FRAME):
        if sess.ended.is_set():
            break
        frame = caller[i:i + FRAME].ljust(FRAME, b"\xff")
        await sess.on_media(base64.b64encode(frame).decode(), int(i / 8))
        tw.pump()
        delay = start + (i + FRAME) / 8000 - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
    await asyncio.sleep(4.0)  # let the last reply finish
    await sess.on_stop()

    print(f"\n=== timeline ({time.monotonic() - t0:.0f}s) ===")
    for e in sess.events:
        extra = {k: v for k, v in e.items() if k not in ("t", "kind", "text")}
        text = (e.get("text") or "")[:110]
        print(f"{e['t']:7.2f} {e['kind']:<20} {text} {json.dumps(extra) if extra else ''}"[:230])
    fa = sorted(e["ms"] for e in sess.events if e["kind"] == "first_audio" and e.get("ms") is not None)
    sam = [e for e in sess.events if e["kind"] == "sam"]
    print("\n=== summary ===")
    print("seller turns:", sum(e["kind"] == "seller" for e in sess.events),
          "| sam replies:", len(sam),
          "| barge-ins:", sum(e["kind"] == "barge_in" for e in sess.events),
          "| errors:", sum(e["kind"] in ("reply_error", "stt_reconnect") for e in sess.events))
    if fa:
        print(f"first audio after turn end (ms): median {fa[len(fa) // 2]}, max {fa[-1]}, n={len(fa)}")
    print("cache-hit replies:", sum(1 for e in sam if e.get("cache_read")), "of", len(sam))
    print(f"sam audio produced: {tw.sent_secs:.1f}s | outcome: {sess.outcome}")
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "sam_out.ulaw").write_bytes(bytes(tw.out))
        if sess.playout:
            rec = sess.playout.write_recording(str(out / "dryrun_call.wav"))
            print("recording:", rec)
        (out / "events.json").write_text(json.dumps(sess.events, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
