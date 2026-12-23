"""The team's Chrome extension: availability, the pass-off card, and ringing a browser."""
import asyncio
import time

from app.voice_agent import ext_api, transfer as xfer


def _agents(**kw):
    ext_api.AGENTS.clear()
    now = time.time()
    for ident, (avail, age, rung) in kw.items():
        ext_api.AGENTS[ident] = {"name": ident, "available": avail, "seen": now - age, "last_rung": rung}


def test_pick_rings_the_agent_who_waited_longest_and_skips_stale_or_away():
    _agents(agent_a=(True, 5, 300.0), agent_b=(True, 5, 100.0), agent_away=(False, 5, 0.0), agent_gone=(True, 500, 0.0))
    assert ext_api.available() == ["agent_b", "agent_a"]
    assert ext_api.pick() == "agent_b"
    assert ext_api.pick() == "agent_a"           # b was just rung, so a is next
    _agents()
    assert ext_api.pick() is None


def test_card_is_kept_for_the_call_and_expires():
    ext_api.CARDS.clear()
    ext_api.save_card("c1", {"seller": "Linda"})
    assert ext_api.CARDS["c1"][1]["seller"] == "Linda"
    ext_api.CARDS["old"] = (time.time() - 1, {})
    ext_api.save_card("c2", {})
    assert "old" not in ext_api.CARDS


def test_transfer_to_a_browser_skips_voicemail_detection_and_joins_on_answer(monkeypatch):
    calls = []

    async def rest(method, path, data=None):
        calls.append((method, path, data))
        if method == "POST" and path == "/Calls.json":
            return {"sid": "CAspec"}
        if method == "GET" and path == "/Calls/CAspec.json":
            return {"status": "in-progress", "answered_by": None}
        return {}

    monkeypatch.setattr(xfer.tw, "_rest", rest)
    ev = []
    ok = asyncio.run(xfer.warm_transfer(seller_call_sid="CAseller", to="client:agent_b?card=abc", from_="+15555550100",
                                        room="jake-1", intro_ulaw=None, on_event=lambda k, **kw: ev.append(k), poll=0.01))
    assert ok and "transfer_joined" in ev
    dial = calls[0][2]
    assert dial["To"] == "client:agent_b?card=abc" and "MachineDetection" not in dial
    assert any(p == "/Calls/CAseller.json" for _, p, _ in calls)        # the seller was moved into the room


def test_transfer_to_a_phone_still_checks_for_voicemail(monkeypatch):
    seen = {}

    async def rest(method, path, data=None):
        if method == "POST" and path == "/Calls.json":
            seen.update(data)
            return {"sid": "CAspec"}
        if method == "GET":
            return {"status": "no-answer"}
        return {}

    async def hang(sid):
        return None

    monkeypatch.setattr(xfer.tw, "_rest", rest)
    monkeypatch.setattr(xfer.tw, "hangup_call", hang)
    ok = asyncio.run(xfer.warm_transfer(seller_call_sid="CAseller", to="+15555550101", from_="+15555550100",
                                        room="jake-1", intro_ulaw=None, poll=0.01))
    assert not ok and seen.get("MachineDetection") == "Enable"


# ---- in-call controls for a pass-off (hold, add a teammate, leave) and do-not-call -----------

def _room(monkeypatch, people):
    """A live pass-off room for agent_a, with Twilio stubbed; returns the list of REST calls made."""
    calls = []
    ext_api.ROOMS.clear()
    ext_api.save_room("c1", room="jake-c1", seller_call_sid="CAseller", agent="agent_a", from_="+18633493709")

    async def rest(method, path, data=None):
        calls.append((method, path, data))
        if path.startswith("/Conferences.json"):
            return {"conferences": [{"sid": "CF1"}] if people is not None else []}
        if path.endswith("/Participants.json"):
            return {"participants": [{"call_sid": s} for s in people]}
        return {"sid": "CAnew"}
    monkeypatch.setattr(ext_api.tw, "_rest", rest)
    monkeypatch.setattr(ext_api, "_user", lambda cookie: {"email": f"{cookie}@x.com", "name": cookie})
    monkeypatch.setattr(ext_api.tw, "identity_for", lambda user: "agent_" + user["name"])
    return calls


