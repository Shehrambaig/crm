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
    assert t.startswith("Ali, it's Jake with a quick summary on Hassan. 412 Maple Street, Tampa, Florida.")
    for piece in ("Decision maker: owner.", "On title: just me.", "Condition: 7 out of 10.", "Big problems: none.", "Owes $148,000.",
                  "Months behind: 5.", "Sale date: 20 Jan.", "The numbers qualify.", "One moment while I bring Hassan on."):
        assert piece in t, piece
    assert "x@example.com" not in t and "Deal check" not in t          # the email and the raw maths stay on the page
    assert "Bankruptcy" not in t and "Occupancy" not in t              # kept short: the rest is on the note page
    order = [t.index(x) for x in ("Decision maker", "Condition", "Owes", "The numbers qualify", "One moment")]
    assert order == sorted(order)
    assert len(t.split()) <= 60, len(t.split())                        # about 20 seconds at most: the seller is waiting


def test_summary_survives_missing_and_odd_answers():
    t = passoff.brief_text({"seller": "", "address": "", "answers": {}, "decision": None})
    assert t == "it's Jake with a quick summary on the homeowner. The rest is on your screen. One moment while I bring the homeowner on."
    odd = passoff.brief_text({"seller": "Ann", "agent": "Jake", "answers": {
        "condition_1_10": "somewhere between a 6 and a 7", "total_owed": "declined", "big_problems": "[shout] roof\n leaks <b>",
        "on_title": "x" * 300}, "decision": {"band": "borderline"}}, "Mike")
    assert "Condition: somewhere between a 6 and a 7." in odd and "out of 10" not in odd
    assert "Owes declined." in odd
    assert "[" not in odd and "<" not in odd and "\n" not in odd      # a bracket would be read as a voice instruction
    assert "thin deal" in odd and len(odd) < 500
    assert passoff._money("148k") == "$148,000" and passoff._money("about 148,000") == "$148,000" and passoff._money("5") == "5"


# ------------------------------------------------------------------ the order of the transfer
class Twilio:
    """The specialist is in the room only after `brief_polls` looks, as if the summary were still playing."""

    def __init__(self, *, answered_by="human", brief_polls=3, leaves_after=None, late_machine=False):
        self.log, self.answered_by, self.brief_polls, self.leaves_after = [], answered_by, brief_polls, leaves_after
        self.room_looks, self.seller_in, self.late_machine = 0, False, late_machine
        xfer.AMD.clear()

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

        async def on_landed():
            marks.append(("landed", tw_fake.spec_in(), tw_fake.seller_in))
        ok = await xfer.warm_transfer(seller_call_sid="CAseller", to=to, from_="+15555550102", room="jake-1", intro_ulaw=intro,
                                      on_event=lambda k, **kw: events.append(k), before_move=before_move, poll=0.001,
                                      brief_ulaw=brief, on_answered=on_answered, on_landed=on_landed if brief else None)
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
    # ...and Jake's "are you still there?" comes after the summary, with the specialist in the room and the seller not yet moved
    assert marks == [("answered", False), ("landed", True, False), ("moved", True)]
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


