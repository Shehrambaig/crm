"""The warm pass-off: the specialist hears a summary alone, then the seller joins, then Jake
introduces them and is gone. And the note page that every pass-off leaves, for the CRM and the
extension, whoever it rang.

Twilio is a small fake here that behaves like the real thing in the one way that matters: a call
is a participant of the conference only once its own instructions have reached <Conference>.
"""
import asyncio
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.voice_agent import ext_api, passoff, transfer as xfer
from app.voice_agent import session as S

CARD = {"call": "abc123def456", "seller": "Hassan", "address": "412 Maple Street, Tampa, Florida", "phone": "+15555550199",
        "sale_date": "January 20th", "agent": "Jake",
        "answers": {"decision_maker": "owner", "on_title": "just me", "occupancy": "occupied, seller lives there",
                    "condition_1_10": "7", "big_problems": "none", "updates": "new water heater", "sale_date": "20 Jan",
                    "total_owed": "148000", "payoff_includes": "mortgage, past dues, and fees", "months_behind": "5",
                    "bankruptcy": "never", "email": "x@example.com"},
        "decision": {"band": "pass", "note": "Deal check: PASS"}}


# ------------------------------------------------------------------ the spoken summary
def test_summary_says_what_was_collected_and_nothing_else():
    t = passoff.brief_text(CARD, "Ali")
    assert t.startswith("Ali, it's Jake with a quick summary before I bring Hassan on.")
    for piece in ("The house is 412 Maple Street, Tampa, Florida.", "Decision maker: owner.", "On title: just me.",
                  "Condition: 7 out of 10.", "Big problems: none.", "Sale date: 20 Jan.", "Total owed: $148,000.",
                  "Months behind: 5.", "Bankruptcy: never.", "The numbers qualify.", "Bringing Hassan on now."):
        assert piece in t, piece
    assert "x@example.com" not in t and "Deal check" not in t          # the email and the raw maths stay on the page
    order = [t.index(x) for x in ("Decision maker", "Condition", "Total owed", "The numbers qualify", "Bringing Hassan")]
    assert order == sorted(order)


def test_summary_survives_missing_and_odd_answers():
    t = passoff.brief_text({"seller": "", "address": "", "answers": {}, "decision": None})
    assert t == "it's Jake with a quick summary before I bring the homeowner on. The full notes are on your screen. Bringing the homeowner on now."
    odd = passoff.brief_text({"seller": "Ann", "agent": "Jake", "answers": {
        "condition_1_10": "somewhere between a 6 and a 7", "total_owed": "declined", "big_problems": "[shout] roof\n leaks <b>",
        "motivation": "x" * 300}, "decision": {"band": "borderline"}}, "Mike")
    assert "Condition: somewhere between a 6 and a 7." in odd and "out of 10" not in odd
    assert "Total owed: declined." in odd
    assert "[" not in odd and "<" not in odd and "\n" not in odd      # a bracket would be read as a voice instruction
    assert "thin deal" in odd and len(odd) < 700
    assert passoff._money("148k") == "$148,000" and passoff._money("about 148,000") == "$148,000" and passoff._money("5") == "5"