def test_hold_holds_only_the_seller_and_only_for_the_agent_on_the_call(monkeypatch):
    calls = _room(monkeypatch, ["CAseller", "CAme"])
    out = asyncio.run(ext_api.hold(ext_api.HoldIn(card="c1", hold=True), crm_session="a"))
    assert out == {"ok": True, "held": True}
    assert calls[-1] == ("POST", "/Conferences/CF1/Participants/CAseller.json", {"Hold": "true"})
    try:
        asyncio.run(ext_api.hold(ext_api.HoldIn(card="c1", hold=True), crm_session="stranger"))
        assert False, "someone not on the call must be refused"
    except ext_api.HTTPException as e:
        assert e.status_code == 403
    try:
        asyncio.run(ext_api.hold(ext_api.HoldIn(card="nope", hold=True), crm_session="a"))
        assert False
    except ext_api.HTTPException as e:
        assert e.status_code == 404


def test_hold_says_so_when_the_call_has_ended(monkeypatch):
    _room(monkeypatch, None)
    try:
        asyncio.run(ext_api.hold(ext_api.HoldIn(card="c1", hold=True), crm_session="a"))
        assert False
    except ext_api.HTTPException as e:
        assert e.status_code == 409


def test_add_rings_an_online_teammate_into_the_room_without_ending_it_when_they_leave(monkeypatch):
    calls = _room(monkeypatch, ["CAseller", "CAme"])
    _agents(agent_b=(True, 5, 0.0), agent_gone=(True, 500, 0.0))
    out = asyncio.run(ext_api.add(ext_api.AddIn(card="c1", identity="agent_b"), crm_session="a"))
    assert out["ok"] and out["call_sid"] == "CAnew"
    method, path, data = calls[-1]
    assert (method, path) == ("POST", "/Calls.json")
    assert data["To"] == "client:agent_b?card=c1" and data["From"] == "+18633493709"
    assert "jake-c1" in data["Twiml"] and 'endConferenceOnExit="false"' in data["Twiml"]
    # the added teammate can now use hold too
    assert asyncio.run(ext_api.hold(ext_api.HoldIn(card="c1", hold=False), crm_session="b"))["held"] is False
    for ident, code in (("agent_gone", 409), ("agent_nobody", 409), ("agent_b", 400)):      # stale, unknown, already on the call
        try:
            asyncio.run(ext_api.add(ext_api.AddIn(card="c1", identity=ident), crm_session="a"))
            assert False, ident
        except ext_api.HTTPException as e:
            assert e.status_code == code, ident


def test_leave_keeps_the_call_alive_but_never_strands_the_seller(monkeypatch):
    calls = _room(monkeypatch, ["CAseller", "CAme"])            # nobody else has joined
    try:
        asyncio.run(ext_api.leave(ext_api.LeaveIn(card="c1", call_sid="CAme"), crm_session="a"))
        assert False, "leaving would leave the seller alone"
    except ext_api.HTTPException as e:
        assert e.status_code == 409
    assert not [c for c in calls if c[0] == "POST"]
    calls = _room(monkeypatch, ["CAseller", "CAme", "CAmate"])
    assert asyncio.run(ext_api.leave(ext_api.LeaveIn(card="c1", call_sid="CAme"), crm_session="a")) == {"ok": True}
    posts = [c for c in calls if c[0] == "POST"]
    assert posts[0] == ("POST", "/Conferences/CF1/Participants/CAme.json", {"EndConferenceOnExit": "false"})
    assert posts[1] == ("POST", "/Conferences/CF1/Participants/CAseller.json", {"Hold": "false"})      # the seller is never left on hold
    try:
        asyncio.run(ext_api.leave(ext_api.LeaveIn(card="c1", call_sid="CAother"), crm_session="a"))
        assert False
    except ext_api.HTTPException as e:
        assert e.status_code == 409


def test_any_agent_can_add_a_number_to_do_not_call_but_not_a_bad_number(monkeypatch):
    import contextlib
    from app import compliance, db
    added = []

    async def add_suppression(conn, phone, reason, added_by):
        added.append((phone, reason, added_by))

    class Pool:
        @contextlib.asynccontextmanager
        async def acquire(self):
            yield object()
    monkeypatch.setattr(compliance, "add_suppression", add_suppression)
    monkeypatch.setattr(db, "pool", lambda: Pool())
    monkeypatch.setattr(ext_api, "_user", lambda cookie: {"email": "a@x.com"})
    out = asyncio.run(ext_api.dnc(ext_api.DncIn(phone="+1 (555) 555-0123", reason="Asked on a call"), crm_session="a"))
    assert out == {"ok": True, "phone": "5555550123"} and added == [("5555550123", "Asked on a call", "a@x.com")]
    try:
        asyncio.run(ext_api.dnc(ext_api.DncIn(phone="12345"), crm_session="a"))
        assert False
    except ext_api.HTTPException as e:
        assert e.status_code == 400
    assert len(added) == 1
