"""Offline tests for our own voice agent (no network, no API spend)."""
from __future__ import annotations
import os as _os
_os.environ.setdefault("VOICE_AGENT_SCRIPT", "sam")   # these tests were written for Sam's path; Jake's tests name "script": "jake"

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
    monkeypatch.setattr(S.judge, "enabled", lambda: False)   # tests never call the OpenAI shadow judge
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
        sess.last_speech = time.monotonic() - (S.CONTINUATION_HOLD + 0.1)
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

    async def fake_judge(client, model, last_sam, text, timeout=4.0, **kw):
        calls.append(text)
        return verdict

    monkeypatch.setattr(S, "judge_monologue", fake_judge)
    return sess, ended, calls


def test_no_check_before_threshold(monkeypatch):
    async def run():
        sess, ended, calls = _rant_session(monkeypatch, {"interrupt": True, "sensitive": False})
        now = time.monotonic()
        sess.floor_start = now - (S.RANT_FIRST_SECS - 5)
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
        if self.fail_feed:
            raise ConnectionError("voice socket is closed")
        self.said.append(t)

    async def finish(self):
        pass

    async def cancel(self):
        pass

    silent = False
    fail_feed = False

    async def audio(self):
        if not self.silent and self.said:
            yield b"\x00\x00" * 640  # 40 ms of pcm_16000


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

    def __init__(self):
        self.queued = []

    def enqueue(self, audio, mark=None, stream=False):
        self.queued.append(mark)

    def end_stream(self):
        pass

    async def fade_out(self):
        pass

    async def clear(self):
        return []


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
        # the model said pass_off, but fields are missing: code records it as blocked
        assert sess.outcome["outcome"] == "pass_off_blocked" and sess.outcome["model_outcome"] == "pass_off"
        assert "email" in sess.outcome["checklist_missing"]

    asyncio.run(run())


# --- regressions from the pre-launch review ----------------------------------------

class _EchoSTT:
    """Like real Scribe: a manual commit comes back as committed_transcript."""
    def __init__(self, sess):
        self.sess, self.text = sess, ""

    async def commit(self):
        t = self.text
        asyncio.get_running_loop().call_later(0.01, lambda: self.sess._on_commit(t))


def test_commit_echo_does_not_replay_the_turn(monkeypatch):
    async def run():
        sess, _ = make_session(monkeypatch)
        sess._end_turn = S.CallSession._end_turn.__get__(sess)
        replies = []

        async def fake_reply(spec, note_extra):
            replies.append(1)

        sess._reply = fake_reply
        sess.stt = _EchoSTT(sess)
        sess.stt.text = "I owe about one fifty on it."
        sess._on_partial(sess.stt.text, 0.95)
        await sess._end_turn(sess.stt.text)
        await asyncio.sleep(0.05)          # the echo arrives
        assert sess._turn_text() == ""     # ...and is not a new turn
        sess._on_partial("And the roof leaks", 0.2)   # real new speech after the echo is heard
        assert sess._turn_text() == "And the roof leaks"
        await asyncio.sleep(0)
        assert replies == [1]
    asyncio.run(run())


def _reply_session(monkeypatch):
    sess, _ = make_session(monkeypatch)
    sess.tts, sess.playout = _FakePool(), _StubPlayout()
    sess.pre["recover"] = b"\xff" * 160
    said = []
    sess.brain.add_assistant = lambda text, tools=None: said.append(text)
    return sess, said


def test_llm_error_plays_recovery_line_not_dead_air(monkeypatch):
    async def run():
        sess, said = _reply_session(monkeypatch)

        async def stream_reply(pending, note, res):
            raise RuntimeError("529 overloaded")
            yield ""  # pragma: no cover

        sess.brain.stream_reply = stream_reply
        await sess._reply(None, "")
        assert said == [S.RECOVER_TEXT] and sess.playout.queued[-1].startswith("fx")
        assert sess.idle_since > 0
    asyncio.run(run())


def test_dead_voice_socket_plays_recovery_line(monkeypatch):
    async def run():
        sess, said = _reply_session(monkeypatch)
        _FakeTTS.fail_feed = True
        try:
            async def stream_reply(pending, note, res):
                res.text = "Gotcha. And who's on the title?"
                yield res.text

            sess.brain.stream_reply = stream_reply
            await sess._reply(None, "")
        finally:
            _FakeTTS.fail_feed = False
        assert said == [S.RECOVER_TEXT]   # the unspoken line is NOT stored as said
    asyncio.run(run())


def test_silent_voice_reply_is_not_stored_as_spoken(monkeypatch):
    async def run():
        sess, said = _reply_session(monkeypatch)
        _FakeTTS.silent = True
        try:
            async def stream_reply(pending, note, res):
                res.text = "Gotcha. And who's on the title?"
                yield res.text

            sess.brain.stream_reply = stream_reply
            await sess._reply(None, "")
        finally:
            _FakeTTS.silent = False
        assert said == [S.RECOVER_TEXT]
    asyncio.run(run())


def test_refusal_never_runs_tools_and_recovers(monkeypatch):
    async def run():
        sess, said = _reply_session(monkeypatch)

        async def stream_reply(pending, note, res):
            res.text = "I can't"
            res.stop_reason = "refusal"
            yield res.text

        sess.brain.stream_reply = stream_reply
        await sess._reply(None, "")
        assert said == [S.RECOVER_TEXT] and not sess.outcome
    asyncio.run(run())


def test_three_failures_end_the_call(monkeypatch):
    async def run():
        sess, _ = _reply_session(monkeypatch)
        shut = []

        async def fake_shutdown(why):
            shut.append(why)
            sess.ended.set()

        sess._shutdown = fake_shutdown

        async def stream_reply(pending, note, res):
            raise RuntimeError("down")
            yield ""  # pragma: no cover

        sess.brain.stream_reply = stream_reply
        for _ in range(4):
            await sess._reply(None, "")
        assert shut == ["error"]
    asyncio.run(run())


def test_voicemail_tool_shutdown_from_inside_the_reply(monkeypatch):
    """_shutdown used to cancel the reply task it was running in, leaking the sockets."""
    async def run():
        sess, _ = _reply_session(monkeypatch)
        closed = []

        class _T:
            async def close(self):
                closed.append("tts")

        async def stream_reply(pending, note, res):
            res.tools.append(("t1", "voicemail_detected", {"kind": "voicemail"}))
            return
            yield ""  # pragma: no cover

        sess.brain.stream_reply = stream_reply
        sess.playout = None
        pool = sess.tts
        pool.close = _T().close
        sess.reply_task = asyncio.create_task(sess._reply(None, ""))
        await sess.reply_task
        assert sess.ended.is_set() and closed == ["tts"] and sess.outcome["outcome"] == "voicemail"
    asyncio.run(run())


def test_answers_survive_a_barge_in_during_playback(monkeypatch):
    async def run():
        sess, _ = _reply_session(monkeypatch)
        sess.playout.speaking = True   # audio still playing when the seller cuts in

        async def stream_reply(pending, note, res):
            res.text = "Gotcha, a six."
            res.tools.append(("t1", "record_answers", {"condition_1_10": "6"}))
            yield res.text

        sess.brain.stream_reply = stream_reply
        task = asyncio.create_task(sess._reply(None, ""))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert sess.checklist.slots == {"condition_1_10": "6"}
    asyncio.run(run())


def test_goodbye_cannot_be_interrupted(monkeypatch):
    async def run():
        sess, _ = _reply_session(monkeypatch)
        sess.playout.speaking = True

        async def stream_reply(pending, note, res):
            res.text = "Take care now."
            res.tools.append(("t1", "end_call", {"outcome": "callback", "reason": "busy"}))
            yield res.text

        sess.brain.stream_reply = stream_reply
        task = asyncio.create_task(sess._reply(None, ""))
        await asyncio.sleep(0.1)
        assert sess.phase == "ending"      # _step ignores speech in this phase: no barge-in
        task.cancel()
    asyncio.run(run())


def test_pickup_click_does_not_disable_hello(monkeypatch):
    async def run():
        sess, _ = make_session(monkeypatch)
        played = []

        async def play(key):
            played.append(key)

        sess._play_fixed = play
        sess.phase = "waiting_hello"
        now = time.monotonic()
        sess.connected_at = now - 3.5
        sess.last_speech = now - 3.4       # a click right at pickup, then nothing
        await sess._step()
        assert played == ["hello"]
    asyncio.run(run())