# ------------------------------------------------------------------ the order of the transfer
class Twilio:
    """The specialist is in the room only after `brief_polls` looks, as if the summary were still playing."""

    def __init__(self, *, answered_by="human", brief_polls=3, leaves_after=None, late_machine=False):
        self.log, self.answered_by, self.brief_polls, self.leaves_after = [], answered_by, brief_polls, leaves_after
        self.room_looks, self.seller_in, self.late_machine = 0, False, late_machine

    async def rest(self, method, path, data=None):
        self.log.append((method, path, data))
        if method == "POST" and path == "/Calls.json":
            return {"sid": "CAspec"}
        if method == "GET" and path == "/Calls/CAspec.json":
            if self.leaves_after is not None and self.room_looks > self.leaves_after:
                return {"status": "completed", "answered_by": self.answered_by}
            by = "machine_start" if (self.late_machine and self.room_looks > 1) else self.answered_by
            return {"status": "in-progress", "answered_by": by}
        if method == "POST" and path == "/Calls/CAseller.json":
            self.seller_in = True
            return {}
        if method == "POST" and path == "/Conferences/CF1.json":
            self.held_at_announce = len(xfer._tasks)       # the introduction's task, while it is still running
            return {}
        if path.startswith("/Conferences.json"):
            self.room_looks += 1
            return {"conferences": [{"sid": "CF1"}] if (self.spec_in() or self.seller_in) else []}
        if path.endswith("/Participants.json"):
            people = ([{"call_sid": "CAspec"}] if self.spec_in() else []) + ([{"call_sid": "CAseller"}] if self.seller_in else [])
            return {"participants": people}
        return {}

    def spec_in(self):
        if self.leaves_after is not None:
            return False
        return self.room_looks > self.brief_polls

    async def hang(self, sid):
        self.log.append(("HANGUP", sid, None))

    def at(self, method, path):
        return next(i for i, c in enumerate(self.log) if c[0] == method and c[1] == path)


def run_transfer(monkeypatch, tw_fake, *, to="client:agent_ali?card=abc", brief=b"\xff" * 8000, intro=b"\xff" * 800):
    monkeypatch.setattr(xfer.tw, "_rest", tw_fake.rest)
    monkeypatch.setattr(xfer.tw, "hangup_call", tw_fake.hang)
    monkeypatch.setattr(xfer.tw, "public_url", lambda p: "https://x.test" + p)
    monkeypatch.setattr(xfer, "BRIEF_SLACK_SECS", 0.2)
    monkeypatch.setattr(xfer, "BRIEF_LEAD_SECS", 0)
    events, marks = [], []

    async def go():
        async def before_move():
            marks.append(("moved", tw_fake.spec_in()))

        async def on_answered():
            marks.append(("answered", tw_fake.seller_in))
        ok = await xfer.warm_transfer(seller_call_sid="CAseller", to=to, from_="+15555550102", room="jake-1", intro_ulaw=intro,
                                      on_event=lambda k, **kw: events.append(k), before_move=before_move, poll=0.001,
                                      brief_ulaw=brief, on_answered=on_answered)
        await asyncio.sleep(0.1)                # the introduction runs after warm_transfer returns
        return ok
    return asyncio.run(go()), events, marks


def test_specialist_hears_the_summary_alone_then_the_seller_joins_then_the_introduction(monkeypatch):
    t = Twilio(brief_polls=3)
    ok, events, marks = run_transfer(monkeypatch, t)
    assert ok
    assert events == ["transfer_dialing", "transfer_answered", "transfer_brief_started", "transfer_brief_done",
                      "transfer_joined", "transfer_intro_played"]
    # the specialist's own instructions: the summary first, then the room
    twiml = t.log[0][2]["Twiml"]
    assert twiml.index("<Play>https://x.test/api/voice-agent/audio/") < twiml.index("<Conference")
    assert "MachineDetection" not in t.log[0][2]                       # an extension has no voicemail
    # the seller is told about the wait while still with Jake, and is moved only once the specialist is in the room
    assert marks == [("answered", False), ("moved", True)]
    # the introduction is announced to the room after both are in it
    assert t.at("POST", "/Calls/CAseller.json") < t.at("POST", "/Conferences/CF1.json")
    ann = t.log[t.at("POST", "/Conferences/CF1.json")][2]["AnnounceUrl"]
    assert ann.startswith("https://x.test/api/voice-agent/announce/")
    assert t.held_at_announce == 1 and not xfer._tasks                 # the introduction's task is held while it runs, released after


