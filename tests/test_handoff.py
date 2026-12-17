"""Policy tests for the pass-off (warm transfer) engine (app/handoff.py) and the
power dialer's lift-out (twilio_dialer.begin_handoff).

The Twilio REST layer is swapped for a fake, so these drive the exact operator
policy synchronously: add auto-holds the seller, department picks round-robin
over the available roster, no-answer advances to the next teammate, leave flips
EndConferenceOnExit before hanging the operator up, and the conference is ended
when the last teammate drops after a completed pass-off.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from app import handoff as ho
from app import twilio_dialer as pd
from app import twilio_telephony as tt


class FakeTw:
    TwilioError = tt.TwilioError
    identity_for_email = staticmethod(tt.identity_for_email)
    normalize_e164 = staticmethod(tt.normalize_e164)

    def __init__(self):
        self.participants: list[dict] = []
        self.updates: list[dict] = []
        self.hungup: list[str] = []
        self.ended_conferences: list[str] = []
        self._n = 0

    def public_url(self, path: str) -> str:
        return "https://crm.test" + path

    async def conference_by_name(self, name: str, status: str = "in-progress"):
        return {"sid": f"CF-{name}"}

    async def add_participant(self, conf_sid, from_, to, **kw):
        self._n += 1
        sid = f"CA-member-{self._n:02d}"
        self.participants.append({"conf": conf_sid, "from": from_, "to": to, "sid": sid, **kw})
        return {"call_sid": sid}

    async def update_participant(self, conf_sid, call_sid, **kw):
        self.updates.append({"conf": conf_sid, "sid": call_sid, **kw})
        return {}

    async def hangup_call(self, sid):
        self.hungup.append(sid)
        return {}

    async def end_conference(self, sid):
        self.ended_conferences.append(sid)
        return {}


ROSTER = [
    {"name": "Dana Dispo", "email": "dana@x.com", "department": "Disposition", "number": "+16623995299"},
    {"name": "Drew Dispo", "email": "drew@x.com", "department": "Disposition", "number": None},
    {"name": "Uma UW", "email": "uma@x.com", "department": "Underwriting", "number": None},
]
ONLINE = {e: {"online": True, "status": "Available"} for e in ("dana@x.com", "drew@x.com")}


class FakePresence:
    def __init__(self, snap):
        self._snap = snap

    def snapshot(self):
        return dict(self._snap)


@pytest.fixture()
def fake(monkeypatch):
    f = FakeTw()
    monkeypatch.setattr(ho, "tw", f)
    monkeypatch.setattr(ho, "presence", FakePresence(ONLINE))

    async def roster():
        return [dict(r) for r in ROSTER]

    async def log_call(sid, **kw):
        return None

    monkeypatch.setattr(ho, "_roster", roster)
    monkeypatch.setattr(ho, "_log_call", log_call)
    monkeypatch.setattr(ho.compliance, "test_blocked", lambda n: False)
    ho._handoffs.clear()
    ho._rr.clear()
    pd._sessions.clear()
    return f


def make_handoff(**over) -> ho.Handoff:
    h = ho.Handoff(
        conference="call-CAagent01", kind="manual",
        seller_call_sid="CAseller01", seller_phone="+16623995201",
        seller_name="Jane Seller", podio_item_id=None,
        operator_identity="agent_oscar", operator_name="Oscar",
        caller_id="+16624304416", operator_call_sid="CAagent01",
    )
    for k, v in over.items():
        setattr(h, k, v)
    ho._handoffs[h.conference] = h
    return h


def test_add_department_holds_seller_and_round_robins(fake):
    async def run():
        h = make_handoff()
        m1 = await ho.add_department(h, "Disposition")
        # the seller was auto-held BEFORE the teammate's line rang
        assert fake.updates[0]["sid"] == "CAseller01" and fake.updates[0]["hold"] is True
        assert h.seller_held
        # browser target, From = the operator's client identity (marks it a pass-off)
        p = fake.participants[0]
        assert p["to"] == "client:agent_dana" and p["from"] == "client:agent_oscar"
        assert m1.phase == "ringing" and m1.department == "Disposition"

        # dana never answers -> the engine advances to drew (round-robin, no repeat)
        await ho.member_status(h, m1.call_sid, "no-answer")
        assert m1.phase == "no_answer"
        assert fake.participants[1]["to"] == "client:agent_drew"

        # drew doesn't answer either -> department exhausted, clear operator message
        m2 = h.members[1]
        await ho.member_status(h, m2.call_sid, "no-answer")
        assert h.notice and "Disposition" in h.notice
        assert len(fake.participants) == 2  # nobody else to ring (TODO mobile apps)

    asyncio.run(run())


def test_unavailable_department_is_a_hard_stop(fake):
    async def run():
        h = make_handoff()
        with pytest.raises(HTTPException) as e:
            await ho.add_department(h, "Underwriting")  # uma is offline
        assert e.value.status_code == 409
        assert fake.participants == []

    asyncio.run(run())


def test_leave_flips_eoe_unholds_and_notes(fake):
    async def run():
        h = make_handoff()
        m = await ho.add_department(h, "Disposition")
        # can't leave while the teammate is still ringing
        with pytest.raises(HTTPException):
            await ho.leave(h)
        await ho.member_status(h, m.call_sid, "in-progress")
        assert m.phase == "joined"

        await ho.leave(h)
        # seller unheld, operator EOE flipped off, THEN hung up — order matters
        holds = [u for u in fake.updates if u.get("hold") is False]
        assert holds and holds[0]["sid"] == "CAseller01"
        eoe = [u for u in fake.updates if u.get("end_conference_on_exit") is False]
        assert eoe and eoe[0]["sid"] == "CAagent01"
        assert fake.hungup == ["CAagent01"]
        assert h.operator_left

        # the teammate hangs up later -> the seller must not sit alone: conference ends
        await ho.member_status(h, m.call_sid, "completed")
        assert fake.ended_conferences == ["CF-call-CAagent01"]
        assert ho.get("call-CAagent01") is None  # registry cleaned

    asyncio.run(run())


def test_seller_hangup_cleans_registry(fake):
    async def run():
        h = make_handoff()
        await ho.add_department(h, "Disposition")
        ho.on_call_ended("CAseller01")
        assert ho.get("call-CAagent01") is None

    asyncio.run(run())


def test_pd_lift_out_pauses_session_and_resumes(monkeypatch):
    """begin_handoff moves the bridged seller to a handoff conference, pauses
    dialing, and agent_joined (the operator reconnecting) resumes the pump."""

    class FakePdTw:
        TwilioError = tt.TwilioError
        twiml = staticmethod(tt.twiml)
        verb_say = staticmethod(tt.verb_say)
        verb_play = staticmethod(tt.verb_play)
        verb_pause = staticmethod(tt.verb_pause)
        verb_hangup = staticmethod(tt.verb_hangup)
        verb_conference = staticmethod(tt.verb_conference)

        def __init__(self):
            self.originated: list[tuple[str, str]] = []
            self.redirected: list[tuple[str, str]] = []
            self._n = 0

        def public_url(self, path):
            return "https://crm.test" + path

        def sign_query(self, path, params, ttl_secs=600):
            from urllib.parse import urlencode

            return path + "?" + urlencode({**params, "exp": "1", "sig": "t"})

        async def originate_call(self, to, from_, url, **kw):
            self._n += 1
            sid = f"CA{self._n:04d}"
            self.originated.append((sid, to))
            return {"sid": sid}

        async def redirect_call(self, sid, url):
            self.redirected.append((sid, url))
            return {}

        async def hangup_call(self, sid):
            return {}

    async def run():
        f = FakePdTw()
        monkeypatch.setattr(pd, "tw", f)
        pd._sessions.clear()
        leads = [pd.Lead(lead_id=str(i), phone=f"+166239952{10 + i}", name=f"Lead {i}") for i in range(4)]
        s = pd.start_session(agent_identity="agent_oscar", caller_id="+16624304416",
                             leads=leads, lines=2, vm_clip_id=None)
        await pd.agent_joined(s.id, "CAagentleg")
        sid0 = f.originated[0][0]
        await pd.handle_answer(s.id, "0", sid0, "human")
        assert s.operator_call_sid == sid0

        out = await pd.begin_handoff(s.id, sid0)
        assert out and out["conference"].startswith("handoff-")
        # the seller's leg was redirected to the conf-join TwiML for that conference
        assert f.redirected and f.redirected[0][0] == sid0
        assert out["conference"] in f.redirected[0][1]
        assert s.state == "passing_off" and s.operator_call_sid is None
        assert s.legs[sid0].phase == "passed_off"

        # paused: completing another leg must NOT refill lines
        dialed_before = len(f.originated)
        await pd.handle_status(s.id, "1", f.originated[1][0], "no-answer")
        assert len(f.originated) == dialed_before

        # the operator's Device reconnects -> dialing resumes
        await pd.agent_joined(s.id, "CAagentleg2")
        assert s.state == "running"
        assert len(f.originated) > dialed_before

        # a non-bridged leg can't be lifted out
        assert await pd.begin_handoff(s.id, "CA-nope") is None

    asyncio.run(run())