def test_on_a_phone_the_summary_starts_at_once_and_a_voicemail_is_hung_up_on(monkeypatch):
    """Call 41: the specialist answered and heard eight seconds of nothing, because Twilio was held
    back until it had decided who answered. Now the summary starts on answer and the verdict comes later."""
    monkeypatch.setattr(xfer.tw, "public_url", lambda p: "https://x.test" + p)
    assert "<Pause" not in xfer.specialist_twiml("jake-1", "tok", xfer.BRIEF_LEAD_SECS) and xfer.BRIEF_LEAD_SECS == 0
    # a person: no verdict yet when they answer, and the transfer does not wait for one
    t = Twilio(answered_by=None, brief_polls=3)
    ok, events, marks = run_transfer(monkeypatch, t, to="+15555550101")
    dial = t.log[0][2]
    assert ok and dial["MachineDetection"] == "Enable" and dial["AsyncAmd"] == "true"
    assert dial["AsyncAmdStatusCallback"] == "https://x.test/api/voice-agent/status"
    assert dial["MachineDetectionSpeechThreshold"] == "6000"            # call 44: a talking person was taken for a voicemail at the 2.4 s default
    assert dial["Twiml"].startswith("<Response><Play>")                # nothing before the summary
    assert events[:3] == ["transfer_dialing", "transfer_answered", "transfer_brief_started"]
    # a voicemail: Twilio tells us a few seconds in, by its callback
    t = Twilio(answered_by=None, brief_polls=50)
    real = t.rest

    async def rest(method, path, data=None):
        if path.startswith("/Conferences.json") and t.room_looks == 2:
            xfer.amd_result("CAspec", "machine_start")                 # the callback lands while the summary plays
        return await real(method, path, data)
    t.rest = rest
    ok, events, _ = run_transfer(monkeypatch, t, to="+15555550101")
    assert not ok and events[-1] == "transfer_voicemail" and ("HANGUP", "CAspec", None) in t.log and not t.seller_in
    # ...or the call's own record says so
    t = Twilio(answered_by="unknown", late_machine=True, brief_polls=50)
    ok, events, _ = run_transfer(monkeypatch, t, to="+15555550101")
    assert not ok and events[-1] == "transfer_voicemail" and not t.seller_in
    # without a summary nothing changes: Twilio decides first, as before
    t = Twilio(answered_by="machine_start")
    ok, events, _ = run_transfer(monkeypatch, t, to="+15555550101", brief=None)
    assert not ok and "AsyncAmd" not in t.log[0][2] and "transfer_voicemail" in events


def test_twilios_verdict_reaches_the_transfer_through_the_status_address(monkeypatch):
    from app.voice_agent import routes as R
    xfer.AMD.clear()
    monkeypatch.setattr(R.tw, "validate_signature", lambda path, form, sig: sig == "good")
    app = FastAPI()
    app.include_router(R.router)
    c = TestClient(app)
    assert c.post("/api/voice-agent/status", data={"CallSid": "CAspec", "AnsweredBy": "machine_start"}, headers={"x-twilio-signature": "bad"}).status_code == 403
    assert "CAspec" not in xfer.AMD                                     # an unsigned request cannot fake a verdict
    assert c.post("/api/voice-agent/status", data={"CallSid": "CAspec", "AnsweredBy": "machine_start"}, headers={"x-twilio-signature": "good"}).status_code == 200
    assert xfer.AMD["CAspec"][1] == "machine_start"
    xfer.AMD["old"] = (time.time() - 1000, "human")
    xfer.amd_result("CAnew", "Human")
    assert "old" not in xfer.AMD and xfer.AMD["CAnew"][1] == "human"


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
    sess._voice_now = lambda now: False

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
        await kw["on_landed"]()
        await kw["before_move"]()
        kw["on_event"]("transfer_joined")
        return True
    monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)

    monkeypatch.setattr(S, "STILL_THERE_WAIT", 0.05)

    async def go():
        sess, said, shut = make_jake(monkeypatch, "+17275550189")
        await sess._transfer()
        await asyncio.sleep(0.01)
        return sess, said, shut
    sess, said, shut = asyncio.run(go())
    assert seen["to"] == "+17275550189" and seen["brief_ulaw"] == b"\xff" * 8000 and seen["intro_ulaw"]
    rendered = next(x[1] for x in said if isinstance(x, tuple))
    assert "quick summary on Hassan" in rendered and "one hundred forty-eight thousand dollars" in rendered   # money as words
    spoken = [x for x in said if isinstance(x, str)]
    # the seller is told why there is a short wait, asked if they are still there, and told he is coming on
    # the seller hears music, not updates: Jake only asks if they are still there, and says who is coming on
    assert spoken[0] == "Thanks for holding, Linda. Are you still there?" and spoken[1].startswith("Perfect. Here") and len(spoken) == 2
    assert S.HOLD_FIRST_SECS == 90 and S.HOLD_EVERY_SECS == 90        # no line over the music for a minute and a half
    assert shut == ["transfer"] and sess.moved is True
    rec = page.get("/api/voice-agent/passoffs/" + sess.id).json()       # the page exists although it rang a phone
    assert rec["mine"] is True and rec["card"]["seller"] == "Hassan" and rec["state"] == "joined"
    assert [s["kind"] for s in rec["steps"]] == ["transfer_dialing", "transfer_seller_checked", "transfer_joined"]
    assert "handed over anyway" in rec["steps"][1]["text"]          # nobody spoke in this test: it went on anyway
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
    monkeypatch.setattr(S, "STILL_THERE_WAIT", 0.05)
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