def test_the_seller_is_never_moved_before_the_summary_ends(monkeypatch):
    """Put the bug back in your head: moving the seller on answer would land them in an empty room
    listening to nothing while the specialist is still being briefed."""
    t = Twilio(brief_polls=6)
    ok, events, marks = run_transfer(monkeypatch, t)
    assert ok and marks[-1] == ("moved", True)
    looks_before_move = sum(1 for c in t.log[:t.at("POST", "/Calls/CAseller.json")] if c[1].startswith("/Conferences.json"))
    assert looks_before_move >= 7                                       # it kept looking until the specialist landed


def test_without_a_summary_the_transfer_works_as_before(monkeypatch):
    t = Twilio(brief_polls=0)
    ok, events, marks = run_transfer(monkeypatch, t, brief=None)
    assert ok and events == ["transfer_dialing", "transfer_answered", "transfer_joined", "transfer_intro_played"]
    assert t.log[0][2]["Twiml"] == xfer.conference_twiml("jake-1")


def test_specialist_hanging_up_during_the_summary_leaves_the_seller_with_jake(monkeypatch):
    t = Twilio(leaves_after=1)
    ok, events, marks = run_transfer(monkeypatch, t)
    assert not ok and "transfer_specialist_left" in events and "transfer_joined" not in events
    assert not t.seller_in and ("moved", True) not in marks and ("moved", False) not in marks


def test_a_phone_gets_a_pause_and_a_voicemail_never_hears_the_summary_or_the_seller(monkeypatch):
    monkeypatch.setattr(xfer.tw, "public_url", lambda p: "https://x.test" + p)
    assert "<Pause length=\"2\"/><Play>" in xfer.specialist_twiml("jake-1", "tok", xfer.BRIEF_LEAD_SECS)
    assert "<Pause" not in xfer.specialist_twiml("jake-1", "tok", 0)
    # answered by a machine straight away
    t = Twilio(answered_by="machine_start")
    ok, events, _ = run_transfer(monkeypatch, t, to="+15555550101")
    assert not ok and "transfer_voicemail" in events and ("HANGUP", "CAspec", None) in t.log and not t.seller_in
    assert t.log[0][2]["MachineDetection"] == "Enable"
    # Twilio changes its mind during the summary
    t = Twilio(answered_by="unknown", late_machine=True, brief_polls=50)
    ok, events, _ = run_transfer(monkeypatch, t, to="+15555550101")
    assert not ok and events[-1] == "transfer_voicemail" and ("HANGUP", "CAspec", None) in t.log and not t.seller_in


def test_a_summary_that_never_ends_does_not_strand_the_seller(monkeypatch):
    t = Twilio(brief_polls=10 ** 9)                                     # the room never shows the specialist
    ok, events, _ = run_transfer(monkeypatch, t, intro=None)
    assert ok and "transfer_brief_timeout" in events and t.seller_in    # brought on anyway; the specialist joins when it ends
    assert events[-1] == "transfer_intro_skipped"


def test_twilio_can_fetch_the_audio_without_a_login():
    """The introduction never played on the live server: the login gate answered Twilio with 401."""
    from app import main as M
    paths = ("/api/voice-agent/audio/sometoken.wav", "/api/voice-agent/announce/sometoken")
    for p in paths:
        assert any(p.startswith(x) for x in M._OPEN_PREFIX), p
    for p in ("/api/voice-agent/calls", "/api/voice-agent/passoffs", "/api/voice-agent/test-call", "/api/voice-agent/ext/card/x"):
        assert p not in M._OPEN_EXACT and not any(p.startswith(x) for x in M._OPEN_PREFIX), p   # everything else stays behind the login
    r = TestClient(M.app).get(paths[1])
    assert r.status_code == 404                                         # reached the route (unknown token), not the gate


