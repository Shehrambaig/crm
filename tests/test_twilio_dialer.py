"""Policy tests for the Twilio multi-line power dialer engine (app/twilio_dialer.py).

The REST layer is swapped for a fake, so these drive the exact operator policy
synchronously: first human bridges, machines get the VM clip, surplus humans are
abandoned (and trip the <3% governor), completed legs refill the lines.
"""
from __future__ import annotations

import asyncio

import pytest

from app import twilio_dialer as pd
from app import twilio_telephony as tt


class FakeTw:
    """Stands in for twilio_telephony inside the engine: real TwiML builders,
    fake REST + URL plumbing (no settings, no network)."""

    TwilioError = tt.TwilioError
    twiml = staticmethod(tt.twiml)
    verb_say = staticmethod(tt.verb_say)
    verb_play = staticmethod(tt.verb_play)
    verb_pause = staticmethod(tt.verb_pause)
    verb_hangup = staticmethod(tt.verb_hangup)
    verb_conference = staticmethod(tt.verb_conference)

    def __init__(self, fail_numbers: set[str] | None = None):
        self.originated: list[tuple[str, str]] = []  # (sid, to)
        self.hungup: list[str] = []
        self.redirected: list[tuple[str, str]] = []
        self.fail_numbers = fail_numbers or set()
        self._n = 0

    def public_url(self, path: str) -> str:
        return "https://crm.test" + path

    def sign_path(self, path: str, ttl_secs: int = 7200) -> str:
        return path + "?sig=test"

    async def originate_call(self, to, from_, url, **kw):
        if to in self.fail_numbers:
            raise tt.TwilioError("originate refused")
        self._n += 1
        sid = f"CA{self._n:04d}"
        self.originated.append((sid, to))
        return {"sid": sid}

    async def hangup_call(self, sid):
        self.hungup.append(sid)
        return {}

    async def redirect_call(self, sid, url):
        self.redirected.append((sid, url))
        return {}


@pytest.fixture()
def fake(monkeypatch):
    f = FakeTw()
    monkeypatch.setattr(pd, "tw", f)
    pd._sessions.clear()
    return f


def leads(n: int) -> list[pd.Lead]:
    return [pd.Lead(lead_id=str(i), phone=f"+1662399{5200 + i}", name=f"Lead {i}") for i in range(n)]


def test_full_session_policy(fake):
    async def run():
        s = pd.start_session(
            agent_identity="agent_x", caller_id="+16623995216",
            leads=leads(6), lines=4, vm_clip_id=7, surplus_policy="hangup",
        )
        assert s.state == "waiting_agent"
        # nothing dials until the agent's leg reaches the conference
        await pd.pump(s.id)
        assert fake.originated == []

        await pd.agent_joined(s.id)
        assert s.state == "running"
        assert len(fake.originated) == 4  # all 4 lines fired
        sids = [sid for sid, _ in fake.originated]

        # 1) first HUMAN answer → bridged into the agent's conference
        xml = await pd.handle_answer(s.id, "0", sids[0], "human")
        assert "Conference" in xml and pd.conference_name(s.id) in xml
        assert s.operator_call_sid == sids[0] and s.humans_bridged == 1

        # 2) machine at greeting end → server-side VM drop
        xml = await pd.handle_answer(s.id, "1", sids[1], "machine_end_beep")
        assert "<Play>" in xml and "vm-clip/7" in xml and "<Hangup/>" in xml
        assert s.vm_dropped == 1

        # 3) surplus HUMAN while the operator is busy → abandoned + governor trips
        xml = await pd.handle_answer(s.id, "2", sids[2], "human")
        assert "<Hangup/>" in xml and "<Play>" not in xml  # hangup policy: no clip at a live person
        assert s.humans_abandoned == 1
        assert s.effective_lines == 1  # 50% abandonment >> 3% → single-line ratchet

        # legs complete → operator freed; refill honors the ratcheted line count
        await pd.handle_status(s.id, "1", sids[1], "completed")
        await pd.handle_status(s.id, "2", sids[2], "completed")
        await pd.handle_status(s.id, "0", sids[0], "completed")
        assert s.operator_call_sid is None
        assert len(fake.originated) == 4  # leg 3 still ringing = the 1 allowed line
        await pd.handle_status(s.id, "3", sids[3], "no-answer")
        assert len(fake.originated) == 5  # one new dial, not three

        snap = pd.snapshot(s)
        assert snap["counters"] == {
            "humans_bridged": 1, "humans_abandoned": 1, "abandon_rate": 0.5,
            "vm_dropped": 1, "completed": 4,
        }
        assert snap["queue_left"] == 1
        return s

    asyncio.run(run())


def test_machine_without_clip_just_hangs_up(fake):
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(1), lines=1, vm_clip_id=None)
        await pd.agent_joined(s.id)
        sid = fake.originated[0][0]
        xml = await pd.handle_answer(s.id, "0", sid, "machine_end_silence")
        assert "<Play>" not in xml and "<Hangup/>" in xml
        assert s.vm_dropped == 0
    asyncio.run(run())


def test_surplus_message_policy_plays_identification_clip(fake):
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(2), lines=2, vm_clip_id=9, surplus_policy="message")
        await pd.agent_joined(s.id)
        sids = [sid for sid, _ in fake.originated]
        await pd.handle_answer(s.id, "0", sids[0], "human")
        xml = await pd.handle_answer(s.id, "1", sids[1], "human")
        assert "<Play>" in xml and "vm-clip/9" in xml  # TSR abandonment message
    asyncio.run(run())


def test_originate_failure_skips_lead_and_continues(fake):
    async def run():
        fake.fail_numbers = {"+16623995201"}  # lead 1's number refuses
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(3), lines=2, vm_clip_id=None)
        await pd.agent_joined(s.id)
        # lead 0 dials; lead 1 fails at originate → lead 2 fills the second line
        assert [to for _, to in fake.originated] == ["+16623995200", "+16623995202"]
        assert any("originate failed" in a["msg"] for a in s.actions)
    asyncio.run(run())


def test_stop_hangs_up_live_legs(fake):
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(3), lines=2, vm_clip_id=None)
        await pd.agent_joined(s.id)
        assert len(fake.originated) == 2
        await pd.stop_session(s.id)
        assert s.state == "done" and not s.queue
        assert set(fake.hungup) == {sid for sid, _ in fake.originated}
        # late webhooks after stop just hang up
        xml = await pd.handle_answer(s.id, "0", fake.originated[0][0], "human")
        assert "<Hangup/>" in xml and s.humans_bridged == 0
    asyncio.run(run())


def test_manual_vm_drop_redirects_leg(fake):
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(1), lines=1, vm_clip_id=3)
        await pd.agent_joined(s.id)
        sid = fake.originated[0][0]
        ok = await pd.drop_vm_on_leg(s.id, sid)
        assert ok and fake.redirected and "pd/vm-twiml/3" in fake.redirected[0][1]
        assert s.legs[sid].phase == "vm_dropping"
    asyncio.run(run())


def test_unknown_session_answers_hangup(fake):
    async def run():
        xml = await pd.handle_answer("nope", "0", "CA1", "human")
        assert "<Hangup/>" in xml
    asyncio.run(run())