def test_the_seller_is_not_left_in_silence_while_the_specialist_rings_and_is_briefed(monkeypatch, page):
    """Call 41: the seller heard nothing for 35 seconds while the specialist was being briefed, and
    could have hung up. Now there is a short line every few seconds, in both phases."""
    monkeypatch.setattr(S, "HOLD_FIRST_SECS", 0.05)
    monkeypatch.setattr(S, "HOLD_EVERY_SECS", 0.12)
    monkeypatch.setattr(S, "STILL_THERE_WAIT", 0.05)
    talking = {"jake": False, "seller": False}

    async def fake_transfer(**kw):
        await asyncio.sleep(0.9)                 # ringing
        await kw["on_answered"]()
        await asyncio.sleep(0.9)                 # the summary
        talking["seller"] = True
        await asyncio.sleep(0.8)                 # the seller is talking: no line on top of them
        talking["seller"] = False
        await kw["on_landed"]()
        await kw["before_move"]()
        return True
    monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)

    async def go():
        sess, said, shut = make_jake(monkeypatch, "+17275550189")
        sess._voice_now = lambda now: talking["seller"]
        real = sess._speak_text
        stamps = []

        async def speak(text):
            stamps.append((text, talking["seller"]))
            await real(text)
        sess._speak_text = speak
        await sess._transfer()
        await asyncio.sleep(0.3)
        return sess, [x for x in said if isinstance(x, str)], stamps
    sess, spoken, stamps = asyncio.run(go())
    assert S.BRIEF_WAIT_TEXT not in spoken                               # no "filling him in" announcement: the music carries on
    ring = [x for x in spoken if "picking up" in x or "Still ringing" in x]
    assert ring and ring[0].endswith("just picking up, Linda. One moment.") and all("Linda" in x for x in ring)
    after = spoken[len(ring):]
    assert after[0] == "Still here, Linda. Just filling him in, a few more seconds."
    assert after[-2] == "Thanks for holding, Linda. Are you still there?" and after[-1].startswith("Perfect. Here")
    assert not any(over for _, over in stamps)                          # never on top of the seller
    n = len(spoken)

    async def later():
        await asyncio.sleep(0.4)
    asyncio.run(later())
    assert len(spoken) == n                                             # and nothing more once the seller is handed over


def test_the_seller_answering_still_there_is_heard(monkeypatch, page):
    async def fake_transfer(**kw):
        await kw["on_answered"]()
        await kw["on_landed"]()
        await kw["before_move"]()
        return True
    monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)

    async def go():
        sess, said, shut = make_jake(monkeypatch, "+17275550189")

        async def speak(text):
            said.append(text)
            if "still there" in text:
                asyncio.get_running_loop().call_later(0.2, lambda: setattr(sess, "last_speech", time.monotonic()))   # "yes, I'm here"
        sess._speak_text = speak
        t0 = time.monotonic()
        await sess._transfer()
        await asyncio.sleep(0.01)
        return sess, time.monotonic() - t0
    sess, took = asyncio.run(go())
    steps = page.get("/api/voice-agent/passoffs/" + sess.id).json()["steps"]
    assert steps[0]["text"] == "Jake checked the seller was still on the line: the seller answered"
    assert took < 2.5                                                   # it did not sit out the whole 5 seconds