# ------------------------------------------------------------------ the note page
@pytest.fixture
def page(monkeypatch):
    passoff.STORE.clear()
    ext_api.CARDS.clear()
    saved = {}

    async def write(call_id, rec):
        saved[call_id] = rec
    monkeypatch.setattr(passoff, "_write", write)
    users = {"ali": {"email": "ali@360homeoffers.com", "name": "Ali Hamza"}, "hassan": {"email": "hassan@360homeoffers.com", "name": "Hassan"},
             "other": {"email": "other@360homeoffers.com", "name": "Other"}}
    monkeypatch.setattr(auth, "verify_jwt", lambda tok: users.get(tok))
    app = FastAPI()
    app.include_router(passoff.router)

    def get(path, who="ali"):
        c = TestClient(app)
        if who:
            c.cookies.set("crm_session", who)
        return c.get(path)

    def post(path, body, who="ali"):
        c = TestClient(app)
        if who:
            c.cookies.set("crm_session", who)
        return c.post(path, json=body)
    return type("P", (), {"get": staticmethod(get), "post": staticmethod(post), "saved": saved})


def test_a_pass_off_to_a_phone_has_a_note_page_for_the_person_who_started_the_call(page):
    """The reported bug: passed to Hassan's extension there was a page, passed to Ali's phone there was none."""
    async def go():
        passoff.save("abc123def456", CARD, to="+17275550189", started_by="Ali@360homeoffers.com", hbs="Ali")
        passoff.step("abc123def456", "transfer_dialing")
        await asyncio.sleep(0.01)
    asyncio.run(go())
    mine = page.get("/api/voice-agent/passoffs/current").json()["passoff"]
    assert mine and mine["card"]["seller"] == "Hassan" and mine["to_phone"] == "…0189" and mine["state"] == "ringing"
    assert "started_by" not in mine and "7275550189" not in str(mine)   # the full phone and who started it are not sent out
    assert page.get("/api/voice-agent/passoffs/current", "hassan").json()["passoff"] is None      # not passed to him
    assert page.get("/api/voice-agent/passoffs/abc123def456", "hassan").json()["mine"] is False   # but he can open it by id
    assert page.get("/api/voice-agent/passoffs/current", None).status_code == 401
    assert page.saved["abc123def456"]["started_by"] == "ali@360homeoffers.com"                    # written to the call's row


def test_a_pass_off_to_an_extension_belongs_to_that_agent_only(page):
    async def go():
        passoff.save("ext1ext1ext1", CARD, agent="agent_hassan", started_by="ali@360homeoffers.com")
    asyncio.run(go())
    assert page.get("/api/voice-agent/passoffs/current", "hassan").json()["passoff"]["id"] == "ext1ext1ext1"
    assert page.get("/api/voice-agent/passoffs/current", "ali").json()["passoff"] is None
    assert page.get("/api/voice-agent/passoffs/current", "other").json()["passoff"] is None


def test_the_timeline_tells_the_story_and_marks_what_went_wrong(page):
    async def go():
        passoff.save("tl1tl1tl1tl1", CARD, agent="agent_ali")
        for k, kw in (("transfer_extension", {"agent": "Ali Hamza"}), ("transfer_dialing", {}), ("transfer_answered", {}),
                      ("transfer_brief_started", {"seconds": 14.2}), ("transfer_brief_done", {}), ("transfer_joined", {}),
                      ("transfer_intro_failed", {"error": "Twilio said 401"}), ("seller", {"text": "not a transfer step"})):
            passoff.step("tl1tl1tl1tl1", k, **kw)
        passoff.step("nosuchcall", "transfer_dialing")                  # an unknown call is ignored, never raises
    asyncio.run(go())
    rec = page.get("/api/voice-agent/passoffs/tl1tl1tl1tl1").json()
    texts = [s["text"] for s in rec["steps"]]
    assert texts == ["Ringing Ali Hamza's extension", "Ringing the specialist", "The specialist answered",
                     "Jake is giving the specialist the summary", "Summary finished", "The seller joined the specialist",
                     "The introduction could not be played"]
    assert rec["state"] == "joined" and rec["steps"][-1]["bad"] and rec["steps"][-1]["error"] == "Twilio said 401"
    assert not any(s["bad"] for s in rec["steps"][:-1])