def test_noisy_line_still_ends_the_turn(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.partial, sess.p_turn = "It needs a new roof", 0.3
        sess.last_speech = time.monotonic()            # a TV keeps the energy detector busy
        sess.text_changed_at = time.monotonic() - 3.2  # but the words stopped 3 s ago
        await sess._step()
        assert ended == [("It needs a new roof", False)]
    asyncio.run(run())


def test_silent_seller_gets_a_nudge_then_the_call_ends(monkeypatch):
    async def run():
        sess, _ = make_session(monkeypatch)
        nudged, shut = [], []

        async def fake_reply(spec, note_extra):
            nudged.append(sess.brain.messages[-1]["content"])

        async def fake_shutdown(why):
            shut.append(why)

        sess._reply, sess._shutdown = fake_reply, fake_shutdown
        for _ in range(4):
            sess.idle_since = time.monotonic() - 11
            await sess._step()
            await asyncio.sleep(0)
        assert len(nudged) == 3 and "silence for 10 seconds" in nudged[0]
        assert shut == ["no_response"]
    asyncio.run(run())


def test_bad_line_moves_are_counted_in_the_note(monkeypatch):
    async def run():
        sess, _ = _reply_session(monkeypatch)

        async def stream_reply(pending, note, res):
            res.text = "Hello?… sorry, you cut out on me. Is anyone living there?"
            yield res.text

        sess.brain.stream_reply = stream_reply
        await sess._reply(None, "")
        assert sess.badline_uses == 1 and "Bad-line moves used: 1 of 3" in sess._note()
    asyncio.run(run())


@pytest.mark.parametrize("greeting", [
    "Hi, you've reached Linda, I can't get to the phone right now",
    "Your call has been forwarded to an automatic voice message system",
    "Please leave a message after the tone",
])
def test_voicemail_greetings(greeting):
    assert S.VOICEMAIL_RX.search(greeting)


def test_checklist_review_cases():
    from app.voice_agent.checklist import Checklist, money
    assert money("150 to 160k") == 150_000
    assert money("3 months, about 4500") == 4500
    assert money("back taxes 2023, 8k") == 8000
    assert money("150", assume_k=True) == 150_000
    c = Checklist()
    c.record({"total_owed": "no idea, maybe 80k"})
    assert c.applies("mortgage_status")                      # "no idea" is not "no mortgage"
    c = Checklist()
    c.record({"mortgage_status": "current, never been behind"})
    assert not c.applies("months_behind")
    c = Checklist()
    c.record({"mortgage_status": "currently 3 months behind", "months_behind": "3"})
    assert c.contradictions() == []
    c = Checklist()
    c.record({"occupancy": "tenant, paying me"})
    assert c.applies("last_inside")
    c = Checklist()
    c.record({"condition_1_10": "9", "big_problems": "none, new roof in 2022"})
    assert c.contradictions() == []


def test_contradiction_asked_once_then_blocks_the_passoff():
    from app.voice_agent.checklist import Checklist
    c = Checklist()
    c.record({"condition_1_10": "10", "big_problems": "foundation gone, mold"})
    assert "Clarify gently" in c.note() and not c.blockers()
    c.turn_done()
    c.turn_done()                                            # seller repeated "still a ten"
    n = c.note()
    assert "Clarify gently" not in n and "NOT a pass-off" in n and c.blockers()


def test_no_room_and_declined_money_block_the_passoff():
    from app.voice_agent.checklist import Checklist
    c = Checklist()
    c.record({"total_owed": "200000", "asking_price": "180000"})
    assert any("no room" in b for b in c.blockers())
    c = Checklist()
    c.record({"total_owed": "declined"})
    assert c.blockers() and not c.ready_for_passoff()


def test_system_prompt_is_static_and_test_line_is_gated(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    from app.voice_agent import llm
    monkeypatch.setenv("VOICE_AGENT_INTERNAL_TEST", "0")
    a = llm.build_system({"seller_first_name": "Linda"})
    b = llm.build_system({"seller_first_name": "Oscar"})
    assert a[0]["text"] == b[0]["text"] and "{{" not in a[0]["text"]     # shared cache prefix
    assert "Linda" in a[1]["text"] and "INTERNAL TEST MODE" not in a[0]["text"] + a[1]["text"]
    monkeypatch.delenv("VOICE_AGENT_INTERNAL_TEST", raising=False)   # default in this test build: on
    assert "INTERNAL TEST MODE" in llm.build_system({})[1]["text"]


def test_allowlist_is_strict_us_only(monkeypatch):
    from app.voice_agent import routes as R
    monkeypatch.setenv("VOICE_AGENT_TEST_NUMBERS", "+12025550143, (202) 555-0178")
    assert R._allowlist() == {"+12025550143", "+12025550178"}
    assert R._us_e164("202-555-0143") == "+12025550143"
    assert R._us_e164("+6591234567") is None          # 10 digits after a non-US plus: never "+1…"
    assert R._us_e164("+925550100000") is None
    assert R._us_e164("12025550143 x12") is None
    monkeypatch.setenv("VOICE_AGENT_TEST_NUMBERS", "")
    assert R._allowlist() == set()                     # unset = nobody can be called


def test_bogus_media_timestamp_does_not_allocate(monkeypatch):
    async def send(_):
        pass
    p = Playout(send)
    p.add_inbound(base64.b64encode(b"\xff" * 160).decode(), 10**12)
    assert len(p.rec_in) == 0


def test_recordings_are_never_deleted_by_default(monkeypatch, tmp_path):
    from app.voice_agent import routes as R
    old = tmp_path / "old.wav"
    old.write_bytes(b"x")
    os.utime(old, (1, 1))                      # decades old
    monkeypatch.setattr(R, "REC_DIR", tmp_path)
    monkeypatch.delenv("VOICE_AGENT_RETENTION_DAYS", raising=False)
    R._prune_recordings()
    assert old.exists()


def test_expressive_mode_adds_audio_tag_rules(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    from app.voice_agent import llm
    monkeypatch.delenv("VOICE_AGENT_EXPRESSIVE", raising=False)
    assert "expressive mode" not in llm.build_system({})[0]["text"]   # steady voice by default
    assert S.CallSession._voice_text("[concerned] I'm sorry to hear that.") == "I'm sorry to hear that."
    monkeypatch.setenv("VOICE_AGENT_EXPRESSIVE", "1")
    assert "[concerned]" in llm.build_system({})[0]["text"]
    assert S.CallSession._voice_text("[concerned] I'm sorry.") == "[concerned] I'm sorry."


def test_late_partial_does_not_restart_the_silence_timer(monkeypatch):
    """Scribe's last partial lands ~0.7 s after the seller's last word: it must not count as speech 'now'."""
    sess, _ = make_session(monkeypatch)
    sess.last_speech = time.monotonic() - 0.9
    sess._on_partial("We owe about ninety.", 0.9)
    assert time.monotonic() - sess.last_speech >= S.PARTIAL_LAG - 0.05


def test_commit_echo_corrects_a_turn_that_ended_early(monkeypatch):
    sess, _ = make_session(monkeypatch)
    sess.brain.messages = [{"role": "user", "content": "We owe about ninety"}]
    sess._sent_partial = sess._sent_turn = "We owe about ninety"
    sess._expect_commits, sess._expect_until = 1, time.monotonic() + 1
    sess._on_commit("We owe about ninety thousand.")
    assert sess.brain.messages[-1]["content"] == "We owe about ninety thousand."


# ---- fixes from the first real call (2026-12-15) ----

def test_commit_is_skipped_without_enough_new_audio():
    """Scribe closes the session on a commit with under 0.3 s of uncommitted audio."""
    from app.voice_agent import stt as STT

    class WS:
        def __init__(self): self.sent = []
        async def send(self, m): self.sent.append(m)

    async def run():
        st = STT.ScribeStream(lambda *a: None, lambda *a: None)
        st._ws = WS()
        assert await st.commit() is False and st._ws.sent == []
        await st.send_audio(b"\xff" * STT.MIN_COMMIT_BYTES)
        assert await st.commit() is True
        assert await st.commit() is False  # a second commit straight after: skipped, not sent
        assert len(st._ws.sent) == 2
    asyncio.run(run())


def test_bare_filler_is_not_an_answer(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.partial, sess.p_turn = "Uh-", 0.9
        sess.last_speech = time.monotonic() - 1.8   # past the continuation hold
        sess.text_changed_at = time.monotonic() - 5
        await sess._step()
        assert ended == []
        sess.last_speech = time.monotonic() - (S.HARD_CAP + 0.1)
        await sess._step()
        assert ended == [("Uh-", False)]
    asyncio.run(run())


def test_cutin_holds_the_floor():
    assert S.CUTIN_HOLD >= 4.0 and S.NO_ANSWER_GIVEUP >= 30


def test_words_heard_under_sam_get_a_fresh_pause(monkeypatch):
    """'I had-' said while Sam was talking must not end the turn the instant he stops."""
    async def run():
        sess, ended = make_session(monkeypatch)
        sess._was_busy = True                       # Sam was speaking until this tick
        sess.partial, sess.p_turn = "Yeah, I had him.", 0.95
        sess.last_speech = time.monotonic() - 3.0   # heard mid-way through Sam's line
        await sess._step()
        assert ended == []
        sess.last_speech = time.monotonic() - 0.4
        await sess._step()
        assert ended == []                          # never on the fastest timer: it may be half an answer
        sess.last_speech = time.monotonic() - 0.9
        await sess._step()
        assert ended == [("Yeah, I had him.", False)]
    asyncio.run(run())


def test_unfinished_sentence_is_held(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.partial, sess.p_turn = "Yeah. I had him for like", 0.9
        sess.last_speech = time.monotonic() - 1.7
        sess.text_changed_at = time.monotonic() - 1.7
        await sess._step()
        assert ended == []
    asyncio.run(run())


def test_spelled_out_email_is_still_going(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.last_sam_text = "Real quick, what's a good email for you?"
        sess.partial, sess.p_turn = "Yeah. S-H-E-H-R-A-M.B-A-I-G.", 0.95
        sess.last_speech = time.monotonic() - 1.0
        sess.text_changed_at = time.monotonic() - 1.0
        await sess._step()
        assert ended == []
    asyncio.run(run())


def test_stray_letter_under_sam_is_not_a_turn(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)

        async def no_commit(): pass
        sess._commit_turn = no_commit
        sess._was_busy = True
        sess.partial, sess.p_turn = "S", 0.9
        sess.last_speech = time.monotonic() - 3.0
        await sess._step()
        assert ended == [] and sess._turn_text() == ""
    asyncio.run(run())


def test_alt_phone_is_optional():
    from app.voice_agent.checklist import Checklist
    c = Checklist({})
    assert "alt_phone" not in c.missing()


def test_words_folded_into_the_commit_become_a_new_turn(monkeypatch):
    """Call 3: '…and also' ended the turn; 'I've got a newborn' arrived inside its commit echo and
    was only patched into history, so Sam went silent for ten seconds."""
    sess, _ = make_session(monkeypatch)
    sess._sent_partial = sess._sent_turn = "Uh, couple of years. And also"
    sess.brain.messages.append({"role": "user", "content": sess._sent_turn})
    sess._fix_last_turn("Ah, couple of years, and also I've got a newborn.")
    assert sess._turn_text() == "I've got a newborn."
    assert sess.brain.messages[-1]["content"] == "Ah, couple of years, and also"


def test_notes_to_self_are_recognised():
    assert S.META_START_RX.search("The email sounds incomplete,")
    assert S._is_meta("The email sounds incomplete, with no domain given, so the script says to ask once more, lightly.")
    assert S.META_START_RX.search('"About an hour" is a strange answer,')
    assert S._is_meta('"About an hour" is a strange answer, so I\'ll check I heard it right before I move on.')
    assert S._is_meta('"Mm-hmm" was a bit unclear, so let me ask it simply.')
    for ok in ("Gotcha, and what comes after that, like gmail dot com or something else?",
               "[concerned] I'm so sorry, Linda… losing your dog on top of all that.",
               "Sure, it's S-H-E-H-R-A-M, then a dot, then B-A-I-G, at yahoo dot com."):
        assert not S.META_START_RX.search(ok) and not S._is_meta(ok)
    assert S._sentence_end("One thing. Two") == 10


def test_spelling_hold_only_for_an_email_being_given(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.last_sam_text = "So shehram dot beig at yahoo dot com, right?"
        sess.partial, sess.p_turn = "No, it's B-E-I-G.", 0.95
        sess.last_speech = time.monotonic() - 0.4
        sess.text_changed_at = time.monotonic() - 0.4
        await sess._step()
        assert ended == [("No, it's B-E-I-G.", False)]
    asyncio.run(run())


def test_respelled_number_is_not_new_speech(monkeypatch):
    sess, _ = make_session(monkeypatch)
    sess._sent_partial = sess._sent_turn = "Uh, like, uh, $12,000."
    sess.brain.messages.append({"role": "user", "content": sess._sent_turn})
    sess._fix_last_turn("Uh, like, uh, twelve thousand dollars.")
    assert sess._turn_text() == ""


def test_repeat_of_last_answer_under_sam_is_dropped(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)

        async def no_commit(): pass
        sess._commit_turn = no_commit
        sess._last_seller_words = S._words("Yeah. Nothing.")
        sess._was_busy = True
        sess.partial, sess.p_turn = "Nothing.", 0.9
        sess.last_speech = time.monotonic() - 3.0
        await sess._step()
        assert ended == [] and sess._turn_text() == ""
    asyncio.run(run())


def test_fresh_pause_is_not_cut_short_by_the_stall_rule(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess._was_busy = True
        sess.partial, sess.p_turn = "Hello there now", 0.3
        sess.last_speech = time.monotonic() - 4.0
        sess.text_changed_at = time.monotonic() - 4.0
        await sess._step()
        await sess._step()
        assert ended == []
    asyncio.run(run())


def test_lone_word_under_sam_is_never_a_turn(monkeypatch):
    async def run():
        for word, dropped in (("No.", True), ("Hello?", True), ("S-H-E-H", False), ("237", False)):
            sess, ended = make_session(monkeypatch)

            async def no_commit(): pass
            sess._commit_turn = no_commit
            sess._was_busy = True
            sess.partial, sess.p_turn = word, 0.9
            sess.last_speech = time.monotonic() - 3.0
            await sess._step()
            assert (sess._turn_text() == "") is dropped, word
    asyncio.run(run())


# --- local listening models: transcriber gate, pause-and-resume, Smart Turn -----------------

class FakePlayout:
    def __init__(self):
        self.speaking, self.paused, self.cleared = True, False, False
        self.ducked, self.faded = False, False
        self.last_voice_frame_at = 0.0

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused, self.ducked = False, False

    def duck(self):
        self.ducked = True

    def unduck(self):
        self.ducked = False

    async def fade_out(self):
        self.faded = True

    async def clear(self):
        self.cleared, self.paused, self.ducked = True, False, False
        return []


def test_playout_pause_holds_the_line_and_resume_continues():
    async def run():
        sent = []

        async def send(o):
            sent.append(o)

        p = Playout(send, record=False)
        p.start("MZ1")
        p.enqueue(bytes([0x7F]) * 8000, mark="a")  # 1 s
        await asyncio.sleep(0.1)
        p.pause()
        left = len(p.voice)
        n = len([o for o in sent if o["event"] == "media"])
        await asyncio.sleep(0.2)
        assert len(p.voice) == left and p.speaking          # nothing consumed, still "talking"
        assert len([o for o in sent if o["event"] == "media"]) > n   # the line stays alive
        assert not [o for o in sent if o["event"] == "mark"]         # the mark is not fired early
        p.resume()
        await asyncio.sleep(0.15)
        assert len(p.voice) < left
        await p.stop()
    asyncio.run(run())


def test_ears_models_load_and_silence_is_not_speech():
    from app.voice_agent import ears
    vad_cls, st = ears.load()
    if vad_cls is None:
        pytest.skip("onnxruntime not installed")
    v = vad_cls()
    probs = []
    for _ in range(50):
        probs += v.feed(bytes([0xFF]) * 160)
    assert probs and max(probs) < S.VAD_ON   # (Silero is not near 0 on pure digital silence; it stays under the bar)
    assert ears.whisper_features(ears.upsample_8k_to_16k(ears.ulaw_to_float(bytes([0xFF]) * 8000))).shape == (1, 80, 800)
    assert st is None or 0.0 <= st.complete_prob(bytes([0xFF]) * 16000) <= 1.0


def test_transcriber_gets_silence_under_sam_until_a_voice_is_heard(monkeypatch):
    sess, _ = make_session(monkeypatch)
    sess.svad = object()            # "the detector is running"; state is set by hand below
    sess.playout = FakePlayout()
    noise = bytes([0x55]) * 160
    out = [sess._gate(noise) for _ in range(5)]
    assert all(o == bytes([0xFF]) * 160 for o in out)       # faint sound under Sam never reaches Scribe
    sess.vad_speech = True                                   # a real voice
    first = sess._gate(noise)
    assert first == noise * 6                                # the held-back onset, then the live frame
    assert sess._gate(noise) == noise
    sess.vad_speech = False
    sess.playout.speaking = False                            # Sam is not talking: everything passes
    assert sess._gate(noise) == noise


def test_voice_under_sam_pauses_him_and_no_words_resumes(monkeypatch):
    sess, _ = make_session(monkeypatch)
    sess.svad = object()
    sess.playout = FakePlayout()
    t0 = time.monotonic()                                     # the seller's voice starts here
    sess.reply_started = t0 - 2.0
    sess.vad_speech, sess.speech_onset = True, t0

    def at(secs, text=""):
        sess.vad_last = t0 + secs if sess.vad_speech else sess.vad_last
        sess._check_pause(t0 + secs, text)

    at(0.2)
    assert not sess.playout.ducked and not sess.playout.paused   # 0.2 s of sound is not enough
    at(0.45)
    assert sess.playout.ducked and not sess.playout.paused and sess.events[-1]["kind"] == "ducked"   # quieter, still talking
    at(0.55)
    assert not sess.playout.paused                            # about half a second of voice: he talks on
    at(0.65)
    assert sess.playout.paused and sess.events[-1]["kind"] == "paused"   # call 47: he gives way after 0.6 s, not 1.0
    at(1.05)
    assert sess.playout.paused and sess.events[-1]["kind"] == "paused"   # the voice kept going and no words yet: hold
    sess.vad_speech = False                                   # the voice stops at 1.05
    at(1.35)
    assert sess.playout.paused                                # still waiting to see if words arrive
    at(1.85)
    assert not sess.playout.paused and not sess.playout.ducked and sess.events[-1]["why"] == "no_words"
    sess.vad_speech = True                                    # the same burst of voice carries on
    at(1.9)
    assert not sess.playout.paused and not sess.playout.ducked   # one give-way per burst: no flicker
    sess.speech_onset = t0 + 2.5                              # a new burst
    at(2.95)
    assert sess.playout.ducked and not sess.playout.paused


def test_a_short_sound_under_sam_never_stops_him(monkeypatch):
    """Call 40: "Mm-hmm" paused Sam for 0.6 s. Now he gets quieter, keeps talking, and comes back."""
    sess, _ = make_session(monkeypatch)
    sess.svad = object()
    sess.playout = FakePlayout()
    now = time.monotonic()
    sess.reply_started = now - 2.0
    sess.vad_speech, sess.speech_onset, sess.vad_last = True, now - 0.45, now
    sess._check_pause(now, "")
    assert sess.playout.ducked and not sess.playout.paused
    sess.vad_speech, sess.vad_last = False, now - 0.4          # the sound is over
    sess._check_pause(now, "Mm-hmm.")
    assert not sess.playout.ducked and not sess.playout.paused
    assert sess.events[-1]["kind"] == "talked_through" and sess.events[-1]["why"] == "listening"
    assert not [e for e in sess.events if e["kind"] == "paused"]
    # a long "yeah, yeah, right" is still only listening: quiet, never held
    sess.vad_speech, sess.speech_onset, sess.vad_last = True, now - 0.45, now
    sess._pause_onset = 0.0
    sess._check_pause(now, "")
    sess.speech_onset = now - 1.6
    sess._check_pause(now, "Yeah, yeah. Right.")
    assert sess.playout.ducked and not sess.playout.paused


def test_a_courtesy_over_sam_does_not_cancel_his_line(monkeypatch):
    """Call 40: "You're welcome." cancelled the line Sam had just started and he began it again."""
    async def run():
        sess, _ = make_session(monkeypatch)
        sess.svad = object()
        sess.playout = FakePlayout()
        now = time.monotonic()
        sess.reply_started = now - 2.0
        sess.reply_text = "From what you've told me, this looks like something we may be able to help with."
        sess.vad_speech, sess.speech_onset, sess.vad_last = True, now - 0.7, now
        for said in ("You're welcome.", "Uh, you're welcome.", "No problem.", "Yeah, sounds good.", "Thank you."):
            await sess._check_barge_in(now, said)
            assert not sess.playout.cleared, said
        assert not [e for e in sess.events if e["kind"] == "barge_in"]
        assert S._is_courtesy("Uh, you're welcome.") and not S._is_courtesy("Sounds good.") and not S._is_courtesy("No.")
        await sess._check_barge_in(now, "Wait, who is Mike?")
        assert sess.playout.cleared and sess.playout.faded      # a real interruption: he trails off, then stops
    asyncio.run(run())


def test_a_cut_off_line_is_picked_up_where_it_stopped():
    full = ("[neutral] Okay, cool… So listen, Erikson, this first part is pretty basic. I just want to find out a little "
            "about the house and what's going on with it, to see if we can help. Is that okay?")
    cut = S._cut_split(full, "[neutral] Okay, cool… So listen, Erikson, this first part is pretty basic. I just want to")
    assert cut["heard"].endswith("pretty basic.") and cut["rest"].startswith("I just want to find out")   # the cut sentence is said whole
    cut2 = S._cut_split(full, full[:full.index("to see if")])
    assert cut2["rest"] == "Is that okay?"                    # most of a sentence was out: it is not said again
    assert S._cut_split("[calm] From what you've told me, this looks like something we may be able to help with.", "[calm] From what") is None
    assert S._cut_split(full, full) is None                   # nothing left to say
    assert S._continues(cut, "[neutral] I just want to find out a little about the house.") and not S._continues(cut, "Mike is our specialist.")


def test_the_cut_off_note_reaches_the_next_reply_and_the_pointer_counts_both_halves(monkeypatch):
    sess, _ = make_session(monkeypatch)
    assert "CUT OFF" not in sess._note()
    sess._cut_line = {"heard": "Okay, cool… So listen, this first part is pretty basic.", "rest": "I just want to find out a little about the house."}
    n = sess._note()
    assert "CUT OFF" in n and "I just want to find out a little about the house." in n and "pretty basic." in n
    assert "never say again" in n


def test_playout_gives_way_softly_and_picks_the_phrase_up_again():
    """A stop trails off (no frame goes from full level to nothing) and carrying on goes back to the
    last gap between words, so no word is lost or left half said."""
    import array
    import math

    def tone(ms, amp=9000):
        return g711.pcm_to_ulaw(array.array("h", [int(amp * math.sin(2 * math.pi * 300 * i / 8000)) for i in range(8 * ms)]))

    async def run():
        sent = []

        async def send(o):
            sent.append(o)

        p = Playout(send, record=False)
        p.bed = [bytes([0xFF]) * 160]                         # no line hiss: levels below are the voice alone
        p.start("MZ1")
        word, gap = tone(300), bytes([0xFF]) * 160 * 3
        p.enqueue(word + gap + word + gap + word + gap + word, mark="end")
        await asyncio.sleep(0.50)                             # in the middle of the second word
        n0 = len([o for o in sent if o["event"] == "media"])
        p.pause()
        assert not p.paused                                   # mid-word: it trails off first
        await asyncio.sleep(0.4)
        assert p.paused
        frames = [base64.b64decode(o["media"]["payload"]) for o in sent if o["event"] == "media"]
        levels = [g711.rms_dbfs(f) for f in frames[n0:n0 + 12]]
        loud = [lv for lv in levels if lv > -60]
        assert loud and all(a >= b - 0.5 for a, b in zip(loud, loud[1:]))     # each frame quieter than the one before
        assert levels[-1] < -60                                # then silence: held
        left = len(p.voice)
        assert len(p._rewind) > 0 and not [o for o in sent if o["event"] == "mark"]
        p.resume()
        assert len(p.voice) == left + len(p._rewind or b"") or len(p.voice) > left   # what he was saying is queued again
        assert p.voice[:160] != bytes([0xFF]) * 160            # and it starts on the word, not on silence
        await asyncio.sleep(1.2)
        assert [o for o in sent if o["event"] == "mark"]       # the line is said to its end
        # quieter while the seller may only be saying "mm-hmm", back to full afterwards
        p.enqueue(tone(1000), mark="b")
        await asyncio.sleep(0.1)
        p.duck()
        await asyncio.sleep(0.3)
        frames = [base64.b64decode(o["media"]["payload"]) for o in sent if o["event"] == "media"]
        quiet = g711.rms_dbfs(frames[-1])
        p.unduck()
        await asyncio.sleep(0.3)
        frames = [base64.b64decode(o["media"]["payload"]) for o in sent if o["event"] == "media"]
        assert 4.5 < g711.rms_dbfs(frames[-1]) - quiet < 7.5   # half level is about 6 dB down
        await p.stop()
    asyncio.run(run())


def test_money_and_dates_are_voiced_as_words_and_the_rest_is_left_alone(monkeypatch):
    from app.voice_agent.spoken import speakable
    assert speakable("So you owe about $187,400 on it, is that right?") == \
        "So you owe about one hundred eighty-seven thousand four hundred dollars on it, is that right?"
    assert speakable("$12,000.") == "twelve thousand dollars." and speakable("$185k") == "one hundred eighty-five thousand dollars"
    assert speakable("$1.2 million") == "one point two million dollars" and speakable("$0.50") == "fifty cents"
    assert speakable("The sale is set for 02/12/2027.") == "The sale is set for February twelfth, twenty twenty-seven."
    assert speakable("2027-02-12") == "February twelfth, twenty twenty-seven" and speakable("Feb. 12") == "February twelfth"
    assert speakable("on the 21st, right?") == "on the twenty-first, right?" and speakable("about 10% down") == "about ten percent down"
    assert speakable("1,400 sq ft") == "one thousand four hundred square feet"
    for same in ("call 988", "at 4:30 PM", "123 Oak Street", "(863) 349-3709", "1/2 acre", "24/7", "A 10 is brand new.",
                 "[speaking gently] I'm sorry.", "the twelfth of February", "2.5 baths", "in 2019"):
        assert speakable(same) == same, same
    sess, _ = make_session(monkeypatch)
    sess.expressive = False
    assert sess._voice_out("You said $200,000, right?", first=True) == "You said two hundred thousand dollars, right?"


def test_backchannel_while_held_resumes_and_real_word_stops_him(monkeypatch):
    async def run():
        sess, _ = make_session(monkeypatch)
        sess.svad = object()
        sess.playout = FakePlayout()
        now = time.monotonic()
        sess.reply_started = now - 2.0
        sess.playout.pause()
        sess._paused_at, sess.vad_last = now - 0.5, now - 0.35
        sess._check_pause(now, "Mm-hmm.")
        assert not sess.playout.paused and sess.events[-1]["why"] == "backchannel"
        sess.playout.pause()
        sess._paused_at = now - 0.5
        sess._check_pause(now, "Uh, you're welcome.")           # a courtesy is listening too
        assert not sess.playout.paused and sess.events[-1]["why"] == "backchannel"
        sess.playout.pause()
        sess._paused_at = now - 0.5
        sess.reply_text = "So how long have you owned the place?"
        await sess._check_barge_in(now, "Wait.")
        assert sess.playout.cleared and sess.events[-1]["kind"] == "barge_in" and not sess._paused_at
    asyncio.run(run())


def test_cut_in_line_is_never_paused(monkeypatch):
    sess, _ = make_session(monkeypatch)
    sess.svad = object()
    sess.playout = FakePlayout()
    now = time.monotonic()
    sess.reply_started = now - 2.0
    sess.barge_hold_until = now + 5.0                         # the rant cut-in keeps the floor
    sess.vad_speech, sess.speech_onset, sess.vad_last = True, now - 1.0, now
    sess._check_pause(now, "")
    assert not sess.playout.paused


def test_smart_turn_shortens_a_finished_turn_and_holds_an_unfinished_one(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.smart_turn = object()
        now = time.monotonic()
        sess.vad_last = sess._st_key = now - 0.65
        sess._st_p = 0.95                                     # the voice says "finished"
        sess._turn_voice_ms = 600                             # ...about a voice heard this turn
        sess.partial, sess.p_turn = "It's about three bedrooms.", 0.1   # Scribe alone would wait 1.2 s
        sess.last_speech = now - 0.65
        await sess._step()
        assert ended == [("It's about three bedrooms.", False)]

        sess, ended = make_session(monkeypatch)
        sess.smart_turn = object()
        now = time.monotonic()
        sess.vad_last = sess._st_key = now - 0.5
        sess._st_p = 0.05                                     # the voice says "more coming"
        sess._turn_voice_ms = 600
        sess.partial, sess.p_turn = "It's like around two hundred.", 0.95   # Scribe alone would end at 0.2 s
        sess.last_speech = now - 0.5
        await sess._step()
        assert ended == []
        sess.last_speech = time.monotonic() - (S.ST_HOLD + 0.1)
        await sess._step()
        assert ended
    asyncio.run(run())


def test_lone_word_under_sam_is_kept_when_a_voice_was_really_heard(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.svad = object()
        sess._was_busy = True
        sess._under_sam_voice = 0.3                           # the detector heard a real "No." over Sam
        sess.partial, sess.p_turn = "No.", 0.9
        sess.last_speech = time.monotonic() - 1.0
        await sess._step()
        assert sess._turn_text() == "No."                     # kept, with a fresh pause
    asyncio.run(run())


def test_call6_notes_to_self_are_caught():
    for line in ("The last words look like an unfinished sentence, so I'll give them a beat.",
                 "Qualified: foreclosure sale set, owner on title, real reason, and room between what's owed and the price."):
        assert S.META_START_RX.search(line) and S._is_meta(line), line
    for line in ("Qualified buyers usually close in two weeks.", "That number works, thanks.", "Mm-hm."):
        assert not S._is_meta(line), line


def test_late_word_correction_restarts_a_reply_nobody_has_heard(monkeypatch):
    """Call 6: the turn ended on 'That is a curious'; the last word arrived as 'accurate.'"""
    async def run():
        sess, _ = make_session(monkeypatch)
        started = []

        async def fake_reply(spec, note_extra):
            started.append(sess.brain.messages[-1]["content"])
            await asyncio.sleep(5)

        sess._reply = fake_reply
        sess.brain.add_user("That is a curious")
        sess._sent_partial = sess._sent_turn = "That is a curious"
        sess.reply_task = first = asyncio.create_task(sess._reply(None, ""))
        await asyncio.sleep(0)
        sess._fix_last_turn("That is accurate.")
        await asyncio.sleep(0.01)
        assert first.cancelled() and started == ["That is a curious", "That is accurate."]
        assert sess.events[-1]["kind"] == "reply_restarted"

        # a filler-only difference, or a reply already being heard, is left alone
        sess._sent_partial = sess._sent_turn = "Right. This is a ten."
        sess.brain.add_user("Right. This is a ten.")
        cur = sess.reply_task
        sess._fix_last_turn("Uh, this is a ten.")
        assert sess.reply_task is cur
        sess._reply_has_audio = True
        sess._sent_partial = sess._sent_turn = "It's 100, 10"
        sess.brain.add_user("It's 100, 10")
        sess._fix_last_turn("It's 100, 100K.")
        assert sess.reply_task is cur
        cur.cancel()
    asyncio.run(run())


class FakeSTT:
    def __init__(self, ok=True):
        self.commits, self.ok = 0, ok

    async def commit(self):
        self.commits += 1
        return self.ok


def test_early_finalise_flushes_once_per_pause_and_the_turn_waits_for_it(monkeypatch):
    async def run():
        monkeypatch.setattr(S, "FLUSH_ON", True)   # the early finalise is opt-in since call 7
        sess, ended = make_session(monkeypatch)
        sess.svad, sess.stt = object(), FakeSTT()
        now = time.monotonic()
        sess.vad_last = sess.last_speech = now - 0.1
        sess.partial, sess.p_turn = "That is a curious", 0.95
        await sess._step()
        assert sess.stt.commits == 0                        # voice stopped only 0.1 s ago
        sess.vad_last = sess.last_speech = time.monotonic() - 0.5
        await sess._step()
        assert sess.stt.commits == 1 and ended == []        # asked for the final words; the turn waits
        await sess._step()
        assert sess.stt.commits == 1                        # once per pause
        sess._on_commit("That is accurate.")                # the final words arrive
        assert sess._turn_text() == "That is accurate." and not sess._flush_wait_until
        sess.last_speech = time.monotonic() - 0.9
        await sess._step()
        assert ended == [("That is accurate.", False)]
    asyncio.run(run())


def test_turn_does_not_wait_forever_for_a_flush_and_silence_is_not_committed_again(monkeypatch):
    async def run():
        monkeypatch.setattr(S, "FLUSH_ON", True)   # the early finalise is opt-in since call 7
        sess, ended = make_session(monkeypatch)
        sess.svad, sess.stt = object(), FakeSTT()
        sess.vad_last = sess.last_speech = time.monotonic() - 1.5
        sess.seg_committed, sess.p_turn = ["It's about three bedrooms."], 0.95
        sess._flush_key = sess.vad_last
        sess._flush_wait_until = time.monotonic() - 0.1     # the answer never came: decide without it
        await sess._step()
        assert ended == [("It's about three bedrooms.", False)]
        await S.CallSession._commit_turn(sess)              # the real end-of-turn commit
        assert sess.stt.commits == 0                        # nothing new was said: no commit of silence
    asyncio.run(run())


def test_shadow_judge_is_logged_and_never_changes_the_turn(monkeypatch):
    async def run():
        from app.voice_agent import judge
        sess, ended = make_session(monkeypatch)
        asked = []

        async def fake_ask(sam, seller, questions, extra=""):
            asked.append((seller, list(questions)))
            return {"finished": 0.03, "ms": 180}            # the judge disagrees with Sam's own rules

        monkeypatch.setattr(judge, "ask", fake_ask)
        monkeypatch.setattr(judge, "enabled", lambda: True)
        sess.partial, sess.p_turn = "That is accurate.", 0.95
        sess.text_changed_at = time.monotonic() - 0.2
        sess.last_speech = time.monotonic() - 0.05
        await sess._step()
        await sess._step()                                   # one question per version of the words
        await asyncio.sleep(0.01)
        assert asked == [("That is accurate.", ["finished"])]
        ev = [e for e in sess.events if e["kind"] == "judge"][0]
        assert ev["about"] == "turn" and ev["finished"] == 0.03
        sess.last_speech = time.monotonic() - 0.9
        await sess._step()
        assert ended == [("That is accurate.", False)]       # Sam's decision is untouched
    asyncio.run(run())


def test_shadow_judge_off_without_a_key(monkeypatch):
    from app.voice_agent import judge
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert not judge.enabled()
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("VOICE_AGENT_JUDGE_SHADOW", "0")
    assert not judge.enabled()


def test_words_before_sam_makes_a_sound_stay_in_the_turn(monkeypatch):
    """Call 7: "That's why." arrived while Sam's reply was still being written. It was dropped and
    nobody had the turn for 11 s."""
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.playout = FakePlayout()
        sess.playout.speaking = False                        # Sam has not made a sound yet

        async def never():
            await asyncio.sleep(30)

        sess.reply_task = asyncio.create_task(never())      # reply in flight, no audio yet
        sess._reply_has_audio = False
        sess.reply_started = time.monotonic() - 1.0
        sess._was_busy = True
        sess.partial = "So"
        await sess._check_barge_in(time.monotonic(), "So")
        assert not [e for e in sess.events if e["kind"] == "barge_in"]   # one opening word alone settles nothing (call 20: "So-")
        sess.partial = "That's why"
        await sess._check_barge_in(time.monotonic(), "That's why")       # they did go on: now it is their turn
        ev = [e for e in sess.events if e["kind"] == "barge_in"][0]
        assert ev["pre_audio"] is True and sess._was_busy is False and sess._unanswered_at
        sess.partial, sess.p_turn = "That's why.", 0.95
        sess.last_speech = time.monotonic() - 0.9
        await asyncio.sleep(0)
        await sess._step()
        assert ended == [("That's why.", False)]             # kept as the seller's turn, not dropped
        assert not [e for e in sess.events if e["kind"] == "under_sam_dropped"]
    asyncio.run(run())


def test_reply_cancelled_by_a_sound_that_came_to_nothing_is_answered_anyway(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        replies = []

        async def fake_reply(spec, note):
            replies.append(spec)

        sess._reply = fake_reply
        sess._unanswered_at = time.monotonic() - 2.0
        sess.last_speech = time.monotonic() - 2.0
        await sess._step()
        await asyncio.sleep(0)
        assert replies == [None] and not sess._unanswered_at
    asyncio.run(run())


def test_lone_word_under_sam_is_dropped_when_the_judge_says_it_is_no_interruption(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.svad = object()
        sess._was_busy, sess._under_sam_voice = True, 0.4   # a real sound was heard under Sam
        sess._interrupt_p[S._norm("Ugh.")] = 0.07
        sess.partial = "Ugh."
        sess.last_speech = time.monotonic() - 0.1
        await sess._step()
        ev = [e for e in sess.events if e["kind"] == "under_sam_dropped"]
        assert ev and ev[0]["why"] == "judge" and ended == []
        # the same sound with a judge verdict of "real interruption" is kept
        sess._was_busy, sess._under_sam_voice = True, 0.4
        sess._interrupt_p[S._norm("Wait.")] = 0.95
        sess.partial = "Wait."
        await sess._step()
        assert len([e for e in sess.events if e["kind"] == "under_sam_dropped"]) == 1
    asyncio.run(run())


def test_sam_follows_up_three_seconds_after_a_bare_listening_noise(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)
        replies = []

        async def fake_reply(spec, note):
            replies.append(spec)

        sess._reply = fake_reply
        sess._ack_only = True
        sess.idle_since = time.monotonic() - 3.2
        sess.last_speech = time.monotonic() - 3.2
        await sess._step()
        await asyncio.sleep(0)
        assert replies == [None] and not sess._ack_only
        assert "listening noise" in sess.brain.messages[-1]["content"]
    asyncio.run(run())


def test_early_finalise_waits_when_the_pause_looks_mid_sentence(monkeypatch):
    async def run():
        monkeypatch.setattr(S, "FLUSH_ON", True)   # the early finalise is opt-in since call 7
        sess, ended = make_session(monkeypatch)
        sess.svad, sess.stt, sess.smart_turn = object(), FakeSTT(), None
        sess.speech_onset = time.monotonic() - 2.0
        sess.vad_last = sess.last_speech = time.monotonic() - 0.5
        sess.partial, sess.p_turn = "There is termites and", 0.3
        await sess._step()
        assert sess.stt.commits == 0                          # "…and": more is coming, don't freeze the fragment
        sess.vad_last = sess.last_speech = time.monotonic() - 1.0
        await sess._step()
        assert sess.stt.commits == 1                          # still flushed before the turn can end
    asyncio.run(run())


def test_late_last_word_restarts_the_reply_even_when_it_is_a_listening_word(monkeypatch):
    async def run():
        sess, ended = make_session(monkeypatch)

        async def never():
            await asyncio.sleep(30)

        sess.reply_task = asyncio.create_task(never())
        sess._reply_has_audio = False
        sess._sent_partial = sess._sent_turn = "Yeah, that's"
        sess.brain.messages.append({"role": "user", "content": "Yeah, that's"})
        sess._fix_last_turn("Yeah, that's right.")
        assert [e for e in sess.events if e["kind"] == "reply_restarted"]
        sess.reply_task.cancel()
    asyncio.run(run())


def test_sanity_check_note_is_never_spoken():
    """Call 9: Sam said "Sanity check: she owes a hundred and thirty thousand…" aloud."""
    for line in ("Sanity check: she owes a hundred and thirty thousand, needs two hundred, and has had a few offers.",
                 "Nothing here looks like a dealbreaker.",
                 "She's declined the other-offers amount, which is fine to note and move past.",
                 'The audio just said "Your call has been forwarded," which is the sort of line a phone system plays.'):
        assert S._is_meta(line), line
    assert S.META_START_RX.search("Sanity check: she owes a hundred")
    assert S.META_START_RX.search('The audio just said "Your call has been forwarded,"')
    assert not S._is_meta("The line cut out for a second, can you say that again?")
    note = "I'll ask for the next one briefly, since he's impatient and wants Mike."
    assert S._is_meta(note) and S.META_START_RX.search(note)   # held from the first chunk, then dropped
    assert not S._is_meta("I'll ask Mike to call you tonight.")
    for ok in ("[neutral] No problem at all, that's fair.", "Just so I have it, was it a couple of offers, or more than that?",
               "She's on title too, got it. Is she okay with selling?", "Got it, so they had the roof checked last year."):
        assert not S._is_meta(ok), ok   # a line that starts "She…" is held to its sentence end, then spoken


# ---- Oscar's feedback on call 9 -------------------------------------------------------------
def test_scale_question_story_is_cut_in_early(monkeypatch):
    """Describing the house instead of giving the 1-10 number is cut in on at ~18 s, not 30."""
    async def run():
        sess, ended, calls = _rant_session(monkeypatch, {"interrupt": True, "sensitive": False, "reason": "scale", "gist": "carpet worn"})
        now = time.monotonic()
        sess.floor_start = now - (S.RANT_FIRST_SECS + 1)
        sess.partial, sess.p_turn, sess.last_speech = "well back in 2005 we redid the floors and", 0.1, now
        await sess._step()
        await asyncio.sleep(0.01)
        assert len(calls) == 1 and sess._mono_armed_at and sess.rant_reason == "scale"
    asyncio.run(run())


def test_plain_offtopic_waits_for_the_general_limit(monkeypatch):
    async def run():
        sess, ended, calls = _rant_session(monkeypatch, {"interrupt": True, "sensitive": False, "reason": "offtopic", "gist": ""})
        now = time.monotonic()
        sess.floor_start = now - (S.RANT_FIRST_SECS + 1)          # 19 s: checked, but too early for plain off-topic
        sess.partial, sess.p_turn, sess.last_speech = "and then my cousin went to New York and", 0.1, now
        await sess._step()
        await asyncio.sleep(0.01)
        assert len(calls) == 1 and not sess._mono_armed_at
    asyncio.run(run())


def test_recent_openers_are_listed_in_the_note(monkeypatch):
    sess, _ = make_session(monkeypatch)
    sess._openers = ["got it", "", "gotcha", "got it"]
    n = sess._note()
    assert '"got it"' in n and '"gotcha"' in n and n.count('"got it"') == 1
    assert S.ACK_RX.match("Got it, three months.").group(1).lower() == "got it"
    assert not S.ACK_RX.match("So the sale is set for January seventeenth.")


def test_bare_answers_are_counted():
    for bare in ("Yeah.", "Mm-hmm.", "No.", "Uh, yeah.", "Yes, sir.", "Okay."):
        ws = S._words(bare)
        assert ws and all(w.strip("-.…,'") in S.BARE_ANSWER for w in ws), (bare, ws)
    for real in ("About three.", "January 17th.", "I'm the owner.", "No, never filed."):
        ws = S._words(real)
        assert not all(w.strip("-.…,'") in S.BARE_ANSWER for w in ws), (real, ws)


def test_typing_clip_is_audible_and_short():
    from app.voice_agent import playout, g711
    c = playout.typing_clip()
    assert 8000 <= len(c) <= 24000
    loud = max(g711.rms_dbfs(c[i:i + 160]) for i in range(0, len(c) - 160, 160))
    assert -34 < loud < -10      # clearly audible on a phone line, still under Sam's voice


def test_company_name():
    from app.voice_agent.llm import build_system
    txt = " ".join(b.get("text", "") for b in build_system({}))
    assert "Auction-Proof" in txt and "360 Homes" not in txt


# ---- free-conversation mode -------------------------------------------------------------------
def test_free_mode_prompt_and_switch(monkeypatch):
    from app.voice_agent import llm
    monkeypatch.delenv("VOICE_AGENT_MODE", raising=False)
    assert "FREE CONVERSATION MODE" not in llm.build_system({})[0]["text"]
    free = llm.build_system({"mode": "free"})[0]["text"]
    assert "FREE CONVERSATION MODE" in free and "BACKGROUND ONLY" in free
    monkeypatch.setenv("VOICE_AGENT_MODE", "free")
    assert llm.free_mode({}) and not llm.free_mode({"mode": "script"})


def test_free_mode_checklist_needs_only_the_core():
    from app.voice_agent.checklist import Checklist
    c = Checklist({}, core_only=True)
    assert "email" not in c.missing() and "asking_price" in c.missing()
    c.record({"reached_out_why": "divorce", "timeline": "60 days", "decision_maker": "me and my ex", "condition_1_10": "6",
              "big_problems": "none", "total_owed": "90k", "mortgage_status": "current", "asking_price": "180k"})
    assert c.missing() == [] and c.ready_for_passoff()
    assert "email" in c.optional_missing() and "Nice to have" in c.note()
    strict = Checklist({})
    strict.record(dict(c.slots))
    assert "email" in strict.missing()


def test_free_mode_urgent_sale_note():
    from app.voice_agent.checklist import Checklist
    c = Checklist({}, core_only=True)
    c.record({"mortgage_status": "behind", "sale_date": "tomorrow at 11"})
    assert c.sale_set() and "hand off NOW" in c.note() and "do not call end_call with pass_off" not in c.note()
    c2 = Checklist({}, core_only=True)
    c2.record({"mortgage_status": "behind", "sale_date": "none set"})
    assert not c2.sale_set() and "hand off NOW" not in c2.note()


def test_line_hiss_bed_is_on_and_faint(monkeypatch):
    """The background bed (line hiss + room tone) runs by default and stays very quiet."""
    from app.voice_agent import playout as P
    monkeypatch.delenv("VOICE_AGENT_AMBIENCE_ON", raising=False)
    monkeypatch.delenv("VOICE_AGENT_AMBIENCE", raising=False)
    monkeypatch.setattr(P, "_AMBIENCE", None)
    bed = P.ambience()
    assert len(bed) > 500                                  # a long loop, not one silent frame
    levels = [g711.rms_dbfs(f) for f in bed[::25]]
    assert -52 < sum(levels) / len(levels) < -42
    monkeypatch.setattr(P, "_AMBIENCE", None)
    monkeypatch.setenv("VOICE_AGENT_AMBIENCE_ON", "0")
    assert len(P.ambience()) == 1
    monkeypatch.setattr(P, "_AMBIENCE", None)


def test_notes_from_the_comparison_runs_are_never_spoken():
    """Strict Sam spoke these aloud in role-plays (2026-12-17); each must be held and dropped."""
    for line in ("They gave a seven or eight, so I need their one number.",
                 "She gave two numbers, so I need her to pick one, but I'll ask for it in a way that's clearly about the rating.",
                 "The state note says it's not a pass-off, but the seller just asked to wrap up, so I'll close in one short line.",
                 "He's the decision-maker, the reason is real, and he isn't difficult. That makes him qualified, and an auction is likely, so this is ULTRA.",
                 "Other offers is the last one to save, and then I can move toward the hand-off."):
        first = line.split(". ")[0] + "."
        assert S.META_START_RX.search(line), line
        assert S._is_meta(first) or S._is_meta(line), line
    for ok in ("She's on title too, got it. Is she okay with selling?", "He'll call you tonight, Don.",
               "They can close on your timeline, that's the whole idea.", "[warm] That makes sense."):
        assert not S._is_meta(ok), ok


def test_call_10_note_and_lost_number():
    note = "Never confirm the number, so I'll keep it neutral and dig into the why."
    assert S.META_START_RX.search(note) and S._is_meta(note)
    assert not S._is_meta("Never mind, that's fine.") and not S._is_meta("Don't worry about the paperwork.")
    sess = S.CallSession(S.Lead(to="+15555550100", vars={}))
    sess._sent_partial = "Hmm. Mm, $153,000."
    sess._sent_turn = "Hmm. Mm, $153,000."
    sess.brain.messages = [{"role": "user", "content": "Hmm. Mm, $153,000."}]
    sess._fix_last_turn("Hmm. Hmm")
    assert sess.brain.messages[0]["content"] == "Hmm. Mm, $153,000."          # the answer survives
    assert any(e["kind"] == "correction_ignored" for e in sess.events)
    assert not any(e["kind"] == "turn_text_corrected" for e in sess.events)


def test_only_text_inside_say_is_spoken():
    """A note outside <say> can never reach the voice, whatever its wording (call 10)."""
    from app.voice_agent.llm import SayGate
    raw = "Never confirm the number, so I'll keep it neutral.\n\n<say>Okay, the letter caught your eye. What's going on with the house?</say>"
    for size in (1, 3, 7, 1000):                       # however the stream is cut up
        g = SayGate(); out = ""
        for i in range(0, len(raw), size):
            out += g.feed(raw[i:i + size])
        out += g.finish()
        assert out.strip() == "Okay, the letter caught your eye. What's going on with the house?", (size, out)
        assert "Never confirm" in g.outside
    g = SayGate()                                       # two blocks with a note between them
    out = g.feed("<say>First part.</say> thinking about it <say>Second part?</say>") + g.finish()
    assert out.split() == "First part. Second part?".split() and "thinking" in g.outside
    g = SayGate()                                       # the model forgot the format: released at the end, not silence
    assert g.feed("Okay, and is it just you on title?") == "" and g.finish() == "Okay, and is it just you on title?"
    g = SayGate()                                       # never closed
    assert (g.feed("<say>Hello there") + g.finish()) == "Hello there"


def test_history_keeps_the_say_format(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    from app.voice_agent import llm
    b = llm.Brain({})
    b.add_assistant("Hey Linda, it's just Sam.")
    assert b.messages[-1]["content"][0]["text"] == "<say>Hey Linda, it's just Sam.</say>"
    assert "<say>" in llm.build_system({})[0]["text"] and "NO SOUNDS" in llm.build_system({})[0]["text"]


def test_tone_ladder_eases_bad_and_good_news_back_to_normal():
    from app.voice_agent.tone import ToneLadder, split_lead_tag, tag_sentences
    assert split_lead_tag("[Concerned] Oh no.") == ("concerned", "Oh no.")
    assert split_lead_tag("Okay.") == (None, "Okay.")
    assert tag_sentences("I'm so sorry. How are you holding up? ", "concerned") == "[concerned] I'm so sorry. [concerned] How are you holding up? "
    assert tag_sentences("Okay. [short pause] And the roof?", "gentle") == "[gentle] Okay. [short pause] And the roof?"
    seq = lambda tags: [ToneLadder.next(t, x) for t in [ToneLadder()] for x in tags]
    assert seq(("concerned", None, None, None)) == [("concerned", True), ("gentle", True), ("calm", False), (None, False)]
    assert seq(("cheerful", None, None)) == [("cheerful", True), ("warm", False), (None, False)]
    assert seq(("serious", None, None)) == [("serious", True), ("calm", False), (None, False)]
    # a bright tag chosen too soon is replaced by the next step, not voiced
    assert seq(("empathetic", "casual", "curious", "casual")) == [("empathetic", True), ("gentle", True), ("calm", False), ("casual", False)]
    # pushback ends the easing at once
    assert seq(("concerned", "matter-of-fact", None)) == [("concerned", True), ("matter-of-fact", False), (None, False)]
    # new bad news restarts it
    assert seq(("concerned", None, "serious", None, None)) == [("concerned", True), ("gentle", True), ("serious", True), ("calm", False), (None, False)]


def test_voice_out_applies_the_ladder_only_in_expressive_mode(monkeypatch):
    import app.voice_agent.session as _sess
    monkeypatch.setattr(_sess, "TAG_EVERY_SENTENCE", True)   # the per-sentence mode is off by default since 2026-12-18
    monkeypatch.setattr(_sess, "TONE_STYLE", "classic")
    from app.voice_agent.session import CallSession
    s = CallSession.__new__(CallSession); s._ev = lambda *a, **k: None
    monkeypatch.setenv("VOICE_AGENT_EXPRESSIVE", "0")
    assert s._voice_out("[concerned] Oh no.", first=True) == "Oh no."
    monkeypatch.setenv("VOICE_AGENT_EXPRESSIVE", "1")
    # the reply where the mood changes: the tone is repeated on every sentence, in every chunk
    assert s._voice_out("[concerned] Oh no. I'm so sorry.", first=True) == "[concerned] Oh no. [concerned] I'm so sorry."
    assert s._voice_out(" How long ago?", first=False) == " [concerned] How long ago?"
    # next reply: a step softer, still on every sentence
    assert s._voice_out("Okay. Whenever you're ready.", first=True) == "[gentle] Okay. [gentle] Whenever you're ready."
    # then calm on the opening only, so the rest fades on its own; a tag Sam chose too early is dropped
    assert s._voice_out("[casual] Got it.", first=True) == "[calm] Got it."
    assert s._voice_out(" And the roof?", first=False) == " And the roof?"
    assert s._voice_out("Got it.", first=True) == "Got it."


def test_tone_is_a_per_call_switch(monkeypatch):
    from app.voice_agent import llm
    monkeypatch.setenv("VOICE_AGENT_EXPRESSIVE", "0")
    assert not llm.expressive_mode({}) and llm.expressive_mode({"tone": "on"})
    assert "MOODS EASE IN AND OUT" in llm.build_system({"tone": "on"})[0]["text"]
    assert "MOODS EASE IN AND OUT" not in llm.build_system({})[0]["text"]
    monkeypatch.setenv("VOICE_AGENT_EXPRESSIVE", "1")
    assert not llm.expressive_mode({"tone": "off"})


def test_streamed_reply_start_is_held_until_enough_audio_then_plays_without_a_hole():
    """The voice engine's second piece can arrive late: the first 300 ms are held so the line
    does not run dry mid-word. Ready-made clips and finished short replies are not held."""
    from app.voice_agent import playout as po

    async def run():
        sent = []

        async def send(o):
            sent.append(o)
        p = po.Playout(send, record=True)
        p.start("S")
        await asyncio.sleep(0.05)
        voice = bytes([0x10]) * 1600                      # 200 ms: under the 300 ms threshold
        p.enqueue(voice, stream=True)
        await asyncio.sleep(0.12)
        assert len(p.voice) == 1600 and p.speaking        # held, but Sam counts as speaking
        p.enqueue(bytes([0x10]) * 1600, stream=True)      # now 400 ms waiting: released
        await asyncio.sleep(0.12)
        assert len(p.voice) < 3200
        gaps = []
        p.on_gap = gaps.append
        await asyncio.sleep(0.5)                          # runs dry mid-reply...
        p.enqueue(bytes([0x10]) * 800, stream=True)       # ...and resumes: logged, not held again
        assert gaps and gaps[0] > 30
        await asyncio.sleep(0.06)
        assert len(p.voice) < 800
        p.end_stream()
        await asyncio.sleep(0.2)
        p.enqueue(bytes([0x10]) * 400, stream=True)       # a short reply that is already complete
        p.end_stream()
        await asyncio.sleep(0.08)
        assert len(p.voice) == 0
        await asyncio.sleep(1.1)
        p.enqueue(bytes([0x10]) * 400)                    # a ready-made clip plays at once
        await asyncio.sleep(0.08)
        assert len(p.voice) == 0
        await p.stop()
    asyncio.run(run())


def test_streamed_reply_hold_gives_up_after_the_wait_limit():
    from app.voice_agent import playout as po

    async def run():
        async def send(o):
            pass
        p = po.Playout(send, record=False)
        p.start("S")
        p.enqueue(bytes([0x10]) * 800, stream=True)       # 100 ms and nothing else arrives
        await asyncio.sleep(po.PRIME_MAX_SECS + 0.2)
        assert len(p.voice) == 0
        await p.stop()
    asyncio.run(run())


def _tone(freqs, secs, amp=4000):
    import math
    from app.voice_agent import g711
    n = int(8000 * secs)
    return g711.pcm_to_ulaw([int(sum(amp * math.sin(2 * math.pi * f * i / 8000) for f in freqs)) for i in range(n)])


def test_ringback_tone_is_recognised_and_speech_like_sound_is_not():
    import random
    from app.voice_agent import g711
    from app.voice_agent.ringback import RingDetector
    ring = _tone((440, 480), 1.0)
    d = RingDetector()
    assert any(d.feed(ring[i:i + 160]) for i in range(0, len(ring), 160))
    rnd = random.Random(1)
    noise = g711.pcm_to_ulaw([int(rnd.gauss(0, 3000)) for _ in range(8000)])
    voicey = _tone((130, 260, 390, 700, 1200), 1.0)       # a pitched voice-like sound
    busy = _tone((480, 620), 1.0)                         # busy tone is not ringing
    for clip in (noise, voicey, busy, bytes([0xFF]) * 8000):
        d = RingDetector()
        assert not any(d.feed(clip[i:i + 160]) for i in range(0, len(clip), 160))


def test_plain_yes_matcher():
    from app.voice_agent.session import is_plain_yes
    for t in ("Correct.", "Yeah.", "Yes.", "Uh, yeah.", "Yes, that's right.", "That's correct.", "Yep, yep.", "Mm-hmm.", "Yes sir.", "Yeah, I did."):
        assert is_plain_yes(t), t
    for t in ("Who is this?", "Yeah, who's calling?", "No.", "Yes but I already sold it.", "Correct, what offer?", "", "Hello?", "Right now is not a good time."):
        assert not is_plain_yes(t), t


def test_first_send_is_never_a_short_sentence_alone():
    from app.voice_agent.session import _grow_first_send, _chunk_point
    buf = "Thanks for confirming. This first part is pretty basic, I just want to learn a bit about the house. "
    cut = _chunk_point(buf, first=False)
    assert buf[:cut] == "Thanks for confirming."
    grown = _grow_first_send(buf, cut, 60)
    assert buf[:grown].endswith("about the house.") and grown >= 60
    assert _grow_first_send("Thanks for confirming. This first part", 22, 60) == 0      # wait for more text
    assert _grow_first_send(buf, 99, 60) == 99                                          # long enough already


def test_silence_cap_shortens_only_true_silence():
    from app.voice_agent import g711
    from app.voice_agent.playout import SilenceCap
    import array, math
    sil = bytes([g711.MULAW_SILENCE]) * 160
    tone = g711.pcm_to_ulaw(array.array("h", [int(8000 * math.sin(2 * math.pi * 300 * i / 8000)) for i in range(160)]))
    quiet = g711.pcm_to_ulaw(array.array("h", [int(300 * math.sin(2 * math.pi * 300 * i / 8000)) for i in range(160)]))   # a breath
    cap = SilenceCap(260)
    out = cap.feed(tone * 10 + sil * 60 + tone * 10) + cap.flush()        # 1.2 s of silence between speech
    assert len(out) == (10 + 13 + 10) * 160 and cap.dropped == 47
    cap = SilenceCap(260)
    out = cap.feed(tone * 5 + quiet * 40 + tone * 5 + b"\xff" * 7) + cap.flush()
    assert len(out) == 50 * 160 + 7 and cap.dropped == 0                  # quiet sound and a partial frame are kept


def test_reply_tools_have_no_answer_saving():
    from app.voice_agent import llm
    assert llm.BG_TRACKER and "record_answers" not in [t["name"] for t in llm.REPLY_TOOLS]
    assert {"end_call", "voicemail_detected"} <= {t["name"] for t in llm.REPLY_TOOLS}
    txt = " ".join(b.get("text", "") for b in llm.build_system({}))
    assert "record_answers" not in txt


def test_descriptive_tone_holds_through_the_question_then_steps_down(monkeypatch):
    from app.voice_agent.session import CallSession
    s = CallSession.__new__(CallSession); s._ev = lambda *a, **k: None
    monkeypatch.setenv("VOICE_AGENT_EXPRESSIVE", "1")
    # the winning recipe: phrase tag at the start, a "still ..." tag in front of the question
    assert s._voice_out("[empathetic] I'm sorry you're dealing with that, Linda...", first=True) == "[speaking gently] I'm sorry you're dealing with that, Linda..."
    assert s._voice_out(" I know that's a lot of stress to carry...", first=False) == " I know that's a lot of stress to carry..."
    assert s._voice_out(" So the sale is set for the twelfth of February, is that right?", first=False) == " [still gentle] So the sale is set for the twelfth of February, is that right?"
    # after the seller answers: gentle at the start only (a step lighter); then calm; then normal
    assert s._voice_out("Okay, the twelfth. And is it just you on the title?", first=True) == "[speaking gently] Okay, the twelfth. And is it just you on the title?"
    assert s._voice_out("[casual] Got it. And how long have you owned it?", first=True) == "[calm] Got it. And how long have you owned it?"
    assert s._voice_out("[casual] Okay. And the roof?", first=True) == "[casual] Okay. And the roof?"
    # good news holds the same way; a long mood reply with no question is re-tagged after 12 words
    assert s._voice_out("[cheerful] Oh, that's great news! So how many bedrooms does it have?", first=True) == "[sounding glad and upbeat] Oh, that's great news! [still warm and bright] So how many bedrooms does it have?"
    s2 = CallSession.__new__(CallSession); s2._ev = lambda *a, **k: None
    out = s2._voice_out("[concerned] I'm so sorry to hear that, that sounds like a really hard year for you. Take whatever time you need.", first=True)
    assert out == "[speaking gently] I'm so sorry to hear that, that sounds like a really hard year for you. [still gentle] Take whatever time you need."
    # pushback ends it at once; plain calls never carry tags
    s3 = CallSession.__new__(CallSession); s3._ev = lambda *a, **k: None
    s3._voice_out("[concerned] Oh no.", first=True)
    assert s3._voice_out("[matter-of-fact] It's so the specialist has the full picture. What's owed?", first=True) == "[matter-of-fact] It's so the specialist has the full picture. What's owed?"
    monkeypatch.setenv("VOICE_AGENT_EXPRESSIVE", "0")
    assert s3._voice_out("[concerned] Oh no.", first=True) == "Oh no."


def test_tone_tag_once_per_reply_by_default(monkeypatch):
    import app.voice_agent.session as _sess
    monkeypatch.setattr(_sess, "TONE_STYLE", "classic")
    from app.voice_agent.session import CallSession
    s = CallSession.__new__(CallSession); s._ev = lambda *a, **k: None
    monkeypatch.setenv("VOICE_AGENT_EXPRESSIVE", "1")
    assert s._voice_out("[concerned] Oh no. I'm so sorry.", first=True) == "[concerned] Oh no. I'm so sorry."


def test_answer_schemas_avoid_optional_field_limit():
    from app.voice_agent import llm, postcall
    from app.voice_agent.checklist import SLOT_DESCRIPTIONS
    item = llm.TRACK_SCHEMA["properties"]["answers"]["items"]
    assert item["required"] == ["field", "value"] and set(item["properties"]["field"]["enum"]) == set(SLOT_DESCRIPTIONS)
    assert set(postcall.SCHEMA["required"]) == set(postcall.SCHEMA["properties"])      # nothing optional
    assert "condition_1_10" in llm.TRACK_SYSTEM and "condition_1_10" in postcall.SYSTEM


def test_postcall_skips_short_calls_and_missing_recordings(monkeypatch):
    from app.voice_agent import postcall
    started = []
    monkeypatch.setattr(postcall.asyncio, "create_task", lambda coro: (started.append(1), coro.close())[0])
    postcall.start("x", None, 300)          # no recording
    postcall.start("x", "/tmp/x.wav", 5)    # a hang-up
    assert not started


def test_echo_bridge_text_only_for_short_plain_facts():
    from app.voice_agent.session import echo_bridge_text as e
    assert e("Uh, two months ago.") == "Two months ago, okay…"
    assert e("It's vacant.") == "Vacant, okay…"
    assert e("173,000 dollars.") == "173,000 dollars, okay…"
    assert e("Uh, it's a seven.") == "A seven, okay…"
    assert e("No bankruptcy.") == "No bankruptcy, okay…"
    assert e("No, nothing.") == "Nothing, okay…"
    assert e("Yeah, last month.") == "Last month, okay…"
    for bad in ("Correct.", "Yeah.", "No.", "Who is this?", "I bought it, man.", "My husband died last year.",
                "Impending foreclosure on 12th of January.", "Yeah, driveway needs some work and so does the garage and plumbing.", ""):
        assert e(bad) == "", bad


def test_leading_echo_is_stripped_after_the_bridge():
    from app.voice_agent.session import strip_leading_echo as s
    assert s("A seven, nice. What makes it a seven and not a ten?", "A seven, okay…") == "What makes it a seven and not a ten?"
    assert s("[calm] Two months back, got it. On a scale of one to ten", "Two months ago, okay…") == "[calm] On a scale of one to ten"
    assert s("And who's living there right now?", "Vacant, okay…") == "And who's living there right now?"


def test_noise_words_are_not_speech():
    from app.voice_agent.session import NOISE_RX
    assert all(NOISE_RX.match(w) for w in ("shh", "sh", "shhh", "psst", "hmm"))
    assert not any(NOISE_RX.match(w) for w in ("she", "sure", "ship", "yes", "hi"))


def test_typing_rotates_real_recordings():
    from app.voice_agent import playout
    clips = [playout.typing_clip() for _ in range(12)]
    assert playout._TYPING_REAL and len(playout._TYPING_REAL) >= 4
    assert all(a != b for a, b in zip(clips, clips[1:]))      # never the same stretch twice running
    assert len(set(clips)) >= 3


def test_slow_reply_is_bridged_then_given_up_on(monkeypatch):
    """Nothing from the model: typing, "Okaaay…", "Let me just get this down…", and at the
    limit the recovery line. Never an open-ended wait."""
    async def run():
        sess, said = _reply_session(monkeypatch)
        monkeypatch.setattr(S, "TYPING_AFTER", 0.05)
        monkeypatch.setattr(S, "FILLER_AFTER", 0.1)
        monkeypatch.setattr(S, "HOLD_NOTE_AFTER", 0.2)
        monkeypatch.setattr(S, "REPLY_GIVE_UP", 2.2)
        sess.pre["filler0"] = b"\xff" * 160
        sess.pre["holdnote"] = b"\xff" * 160

        async def stream_reply(pending, note, res):
            await asyncio.sleep(30)
            yield ""  # pragma: no cover

        sess.brain.stream_reply = stream_reply
        t0 = time.monotonic()
        await sess._reply(None, "")
        assert time.monotonic() - t0 < 3.5
        kinds = [(e["kind"], e.get("clip")) for e in sess.events]
        assert ("typing", None) in kinds and ("filler", "filler0") in kinds and ("filler", "holdnote") in kinds
        assert any(k == "reply_timeout" for k, _ in kinds)
        assert said == [S.RECOVER_TEXT]
    asyncio.run(run())


def test_voice_can_be_picked_per_call():
    from app.voice_agent.tts import pick_voice, VOICE_NICK, VOICES, DEFAULT_VOICE
    assert DEFAULT_VOICE == VOICES["erikson"]         # the default since 2026-12-24 (Will before that)
    assert pick_voice("trevor") == VOICES["trevor"] != DEFAULT_VOICE
    assert pick_voice("Erikson") == "zk0X3tA9s2Z6q362UrZs" == pick_voice("zk0X3tA9s2Z6q362UrZs")   # by name or by raw id
    assert pick_voice("will") == VOICES["will"] != DEFAULT_VOICE
    assert pick_voice("") == DEFAULT_VOICE and pick_voice(None) == DEFAULT_VOICE and pick_voice("bland") == DEFAULT_VOICE
    assert pick_voice("nick") == VOICE_NICK
    assert pick_voice("Patrick") == VOICES["patrick"] != VOICE_NICK
    assert pick_voice("abcdefghij0123456789") == "abcdefghij0123456789"


def test_voicemail_flag_is_ignored_once_a_person_is_talking(monkeypatch):
    """Call 23: the model flagged voicemail seven minutes into a live call and it was cut."""
    async def run(turns):
        sess, said = _reply_session(monkeypatch)
        sess._seller_turns = turns
        ended = []

        async def fake_shutdown(why):
            ended.append(why)
        sess._shutdown = fake_shutdown

        async def stream_reply(pending, note, res):
            res.tools = [("t1", "voicemail_detected", {"reason": "greeting"})]
            res.stop_reason = "tool_use"
            yield "<say>What month did you last see that number, roughly?</say>"

        sess.brain.stream_reply = stream_reply
        await sess._reply(None, "")
        return ended, [e["kind"] for e in sess.events]
    ended, kinds = asyncio.run(run(12))
    assert ended == [] and "voicemail_ignored" in kinds
    ended, kinds = asyncio.run(run(1))
    assert ended == ["voicemail"]


# ----------------------------------------------------------------------------------------------
# Turn-logic fixes after calls 20 and 23 (reviewed by two outside models, 2026-12-19)
# ----------------------------------------------------------------------------------------------

def test_a_sentence_ending_on_that_is_finished():
    from app.voice_agent.session import _open_ended
    assert _open_ended("I want to sell it now because")
    assert _open_ended("and then the")
    assert _open_ended("So.")                                  # too short to call finished
    assert not _open_ended("So, there's that.")                # call 20: held 2.2 s as "unfinished"
    assert not _open_ended("We did the floors and the roof.")
    assert _open_ended("I was going to but.")                  # "but." is still a sentence in progress
    for unfinished in ("I lost my job, so.", "We fixed the roof, and then.", "The roof leaks, which."):
        assert _open_ended(unfinished), unfinished             # the transcriber adds a full stop on a pause
    assert not _open_ended("A month or so.") and not _open_ended("I think so.")
    assert not _open_ended("Think so.") and not _open_ended("That's that.")
    for unfinished in ("The problem is that.", "I was thinking that...", "The house looks like.", "I tried and so."):
        assert _open_ended(unfinished), unfinished


def test_a_transcript_revision_in_silence_does_not_restart_the_silence_clock(monkeypatch):
    """Call 23: the transcriber rewrote words already spoken while the line was silent; each rewrite
    counted as speech and the turn ended 2.6 s late."""
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.svad = object()                                   # the voice detector is running
        now = time.monotonic()
        sess.vad_last = now
        sess._on_partial("I want to sell it now because if not, I lose it.", 0.2)   # heard while speaking
        sess.vad_last = sess.last_speech = now - 1.5           # nobody has made a sound for 1.5 s
        sess._on_partial("I want to sell it now because if not", 0.2)
        assert sess.last_speech == now - 1.5                   # a rewrite, not speech
        sess._on_partial("I want to sell it now because if not, I lose it.", 0.2)   # put back: still a rewrite
        assert sess.last_speech == now - 1.5
        # words beyond anything heard this turn are speech even if the voice detector missed them (quiet speaker)
        sess._on_partial("I want to sell it now because if not, I lose it. And my kids", 0.2)
        assert sess.last_speech > now - 1.5
    asyncio.run(run())


def test_late_words_with_no_new_sound_join_the_same_turn(monkeypatch):
    """Call 23: "I lose it." was said before the turn ended and written down late. It was treated as
    the seller speaking again, which cancelled the reply and cost a second wait."""
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.svad = object()
        sent = "I want to sell it now because if not"
        sess.brain.messages.append({"role": "user", "content": sent})
        sess._sent_partial = sess._sent_turn = sent
        sess.vad_last = time.monotonic() - 2.0
        sess._turn_decided_at = time.monotonic() - 0.2         # no sound since the turn was decided

        async def never():
            await asyncio.sleep(30)

        async def fake_reply(spec, note):
            pass
        sess._reply = fake_reply
        sess.phase = "talk"
        first = sess.reply_task = asyncio.create_task(never())   # a reply in flight, nothing heard yet
        sess._reply_has_audio = False
        sess._fix_last_turn("I want to sell it now because if not, I lose it.")
        kinds = [e["kind"] for e in sess.events]
        assert "late_words_merged" in kinds and "carried_over" not in kinds and "reply_restarted" in kinds
        assert sess.seg_committed == [] and sess.reply_task is not first   # same turn, answered again in full
        await asyncio.sleep(0)
        # once Sam is already audible the reply cannot be redone: the words are a new turn, as before
        sess3, _ = make_session(monkeypatch)
        sess3.svad = object()
        sess3.brain.messages.append({"role": "user", "content": sent})
        sess3._sent_partial = sess3._sent_turn = sent
        sess3.vad_last = time.monotonic() - 2.0
        sess3._turn_decided_at = time.monotonic() - 0.2
        sess3.reply_task = asyncio.create_task(never())
        sess3._reply_has_audio = True
        sess3._fix_last_turn("I want to sell it now because if not, I lose it.")
        assert "carried_over" in [e["kind"] for e in sess3.events]
        sess3.reply_task.cancel()
        assert sess.brain.messages[-1]["content"].endswith("I lose it.")
        # ...but if the seller HAS made a sound since, they are speaking again (the "newborn" case)
        sess2, _ = make_session(monkeypatch)
        sess2.svad = object()
        sess2.brain.messages.append({"role": "user", "content": sent})
        sess2._sent_partial = sess2._sent_turn = sent
        sess2._turn_decided_at = time.monotonic() - 1.0
        sess2.vad_last = time.monotonic() - 0.1
        sess2._fix_last_turn("I want to sell it now because if not, I lose it.")
        assert "carried_over" in [e["kind"] for e in sess2.events] and sess2.seg_committed == ["I lose it."]
    asyncio.run(run())


def test_one_opening_word_before_sam_speaks_does_not_cancel_his_reply(monkeypatch):
    """Call 20: "So-" (and later "Ooh.") threw away a reply that was nearly ready."""
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.playout = FakePlayout()
        sess.playout.speaking = False

        async def never():
            await asyncio.sleep(30)

        sess.reply_task = asyncio.create_task(never())
        sess._reply_has_audio = False
        sess.reply_started = time.monotonic() - 1.0
        for word in ("So-", "Ooh.", "Well"):
            await sess._check_barge_in(time.monotonic(), word)
        assert not [e for e in sess.events if e["kind"] == "barge_in"] and not sess.reply_task.done()
        for q in ("Which?", "That?"):                                   # a one-word question is a turn
            s2, _ = make_session(monkeypatch)
            s2.playout = FakePlayout(); s2.playout.speaking = False
            s2.reply_task = asyncio.create_task(never()); s2._reply_has_audio = False
            s2.reply_started = time.monotonic() - 1.0
            await s2._check_barge_in(time.monotonic(), q)
            assert [e for e in s2.events if e["kind"] == "barge_in"], q
        await sess._check_barge_in(time.monotonic(), "I like it.")      # a sentence, not one opening word
        assert [e for e in sess.events if e["kind"] == "barge_in"]
    asyncio.run(run())


def test_actions_written_as_text_tags_are_read_and_never_spoken():
    """Timing test 2026-12-19: tools attached to a reply cost 0.7 s of first-word time. Sam writes the
    action as a tag after </say> instead."""
    from app.voice_agent import llm
    acts, rest = llm.take_actions('<end_call>{"outcome": "callback", "reason": "call Friday"}</end_call>')
    assert acts == [("txt_0", "end_call", {"outcome": "callback", "reason": "call Friday"})] and not rest.strip()
    acts, rest = llm.take_actions(' <voicemail_detected>{"kind": "voicemail"}</voicemail_detected> ')
    assert acts[0][1:] == ("voicemail_detected", {"kind": "voicemail"})
    # broken forms still hang up, and nothing of a tag is ever left to be spoken
    for broken in ("<end_call>callback</end_call>", '<end_call>{"outcome": "callback", "reason": "x"}', "<end_call/>",
                   '<end_call>```json\n{"outcome":"callback","reason":"x"}\n```</end_call>'):
        acts, rest = llm.take_actions(broken)
        assert len(acts) == 1 and acts[0][1] == "end_call" and "<" not in rest, broken
    acts, rest = llm.take_actions('<voicemail_detected>{"kind": "voicemail"}')
    assert acts[0][1:] == ("voicemail_detected", {"kind": "voicemail"}) and not rest.strip()
    # outcomes the strict tool used to guarantee
    assert llm.take_actions('<end_call>{"outcome":"Pass-Off","reason":"r"}</end_call>')[0][0][2]["outcome"] == "pass_off"
    odd = llm.take_actions('<end_call>{"outcome":"qualified","reason":"r"}</end_call>')[0][0][2]
    assert odd["outcome"] == "other" and odd["model_outcome"] == "qualified"
    # a tag mentioned inside a note is not a hang-up, and none of it is left to be spoken
    for note in ("I must not write <end_call></end_call> yet",
                 'I should not write <end_call>{"outcome":"other","reason":"not done"}</end_call>',
                 'Note <voicemail_detected>{"kind":"voicemail"}</voicemail_detected> would be wrong here'):
        acts, rest = llm.take_actions(note)
        assert acts == [] and "<" not in rest and "end_call" not in rest and "voicemail_detected" not in rest, note
    # an unclosed tag that runs on into a note is not a hang-up; a note after a tag never is
    for note in ("<end_call> is not right here, the seller still has questions",
                 '<end_call>{"outcome":"callback","reason":"x"} Actually wait, I should not end the call.',
                 '<end_call>{"outcome":"callback","reason":"x"}</end_call> Actually no.'):
        acts, rest = llm.take_actions(note, "Okay.")
        assert acts == [] and "<" not in rest, note
    # a stray note BEFORE a clean closed tag: a goodbye still hangs up, a reply that asks something never does
    tail = 'Outcome: callback.<end_call>{"outcome":"callback","reason":"x"}</end_call>'
    assert llm.take_actions(tail, "Talk Friday, bye.")[0][0][2]["outcome"] == "callback"
    assert llm.take_actions(tail, "How much do you still owe on it?")[0] == []
    assert llm.take_actions('```json\n<end_call>{"outcome":"callback","reason":"x"}</end_call>\n```', "Bye.")[0]
    assert "temperature" not in llm.take_actions('<end_call>{"outcome":"pass_off","reason":"r","temperature":"spicy"}</end_call>')[0][0][2]
    # a "<say>" inside an action's JSON is never speech; partial tags at a speech boundary are dropped
    def gate(text, n):
        g = llm.SayGate()
        return ("".join(g.feed(text[i:i + n]) for i in range(0, len(text), n)) + g.finish()).strip(), g
    for n in (1, 2, 5, 400):
        spoken, g = gate('<say>Bye.</say><end_call>{"outcome":"other","reason":"<say>internal note</say>"}</end_call>', n)
        assert spoken == "Bye.", (n, spoken)
        assert gate("<say>Thanks. <end_ca</say>", n)[0] == "Thanks.", n
        assert gate("Thanks. <end_ca", n)[0] == "Thanks.", n
        assert gate("<say>It is 3 < 5, right?</say>", n)[0] == "It is 3 < 5, right?", n
        spoken, g = gate('<SAY>Talk Friday, bye!</SAY><END_CALL>{"outcome":"callback","reason":"Friday"}</END_CALL>', n)
        assert spoken == "Talk Friday, bye!" and llm.take_actions(g.outside + g.pend, spoken)[0][0][2]["outcome"] == "callback", n
        spoken, g = gate('Callback requested.\n<say>Ring you Friday. Take care!</say><end_call>{"outcome":"callback","reason":"Friday"}</end_call>', n)
        assert llm.take_actions(g.outside + g.pend, spoken)[0], n       # a note before <say> does not cost the hang-up
        spoken, g = gate('Wait: check the list first.<say>Mike will call you. Would today or tomorrow work better?</say><end_call>{"outcome":"pass_off","reason":"qualified"}</end_call>', n)
        assert llm.take_actions(g.outside + g.pend, spoken)[0][0][2]["outcome"] == "pass_off", n   # a pass-off line ends on a question
    # with no <say> at all the raw reply is what gets parsed: a note on the line above does not cost the flag
    assert llm.take_actions('This is a recorded greeting.\n<voicemail_detected>{"kind":"voicemail"}</voicemail_detected>', "")[0][0][1] == "voicemail_detected"
    # extra JSON fields never get through, and a voicemail tag cannot carry an outcome
    assert llm.take_actions('<voicemail_detected>{"kind":"x","outcome":"pass_off"}</voicemail_detected>')[0][0][2] == {"kind": "voicemail"}
    assert "hack" not in llm.take_actions('<end_call>{"outcome":"callback","reason":"r","hack":1}</end_call>')[0][0][2]
    assert llm.take_actions('<END_CALL>{"outcome":"callback","reason":"r"}</END_CALL>')[0][0][1] == "end_call"
    # a tag still being written when the stream stops is never spoken
    g = llm.SayGate()
    assert (g.feed("<say>Thanks for your time.<end_ca") + g.finish()).strip() == "Thanks for your time."
    # a tag written INSIDE <say> ends the speech there, at any chunk size
    whole = '<say>Bye now.<end_call>{"outcome":"callback","reason":"x"}</end_call></say>'
    for n in (1, 3, 7, len(whole)):
        g = llm.SayGate()
        spoken = "".join(g.feed(whole[i:i + n]) for i in range(0, len(whole), n))
        acts, rest = llm.take_actions(g.outside + g.pend)
        assert spoken.strip() == "Bye now." and acts and acts[0][2]["outcome"] == "callback", n
    assert llm.take_actions("just a note to self") == ([], "just a note to self")
    assert "<end_call>" in llm._actions_prompt() and "voicemail_detected" in llm._actions_prompt()
    # the history keeps a text action as text: a tool_use block is not allowed without tools on the request
    b = llm.Brain.__new__(llm.Brain)
    b.messages = []
    b.add_assistant("Talk soon, bye.", [("txt_0", "end_call", {"outcome": "callback", "reason": "x"})])
    assert len(b.messages) == 1 and b.messages[0]["content"][0]["type"] == "text"
    assert b.messages[0]["content"][0]["text"].startswith("<say>Talk soon, bye.</say><end_call>")


def test_normal_replies_carry_no_tools(monkeypatch):
    from app.voice_agent import llm
    b = llm.Brain.__new__(llm.Brain)
    b.model, b.system = llm.MODEL, []
    monkeypatch.setattr(llm, "TEXT_ACTIONS", True)
    monkeypatch.setattr(llm, "BG_TRACKER", True)
    assert "tools" not in b._params([{"role": "user", "content": "hi"}], 600)
    monkeypatch.setattr(llm, "TEXT_ACTIONS", False)
    assert [t["name"] for t in b._params([{"role": "user", "content": "hi"}], 600)["tools"]] == ["end_call", "voicemail_detected"]


def test_stalled_voice_does_not_switch_the_limit_off(monkeypatch):
    """Outside review 2026-12-19: once Sam's words had gone to the voice the 7-second limit was
    off for good, so a voice connection that never produced sound meant silence for up to 25 s."""
    async def run():
        sess, said = _reply_session(monkeypatch)
        monkeypatch.setattr(S, "TYPING_AFTER", 0.05)
        monkeypatch.setattr(S, "FILLER_AFTER", 0.1)
        monkeypatch.setattr(S, "HOLD_NOTE_AFTER", 0.2)
        monkeypatch.setattr(S, "REPLY_GIVE_UP", 1.0)
        monkeypatch.setattr(S, "VOICE_START_GRACE", 0.4)

        class Stalled(_FakeTTS):
            async def audio(self):
                await asyncio.sleep(30)          # has the words, never makes a sound
                yield b""  # pragma: no cover

            async def finish(self):
                pass

        class Pool(_FakePool):
            async def take(self):
                t = Stalled()
                self.all.append(t)
                return t

        sess.tts = Pool()

        async def stream_reply(pending, note, res):
            res.text = "Gotcha. And who's on the title?"
            yield res.text

        sess.brain.stream_reply = stream_reply
        t0 = time.monotonic()
        await sess._reply(None, "")
        assert time.monotonic() - t0 < 2.5       # not 25 s
        assert any(e["kind"] == "reply_timeout" for e in sess.events) and said == [S.RECOVER_TEXT]
    asyncio.run(run())


def test_slow_reply_timer_runs_while_waiting_for_a_voice_connection(monkeypatch):
    """The typing/bridge timer used to start only after a voice connection was in hand, which can
    take seconds when the pool is empty."""
    async def run():
        sess, said = _reply_session(monkeypatch)
        monkeypatch.setattr(S, "TYPING_AFTER", 0.05)
        monkeypatch.setattr(S, "FILLER_AFTER", 0.0)
        monkeypatch.setattr(S, "REPLY_GIVE_UP", 0.8)

        class Pool(_FakePool):
            async def take(self):
                await asyncio.sleep(30)          # no connection to be had

        sess.tts = Pool()
        t0 = time.monotonic()
        await sess._reply(None, "")
        assert time.monotonic() - t0 < 2.0
        kinds = [e["kind"] for e in sess.events]
        assert "typing" in kinds and "reply_timeout" in kinds and said == [S.RECOVER_TEXT]
    asyncio.run(run())


def test_slow_reply_clock_is_never_older_than_the_turn_decision(monkeypatch):
    """Review 2026-12-19: counted straight from the last sound, the steps were already due when a turn
    had been held 2+ s or Sam followed up after a pause."""
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.svad = object()
        sess.vad_last = time.monotonic() - 6.5                # last sound long ago (held turn / word under Sam)
        sess._commit_turn = lambda: asyncio.sleep(0)
        sess._start_reply = lambda *a, **k: None
        try:
            await S.CallSession._end_turn(sess, "okay")      # the real one (make_session replaces it)
        except Exception:
            pass
        assert time.monotonic() - sess._wait_anchor < S.WAIT_SOUND_SHIFT + 0.3
    asyncio.run(run())


def test_failed_goodbye_still_hangs_up(monkeypatch):
    async def run():
        sess, said = _reply_session(monkeypatch)
        why = []

        async def fake_shutdown(w):
            why.append(w)
        sess._shutdown = fake_shutdown
        sess.phase, sess._ending_outcome = "ending", {"outcome": "callback", "reason": "Friday"}
        await sess._recover()
        assert why == ["end_call"] and sess.outcome["outcome"] == "callback" and said == []
    asyncio.run(run())


def test_first_word_of_a_new_turn_is_speech_even_if_the_voice_detector_missed_it(monkeypatch):
    """Gemini review: with a stale last-voice time, a quiet seller's first words were taken for a rewrite
    and the turn ended two words in."""
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.svad = object()
        now = time.monotonic()
        sess.vad_last = sess.last_speech = now - 14.0          # last voice heard was a previous turn
        sess._turn_max_words = 9                                # left over
        sess._on_partial("I owe about", 0.2)
        assert sess.last_speech > now - 1.0
    asyncio.run(run())


def test_realtime_mode_keeps_its_tools_in_the_prompt():
    from app.voice_agent import llm
    lead = {"seller_first_name": "Linda", "street": "Maple Street"}
    assert "# Actions" not in "".join(b["text"] for b in llm.build_system(lead, text_actions=False))
    assert "# Actions" in "".join(b["text"] for b in llm.build_system(lead, text_actions=True))


def test_a_dropped_noise_turn_leaves_no_slow_reply_clock_behind(monkeypatch):
    """Fable review, round 2: "Hmm." was dropped as noise but had already set the clock, so the nudge
    10 s later started with "Okaaay…" and could time out at once."""
    async def run():
        sess, ended = make_session(monkeypatch)
        sess.svad = object()
        sess.vad_last = time.monotonic() - 2.5
        sess._wait_anchor = 0.0
        sess._commit_turn = lambda: asyncio.sleep(0)
        await S.CallSession._end_turn(sess, "Shh.")
        assert "noise_dropped" in [e["kind"] for e in sess.events] and sess._wait_anchor == 0.0
    asyncio.run(run())


def test_failed_goodbye_on_a_complete_pass_off_is_still_a_pass_off(monkeypatch):
    async def run(missing):
        sess, said = _reply_session(monkeypatch)

        async def fake_shutdown(w):
            pass
        sess._shutdown = fake_shutdown
        sess.checklist.missing = lambda: missing
        sess.checklist.contradictions = lambda: []
        sess.checklist.blockers = lambda: []
        sess.phase, sess._ending_outcome = "ending", {"outcome": "pass_off", "reason": "qualified"}
        await sess._recover()
        return sess.outcome["outcome"]
    assert asyncio.run(run([])) == "pass_off"
    assert asyncio.run(run(["total_owed"])) == "pass_off_blocked"


# ----------------------------------------------------------------------------- Jake (AI Bot Call Script v13)
JAKE_LEAD = {"script": "jake", "seller_first_name": "Linda", "street": "Maple Street", "beds": "3", "baths": "2",
             "sqft": "1,400", "sale_date": "January 4", "hbs_name": "Mike", "zillow_value": "200000"}
JAKE_SAID = [   # Jake's lines, as the script writes them, in order (auction set)
    "So listen, Linda, this first part is pretty basic. I just want to find out a little about the house, to see if we're even a fit. Would that help?",
    "Are you the owner, or are you helping someone out with this?", "Okay… and who's on title? Just you, or anybody else?",
    "Alright, Linda, let's talk about the house itself. I'm showing 3 beds, 2 baths. Does that sound right?",
    "Got it. And is the property occupied or vacant right now?",
    "Okay, makes sense. A 10 is brand new… And a 1 is a full teardown. Which one sounds closest to your place?",
    "A five… okay. What makes it a five?",
    "Gotcha. And is there anything bigger going on with it? Any roof or water leaks?… Fire damage?… Mold?",
    "Okay, good to know. And anything updated in the last five years?",
    "Okay, Linda. I just want to make sure this is something we can actually buy… So a couple quick numbers.",
    "Do you know what date the sale is set for?",
    "Alright. Now, the total payoff… Do you have a rough idea of what's owed all together?",
    "Okay, about a hundred and twenty… And what's included in that? Just the mortgage, or other stuff too?",
    "Okay. And about how many months behind is it?",
    "Got it. Last one, and no judgment at all… have you ever filed bankruptcy, or is anything going on with that right now?",
    "Okay. I really appreciate you walking me through all that, Linda.",
]
JAKE_ANSWERS = {"decision_maker": "owner", "on_title": "just me", "property_details": "3/2 1400 confirmed",
                "occupancy": "owner lives there", "condition_1_10": "5", "updates": "none", "sale_date": "January 4",
                "months_behind": "6", "bankruptcy": "never",
                **{k: "no" for k in ("bp_roof", "bp_fire", "bp_mold", "bp_foundation", "bp_floors", "bp_plumbing",
                                     "bp_electrical", "bp_pests", "bp_cleanout", "bp_code", "bp_permits")}}


def _jake_call(lead=None, said=JAKE_SAID, **answers):
    from app.voice_agent.jake import JakeChecklist
    c = JakeChecklist({**JAKE_LEAD, **(lead or {})})
    for line in said:
        c.mark_said(line)
    c.record({**JAKE_ANSWERS, **answers})
    return c


def test_jake_prompt_is_the_two_documents_and_nothing_of_sams():
    from app.voice_agent import llm
    blocks = llm.build_system(dict(JAKE_LEAD))
    static, lead = blocks[0]["text"], blocks[1]["text"]
    assert "AI Bot Call Script (Jake) v13" in static and "AI Bot Objection Buckets (Jake) v13" in static
    assert "A 10 is brand new." in static and "I'm an assistant with Auction Proof." in static
    assert "[OPEN" not in static and "Notes For Review" not in static
    import re as _re
    assert "NEPQ" not in static and "FUS Call Script" not in static and not _re.search(r"\bSam\b", static)
    assert "<transfer>" in static and "[empathetic]" in static          # the action and the nine tones
    assert "not an AI" in static and "INTERNAL TEST" not in lead        # the script's own line for the AI question
    assert "Seller type: auction set" in lead and "appointment" in lead
    assert llm.expressive_mode(dict(JAKE_LEAD)) and not llm.expressive_mode({**JAKE_LEAD, "tone": "off"})
    assert _re.search(r"\bSam\b", llm.build_system({"seller_first_name": "Linda", "script": "sam"})[0]["text"])



def test_jake_checklist_follows_the_script_and_the_seller_type():
    from app.voice_agent.jake import JakeChecklist, fixed_lines, opener_kind, transfer_intro
    c = JakeChecklist(dict(JAKE_LEAD))                                  # auction set: no "Why Now"
    assert "motivation" not in c.missing() and "mortgage_status" not in c.missing() and "months_behind" in c.missing()
    n = JakeChecklist({**JAKE_LEAD, "sale_date": "", "seller_type": "no_auction"})
    assert "motivation" in n.missing() and "importance_now" in n.missing() and "months_behind" not in n.missing()
    n.record({"mortgage_status": "behind"})
    assert "months_behind" in n.missing() and "sale_date" in n.missing()
    assert c.missing()[0] == "status_frame" and "Status Frame" in c.note() and "No DECISION yet" in c.note()
    assert fixed_lines(JAKE_LEAD)["opener"] == "Hey, Linda?" and opener_kind({"opener": "Call Now"}) == "call_now"
    assert fixed_lines({**JAKE_LEAD, "opener": "inbound"})["opener"] == "Hello, this is Jake."
    assert transfer_intro(JAKE_LEAD) == "Mike, I've got Linda on with me about Maple Street… Linda, you're in good hands. I'll let you two talk."


def test_jake_pointer_knows_where_he_is_and_what_he_skipped():
    from app.voice_agent.jake import JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    assert c.mark_said(JAKE_SAID[0]) == ["status_frame"] and c.done("status_frame")
    c.mark_said(JAKE_SAID[1])                                            # asked "are you the owner": the answer is not noted yet
    n = c.note()
    assert "The last script step you said: 2. Owner" in n and "your next line is: 2. Title" in n and "SKIPPED" not in n
    c.record({"decision_maker": "owner"})
    c.mark_said(JAKE_SAID[4])                                            # jumped to "occupied or vacant": title and the property were never said
    n = c.note()
    assert "Still open from earlier" in n and "2. Title" in n and "3. Confirm The Property" in n and "nothing is dropped" in n
    assert c.ending() is None and "No DECISION yet" in n                 # nothing ends while a step is open
    c.mark_said(JAKE_SAID[2])
    c.mark_said(JAKE_SAID[2])                                            # asked twice with no answer: never a third time
    assert c.done("on_title") and "on_title" not in c.missing()
    c.pointer_on = False                                                 # the call went on in Spanish: lines that only need saying stop counting
    assert c.done("numbers_bridge") and not c.done("total_owed")


def test_jake_pointer_tracks_every_item_of_the_big_problems_list():
    from app.voice_agent.jake import BIG_ITEMS, JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID[:8]:
        c.mark_said(line)
    c.record({"bp_roof": "yes, leaks in the back bedroom", "bp_fire": "no", "bp_mold": "no"})      # the seller cut in after three items
    assert len(c.open_items()) == len(BIG_ITEMS) - 3 and not c.done("big_problems")
    n = c.note()
    assert "You were cut off before" in n and "And the rest: foundation problems, soft or sagging floors" in n
    assert c.slots["big_problems"].startswith("roof or water leaks: yes")
    c.record({k: "no" for k in c.open_items()})
    assert c.done("big_problems") and "You were cut off before" not in c.note()
    assert c.slots["big_problems"] == "roof or water leaks: yes, leaks in the back bedroom"
    assert c.record({"asking_price": "200000"}) == []                    # not one of Jake's fields


def test_jake_decision_stops_only_when_it_is_clear():
    def ending(lead=None, said=JAKE_SAID, **answers):
        return _jake_call(lead, said, **answers)
    assert ending(said=JAKE_SAID[:-1]).ending() is None                  # the payoff is still missing
    assert ending().ending() == "B"                                      # ...but once the closing bridge is said, the questions are over (call 47)
    # only the closing bridge is left: the decision is ready, because the bridge runs straight into the ending in ONE reply
    # (2026-12-30: the note said "No DECISION yet" in the very reply the pointer sent him on to "the ending the DECISION names")
    assert ending(said=JAKE_SAID[:-1], total_owed="120000").ending() == "B"
    assert ending(total_owed="120000").ending() == "B"                   # 120k + repairs + costs on a 200k house: pass-off
    assert ending(total_owed="290000").ending() == "C"                   # owes far more than the house: dead deal
    assert "ending C" in ending(total_owed="290000").note() and ending(total_owed="290000").blockers()
    assert ending({"zillow_value": ""}, total_owed="290000").ending() == "B"      # no house value on file: pass-off
    assert ending(total_owed="declined").ending() == "B"                 # no payoff number: pass-off
    c = ending(total_owed="120000")
    c.transfer_ready = True
    assert c.ending() == "A" and "transfer action" in c.note()
    c.transfer_failed = True
    assert c.ending() == "B" and "did not pick up" in c.note()
    assert ending({"force_ending": "c"}).ending() == "C"                 # a test call can force any ending


def test_jake_tones_map_to_voice_phrases_and_ease_back():
    from app.voice_agent.tone import ReplyTone, ToneLadder
    t = ToneLadder(jake=True)
    assert t.plan("casual") == (None, None) and t.plan("neutral") == (None, None)
    assert t.plan("curious") == (None, None) and t.plan("concerned") == (None, None)   # plain voice on questions (call 29)
    assert t.plan("cheerful") == (None, None)                            # not one of the nine: never voiced
    open_, hold = t.plan("empathetic")
    out = ReplyTone(open_, hold).voice("Okay… I'm sorry you're dealing with that. And has the lender sent anything about a sale date?", True)
    assert out.startswith("[speaking gently] Okay…") and "[still gentle] And has the lender" in out
    assert t.plan("neutral") == ("speaking gently", None)                # the reply after it is eased, not snapped
    assert t.plan("neutral") == (None, None)                             # then the plain voice
    t.plan("serious")
    assert t.plan("direct") == ("matter-of-fact", None)                  # pushback is answered straight
    assert t.plan("warm") == ("warm and friendly", None)


def test_jake_tone_shifts_flagged_on_call_46():
    """Picked by ear on 2026-12-29 (voice-audition-elevenlabs/tone-shift-test: opener-2, ending-2, sale-date-1)."""
    from app.voice_agent.tone import ReplyTone, ToneLadder
    t = ToneLadder(jake=True)
    # warm, then the next reply: eased with a lighter "warm", not dropped straight to the plain voice
    assert t.plan("warm") == ("warm and friendly", None)
    assert t.plan("neutral") == ("warm", None)
    assert t.plan("curious") == (None, None)
    # the ending: "[warm and friendly] I really appreciate…", "[warm] From what you've told me…", then plain.
    # The script marks every ending line Calm; calm carries no tag of its own.
    assert t.plan("warm") == ("warm and friendly", None)
    assert t.plan("calm") == ("warm", None) and t.plan("calm") == (None, None) and t.plan("calm") == (None, None)
    # the sale-date question keeps the one mid-reply tone that was picked by ear…
    rt = ReplyTone(*t.plan("neutral"), strip_inline=True)
    out = rt.voice("Got it. So a couple quick numbers. They don't need to be exact. [concerned] Do you know what date the sale is set for?", True)
    assert out == "Got it. So a couple quick numbers. They don't need to be exact. [concerned] Do you know what date the sale is set for?"
    assert rt.voice("[concerned] Do you know what date the sale is set for?", False).startswith("[concerned] Do you know")   # in a later chunk too
    # …and every other tone written mid-reply is dropped
    rt = ReplyTone(*t.plan("neutral"), strip_inline=True)
    assert rt.voice("Okay. [curious] Are you the owner? ", True) == "Okay. Are you the owner? "
    assert rt.voice("[calm] And who is on title, [serious] just you?", False) == "And who is on title, just you?"
    # heavy tones keep their opening tag and their hold
    rt = ReplyTone(*t.plan("empathetic"), strip_inline=True)
    out = rt.voice("I'm sorry to hear that. [warm] And when did that start?", True)
    assert out == "[speaking gently] I'm sorry to hear that. [still gentle] And when did that start?"
    assert t.plan("warm") == ("speaking gently", None)                   # eased after the heavy reply, as before
    # Sam (not Jake) keeps a tag he wrote himself
    assert "[still gentle]" in ReplyTone(None, None).voice("Okay. [still gentle] And when?", True)


def test_jake_actions_transfer_and_ending():
    from app.voice_agent.llm import SayGate, take_actions
    g = SayGate()
    spoken = g.feed("<say>[calm] Okay. Stay on with me, I'm bringing him on now.</say><transfer>{\"email\": \"linda@example.com\"}</transfer>") + g.finish()
    assert spoken.strip() == "[calm] Okay. Stay on with me, I'm bringing him on now."
    acts, rest = take_actions(g.outside, spoken)
    assert acts == [("txt_0", "transfer", {"email": "linda@example.com"})] and not rest.strip()
    acts, _ = take_actions('<end_call>{"outcome": "stop_request", "ending": "e", "reason": "asked to stop"}</end_call>', "Take care.")
    assert acts[0][2]["ending"] == "E" and acts[0][2]["outcome"] == "stop_request"
    assert take_actions("I should not write <transfer>{}</transfer> yet", "And who's on title?")[0] == []


def test_jake_session_uses_his_script_settings(monkeypatch):
    import asyncio
    from app.voice_agent.session import CallSession, Lead

    async def run():
        s = CallSession(Lead(to="+15555550100", vars=dict(JAKE_LEAD, transfer_to="+15555550101", transfer_from="+15555550102")))
        assert s.jake and s.expressive and s.rant_check_secs == 90 and s.checklist.transfer_ready
        assert s._voice_out("[concerned] Okay… so that's twelve days from now.", True).startswith("Okay…")   # no slow, soft voice
        sam = CallSession(Lead(to="+15555550100", vars={"seller_first_name": "Linda"}))
        assert not sam.jake and sam.rant_check_secs != 90 and not sam.transfer_to
    asyncio.run(run())


def test_live_transfer_moves_the_seller_only_after_a_person_answers(monkeypatch):
    import asyncio
    from app.voice_agent import transfer as xfer

    def make(statuses):
        calls, it = [], iter(statuses)

        async def rest(method, path, data=None):
            calls.append((method, path, data))
            if method == "POST" and path == "/Calls.json":
                return {"sid": "CAspec"}
            if method == "GET" and path == "/Calls/CAspec.json":
                return next(it)
            if path.startswith("/Conferences.json"):
                return {"conferences": [{"sid": "CF1"}]}
            if path.endswith("/Participants.json"):
                return {"participants": [{}, {}]}
            return {}

        async def hang(sid):
            calls.append(("HANGUP", sid, None))
        monkeypatch.setattr(xfer.tw, "_rest", rest)
        monkeypatch.setattr(xfer.tw, "hangup_call", hang)
        monkeypatch.setattr(xfer.tw, "public_url", lambda p: "https://x.test" + p)
        return calls

    async def go(statuses, intro=None):
        calls, events = make(statuses), []
        ok = await xfer.warm_transfer(seller_call_sid="CAseller", to="+15555550101", from_="+15555550102", room="jake-1",
                                      intro_ulaw=intro, on_event=lambda k, **kw: events.append(k), poll=0.001)
        await asyncio.sleep(0.05)
        return ok, calls, events

    ok, calls, events = asyncio.run(go([{"status": "ringing"}, {"status": "in-progress", "answered_by": "human"}], intro=b"\xff" * 800))
    assert ok and ("POST", "/Calls/CAseller.json", {"Twiml": xfer.seller_twiml("jake-1")}) in calls
    assert calls[0][2]["MachineDetection"] == "Enable" and "transfer_intro_played" in events
    ann = next(c for c in calls if c[1] == "/Conferences/CF1.json")[2]["AnnounceUrl"]
    token = ann.rsplit("/", 1)[1]
    assert xfer.AUDIO[token][1][:4] == b"RIFF" and token in xfer.announce_twiml(token)

    for bad in ([{"status": "ringing"}, {"status": "no-answer"}],
                [{"status": "in-progress", "answered_by": "machine_start"}]):
        ok, calls, events = asyncio.run(go(bad))
        assert not ok and ("HANGUP", "CAspec", None) in calls                   # nobody there, or a mailbox
        assert not any(c[1] == "/Calls/CAseller.json" for c in calls)           # the seller's call was never touched


def test_jake_defaults_for_ending_b():
    import datetime as dt
    from zoneinfo import ZoneInfo
    from app.voice_agent.routes import _jake_defaults
    morning = dt.datetime(2026, 12, 23, 10, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()
    evening = dt.datetime(2026, 12, 23, 18, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()
    assert _jake_defaults({}, "+18633493709", morning) == {"slot_a": "today at 4 PM", "slot_b": "tomorrow at 10 AM", "hbs_number": "eight six three… three four nine… three seven zero nine"}
    assert _jake_defaults({}, "+18633493709", evening)["slot_a"] == "tomorrow at 10 AM"
    assert _jake_defaults({"slot_a": "Friday at 3", "slot_b": "Monday at 9", "hbs_number": "x"}, "+18633493709") == {}


def test_jake_is_the_default_script(monkeypatch):
    from app.voice_agent import llm
    from app.voice_agent.jake import jake_mode
    monkeypatch.delenv("VOICE_AGENT_SCRIPT", raising=False)
    monkeypatch.delenv("VOICE_AGENT_MODE", raising=False)
    assert jake_mode({}) and jake_mode({"seller_first_name": "Linda"}) and jake_mode(None)
    assert "AI Bot Call Script (Jake) v13" in llm.build_system({"seller_first_name": "Linda"})[0]["text"]
    assert not jake_mode({"script": "sam"}) and not jake_mode({"mode": "free"}) and not jake_mode({"mode": "realtime"})
    monkeypatch.setenv("VOICE_AGENT_SCRIPT", "sam")
    assert not jake_mode({}) and jake_mode({"script": "jake"})


def test_jake_decision_uses_the_market_numbers_on_the_lead():
    from app.voice_agent.jake import JakeChecklist

    def verdict(**lead):
        return _jake_call(lead, total_owed="150000").verdict()
    plain, slow = verdict(), verdict(sold_30="2", sold_90="30", sold_180="70", market_pending="5", market_dom="120")
    assert plain.market_factor == 1.0 and slow.market_factor < 1.0       # a market that has slowed discounts the value
    assert slow.owed_share > plain.owed_share and plain.costs > 0        # the fixed costs apply on every call


def test_jake_circles_back_to_open_questions_before_the_ending():
    c = _jake_call(said=[x for i, x in enumerate(JAKE_SAID[:-1]) if i != 2], total_owed="120000", on_title="")   # "who's on title" never said
    c.slots.pop("on_title", None)
    c.slots.pop("bankruptcy", None)                                      # asked, and the seller talked about something else
    n = c.note()
    assert "CIRCLE BACK before the ending" in n and "2. Title" in n and "5. Bankruptcy" not in n.split("CIRCLE BACK")[1]
    assert "your next line is: 2. Title" in n and "5. Bridge Into The Ending →" not in n.split("CIRCLE BACK")[0]
    assert c.ending() is None                                            # no ending while anything is open
    c.mark_said(JAKE_SAID[2])
    c.record({"on_title": "just me", "bankruptcy": "never"})
    assert "CIRCLE BACK" not in c.note() and "5. Bridge Into The Ending" in c.note()
    c.mark_said(JAKE_SAID[-1])
    assert c.ending() == "B"


def _finished_draft(deltas):
    """A draft whose model stream has already ended when the reply starts using it."""
    q = asyncio.Queue()
    res = S.TurnResult()
    for d in deltas:
        res.text += d
        q.put_nowait(d)
        if d == "":
            res.say_done = True
    res.say_done = True                     # </say> was seen long before the queue is read
    q.put_nowait(None)
    return {"key": "x", "task": None, "q": q, "res": res, "note": ""}


def test_finished_draft_is_voiced_as_one_piece(monkeypatch):
    """Call 29 (Jake): a short reply was drafted and finished before the seller's turn ended. Reading it
    back, 'the spoken part is complete' was already true on the first words, so the first words were
    sent and flushed alone and the rest followed as a second utterance: "any | body else"."""
    async def run():
        for deltas in (["[neutral] Got it", ". Okay. And about how many months", " behind is it?", ""],
                       ["[neutral] Got it. Okay. And about how many months", " behind is it?", ""],
                       ["[curious] Okay… and who's on title? Just you, or any", "body else?", ""],
                       ["[curious] Got it. And is the property occupied or", " vacant right now?", ""]):
            sess, _ = make_session(monkeypatch)
            sess.tts, sess.playout = _FakePool(), _StubPlayout()
            sess.brain.add_assistant = lambda *a, **k: None
            await sess._reply(_finished_draft(deltas), "")
            said = sess.tts.all[-1].said
            assert len(said) == 1, said
            assert said[0].rstrip().endswith(("behind is it?", "anybody else?", "vacant right now?"))

    asyncio.run(run())


def test_live_stream_still_speaks_as_soon_as_say_closes(monkeypatch):
    """The fix must not delay a live reply: once </say> arrives the text goes out, tool text or not."""
    async def run():
        sess, _ = make_session(monkeypatch)
        sess.tts, sess.playout = _FakePool(), _StubPlayout()
        sess.brain.add_assistant = lambda *a, **k: None
        fed_at = []

        async def stream_reply(pending, note, res):
            for d in ("Got it. ", "And is it vacant?"):
                res.text += d
                yield d
            res.say_done = True
            yield ""
            fed_at.append(list(sess.tts.all[-1].said))      # what the voice had when </say> was signalled
            await asyncio.sleep(0)

        sess.brain.stream_reply = stream_reply
        await sess._reply(None, "")
        assert fed_at and "".join(fed_at[0]).strip().endswith("vacant?")
        assert len(sess.tts.all[-1].said) == 1

    asyncio.run(run())


def test_a_foreign_test_number_is_callable_only_when_listed_in_full(monkeypatch):
    from app.voice_agent import routes as R
    monkeypatch.setenv("VOICE_AGENT_TEST_NUMBERS", "+12025550143, +925550100000, 925550100001, +92 555 0100002")
    assert R._allowlist() == {"+12025550143", "+925550100000"}      # no plus, or spaces: not accepted for a foreign number
    assert R._test_e164("+925550100000") == "+925550100000"
    assert R._test_e164("925550100000") is None and R._test_e164("+92555") is None
    assert R._us_e164("+925550100000") is None                      # the transfer target stays US-only


def test_jake_never_stops_on_a_lead_in():
    from app.voice_agent import jake as J
    # call 38: each of these was a whole reply, and both sides then waited 5 to 9 seconds
    assert J.lead_in_hanging("[neutral] Okay. So let me just get the basics straight real quick. ")
    assert J.lead_in_hanging("Got it. Okay, Linda. I just want to make sure this is something we can actually buy… So a couple quick numbers. They don't need to be exact.")
    assert J.lead_in_hanging("[warm] Okay. I really appreciate you walking me through all that, Linda. ")
    # a lead-in followed by its question is a normal turn; so is any line that is not a lead-in
    assert not J.lead_in_hanging("Okay. So let me just get the basics straight real quick. Are you the owner, or are you helping someone out with this?")
    assert not J.lead_in_hanging("So a couple quick numbers. They don't need to be exact. Do you know what date the sale is set for?")
    assert not J.lead_in_hanging("Okay… so that's sixty-one days from now.") and not J.lead_in_hanging("Sure, take your time.")
    # the pointer tells him to carry on in the same reply
    c = J.JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID:
        if "couple quick numbers" in line:
            break
        c.mark_said(line)
    c.record({"decision_maker": "owner", "on_title": "just me", "occupancy": "vacant", "condition_1_10": "7"})
    n = c.note()
    if "5. Bridge →" in n:
        assert "do not stop after it" in n and "SAME reply" in n and "5. Sale Date" in n.split("SAME reply")[1]


def test_a_hanging_lead_in_is_picked_up_after_a_short_quiet(monkeypatch):
    async def run():
        sess, _ = make_session(monkeypatch)
        went = []

        async def fake_reply(spec, note_extra):
            went.append(sess.brain.messages[-1]["content"])

        sess._reply = fake_reply
        sess._lead_in = True
        sess.idle_since = time.monotonic() - 0.5            # too soon: the seller may still answer
        await sess._step(); await asyncio.sleep(0)
        assert went == []
        sess.idle_since = time.monotonic() - 1.5
        await sess._step(); await asyncio.sleep(0)
        assert len(went) == 1 and "lead-in with no question" in went[0] and "do not apologise" in went[0]
        assert sess._lead_in is False                        # once only
        sess.idle_since = time.monotonic() - 1.5
        await sess._step(); await asyncio.sleep(0)
        assert len(went) == 1
    asyncio.run(run())


def test_a_seller_handed_to_the_specialist_is_not_hung_up(monkeypatch):
    """Call 39: Ali answered, the seller was moved into the conference, and one second later the
    stream's clean-up hung up the seller's call, ending the conference for everyone."""
    import inspect
    from app.voice_agent import routes as R, transfer as xfer

    async def run(answered):
        sess, _ = make_session(monkeypatch)
        sess.transfer_to, sess.transfer_from, sess.call_sid, sess.pre = "+15555550101", "+15555550102", "CAseller", {}
        sess._vet_end_call = lambda inp: inp
        sess.checklist.transfer_failed = False
        notes, shut = [], []
        sess._system_turn = notes.append

        async def fake_shutdown(why):
            shut.append(why)
        sess._shutdown = fake_shutdown
        seen = {}

        async def fake_transfer(**kw):
            if answered:
                await kw["before_move"]()
                seen["moved_at_move"] = sess.moved
            return answered
        monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)
        await sess._transfer()
        return sess, seen, notes, shut

    sess, seen, notes, shut = asyncio.run(run(True))
    assert seen["moved_at_move"] is True and sess.moved is True and shut == ["transfer"]
    sess, seen, notes, shut = asyncio.run(run(False))
    assert sess.moved is False and notes and "did not pick up" in notes[0]          # nobody answered: the call is still Jake's
    src = inspect.getsource(R)
    assert 'not getattr(sess, "moved", False)' in src.split("await sess.on_stop()")[1].split("_finalize")[0]


def test_no_are_you_still_there_while_the_specialist_rings(monkeypatch):
    async def run():
        sess, _ = make_session(monkeypatch)
        went = []

        async def fake_reply(spec, note_extra):
            went.append(1)
        sess._reply = fake_reply
        sess._transfer_task = asyncio.create_task(asyncio.sleep(5))
        sess.idle_since = time.monotonic() - 11
        await sess._step(); await asyncio.sleep(0)
        assert went == []
        sess._transfer_task.cancel()
    asyncio.run(run())


def test_a_misheard_answer_does_not_leave_notes_behind():
    """Call 39: "it's occupied" was heard as "it's auctioned"; a sale date was saved from it and the
    sale-date question was then skipped."""
    from app.voice_agent import jake as J, stt
    assert {"occupied", "vacant"} <= set(stt.KEYTERMS)
    c = J.JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID:
        c.mark_said(line)
        if "occupied or vacant" in line:
            break
    c.record({"decision_maker": "owner"}); c.turn_done()
    c.record({"sale_date": "already happened"}); c.turn_done()          # "it's auctioned"
    c.turn_done()                                                       # "When did what happen?"
    c.record({"sale_date": "declined"}); c.turn_done()                  # "What sale?"
    assert "sale_date" not in c.missing()
    assert J.RETRACT_RX.search("[calm] Sorry, I may have gotten that wrong. I thought you said the house was auctioned.")
    assert not J.RETRACT_RX.search("Okay, got it. And is the property occupied or vacant right now?")
    assert c.retract() == ["sale_date"] and "sale_date" in c.missing()  # the question will be asked properly
    assert c.slots.get("decision_maker") == "owner"                     # an answer to a question he asked stays
    c.record({"occupancy": "vacant"})
    assert c.retract() == []                                            # asked for: not touched
    p = open("app/voice_agent/prompts/jake_system.md").read()
    assert "SOUNDS like one of the answers you offered" in p and "Sorry, I may have gotten that wrong." in p


# ---- call 43 (Oscar): a faint sound taken as "Yeah.", and "Hey, how d-" written down as "Three, five." ----
def _jake_sess(monkeypatch):
    monkeypatch.setattr(S, "Brain", FakeBrain)
    monkeypatch.setattr(S.judge, "enabled", lambda: False)
    monkeypatch.setattr(S, "BG_TRACKER", False)
    sess = S.CallSession(S.Lead(to="+1", vars=dict(JAKE_LEAD)))
    sess.phase = "talk"
    sess._commit_turn = lambda: asyncio.sleep(0)
    replies = []

    async def fake_reply(spec, note_extra):
        replies.append(sess._last_seller_text)
    sess._reply = fake_reply
    return sess, replies


def test_a_sound_far_below_the_sellers_voice_is_not_their_yeah(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess._seller_levels.extend([-22.0, -20.0, -24.0])
        sess.last_sam_text = "Got it. And is the property occupied or vacant right now?"
        sess._turn_level = -50.0
        await sess._end_turn("Yeah.")
        await asyncio.sleep(0)
        assert "faint_dropped" in [e["kind"] for e in sess.events] and replies == []
        sess._turn_level, sess._turn_voice_ms = -27.0, 320   # a quiet but real "yeah" is theirs
        await sess._end_turn("Yeah.")
        await asyncio.sleep(0)
        assert replies == ["Yeah."]
        sess._turn_level = -50.0                        # real words are never dropped, quiet or not
        await sess._end_turn("It's vacant right now.")
        await asyncio.sleep(0)
        assert replies[-1] == "It's vacant right now."
    asyncio.run(run())


def test_no_level_check_before_the_seller_has_been_heard(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess._turn_level, sess._turn_voice_ms = -50.0, 320
        await sess._end_turn("Yeah.")
        await asyncio.sleep(0)
        assert replies == ["Yeah."]
    asyncio.run(run())


def test_a_yeah_with_no_voice_behind_it_is_dropped_and_gets_no_stale_finished_score(monkeypatch):
    """Gemini, review 7: the voice detector heard nobody, yet the "finished" score left over from "Seven."
    ended the "Yeah." turn at once."""
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess.svad = object()
        sess._turn_level, sess._turn_voice_ms = -48.0, 0
        sess.last_sam_text = "Got it. And is the property occupied or vacant right now?"
        await sess._end_turn("Yeah.")
        await asyncio.sleep(0)
        ev = [e for e in sess.events if e["kind"] == "faint_dropped"]
        assert replies == [] and ev and ev[0]["voiced_ms"] == 0

        sess, ended = make_session(monkeypatch)
        sess.svad, sess.smart_turn = object(), object()
        now = time.monotonic()
        sess.vad_last = sess._st_key = now - 6.0       # the last voice was the previous answer
        sess._st_p = 0.97
        sess.last_sam_text = "A seven… okay. What makes it a seven?"
        sess.partial, sess.p_turn = "Yeah.", 0.1
        sess.last_speech = now - 0.65
        await sess._step()
        assert ended == []                              # the bare-yeah hold stands
    asyncio.run(run())


def test_the_held_level_ignores_a_click_and_learns_from_real_turns(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        quiet, loud = bytes([0xFF]) * 160, bytes([0x9A]) * 160
        for f in [quiet] * 6 + [loud] + [quiet] * 6:
            sess._vad(f)
        assert sess._turn_level < -60
        for f in [loud] * 6:
            sess._vad(f)
        assert sess._turn_level > -40
        await sess._end_turn("No, I'm the owner.")
        assert len(sess._seller_levels) == 1 and sess._turn_level == -120.0
    asyncio.run(run())


def test_a_bare_yeah_does_not_answer_what_makes_it_a_seven(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess.last_sam_text = "A seven… okay. What makes it a seven?"
        await sess._end_turn("Yeah.")
        await asyncio.sleep(0)
        assert replies == [] and "ack_not_answer" in [e["kind"] for e in sess.events] and sess._open_wait_at
        # they stay quiet: he asks again, once
        sess._open_wait_at = time.monotonic() - S.OPEN_WAIT - 0.1
        sess.last_speech = time.monotonic() - S.OPEN_WAIT - 0.1
        sess.idle_since = time.monotonic() - 1
        await sess._step()
        await asyncio.sleep(0)
        assert "open_question_again" in [e["kind"] for e in sess.events]
        assert "not an answer" in sess.brain.messages[-1]["content"]
        # a second bare "yeah" goes through: he never waits forever
        sess.last_sam_text = "What is it that makes it a seven?"
        await sess._end_turn("Yeah.")
        await asyncio.sleep(0)
        assert replies[-1] == "Yeah."
    asyncio.run(run())


def test_a_real_answer_or_a_yes_no_question_is_untouched(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess.last_sam_text = "A seven… okay. What makes it a seven?"
        await sess._end_turn("Yeah, it's just dated.")
        await asyncio.sleep(0)
        sess.last_sam_text = "Hey Linda, is now still a good time?"
        await sess._end_turn("Yeah.")
        await asyncio.sleep(0)
        assert replies == ["Yeah, it's just dated.", "Yeah."]
    asyncio.run(run())
    from app.voice_agent import jake
    assert jake.asks_open("[curious] A five… okay. What makes it a five?")
    assert jake.asks_open("Okay, about $200,000… And what's included in that?")
    assert not jake.asks_open("What makes it a seven? Gotcha. And is there anything bigger going on with it?")
    assert not jake.asks_open("And is the property occupied or vacant right now?")


def test_words_said_over_jake_cannot_replace_an_answer_already_given(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess.checklist.record({"condition_1_10": "7"})

        async def fake_track(client, model, last_sam, seller, known, fields=None):
            return fake_track.out
        monkeypatch.setattr(S, "track_answers", fake_track)
        full = "Gotcha. And is there anything bigger going on with it? I'll run through a quick list… Any roof or water leaks?… Fire damage?"
        # call 43: "Three, five." over the start of the big-problems list
        fake_track.out = {"condition_1_10": "5"}
        await sess._track("Gotcha.", "Three, five.", True, "Gotcha. " + full)
        assert sess.checklist.slots["condition_1_10"] == "7"
        assert [e for e in sess.events if e["kind"] == "answer_kept"][0]["ignored"] == {"condition_1_10": "5"}
        # the answer to the question he was cut off from is still taken
        fake_track.out = {"bp_fire": "no", "bp_roof": "no"}
        await sess._track("Gotcha.", "Oh, no, no. No fire damages. No water leaks either.", True, "Gotcha. " + full)
        assert sess.checklist.slots["bp_fire"] == "no" and sess.checklist.slots["bp_roof"] == "no"
        # a blip over him cannot fill a blank nobody asked about; a full sentence can
        fake_track.out = {"months_behind": "3"}
        await sess._track("Gotcha.", "Three.", True, "Gotcha. " + full)
        assert "months_behind" not in sess.checklist.slots
        await sess._track("Gotcha.", "By the way I'm three months behind on it.", True, "Gotcha. " + full)
        assert sess.checklist.slots["months_behind"] == "3"
        # a clean turn still corrects an earlier answer
        fake_track.out = {"condition_1_10": "5"}
        await sess._track("Okay.", "Actually, call it a five.", False, "Okay.")
        assert sess.checklist.slots["condition_1_10"] == "5"
    asyncio.run(run())


def test_a_transcript_that_flips_completely_marks_the_turn_unreliable(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess._on_partial("Hey, how did-", 0.2)
        sess._on_partial("Hey, how did you", 0.2)
        assert not sess._turn_unstable
        sess._on_partial("Three, five.", 0.9)
        assert sess._turn_unstable
        await sess._end_turn("Three, five.")
        assert sess._turn_overlap and not sess._turn_unstable
    asyncio.run(run())


def test_a_bare_word_the_transcriber_takes_back_is_not_answered(monkeypatch):
    """Replay of call 43: "Yeah." was a first guess; the final words for that audio were none."""
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess.brain.messages.append({"role": "user", "content": "Yeah."})
        sess._sent_partial, sess._sent_turn = "Yeah.", "Yeah."
        sess.reply_task = asyncio.create_task(asyncio.sleep(5))
        sess._reply_has_audio = False
        sess._expect_commits, sess._expect_until = 1, time.monotonic() + 1
        sess._on_commit("")
        await asyncio.sleep(0)
        ev = [e for e in sess.events if e["kind"] == "echo_empty"]
        assert ev and ev[0]["retracted"] and sess.reply_task.cancelled()
        assert not [m for m in sess.brain.messages if m.get("content") == "Yeah."]
        # real words are never taken back this way, and nothing is undone once he is audible
        sess.brain.messages.append({"role": "user", "content": "It's vacant."})
        sess._sent_partial, sess._sent_turn = "It's vacant.", "It's vacant."
        sess.reply_task = asyncio.create_task(asyncio.sleep(5))
        sess._expect_commits, sess._expect_until = 1, time.monotonic() + 1
        sess._on_commit("")
        await asyncio.sleep(0)
        assert not sess.reply_task.cancelled() and sess.brain.messages[-1]["content"] == "It's vacant."
        sess.reply_task.cancel()
    asyncio.run(run())


def test_a_refused_commit_stops_the_wait_for_its_echo(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess._expect_commits, sess._expect_until = 1, time.monotonic() + 1.5
        sess._on_partial("I owe about", 0.1)
        assert sess.partial == ""                       # deaf while the echo is awaited
        sess._on_no_commit("commit_throttled")
        sess._on_partial("I owe about", 0.1)
        assert sess.partial == "I owe about" and "no_commit" in [e["kind"] for e in sess.events]
    asyncio.run(run())


def test_a_dropped_sound_does_not_postpone_the_are_you_there_check(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess.svad = object()
        quiet_since = time.monotonic() - 8.0
        sess.last_speech = quiet_since
        sess._on_partial("Yeah.", 0.4)                  # written down with no voice behind it
        assert sess.last_speech > quiet_since
        sess._turn_level, sess._turn_voice_ms = -50.0, 0
        await sess._end_turn("Yeah.")
        assert sess.last_speech == quiet_since and "faint_dropped" in [e["kind"] for e in sess.events]
    asyncio.run(run())


def test_pauses_inside_a_list_are_left_longer(monkeypatch):
    assert S.LIST_RX.search("Gotcha. Now I'm going to name a few of the big problems a house can have. Let me go through the whole list")
    from app.voice_agent.jake import JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    assert "big_problems" in c.mark_said("Gotcha. Now I'm going to name a few of the big problems a house can have. Let me go through "
                                         "the whole list, and then tell me if any of them apply to yours… Any roof or water leaks?")
    assert S.LIST_RX.search("Got it, no mold… And the rest: foundation problems?")
    assert S.LIST_RX.search("Okay, good to know. And anything updated in the last five years? Roof, AC")
    assert not S.LIST_RX.search("Okay. And about how many months behind is it?")
    assert S.LIST_PAUSE_MS > S.SILENCE_CAP_MS


def test_words_finished_before_jakes_question_was_audible_do_not_answer_it(monkeypatch):
    class Line:                                    # the playback side: his line has finished playing
        speaking = False
        last_voice_frame_at = 0.0

    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess.svad, sess.playout = object(), Line()
        notes = []

        async def fake_reply(spec, note_extra):
            replies.append(sess._last_seller_text)
            notes.append(note_extra)
        sess._reply = fake_reply
        now = time.monotonic()
        # call 46: "You got it." (about the email) ended 0.5 s before the next question could be heard
        sess._turn_decided_at = now - 6.0          # "Yeah." was accepted, and his next line answered it
        sess.reply_started, sess.vad_last = now - 4.5, now - 5.0
        sess.playout.last_voice_frame_at = now - 0.8
        sess.last_sam_text = "[calm] Is there anything that would stop you from being able to take that call? "
        sess._turn_voice_ms = 400
        await sess._end_turn("You got it.")
        await asyncio.sleep(0)
        ev = [e for e in sess.events if e["kind"] == "said_before_question"]
        assert ev and ev[0]["text"] == "You got it." and replies == []
        assert "seller" not in [e["kind"] for e in sess.events]
        # the real answer then gets a reply, and that reply is told what was said before the question
        sess.vad_last, sess._turn_voice_ms = time.monotonic() - 0.3, 900
        await sess._end_turn("No, I don't think so. I didn't have any plans.")
        await asyncio.sleep(0)
        assert replies == ["No, I don't think so. I didn't have any plans."]
        assert '"You got it."' in notes[0] and "not an answer" in notes[0] and not sess._next_note
        # an answer that starts while he is still asking is theirs (people answer before a question ends)
        now = time.monotonic()
        sess._turn_decided_at, sess.reply_started, sess.vad_last = now - 6.0, now - 3.0, now - 2.6
        sess.playout.last_voice_frame_at = now - 0.8
        await sess._end_turn("Yeah, that works.")
        await asyncio.sleep(0)
        assert replies[-1] == "Yeah, that works." and len([e for e in sess.events if e["kind"] == "said_before_question"]) == 1
        # a line with no question, a one-word line, an older line, or the rule switched off: nothing is held back
        for sam, started, frame_end, on in (("Okay. Got it.", 4.5, 0.8, True), ("Okay?", 4.5, 4.0, True),
                                            ("And who is on title?", 9.0, 0.8, True), ("And who is on title?", 4.5, 0.8, False)):
            now = time.monotonic()
            monkeypatch.setattr(S, "EARLY_WORDS_ON", on)
            sess._turn_decided_at, sess.reply_started, sess.vad_last = now - 6.0, now - started, now - 5.0
            sess.playout.last_voice_frame_at, sess.last_sam_text = now - frame_end, sam
            await sess._end_turn("And the roof too.")
            await asyncio.sleep(0)
            assert len([e for e in sess.events if e["kind"] == "said_before_question"]) == 1, sam
    asyncio.run(run())


def test_no_hang_up_over_a_seller_who_is_still_talking(monkeypatch):
    async def run():
        monkeypatch.setattr(S, "GOODBYE_QUIET", 0.05)
        sess, replies = _jake_sess(monkeypatch)
        sess.svad = object()
        sess.phase = "ending"
        sess.vad_last = time.monotonic() - 1.0
        # nobody spoke over the closing line: hang up at once, with no wait at all
        sess._under_sam_voice = 0.0
        t0 = time.monotonic()
        assert await sess._goodbye_talked_over() is False and sess.phase == "ending" and time.monotonic() - t0 < 0.02
        # a short real word under it counts as much as a sentence
        sess._under_sam_voice, sess.partial = 0.3, "Wait."
        assert await sess._goodbye_talked_over() is True and sess.phase == "talk"
        sess.phase, sess._next_note = "ending", ""
        sess._reset_turn()
        # "go ahead" / "I'm listening" is not a goodbye
        sess._under_sam_voice, sess.partial = 0.8, "Okay, but can you call tomorrow?"
        assert await sess._goodbye_talked_over() is True
        sess.phase, sess._next_note = "ending", ""
        sess._reset_turn()
        # "okay, thank you, bye" over it is a goodbye, not a reason to stay
        sess._under_sam_voice, sess.partial = 1.1, "Okay, thank you. Bye."
        assert await sess._goodbye_talked_over() is False and sess.phase == "ending"
        # call 46: the seller's real answer, spoken over "You'll hear from Mike today at 4 PM. Take care."
        sess._under_sam_voice, sess.partial = 2.6, "No, I don't think so. I didn't have any plans."
        assert await sess._goodbye_talked_over() is True
        ev = [e for e in sess.events if e["kind"] == "goodbye_talked_over"]
        assert sess.phase == "talk" and ev[-1]["hung_up"] is False and "closing line" in sess._next_note
        assert sess._turn_text() == "No, I don't think so. I didn't have any plans."   # it becomes a normal turn
        # switched off: the old behaviour
        monkeypatch.setattr(S, "GOODBYE_VOICE", 0.0)
        sess.phase = "ending"
        assert await sess._goodbye_talked_over() is False
    asyncio.run(run())


def test_the_goodbye_is_only_locked_once_it_is_heard(monkeypatch):
    async def run():
        sess, replies = _jake_sess(monkeypatch)
        # the closing line has been written but not a sound of it has played: the seller's words still cancel it
        sess._closing_pending, sess._ending_outcome = True, {"outcome": "pass_off"}
        assert sess.phase == "talk"
        await sess._barge_in("No, I don't think so.")
        assert not sess._closing_pending and sess._ending_outcome is None and sess.phase == "talk"
        assert "goodbye_cancelled" in [e["kind"] for e in sess.events]
        # once its first sound plays it is locked, and a line held for the seller is let go
        sess._closing_pending, sess._paused_at = True, 1.0
        sess._lock_ending()
        assert sess.phase == "ending" and not sess._closing_pending and not sess._paused_at
    asyncio.run(run())


def test_words_parked_before_a_question_get_the_question_asked_again_after_a_short_quiet(monkeypatch):
    async def run():
        monkeypatch.setattr(S, "OPEN_WAIT", 0.0)
        sess, replies = _jake_sess(monkeypatch)
        added = []
        sess.brain.add_user = added.append
        started = []

        async def fake_reply(spec, note_extra):
            started.append(note_extra)
        sess._reply = fake_reply
        sess._open_wait_at = time.monotonic() - 1.0
        sess._ask_again_note = "[SYSTEM: the seller has not answered your last question: ask again]"
        sess.last_speech = time.monotonic() - 5.0
        await sess._step()
        await asyncio.sleep(0)
        assert added and "has not answered your last question" in added[0] and started == [""] and not sess._ask_again_note
    asyncio.run(run())


def test_a_yeah_said_over_the_end_of_a_yes_no_question_is_the_answer(monkeypatch):
    class Line:
        speaking = False
        last_voice_frame_at = 0.0

    async def run():
        sess, replies = _jake_sess(monkeypatch)
        sess.svad, sess.playout = object(), Line()
        now = time.monotonic()
        sess.playout.last_voice_frame_at = now
        sess.reply_text = "[casual] Okay. I'm showing 3 beds, 2 baths, about fourteen hundred square feet. Does that sound right? "
        # "Yeah." over "…sound right?": a real voice, in the closing stretch of the question
        sess.partial, sess._under_sam_voice, sess.vad_last = "Yeah.", 0.3, now - 0.5
        assert sess._answered_in_the_question() is True
        # the same word said back at "3 beds" is a listening sound, not the answer
        sess.vad_last = now - 4.0
        assert sess._answered_in_the_question() is False
        # no voice was heard under him (his own echo, or the transcriber guessing): never kept
        sess.vad_last, sess._under_sam_voice = now - 0.5, 0.0
        assert sess._answered_in_the_question() is False
        sess._under_sam_voice = 0.3
        # "mm-hmm" and "okay" are not a yes; an open question has no yes/no answer; a statement has none at all
        sess.partial = "Mm-hmm."
        assert sess._answered_in_the_question() is False
        sess.partial, sess.reply_text = "Yeah.", "[curious] A seven… okay. What makes it a seven? "
        assert sess._answered_in_the_question() is False
        sess.reply_text = "[neutral] Got it. Let me get that down."
        assert sess._answered_in_the_question() is False
        # switched off: the old behaviour
        sess.reply_text = "Does that sound right?"
        assert sess._answered_in_the_question() is True
        monkeypatch.setattr(S, "EARLY_YES_ON", False)
        assert sess._answered_in_the_question() is False
        monkeypatch.setattr(S, "EARLY_YES_ON", True)
        # once kept, the filters for words under his voice do not throw it away, even after another "Yeah."
        sess._early_answer, sess._was_busy = True, True
        sess._last_seller_words, sess._interrupt_p[S._norm("Yeah.")] = ["yeah"], 0.02
        sess.partial, sess.last_speech = "Yeah.", time.monotonic() - 0.1
        await sess._step()
        kinds = [e["kind"] for e in sess.events]
        assert "repeat_dropped" not in kinds and "under_sam_dropped" not in kinds and sess._turn_text() == "Yeah."
        # without the mark, the same word is dropped as before
        sess._was_busy = True
        await sess._step()
        assert "repeat_dropped" in [e["kind"] for e in sess.events]
    asyncio.run(run())


def test_the_two_lists_as_picked_by_ear_on_2026_12_29():
    """voice-audition-elevenlabs/list-test: damage-3-four-groups, updates-2-with-set-up."""
    from app.voice_agent import jake
    script = open(os.path.join(os.path.dirname(jake.__file__), "prompts", "jake_script_v13.md")).read()
    assert "Any roof or water leaks, fire damage, or mold? Any foundation problems, or soft or sagging floors?" in script
    assert "Fire damage?… Mold?…" not in script                      # eleven one-item questions sounded robotic
    new = ("Okay, good to know. Now I'll name a few things that might have been updated in the last five years. "
           "Let me go through them, and then tell me which ones apply. The roof, the AC or furnace")
    assert new in script and S.LIST_RX.search(new)
    c = jake.JakeChecklist(dict(JAKE_LEAD))
    assert "updates" in c.mark_said(new)


# ---- Call 47 (2026-12-29, a deliberately difficult seller), replayed on the pointer and the turn rules ----
def _call47():
    from app.voice_agent import jake
    c = jake.JakeChecklist(dict(JAKE_LEAD))
    def say(text): return c.mark_said(text)
    def hear(**kw):
        c.record(kw); c.turn_done()
    return jake, c, say, hear


def test_call47_a_seller_who_moved_out_is_still_asked_when_he_was_last_inside():
    jake, c, say, hear = _call47()
    say("Got it. And is the property occupied or vacant right now?")
    hear(occupancy="occupied by son; seller and wife moved out")
    assert c._lives_there() is False and c.applies("last_inside") and "last_inside" in c.missing()
    c.slots["occupancy"] = "me and my wife live there"
    assert c._lives_there() is True and not c.applies("last_inside")
    c.slots["occupancy"] = "my son lives there, I don't live there"
    assert c._lives_there() is False


def test_call47_only_true_lead_ins_are_chained():
    jake, c, say, hear = _call47()
    note = c.note()                                  # first step: the status frame (it ends on its own question)
    assert "Status Frame" in note and "no question in it" not in note
    for line, ans in (("see if we're even a fit. Would that help?", {}), ("Are you the owner, or helping?", {"decision_maker": "owner"}),
                      ("who's on title?", {"on_title": "me and my wife"}), ("Does that sound right?", {"property_details": "3/2"}),
                      ("occupied or vacant right now?", {"occupancy": "we live there"}),
                      ("A 10 is brand new… Which one sounds closest?", {"condition_1_10": "7"})):
        say(line); hear(**ans)
    note = c.note()
    assert "What makes it a [N]?" in note and "no question in it" not in note          # it IS a question
    assert "NO script line or script question after it" in note                         # an objection is answered by itself
    say("A seven… okay. What makes it a seven?")
    hear(condition_why="just needs paint")
    assert c.done("condition_why") and c.slots["condition_why"] == "just needs paint"
    # the two real lead-ins still chain
    for k in ("big_problems", "updates"):
        c.asked[k] = 1
    for k in jake.BIG_ITEMS:
        c.slots[k] = "no"
    c.slots["updates"] = "none"
    c.last_step = "updates"
    assert "5. Bridge" in c.note() and "no question in it" in c.note()


def test_call47_what_makes_it_a_five_never_comes_back_after_its_moment():
    jake, c, say, hear = _call47()
    for k in ("status_frame", "decision_maker", "on_title", "property_details", "occupancy"):
        c.asked[k] = 1
    c.slots.update(decision_maker="owner", on_title="both", property_details="3/2", occupancy="we live there")
    say("A 10 is brand new… Which one sounds closest?")
    hear()                                                    # "about a five, about a seven": nothing saved
    assert say("A five or a seven… If you had to pick one? And what makes it that number?") == ["condition_1_10", "condition_why"]
    hear()
    assert c.done("condition_why")                            # a follow-up is asked once
    say("Gotcha. Now I'm going to name a few of the big problems a house can have.")
    assert not c.applies("condition_why") and "condition_why" not in c.missing()
    # "And the rest: the AC…" is the updates list, "And the rest: mold…" the big problems
    assert say("Got it. And the rest: the AC or furnace, the kitchen, the baths?") == ["updates"]
    assert say("Got it. And the rest: mold, foundation problems?") == ["big_problems"]
    # once the closing bridge is said, the questions are over whatever is open
    assert c.missing()
    say("Okay. I really appreciate you walking me through all that, Pat.")
    assert c.missing() == [] and "Every script step is done" in c.note()
    c.record({"importance_now": "now", "email": "pat@example.com"})       # "tomorrow at ten" is not "wants to sell now"
    assert "importance_now" not in c.slots and c.slots["email"] == "pat@example.com"
    assert "importance_now" not in c.track_fields() and "email" in c.track_fields()
    c.record({"condition_1_10": "7"})                        # a late answer to a question that WAS asked is still taken
    assert c.slots["condition_1_10"] == "7"


def test_call47_the_note_taker_cannot_invent_a_condition_number():
    jake, c, say, hear = _call47()
    say("A 10 is brand new… Which one sounds closest?")
    assert c.record({"condition_1_10": "needs some paint"}) == []          # a description is not a number
    assert c.record({"condition_1_10": "ambiguous: 5 or 7"}) == [] and c.ambiguous["condition_1_10"] == "5 or 7"
    assert "Which one fits best?" in c.note() and "condition_1_10" not in c.slots
    assert c.record({"condition_1_10": "5 or 7"}) == []
    assert c.record({"condition_1_10": "7"}) == ["condition_1_10"] and not c.ambiguous
    assert "Which one fits best?" not in c.note()
    assert c.record({"condition_1_10": "about a 6"}) == ["condition_1_10"]
    assert c.record({"sale_date": "n/a"}) == []                              # nothing is n/a before it is asked
    say("Do you know what date the sale is set for?")
    assert c.record({"sale_date": "n/a"}) == ["sale_date"]


def test_call47_cannot_remember_is_an_answer_and_two_asks_is_the_limit():
    jake, c, say, hear = _call47()
    say("Okay. And about how many months behind is it?")
    hear(months_behind="unknown")
    assert c.done("months_behind") and "months_behind" not in c.missing()
    c2 = _call47()[1]
    c2.mark_said("how many months behind is it?"); c2.mark_said("About how many months behind is it?")
    assert c2.done("months_behind") and "5. Months Behind" in c2.note().split("FINISHED")[0].split("Asked twice")[-1] or "Asked twice with no answer" in c2.note()
    assert "months_behind" in c2.unanswered()
    c.record({"bp_mold": "unknown", "bp_roof": "no"})
    assert "mold" not in c.slots.get("big_problems", "")                    # "not sure" is not a yes


def test_call47_unfinished_phrases_keep_the_turn_open():
    for t in ("Um, I'd say about", "Uh, I mean", "Uh, I mean-", "It's probably around", "I think it's", "Let me think", "I'd say"):
        assert S._open_ended(t), t
    for t in ("What are you talking about?", "That's what I'm worried about.", "It was about five.", "Uh, about four months.",
              "Yeah, that sounds about right.", "December 31st.", "I don't know what you mean.", "What do you mean?",
              "Not that I can think about.", "I'm the owner."):
        assert not S._open_ended(t), t


def test_call47_a_false_start_stays_a_false_start():
    assert S._keep_false_starts("I'd say about a fi- about a seven.", "I'd say about a five, about a seven.") == "I'd say about a fi- about a seven."
    assert S._keep_false_starts("It's a seven.", "It's a seven, maybe.") == "It's a seven, maybe."              # nothing cut off
    assert S._keep_false_starts("we owe a hun- a hundred ten", "we owe a hundred a hundred ten") == "we owe a hundred a hundred ten"  # "hundred" was said
    assert S._keep_false_starts("about fi- five", "about five five") == "about five five"


def test_call47_stage2_stop_sound_and_recovery(monkeypatch):
    """Call 47, second round: the fade always runs its whole length, lone "I"/"It" are not listening sounds, a
    sound that cuts Jake's line and comes to nothing is followed by "I'm here" and the line again, the
    callback number is said digit by digit with its pauses kept, and line noise at pickup starts nothing."""
    from app.voice_agent import playout as P, session as S
    from app.voice_agent.routes import _say_phone
    import inspect
    assert P.FADE_FRAMES == 9 and "lv < self._gap()" not in inspect.getsource(P.Playout._run if hasattr(P.Playout, "_run") else P.Playout).split("if self._stopping:")[1][:400]
    assert S.HOLD_AFTER == 0.6
    for t in ("I", "It", "Got", "See", "it got"):
        assert not S._is_backchannel(t), t
    for t in ("Got it.", "I see.", "Yeah, got it.", "Mm-hmm.", "Okay, I see."):
        assert S._is_backchannel(t), t
    said = _say_phone("+18633493709")
    assert said == "eight six three… three four nine… three seven zero nine" and S.PHONE_SAID_RX.search("from " + said + "… Do you have")
    assert not S.PHONE_SAID_RX.search("three beds, two baths, and one more thing")

    async def run():
        sess, _ = make_session(monkeypatch)
        went = []

        async def fake_reply(spec, note_extra):
            went.append(sess.brain.messages[-1]["content"])

        sess._reply = fake_reply
        sess._cut_line = {"heard": "Alright. Now, the total payoff…", "rest": "Do you have a rough idea of what's owed all together?"}
        sess._interrupted_at = time.monotonic() - 0.8          # too soon: they may be about to speak
        sess.vad_last = time.monotonic() - 0.8
        await sess._step(); await asyncio.sleep(0)
        assert went == []
        sess._interrupted_at = sess.vad_last = time.monotonic() - 1.8
        await sess._step(); await asyncio.sleep(0)
        assert len(went) == 1 and "I'm here." in went[0] and "rough idea of what's owed" in went[0]
        assert "interrupt_recovered" in [e["kind"] for e in sess.events] and sess._interrupted_at == 0.0
        await sess._step(); await asyncio.sleep(0)
        assert len(went) == 1                                  # once only
    asyncio.run(run())


def test_call47_line_noise_at_pickup_does_not_start_the_opener(monkeypatch):
    """Call 47: "Mike." appeared 0.3 s after connecting with no voice on the line; "Hey, Oscar?" was said to nobody."""
    async def run(voice_ms):
        sess, _ = make_session(monkeypatch)
        played = []

        async def play(key):
            played.append(key)

        async def commit():
            pass

        sess._play_fixed, sess._commit_turn = play, commit
        sess.svad = object()
        sess.phase = "waiting_hello"
        sess.connected_at = time.monotonic() - 0.4
        sess.partial, sess._turn_voice_ms = "Mike.", voice_ms
        sess.last_speech = time.monotonic() - 0.6
        await sess._step()
        return played, sess.phase, [e["kind"] for e in sess.events]

    played, phase, kinds = asyncio.run(run(0))
    assert played == [] and phase == "waiting_hello" and "pickup_noise" in kinds
    played, phase, kinds = asyncio.run(run(320))
    assert played == ["opener"] and phase == "talk" and "pickup_speech" in kinds


BP_FULL = ("Gotcha. Now I'm going to name a few of the big problems a house can have. Let me go through the whole list, and then "
           "tell me if any of them apply to yours… Any roof or water leaks, fire damage, or mold? Any foundation problems, or soft "
           "or sagging floors? Plumbing, sewer, or electrical problems? And termites or pests, a lot to clean out, code violations, "
           "or any work done without permits?")


def test_sim_big_problems_list_is_read_once():
    """Simulations of 2026-12-30 (calls 01, 03, 10): every item the seller did not name was read back as
    "And the rest: …", up to three passes. An item Jake said and the seller left out is a no."""
    from app.voice_agent.jake import BIG_ITEMS, NOT_MENTIONED, JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID[:7]:
        c.mark_said(line)
    c.mark_said(BP_FULL)
    assert c.bp_said == set(BIG_ITEMS)
    n = c.note()                                         # the notes have not landed yet: nothing tells him to read it back
    assert "And the rest" not in n and "You were cut off" not in n
    c.record({"bp_roof": "yes: leaks a little", "bp_fire": "no", "bp_plumbing": "yes: old but works"})
    assert not c.open_items() and c.done("big_problems")
    assert c.slots["bp_code"] == NOT_MENTIONED and c.slots["bp_foundation"] == NOT_MENTIONED
    assert c.slots["big_problems"] == "roof or water leaks: yes: leaks a little; plumbing or sewer problems: yes: old but works"
    assert "big_problems" not in c.missing() and "And the rest" not in c.note()
    c.record({"bp_foundation": "yes: a crack in the basement wall"})      # said later: still noted
    assert "foundation problems: yes" in c.slots["big_problems"]


def test_sim_list_closes_when_jake_moves_on_and_only_unsaid_items_come_back():
    from app.voice_agent.jake import NOT_MENTIONED, JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID[:7]:
        c.mark_said(line)
    c.mark_said(BP_FULL)                                 # the seller answered with a complaint: nothing was noted
    c.mark_said(JAKE_SAID[8])                            # Jake went on to the updates
    assert not c.open_items() and c.slots["bp_roof"] == NOT_MENTIONED and c.slots["big_problems"] == "none"
    assert "big_problems" not in c.missing()             # never circled back to before the ending
    # cut off after three items: only what he never said is offered again
    c2 = JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID[:8]:
        c2.mark_said(line)
    assert c2.bp_said == {"bp_roof", "bp_fire", "bp_mold"}
    c2.record({"bp_roof": "no"})
    assert c2.slots["bp_fire"] == NOT_MENTIONED and "bp_foundation" in c2.open_items()
    n = c2.note()
    assert "And the rest: foundation problems" in n and "fire damage" not in n.split("And the rest:")[1].split("?")[0]


def test_sim_pointer_names_the_lines_after_the_next_one():
    """Call 10: "the house is in my name", then "Are you the owner?" at the very end. The notes can miss a fact
    given in passing, so the writer is told what comes after the next line and to skip what it has heard."""
    from app.voice_agent.jake import JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    c.mark_said(JAKE_SAID[0])
    n = c.note()
    assert "BEFORE you ask that line" in n and "who's on title" in n.split("BEFORE you ask that line")[1]


def test_sim_note_taker_and_rules_cover_the_reasks():
    from app.voice_agent import llm
    from app.voice_agent.jake import FIELDS, _UNSURE
    assert "in their name" in FIELDS["decision_maker"] and "me and my husband" in FIELDS["on_title"]
    assert "answers nothing and declines nothing" in llm._TRACK_HEAD
    assert _UNSURE.match("not mentioned")
    rules = open("app/voice_agent/prompts/jake_system.md").read()
    for must in ("read ONCE", "Ask permission once", "check the whole call", "Never give the same answer twice", "names a doubt about the next call"):
        assert must in rules, must
    assert "until every item on the big-problems list has an answer" not in rules
    obj = open("app/voice_agent/prompts/jake_objections_v13.md").read()
    assert obj.count("We're an investment company, and we operate nationwide.") == 3 and "that's not one I can answer" not in obj


def test_sim_weak_notes_never_replace_a_real_answer_and_unknown_is_not_a_major_problem():
    from app.voice_agent.jake import JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID:
        c.mark_said(line)
    c.record({"bankruptcy": "never"})
    c.record({"bankruptcy": "declined"})                     # a complaint, noted as a refusal
    assert c.slots["bankruptcy"] == "never"
    c.record({"decision_maker": "declined"})                 # not the question he just asked
    assert "decision_maker" not in c.slots
    c.record({"bankruptcy": "dismissed in 2020"})            # a real correction still lands
    assert c.slots["bankruptcy"] == "dismissed in 2020"
    # the deal check: "unknown" and "not mentioned" on roof / fire / mold / foundation are not a yes
    c2 = JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID[:7]:
        c2.mark_said(line)
    c2.mark_said(BP_FULL)
    c2.record({"bp_plumbing": "yes: toilet backs up", "bp_mold": "unknown"})
    from app.voice_agent.jake import _UNSURE, _is_no
    assert not any(not _is_no(c2.slots[k]) and not _UNSURE.match(c2.slots[k]) for k in ("bp_roof", "bp_fire", "bp_mold", "bp_foundation"))
    assert "wins over every POINTER line" in open("app/voice_agent/prompts/jake_system.md").read()


def test_sim_owner_follows_from_title_and_the_decision_is_ready_for_the_closing_line():
    from app.voice_agent.jake import JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    c.mark_said(JAKE_SAID[0])
    assert "decision_maker" in c.record({"on_title": "just me, it's in my name"})
    assert c.slots["decision_maker"] == "owner (on title)" and c.done("decision_maker")
    c2 = JakeChecklist(dict(JAKE_LEAD))
    c2.record({"on_title": "the bank and the estate"})
    assert "decision_maker" not in c2.slots
    assert "Skip any the seller has already answered" in open("app/voice_agent/jake.py").read()


def test_sim_pointer_never_shows_a_name_placeholder():
    from app.voice_agent.jake import JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID[:9]:
        c.mark_said(line)
        assert "[First Name]" not in c.note()
    assert "Linda" in c.note()
    c2 = JakeChecklist({k: v for k, v in JAKE_LEAD.items() if k != "seller_first_name"})
    assert "[First Name]" not in c2.note()


def test_early_facts_are_saved_skipped_and_said_back_once():
    """User, 2026-12-30: an answer given before its question is saved, the question is skipped, and the facts the
    deal rests on are said back once. Simulations 04 and 12: the opening speech and the scale came anyway."""
    from app.voice_agent.jake import JakeChecklist
    c = JakeChecklist(dict(JAKE_LEAD))
    assert c.applies("status_frame")
    c.record({"property_details": "3 bed, 2 bath", "occupancy": "vacant since August", "total_owed": "96000",
              "months_behind": "7", "on_title": "me and my ex", "condition_1_10": "ambiguous: 7 or unsure"})
    assert c.slots["condition_1_10"] == "7"                       # "a seven maybe" is a seven
    assert not c.applies("status_frame") and "status_frame" not in c.missing()
    n = c.note()
    assert "GIVEN BEFORE YOU ASKED" in n and "the total owed = 96000" in n and "who is on title = me and my ex" in n
    assert "Do NOT read the scale" in n and "5 = needs paint and updating" in n
    assert "property_details" not in c.early and "occupancy" not in c.early       # only acknowledged
    for k in ("total_owed", "months_behind", "on_title", "condition_1_10"):
        assert k not in c.missing()
    c.mark_said("Got it. And when's the last time you were actually inside?")
    assert "GIVEN BEFORE YOU ASKED" in c.note()                   # offered in one more reply (the notes can land late)
    c.mark_said(JAKE_SAID[7])
    assert "GIVEN BEFORE YOU ASKED" not in c.note()
    # asked first, then answered: nothing to say back
    c2 = JakeChecklist(dict(JAKE_LEAD))
    for line in JAKE_SAID[:12]:
        c2.mark_said(line)
    c2.record({"total_owed": "120000"})
    assert not c2.early and "GIVEN BEFORE YOU ASKED" not in c2.note()
    assert "GIVEN BEFORE YOU ASKED" in open("app/voice_agent/prompts/jake_system.md").read()