def test_the_short_test_call_asks_only_condition_and_payoff_then_passes_off():
    from app.voice_agent import jake as jk
    lead = {"seller_first_name": "Hassan", "street": "Maple Street", "zillow_value": "320000", "transfer_to": "+15555550101", "quick": "1"}
    c = jk.JakeChecklist(lead)
    c.transfer_ready = True
    assert c.missing() == ["condition_1_10", "total_owed"]
    assert c.ending() is None
    c.record({"condition_1_10": "7"})
    assert c.missing() == ["total_owed"]
    c.record({"total_owed": "148000"})
    assert c.missing() == [] and c.ending() == "A"
    note = c.note()
    assert "SHORT TEST CALL" in note and "skip the 15 to 20 minutes question and the email" in note
    assert "our Home Buying Specialist on the line for you now" in note      # the seller is told who is coming on
    named = jk.JakeChecklist({**lead, "hbs_name": "Ali"}); named.transfer_ready = True
    named.record({"condition_1_10": "7", "total_owed": "148000"})
    assert "I'm getting Ali, our Home Buying Specialist, on the line for you now." in named.note()
    assert "SHORT TEST CALL" in jk.lead_block(lead)
    # a house that does not qualify is still a dead deal on the short call
    bad = jk.JakeChecklist({**lead})
    bad.transfer_ready = True
    bad.record({"condition_1_10": "2", "total_owed": "900000"})
    assert bad.ending() == "C"
    # an ordinary call is untouched
    full = jk.JakeChecklist({k: v for k, v in lead.items() if k != "quick"})
    assert len(full.missing()) > 8 and "SHORT TEST CALL" not in jk.lead_block({k: v for k, v in lead.items() if k != "quick"})
    assert jk.quick_test({"quick": "0"}) is False and jk.quick_test({}) is False and jk.quick_test(None) is False


def test_the_seller_hears_hold_music_during_the_wait_and_the_normal_line_comes_back_if_nobody_is_reached(monkeypatch, page):
    """Call 44: "Hassan didn't have any music". The wait now has music under Jake's lines."""
    from app.voice_agent import playout as P
    music = P.hold_music()
    assert len(music) > 200 and {len(f) for f in music} == {160}        # a loop of several seconds, in whole 20 ms frames
    level = sum(P.g711.rms_dbfs(f) for f in music) / len(music)
    assert -32 < level < -22                                            # heard as music, well under a voice
    assert P.hold_music() is music                                      # made once

    class FakePlayout:
        bed, bed_pos, speaking, bed_off_under_voice = ["room tone"], 7, False, False
    seen = {}

    async def fake_transfer(**kw):
        seen["during"] = sess_box[0].playout.bed
        seen["voice_only"] = sess_box[0].playout.bed_off_under_voice
        seen["under_voice"] = sess_box[0].playout.voice_bed
        return False                                                    # voicemail / no answer
    monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)
    sess_box = []

    async def go():
        sess, said, shut = make_jake(monkeypatch, "+17275550189")
        sess.playout = FakePlayout()
        sess_box.append(sess)
        try:
            await sess._transfer()
        except Exception:  # noqa: BLE001 - what Jake does after a failed transfer is not this test's subject
            pass
        await asyncio.sleep(0.01)
        return sess
    sess = asyncio.run(go())
    assert seen["during"] is music and seen["voice_only"] is True      # and the music gives way when Jake speaks
    assert sess.playout.bed_off_under_voice is False and sess.playout.voice_bed is None
    assert seen["under_voice"] == ["room tone"]                         # Jake's voice keeps the call's normal room tone, so he sounds the same
    assert sess.playout.bed == ["room tone"] and sess.playout.bed_pos == 7


