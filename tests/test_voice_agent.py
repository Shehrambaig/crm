"""Offline tests for our own voice agent (no network, no API spend)."""
from __future__ import annotations

import asyncio
import base64
import os
import time

import pytest

os.environ.setdefault("ELEVENLABS_API_KEY", "test")

from app.voice_agent import g711, session as S  # noqa: E402
from app.voice_agent.playout import Playout  # noqa: E402


def test_g711_matches_reference():
    audioop = pytest.importorskip("audioop")
    data = bytes(range(256)) * 2
    lin = g711.ulaw_to_pcm(data)
    assert lin.tobytes() == audioop.ulaw2lin(data, 2)
    assert g711.pcm_to_ulaw(lin) == audioop.lin2ulaw(lin.tobytes(), 2)


def test_mix_never_clips_out_of_range():
    loud = bytes([0x80]) * 160  # max negative
    out = g711.mix_ulaw(loud, loud)
    assert len(out) == 160


@pytest.mark.parametrize("buf,first,expect", [
    ("Gotcha, so how many bedrooms is it? And", True, "Gotcha, so how many bedrooms is it?"),  # 'Gotcha,' < 4 words
    ("Oh okay, that makes sense, and who's living there? More", True, "Oh okay, that makes sense,"),
    ("So about $150,000 all in. Next", False, "So about $150,000 all in."),
    ("Is it on Maple St. or Oak? Yes", False, "Is it on Maple St. or Oak?"),
    ("no boundary yet", False, ""),
])
def test_chunk_point(buf, first, expect):
    cut = S._chunk_point(buf, first=first)
    assert buf[:cut] == expect


@pytest.mark.parametrize("q,yn", [
    ("And is this the best number?", True),
    ("So all together about 150. Is that right?", True),
    ("Okay, real quick, any big problems like leaks?", True),
    ("What made you reach out?", False),
    ("Okay, so it's been empty a while.", False),
])
def test_asked_yes_no(q, yn):
    assert S._asked_yes_no(q) is yn


def test_backchannel():
    assert S._is_backchannel("Mm-hmm.")
    assert S._is_backchannel("yeah okay")
    assert not S._is_backchannel("yeah but the roof leaks")
    assert not S._is_backchannel("")


def test_voicemail_and_screening_patterns():
    assert S.VOICEMAIL_RX.search("Please leave a message after the tone")
    assert S.VOICEMAIL_RX.search("The person you are calling is not available")
    assert not S.VOICEMAIL_RX.search("Hello?")
    assert S.SCREENING_RX.search("Hi, who's calling and what is this regarding?")


def test_playout_marks_and_clear():
    async def run():
        sent = []

        async def send(o):
            sent.append(o)

        p = Playout(send, record=True)
        p.start("MZ1")
        p.enqueue(bytes([0x7F]) * 800, mark="a")  # 100 ms
        p.enqueue(bytes([0x7F]) * 8000, mark="b")  # 1 s
        await asyncio.sleep(0.25)
        marks_sent = [o["mark"]["name"] for o in sent if o["event"] == "mark"]
        assert marks_sent == ["a"]
        p.handle_mark("a")
        cut = await p.clear()
        assert "b" in cut and "a" in p.heard
        assert any(o["event"] == "clear" for o in sent)
        await asyncio.sleep(0.1)
        n_media = sum(1 for o in sent if o["event"] == "media")
        assert n_media >= 10  # the clock keeps sending ambience frames after clear
        await p.stop()
        frames = [base64.b64decode(o["media"]["payload"]) for o in sent if o["event"] == "media"]
        assert all(len(f) == 160 for f in frames)

    asyncio.run(run())


# --- turn-taking with fakes -------------------------------------------------------

class FakeBrain:
    def __init__(self, *a, **k):
        self.messages = []
        self.client = None

    async def prewarm(self):
        pass

    def add_user(self, t):
        self.messages.append({"role": "user", "content": t})

    def add_assistant(self, t, *a, **k):
        self.messages.append({"role": "assistant", "content": t})


def make_session(monkeypatch):
    monkeypatch.setattr(S, "Brain", FakeBrain)
    sess = S.CallSession(S.Lead(to="+1", vars={"seller_first_name": "Linda", "street": "Maple"}))
    sess.phase = "talk"
    ended = []

    async def fake_end_turn(text, cutin=False, floor=0.0):
        ended.append((text, cutin))
        sess._reset_turn()

    sess._end_turn = fake_end_turn
    return sess, ended


