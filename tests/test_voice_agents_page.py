import os as _os
_os.environ.setdefault("VOICE_AGENT_SCRIPT", "sam")   # these tests were written for Sam's path; Jake's tests name "script": "jake"
"""The /agents page backend: live meters, viewer queues, line placement, saved voice merge."""
import asyncio
import json
import math

import pytest

from app.voice_agent import agents_api, g711, live


def _tone(hz: float, n: int, amp: float = 0.5) -> bytes:
    return g711.pcm_to_ulaw([int(amp * 32767 * math.sin(2 * math.pi * hz * i / 8000)) for i in range(n)])


@pytest.fixture(autouse=True)
def _clean():
    live._viewers.clear(); live._bufs.clear(); live._voice.clear()
    yield
    live._viewers.clear(); live._bufs.clear(); live._voice.clear()


def test_meter_puts_a_tone_in_the_right_band():
    level, bands = live.meter(_tone(1000, live.WIN))
    assert level > 0.6
    assert len(bands) == live.BANDS
    top = max(range(len(bands)), key=bands.__getitem__)
    lo, hi = live._EDGES[top]
    assert lo * 8000 / live.NFFT <= 1000 <= hi * 8000 / live.NFFT + 16


def test_meter_silence_is_zero():
    level, bands = live.meter(bytes([g711.MULAW_SILENCE]) * live.WIN)
    assert level == 0.0 and max(bands) < 0.05


def test_tap_without_viewers_does_nothing():
    live.tap("x", "seller", _tone(500, 160))
    assert not live._bufs


def test_viewer_gets_meters_and_audio_only_when_listening():
    quiet = live.subscribe("s1")
    ears = live.subscribe("s1", audio=True)
    for _ in range(3):                       # 3 x 20 ms = 60 ms -> one 50 ms meter frame per side
        live.tap("s1", "seller", _tone(400, 160))
        live.tap("s1", "sam", _tone(700, 160), voice=True)
    q = [quiet.queue.get_nowait() for _ in range(quiet.queue.qsize())]
    e = [ears.queue.get_nowait() for _ in range(ears.queue.qsize())]
    assert all(isinstance(m, str) for m in q)
    meters = [json.loads(m) for m in q]
    assert {m["side"] for m in meters} == {"seller", "sam"}
    assert next(m for m in meters if m["side"] == "sam")["voice"] is True
    audio = [m for m in e if isinstance(m, bytes)]
    assert len(audio) == 6 and {m[0] for m in audio} == {0, 1} and all(len(m) == 161 for m in audio)


def test_slow_viewer_drops_oldest_instead_of_blocking():
    v = live.subscribe("s2", audio=True)
    for _ in range(live.QUEUE_MAX + 50):
        live.tap("s2", "seller", _tone(300, 160))
    assert v.queue.qsize() == live.QUEUE_MAX


def test_events_filtered_and_end_closes():
    v = live.subscribe("s3")
    live.event("s3", {"t": 1.0, "kind": "seller", "text": "hi"})
    live.event("s3", {"t": 1.1, "kind": "smart_turn", "p": 0.9})   # timing detail: not forwarded
    live.ended("s3")
    msgs = [v.queue.get_nowait() for _ in range(v.queue.qsize())]
    assert json.loads(msgs[0])["text"] == "hi"
    assert json.loads(msgs[1])["type"] == "ended" and msgs[2] is None
    live.unsubscribe("s3", v)
    assert not live.watching("s3")


def test_place_lines_uses_rec_at_and_snaps_to_voice_onset():
    events = [
        {"t": 2.0, "kind": "connected"},
        {"t": 3.0, "kind": "sam", "text": "Hi, is this Linda?", "fixed": "opener", "rec_at": 1.0},
        {"t": 6.0, "kind": "seller", "text": "yes"},
        {"t": 7.5, "kind": "first_audio", "ms": 900},           # old call: no rec_at -> 7.5 - 2.0 = 5.5
        {"t": 9.0, "kind": "sam", "text": "Great."},
    ]
    energy = [-80.0] * 500
    for f in range(55, 120):    # Sam voice 1.1 s .. 2.4 s
        energy[f] = -20.0
    for f in range(285, 330):   # Sam voice 5.7 s .. 6.6 s
        energy[f] = -20.0
    lines = agents_api.place_lines(events, energy)
    assert [ln["text"] for ln in lines] == ["Hi, is this Linda?", "Great."]
    assert lines[0]["start"] == pytest.approx(1.1) and lines[0]["end"] == pytest.approx(2.4)
    assert lines[1]["start"] == pytest.approx(5.7) and lines[1]["end"] == pytest.approx(6.6)
    assert all(ln["snapped"] for ln in lines)


def test_place_lines_without_recording_estimates():
    lines = agents_api.place_lines([{"t": 1.0, "kind": "connected"}, {"t": 4.0, "kind": "sam", "text": "Hello?"}], None)
    assert lines[0]["start"] == 3.0 and lines[0]["end"] > 3.0 and not lines[0]["snapped"]


def test_apply_saved_merges_but_call_voice_wins(monkeypatch):
    async def saved():
        return {"voice": "patrick", "stability": 0.3, "tone_stability": 0.7, "similarity": 0.9}
    monkeypatch.setattr(agents_api, "saved_settings", saved)
    out = asyncio.run(agents_api.apply_saved({"voice": "", "seller_first_name": "Linda"}))
    assert out["voice"] == "patrick" and out["stability"] == 0.3 and out["similarity"] == 0.9
    out = asyncio.run(agents_api.apply_saved({"voice": "nick"}))
    assert out["voice"] == "nick"


def test_apply_saved_never_blocks_a_call(monkeypatch):
    async def broken():
        raise RuntimeError("db down")
    monkeypatch.setattr(agents_api, "saved_settings", broken)
    assert asyncio.run(agents_api.apply_saved({"voice": ""})) == {"voice": ""}


def test_session_reads_voice_settings_from_vars():
    from app.voice_agent.session import CallSession, Lead
    s = CallSession(Lead(to="+15555550100", vars={"stability": 0.25, "similarity": 0.6, "voice": "patrick"}))
    assert s.tts.stability == 0.25 and s.tts.similarity == 0.6 and s.tts.voice == "nrpkgNCrVFdOm3K0SqBQ"
    s2 = CallSession(Lead(to="+15555550100", vars={"stability": "junk"}))
    assert s2.tts.stability == 0.45


def test_phone_line_halves_the_rate():
    pcm16 = b"".join(int(8000 * math.sin(i / 5)).to_bytes(2, "little", signed=True) for i in range(1600))
    out = agents_api.phone_line(pcm16)
    assert len(out) == 1600     # 800 samples at 8 kHz, 2 bytes each


def test_voice_check():
    assert agents_api._check_voice("Nick") == "nick"
    assert agents_api._check_voice("nrpkgNCrVFdOm3K0SqBQ") == "nrpkgNCrVFdOm3K0SqBQ"
    with pytest.raises(Exception):
        agents_api._check_voice("bland")
    with pytest.raises(Exception):
        agents_api._check_voice("../etc")