def test_a_second_transfer_request_during_the_wait_is_ignored_not_turned_into_ending_b(monkeypatch, page):
    """Call 46: the seller said "okay" on hold, Jake wrote the transfer action again, it was refused, and
    he said "He's on another call right now" seconds before the specialist came on."""
    from app.voice_agent import jake as jk
    gate = asyncio.Event()
    notes = {}

    async def fake_transfer(**kw):
        await gate.wait()
        await kw["before_move"]()
        return True
    monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)

    async def go():
        sess, said, shut = make_jake(monkeypatch, "+17275550189")
        turns = []
        sess._system_turn = turns.append
        sess.jake = True
        sess.checklist.ending = lambda: "A"
        sess.checklist.record = lambda d: None
        sess._start_transfer({})
        assert sess._transfer_task is not None, "the first request starts the transfer"
        first = sess._transfer_task
        await asyncio.sleep(0.05)
        notes["live"] = sess.checklist.transfer_live
        sess._start_transfer({"email": "x@example.com"})          # the model asks again while it rings
        same = sess._transfer_task is first
        failed = getattr(sess.checklist, "transfer_failed", False)
        gate.set()
        await first
        await asyncio.sleep(0.01)
        return sess, turns, same, failed
    sess, turns, same, failed = asyncio.run(go())
    assert same and not failed and turns == []                      # no second call, no "go to ending B"
    assert notes["live"] is True and sess.checklist.transfer_live is False
    assert "transfer_repeat_ignored" in [e["kind"] for e in sess.events] and "transfer_refused" not in [e["kind"] for e in sess.events]
    c = jk.JakeChecklist({"seller_first_name": "A", "zillow_value": "320000", "transfer_to": "+15555550101", "quick": "1"})
    c.transfer_ready = True
    c.record({"condition_1_10": "7", "total_owed": "148000"})
    c.transfer_live = True
    assert "being called RIGHT NOW" in c.note() and "Do NOT write the transfer action again" in c.note()


def test_a_seller_who_hangs_up_during_the_summary_does_not_leave_the_specialist_on_hold(monkeypatch):
    """Call 48: the seller hung up while the specialist heard the summary. The specialist was then put
    in an empty room with hold music, with nobody coming."""
    monkeypatch.setattr(xfer.tw, "public_url", lambda p: "https://x.test" + p)
    monkeypatch.setattr(xfer, "host_audio", lambda b: "tok")
    for when, wait in (("still ringing", 0.0), ("during the summary", 0.08)):
        t = Twilio(answered_by="human", brief_polls=5000)
        monkeypatch.setattr(xfer.tw, "_rest", t.rest)
        monkeypatch.setattr(xfer.tw, "hangup_call", t.hang)
        events = []

        async def go():
            task = asyncio.create_task(xfer.warm_transfer(seller_call_sid="CAseller", to="+15555550101", from_="+15555550102", room="jake-1",
                                                          intro_ulaw=b"\xff" * 800, on_event=lambda k, **kw: events.append(k), poll=0.01,
                                                          brief_ulaw=b"\xff" * 80000))
            await asyncio.sleep(0.005 + wait)
            task.cancel()                                              # what the call session does when the seller's call ends
            try:
                await task
            except asyncio.CancelledError:
                pass
            await asyncio.sleep(0.05)
        asyncio.run(go())
        told = [x for x in t.log if x[0] == "POST" and x[1] == "/Calls/CAspec.json"]
        assert told and "The seller hung up" in told[-1][2]["Twiml"] and "<Hangup/>" in told[-1][2]["Twiml"], when
        assert events[-1] == "transfer_seller_left" and not t.seller_in, when
        if wait:
            assert "transfer_brief_started" in events
    assert "transfer_seller_left" in passoff.BAD_STEPS and "seller hung up" in passoff.STEP_TEXT["transfer_seller_left"]


def test_a_specialist_who_hangs_up_while_the_seller_is_asked_still_there_does_not_get_the_seller_put_in_an_empty_room(monkeypatch):
    """The seller stays with Jake, who then says the specialist is not available and books a time."""
    monkeypatch.setattr(xfer.tw, "public_url", lambda p: "https://x.test" + p)
    monkeypatch.setattr(xfer, "host_audio", lambda b: "tok")
    monkeypatch.setattr(xfer, "BRIEF_SLACK_SECS", 0.2)
    t = Twilio(answered_by="human", brief_polls=2)
    monkeypatch.setattr(xfer.tw, "_rest", t.rest)
    monkeypatch.setattr(xfer.tw, "hangup_call", t.hang)
    events = []

    async def on_landed():
        t.leaves_after = 0                                              # he hangs up while Jake asks "are you still there?"

    async def go():
        return await xfer.warm_transfer(seller_call_sid="CAseller", to="+15555550101", from_="+15555550102", room="jake-1", intro_ulaw=b"\xff" * 800,
                                        on_event=lambda k, **kw: events.append(k), poll=0.01, brief_ulaw=b"\xff" * 800, on_landed=on_landed)
    ok = asyncio.run(go())
    assert ok is False and events[-1] == "transfer_specialist_left" and "transfer_brief_done" in events
    assert not t.seller_in                                              # the seller was never moved