def test_a_pass_off_stops_being_current_after_45_minutes_and_the_newest_wins(page):
    async def go():
        passoff.save("old1old1old1", CARD, agent="agent_ali")
        passoff.save("new1new1new1", CARD, agent="agent_ali")
    asyncio.run(go())
    passoff.STORE["old1old1old1"]["at"] = time.time() - 60
    assert page.get("/api/voice-agent/passoffs/current").json()["passoff"]["id"] == "new1new1new1"
    passoff.STORE["new1new1new1"]["at"] = time.time() - passoff.LIVE_SECS - 1
    assert page.get("/api/voice-agent/passoffs/current").json()["passoff"]["id"] == "old1old1old1"
    passoff.STORE["old1old1old1"]["at"] = time.time() - passoff.LIVE_SECS - 1
    assert page.get("/api/voice-agent/passoffs/current").json()["passoff"] is None


def test_notes_are_saved_with_the_call_and_a_failed_save_says_so(page, monkeypatch):
    class Conn:
        fail = False

        async def execute(self, sql, *a):
            if Conn.fail:
                raise OSError("database is down")
            return "UPDATE 1" if sql.startswith("UPDATE") else "ALTER TABLE"

    class Pool:
        def acquire(self):
            class Ctx:
                async def __aenter__(self_inner):
                    return Conn()

                async def __aexit__(self_inner, *a):
                    return False
            return Ctx()
    from app import db
    monkeypatch.setattr(db, "pool", lambda: Pool())

    async def go():
        passoff.save("note1note1no", CARD, agent="agent_ali")
    asyncio.run(go())
    r = page.post("/api/voice-agent/passoffs/note1note1no/note", {"text": "  Wants to close before the sale date.  "})
    assert r.status_code == 200 and r.json()["note"]["text"] == "Wants to close before the sale date." and r.json()["note"]["by"] == "Ali Hamza"
    assert page.post("/api/voice-agent/passoffs/note1note1no/note", {"text": "   "}).status_code == 400
    assert page.post("/api/voice-agent/passoffs/note1note1no/note", {"text": "x" * (passoff.NOTE_MAX + 1)}).status_code == 400
    assert page.post("/api/voice-agent/passoffs/nosuch000000/note", {"text": "hello"}).status_code in (404, 503)
    assert page.post("/api/voice-agent/passoffs/note1note1no/note", {"text": "x"}, None).status_code == 401
    Conn.fail = True
    r = page.post("/api/voice-agent/passoffs/note1note1no/note", {"text": "second"})
    assert r.status_code == 503 and "could not be saved" in r.json()["detail"]
    notes = page.get("/api/voice-agent/passoffs/note1note1no").json()["notes"]
    assert [n["text"] for n in notes] == ["Wants to close before the sale date."]      # the failed one is not shown as saved


# ------------------------------------------------------------------ the session's side
def make_jake(monkeypatch, transfer_to):
    from tests.test_voice_agent import make_session
    sess, _ = make_session(monkeypatch)
    sess.transfer_to, sess.transfer_from, sess.call_sid, sess.pre = transfer_to, "+15555550102", "CAseller", {"transfer_intro": b"\xff" * 800}
    sess.created_by = "ali@360homeoffers.com"
    sess.lead.vars.update(hbs_name="Ali", address="412 Maple Street, Tampa, Florida")
    sess._vet_end_call = lambda inp: inp
    sess._passoff_card = lambda: dict(CARD)
    said, shut = [], []

    async def speak(text):
        said.append(text)

    async def shutdown(why):
        shut.append(why)
    sess._speak_text, sess._shutdown = speak, shutdown

    class TTS:
        async def render(self, text):
            said.append(("rendered", text))
            return b"\x00" * 16000
    sess.tts = TTS()
    monkeypatch.setattr(S, "AudioConverter", lambda fmt: type("C", (), {"convert": staticmethod(lambda raw: b"\xff" * 8000)})())
    return sess, said, shut


