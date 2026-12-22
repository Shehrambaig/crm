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