def test_when_the_specialist_is_lost_jake_is_told_to_say_so_and_book_a_time(monkeypatch, page):
    from app.voice_agent import jake as jk

    async def fake_transfer(**kw):
        kw["on_event"]("transfer_specialist_left")
        return False
    monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)

    async def go():
        sess, said, shut = make_jake(monkeypatch, "+17275550189")
        turns = []
        sess._system_turn = turns.append
        await sess._transfer()
        return sess, turns
    sess, turns = asyncio.run(go())
    assert len(turns) == 1 and "not available right now" in turns[0] and "ending B" in turns[0] and "book a time" in turns[0]
    assert sess.checklist.transfer_failed is True and sess.checklist.transfer_live is False
    c = jk.JakeChecklist({"seller_first_name": "A", "zillow_value": "320000", "transfer_to": "+15555550101", "hbs_name": "Ali"})
    c.transfer_ready = True
    c.transfer_live = True
    c.ending = lambda: "A"
    assert "ANSWER what they actually asked" in c.note() and "Ali is our Home Buying Specialist" in c.note()


def test_a_seller_whose_specialist_drops_after_joining_is_told_and_not_cut_off_in_silence(monkeypatch):
    """Call 50: the specialist said two words and hung up; the seller's line just went dead."""
    import xml.dom.minidom
    x = xfer.seller_twiml("jake-1", "Ali")
    assert x.startswith("<Response><Dial><Conference") and x.index("</Dial>") < x.index("<Say")   # heard only once the room has closed
    assert "the call with Ali got disconnected" in x and "Everything you told us is saved" in x and x.endswith("<Hangup/></Response>")
    assert "call you" not in x and "call back" not in x                 # no promise of a call back
    assert "the call with Our specialist got disconnected" in xfer.seller_twiml("jake-1")
    xml.dom.minidom.parseString(x)
    odd = xfer.seller_twiml("jake-1", "A<b>&\n" + "x" * 100)
    xml.dom.minidom.parseString(odd)                                    # a strange name cannot break the instructions
    assert "<b>" not in odd
    t = Twilio(answered_by="human", brief_polls=1)
    monkeypatch.setattr(xfer.tw, "_rest", t.rest)
    monkeypatch.setattr(xfer.tw, "hangup_call", t.hang)
    monkeypatch.setattr(xfer.tw, "public_url", lambda p: "https://x.test" + p)
    monkeypatch.setattr(xfer, "host_audio", lambda b: "tok")

    async def go():
        return await xfer.warm_transfer(seller_call_sid="CAseller", to="+15555550101", from_="+15555550102", room="jake-1", intro_ulaw=None,
                                        on_event=lambda k, **kw: None, poll=0.01, brief_ulaw=b"\xff" * 800, specialist_name="Ali")
    assert asyncio.run(go()) is True
    moved = [c for c in t.log if c[0] == "POST" and c[1] == "/Calls/CAseller.json"]
    assert moved[0][2]["Twiml"] == xfer.seller_twiml("jake-1", "Ali")
    assert "<Say" not in t.log[0][2]["Twiml"]                           # the specialist's own side is unchanged


def test_the_hold_music_starts_before_the_summary_is_voiced(monkeypatch, page):
    """The summary can take several seconds to voice; the seller must not sit in silence meanwhile."""
    order = []

    class FakePlayout:
        bed, bed_pos, speaking, bed_off_under_voice, voice_bed = ["room tone"], 0, False, False, None

    async def fake_transfer(**kw):
        return False
    monkeypatch.setattr(xfer, "warm_transfer", fake_transfer)

    async def go():
        sess, said, shut = make_jake(monkeypatch, "+17275550189")
        sess.playout = FakePlayout()

        async def render(card, hbs, ev):
            order.append(("voicing the summary", sess.playout.bed_off_under_voice))
            return None
        sess._render_brief = render
        try:
            await sess._transfer()
        except Exception:  # noqa: BLE001
            pass
    asyncio.run(go())
    assert order == [("voicing the summary", True)]                     # the music was already on