def test_confident_turn_ends_fast(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.partial, sess.p_turn = "It's about three bedrooms.", 0.95
        sess.last_speech = time.monotonic() - 0.3
        await sess._step()
        assert ended == [("It's about three bedrooms.", False)]
    asyncio.run(run())


def test_trailing_and_holds_the_turn(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.partial, sess.p_turn = "We bought it in 2004 and", 0.9
        sess.last_speech = time.monotonic() - 1.0
        await sess._step()
        assert ended == []
        sess.last_speech = time.monotonic() - 1.6
        await sess._step()
        assert ended
    asyncio.run(run())


def test_bare_yeah_after_statement_waits(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.last_sam_text = "Okay, so it's been sitting empty a while."
        sess.partial, sess.p_turn = "Yeah.", 0.9
        sess.last_speech = time.monotonic() - 0.4
        await sess._step()
        assert ended == []  # the ElevenAgents jump-in case
    asyncio.run(run())


def test_yeah_to_yes_no_question_is_a_turn(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.last_sam_text = "And is this the best number?"
        sess.partial, sess.p_turn = "Yeah.", 0.9
        sess.last_speech = time.monotonic() - 0.4
        await sess._step()
        assert ended == [("Yeah.", False)]
    asyncio.run(run())


def _rant_session(monkeypatch, verdict):
    sess, ended = make_session(monkeypatch)
    calls = []

    async def fake_judge(client, model, last_sam, text, timeout=4.0):
        calls.append(text)
        return verdict

    monkeypatch.setattr(S, "judge_monologue", fake_judge)
    return sess, ended, calls


def test_no_check_before_threshold(monkeypatch):
    async def run():
        sess, ended, calls = _rant_session(monkeypatch, {"interrupt": True, "sensitive": False})
        now = time.monotonic()
        sess.floor_start = now - (S.RANT_CHECK_SECS - 5)
        sess.partial, sess.p_turn, sess.last_speech = "and the yacht and Gucci", 0.1, now
        await sess._step()
        await asyncio.sleep(0.01)
        assert calls == [] and not sess._mono_armed_at
    asyncio.run(run())


def test_offtopic_rant_cut_in_after_check(monkeypatch):
    async def run():
        sess, ended, calls = _rant_session(monkeypatch, {"interrupt": True, "sensitive": False, "gist": "roof leaks"})
        now = time.monotonic()
        sess.floor_start = now - (S.RANT_CHECK_SECS + 1)
        sess.partial, sess.p_turn, sess.last_speech = "and then we went to Gucci and the yacht", 0.1, now
        await sess._step()
        await asyncio.sleep(0.01)  # let the check finish
        assert len(calls) == 1 and sess._mono_armed_at and ended == []
        sess.last_speech = time.monotonic() - 0.2  # micro-pause
        await sess._step()
        assert ended and ended[0][1] is True
    asyncio.run(run())


def test_on_topic_or_sensitive_rant_is_left_alone(monkeypatch):
    async def run():
        for verdict in ({"interrupt": False, "sensitive": False}, {"interrupt": True, "sensitive": True}, None):
            sess, ended, calls = _rant_session(monkeypatch, verdict)
            now = time.monotonic()
            sess.floor_start = now - 90
            sess.partial, sess.p_turn, sess.last_speech = "my mom passed and the house", 0.1, now
            await sess._step()
            await asyncio.sleep(0.01)
            await sess._step()  # no second check within 20 s
            assert len(calls) == 1 and not sess._mono_armed_at
    asyncio.run(run())


# --- code checklist ---------------------------------------------------------------
from app.voice_agent.checklist import Checklist, money  # noqa: E402


@pytest.mark.parametrize("v,n", [("about 150k", 150_000), ("$150,000", 150_000), ("1.2 million", 1_200_000),
                                 ("90 grand", 90_000), ("6M", 6_000_000), ("none", None)])
def test_money(v, n):
    assert money(v) == n


def test_checklist_order_and_applicability():
    c = Checklist()
    assert c.missing()[0] == "email"
    c.record({"occupancy": "owner lives there", "total_owed": "150k", "mortgage_status": "current"})
    m = c.missing()
    assert "last_inside" not in m and "months_behind" not in m and "sale_date" not in m
    c.record({"mortgage_status": "behind", "months_behind": "4"})
    assert {"past_due", "sale_date"} <= set(c.missing())
    c2 = Checklist()
    c2.record({"total_owed": "none, paid off"})
    assert "mortgage_status" not in c2.missing()


def test_checklist_contradictions_from_oscar_call():
    c = Checklist()
    c.record({"total_owed": "150k", "other_liens": "6 million lien, inside the total",
              "condition_1_10": "10", "big_problems": "foundation gone, mold, fire", "asking_price": "6 million"})
    bad = " ".join(c.contradictions())
    assert "lien" in bad and "rated it a 10" in bad and "implausible" in bad
    assert not c.ready_for_passoff()
    assert "Not ready" in c.note()


def test_record_answers_feeds_checklist_and_passoff_outcome(monkeypatch):
    async def run():
        sess, _ = make_session(monkeypatch)
        sess.checklist.record({"email": "a@b.com"})
        res = S.TurnResult(text="Gotcha.", tools=[("t1", "record_answers", {"condition_1_10": "6"}),
                                                    ("t2", "end_call", {"outcome": "pass_off", "reason": "x"})])
        assert sess.checklist.slots["email"] == "a@b.com"
        # emulate the tail of _reply
        for _, n, inp in res.tools:
            if n == "record_answers":
                sess.checklist.record(inp)
        assert sess.checklist.slots["condition_1_10"] == "6"
        assert "decision_maker" in sess.checklist.missing()
    asyncio.run(run())


class _FakeTTS:
    def __init__(self):
        self.said = []

    async def feed(self, t, flush=False):
        self.said.append(t)

    async def finish(self):
        pass

    async def cancel(self):
        pass

    async def audio(self):
        if False:
            yield b""


class _FakePool:
    def __init__(self):
        self.all = []

    async def take(self):
        t = _FakeTTS()
        self.all.append(t)
        return t


class _StubPlayout:
    speaking = False
    heard = set()

    def enqueue(self, *a, **k):
        pass


def test_reply_saves_answers_then_speaks_if_tool_came_first(monkeypatch):
    """Sam calls record_answers with no text -> code saves it and asks for the spoken line."""
    async def run():
        sess, _ = make_session(monkeypatch)
        sess._end_turn = S.CallSession._end_turn.__get__(sess)
        sess.tts, sess.playout = _FakePool(), _StubPlayout()
        script = [
            ("", [("t1", "record_answers", {"condition_1_10": "6", "big_problems": "roof leak"})]),
            ("Gotcha, so the roof's the big one. Anything updated lately?", []),
        ]
        notes = []

        async def stream_reply(pending, note, res):
            notes.append(note)
            text, tools = script.pop(0)
            res.tools.extend(tools)
            for w in text.split(" "):
                res.text += w + " "
                yield w + " "

        sess.brain.stream_reply = stream_reply
        sess.brain.add_assistant = lambda *a, **k: None
        await sess._reply(None, "")
        assert sess.checklist.slots == {"condition_1_10": "6", "big_problems": "roof leak"}
        assert "Anything updated lately?" in "".join(sess.tts.all[-1].said)
        assert "condition_1_10=6" in notes[1]  # second pass already sees the saved answer
        assert not script

    asyncio.run(run())


def test_end_call_passoff_records_checklist_gaps(monkeypatch):
    async def run():
        sess, _ = make_session(monkeypatch)
        sess.tts, sess.playout = _FakePool(), _StubPlayout()
        shut = []

        async def fake_shutdown(why):
            shut.append(why)

        sess._shutdown = fake_shutdown

        async def stream_reply(pending, note, res):
            res.tools.append(("t9", "end_call", {"outcome": "pass_off", "reason": "motivated"}))
            res.text = "Perfect, one sec while I bring them in."
            yield res.text

        sess.brain.stream_reply = stream_reply
        await sess._reply(None, "")
        assert shut == ["end_call"]
        assert sess.outcome["outcome"] == "pass_off" and "email" in sess.outcome["checklist_missing"]

    asyncio.run(run())
