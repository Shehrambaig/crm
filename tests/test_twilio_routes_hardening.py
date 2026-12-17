"""Route-level tests for the hardening pass (no DB, no Twilio): signature
check, settings, call logging and the REST layer are faked."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import live_calls, phone_settings, twilio_dialer, twilio_routes as tr


@pytest.fixture()
def client(monkeypatch):
    async def form(request):
        return {k: str(v) for k, v in (await request.form()).items()}

    async def cfg():
        d = phone_settings._defaults()
        d["record_calls"] = True
        return d

    async def nolog(*a, **k):
        return None

    calls = {"hangup": [], "fetch": {}}

    async def hangup(sid):
        calls["hangup"].append(sid)
        return {}

    async def fetch(sid):
        return {"status": calls["fetch"].get(sid, "in-progress")}

    monkeypatch.setattr(tr, "_verified_form", form)
    monkeypatch.setattr(tr, "_cfg", cfg)
    monkeypatch.setattr(tr, "_log_call", nolog)
    monkeypatch.setattr(tr.tw, "hangup_call", hangup)
    monkeypatch.setattr(tr.tw, "fetch_call", fetch)
    monkeypatch.setattr(tr.tw, "public_url", lambda p: "https://crm.test" + p)
    app = FastAPI()
    app.include_router(tr.router)
    c = TestClient(app)
    c.calls = calls
    live_calls._calls.clear()
    yield c
    live_calls._calls.clear()


def _manual(agent="CAagent", lead="CAlead", status="ringing"):
    live_calls.upsert(live_calls.LiveCall(key=f"call-{agent}", kind="manual", conference=f"call-{agent}",
                                          agent_call_sid=agent, lead_call_sid=lead, status=status))


def test_manual_answer_after_agent_left_is_not_bridged(client):
    _manual()
    client.calls["fetch"]["CAagent"] = "completed"
    r = client.post("/api/twilio/hooks/manual-answer?agent=CAagent", data={"CallSid": "CAlead"})
    assert "<Conference" not in r.text and "<Hangup/>" in r.text
    # no registry entry at all (already torn down) -> also not bridged
    r = client.post("/api/twilio/hooks/manual-answer?agent=CAgone", data={"CallSid": "CAx"})
    assert "<Conference" not in r.text


def test_manual_answer_bridges_with_recording_notice(client):
    _manual()
    r = client.post("/api/twilio/hooks/manual-answer?agent=CAagent", data={"CallSid": "CAlead"})
    assert "may be recorded" in r.text and r.text.index("<Say") < r.text.index("<Conference")


def test_agent_leg_end_cancels_ringing_seller_leg(client):
    _manual(status="ringing")
    import asyncio
    assert asyncio.run(tr.cancel_manual_lead_leg("CAagent")) == "CAlead"
    assert client.calls["hangup"] == ["CAlead"]
    assert live_calls.get("call-CAagent").agent_gone is True
    _manual(agent="CAb", lead="CAl2", status="live")  # already bridged: the conference handles it
    assert asyncio.run(tr.cancel_manual_lead_leg("CAb")) is None


def test_manual_dial_fails_closed_when_gate_errors(client, monkeypatch):
    async def boom(phone, state):
        raise RuntimeError("db down")
    monkeypatch.setattr(tr, "compliance_gate", boom)
    r = client.post("/api/twilio/hooks/voice", data={"To": "+16625550000", "CallSid": "CAagent", "From": "client:agent_a"})
    assert "Blocked" in r.text and "<Conference" not in r.text


def test_manual_dial_blocked_reason_is_spoken(client, monkeypatch):
    async def gate(phone, state):
        assert state == "FL"
        return ["Outside 8am–8pm local (FL rule)"]
    monkeypatch.setattr(tr, "compliance_gate", gate)
    r = client.post("/api/twilio/hooks/voice", data={"To": "+17275550000", "CallSid": "CA1", "LeadState": "FL"})
    assert "FL rule" in r.text


def test_screen_requires_a_keypress(client):
    r = client.post("/api/twilio/hooks/screen", data={"From": "+16625550000"})
    assert "<Gather" in r.text and "Press 1" in r.text and r.text.endswith("<Hangup/></Response>")
    assert "<Hangup/>" not in client.post("/api/twilio/hooks/screen-accept", data={"Digits": "1"}).text
    assert "<Hangup/>" in client.post("/api/twilio/hooks/screen-accept", data={"Digits": ""}).text


def test_pd_controls_require_the_owner(client, monkeypatch):
    twilio_dialer._sessions.clear()
    s = twilio_dialer.start_session(agent_identity="agent_owner", caller_id="+16625550001",
                                    leads=[], lines=1, vm_clip_id=None)

    async def stranger(request):
        return {"email": "someone@x.com", "is_manager": False}
    monkeypatch.setattr(tr, "_request_user", stranger)
    assert client.get(f"/api/twilio/pd/{s.id}/state").status_code == 403
    assert client.post(f"/api/twilio/pd/{s.id}/stop").status_code == 403
    assert client.post(f"/api/twilio/pd/{s.id}/line/hangup", json={"call_sid": "CAx"}).status_code == 403

    async def owner(request):
        return {"email": "owner@x.com", "is_manager": False}
    monkeypatch.setattr(tr, "_request_user", owner)
    assert client.get(f"/api/twilio/pd/{s.id}/state").status_code == 200
    # owner, but not one of the session's legs
    assert client.post(f"/api/twilio/pd/{s.id}/line/hangup", json={"call_sid": "CAx"}).status_code == 404
    twilio_dialer._sessions.clear()