def test_a_phone_pass_off_makes_the_note_page_renders_the_summary_and_tells_the_seller(page, monkeypatch):
    seen = {}

    async def fake_transfer(**kw):
        seen.update(kw)
        kw["on_event"]("transfer_dialing")
        await kw["on_answered"]()
        await kw["before_move"]()
        kw["on_event"]("transfer_joined")
        return True
    monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)

    async def go():
        sess, said, shut = make_jake(monkeypatch, "+17275550189")
        await sess._transfer()
        await asyncio.sleep(0.01)
        return sess, said, shut
    sess, said, shut = asyncio.run(go())
    assert seen["to"] == "+17275550189" and seen["brief_ulaw"] == b"\xff" * 8000 and seen["intro_ulaw"]
    rendered = next(x[1] for x in said if isinstance(x, tuple))
    assert "quick summary before I bring Hassan on" in rendered and "one hundred forty-eight thousand dollars" in rendered   # money as words
    assert S.BRIEF_WAIT_TEXT in said                                    # the seller is told why there is a short wait
    assert shut == ["transfer"] and sess.moved is True
    rec = page.get("/api/voice-agent/passoffs/" + sess.id).json()       # the page exists although it rang a phone
    assert rec["mine"] is True and rec["card"]["seller"] == "Hassan" and rec["state"] == "joined"
    assert [s["kind"] for s in rec["steps"]] == ["transfer_dialing", "transfer_joined"]
    assert ext_api.CARDS[sess.id][1]["seller"] == "Hassan"              # and the extension's own card address works too


def test_a_voice_that_fails_or_is_slow_does_not_stop_the_pass_off(page, monkeypatch):
    seen = []

    async def fake_transfer(**kw):
        seen.append(kw["brief_ulaw"])
        await kw["on_answered"]()
        return True
    monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)

    async def go(render, env=None):
        sess, said, shut = make_jake(monkeypatch, "+17275550189")
        sess.tts.render = render
        if env is not None:
            monkeypatch.setenv("VOICE_AGENT_PASSOFF_BRIEF", env)
        await sess._transfer()
        await asyncio.sleep(0.01)
        return sess, said, shut

    async def boom(text):
        raise OSError("voice is down")

    async def slow(text):
        await asyncio.sleep(1)
        return b""
    monkeypatch.setattr(S, "BRIEF_RENDER_SECS", 0.05)
    for render, why in ((boom, "the voice failed"), (slow, "the voice took too long")):
        sess, said, shut = asyncio.run(go(render))
        assert seen[-1] is None and shut == ["transfer"]                # transferred without the summary
        assert S.BRIEF_WAIT_TEXT not in said                            # no "let me fill him in" when there is nothing to fill in
        steps = page.get("/api/voice-agent/passoffs/" + sess.id).json()["steps"]
        assert why in steps[0]["text"], steps

    async def fine(text):
        return b"\x00" * 100
    sess, said, shut = asyncio.run(go(fine, env="off"))
    assert seen[-1] is None and "switched off" in page.get("/api/voice-agent/passoffs/" + sess.id).json()["steps"][0]["text"]


def test_cleaning_up_the_audio_stream_does_not_cancel_a_transfer_that_has_moved_the_seller(monkeypatch):
    """Moving the seller closes Jake's audio stream. Its clean-up cancelled the transfer, so the
    introduction was never started."""
    from tests.test_voice_agent import make_session

    async def go(moved):
        sess, _ = make_session(monkeypatch)
        sess._transfer_task = asyncio.create_task(asyncio.sleep(0.2))
        sess.moved = moved
        await sess._shutdown("stream_closed")
        await asyncio.sleep(0)
        cancelled = sess._transfer_task.cancelled() or sess._transfer_task.cancelling() > 0
        sess._transfer_task.cancel()
        return cancelled
    assert asyncio.run(go(moved=True)) is False
    assert asyncio.run(go(moved=False)) is True            # an ordinary hang-up while it rings still stops the transfer
