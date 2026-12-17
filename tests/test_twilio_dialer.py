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
    verb_gather = staticmethod(tt.verb_gather)

    def __init__(self, fail_numbers: set[str] | None = None):
        self.originated: list[tuple[str, str]] = []  # (sid, to)
        self.originate_kw: list[dict] = []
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
        self.originate_kw.append({"from": from_, **kw})
        return {"sid": sid}

    async def fetch_call(self, sid):
        return {"status": "completed"}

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
    monkeypatch.setattr(pd, "gate", None)
    monkeypatch.setattr(pd, "persist", None)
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
        # abandoned humans ALWAYS get the identification message + press-9 opt-out
        assert "<Gather" in xml and "do not call list" in xml and "<Hangup/>" in xml
        assert "<Play>" not in xml  # never the sales VM clip
        assert "6, 2, 3" not in xml and "6 6 2, 3 9 9, 5 2 1 6" in xml  # spoken callback number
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
            "vm_dropped": 1, "skipped": 0, "texted": 0, "completed": 4,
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


def test_surplus_never_plays_the_vm_clip(fake):
    """The abandonment message must identify the caller with no pitch — the VM
    clip is a sales message, so it is never the fallback. A custom surplus
    clip plays instead of the spoken intro, and the opt-out is always appended."""
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(3), lines=3, vm_clip_id=9, surplus_policy="hangup")
        await pd.agent_joined(s.id)
        sids = [sid for sid, _ in fake.originated]
        await pd.handle_answer(s.id, "0", sids[0], "human")
        xml = await pd.handle_answer(s.id, "1", sids[1], "human")
        assert "vm-clip/9" not in xml and "<Say" in xml and "press 9" in xml
        s.surplus_clip_id = 11
        xml = await pd.handle_answer(s.id, "2", sids[2], "human")
        assert "vm-clip/11" in xml and "press 9" in xml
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
        assert "Conference" not in xml and "<Hangup/>" in xml and s.humans_bridged == 0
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
        xml = await pd.handle_answer("nope", "0", "CA1", "human", "+17274985166")
        assert "<Hangup/>" in xml and "press 9" in xml  # a person: identify, never silence
        xml = await pd.handle_answer("nope", "0", "CA1", "machine_end_beep")
        assert "<Gather" not in xml
    asyncio.run(run())


def test_agent_drop_pauses_cancels_and_auto_stops(fake, monkeypatch):
    """Dead-man switch: the agent's leg vanishing (page close, crash) pauses
    dialing, cancels in-flight legs so nobody answers into an empty conference,
    and — with no rejoin inside the grace window — auto-stops the session instead
    of burning through the queue calling real people."""
    monkeypatch.setattr(pd, "AGENT_GONE_GRACE_SECS", 0.0)

    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(6), lines=2, vm_clip_id=None)
        await pd.agent_joined(s.id, "CAAGENT")
        assert len(fake.originated) == 2

        await pd.agent_left(s.id, "CAAGENT")
        assert s.state == "waiting_agent"
        assert set(fake.hungup) == {sid for sid, _ in fake.originated}  # in-flight canceled

        # the canceled legs' status callbacks arrive — a paused session must not refill
        for i, (sid, _) in enumerate(list(fake.originated)):
            await pd.handle_status(s.id, str(i), sid, "canceled")
        assert len(fake.originated) == 2

        await asyncio.sleep(0.01)  # grace 0 → the watchdog fires
        assert s.state == "done"
        assert any("auto-stopped" in a["msg"] for a in s.actions)
    asyncio.run(run())


def test_agent_rejoin_within_grace_resumes_dialing(fake, monkeypatch):
    """A hard refresh drops the agent leg for a few seconds; the board reattaches
    via /pd/active → agent_joined. Dialing resumes and the stale watchdog no-ops."""
    monkeypatch.setattr(pd, "AGENT_GONE_GRACE_SECS", 0.0)

    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(6), lines=2, vm_clip_id=None)
        await pd.agent_joined(s.id, "CAAGENT")
        await pd.agent_left(s.id, "CAAGENT")  # arms a grace-0 watchdog
        for i, (sid, _) in enumerate(list(fake.originated)):
            await pd.handle_status(s.id, str(i), sid, "canceled")

        await pd.agent_joined(s.id, "CAAGENT2")  # rejoin BEFORE the watchdog runs
        assert s.state == "running"
        assert len(fake.originated) == 4  # freed lines refill immediately
        await asyncio.sleep(0.01)  # the stale watchdog fires — epoch moved on, must no-op
        assert s.state == "running"
    asyncio.run(run())


def test_human_answer_while_agent_gone_is_abandoned_not_bridged(fake):
    """The cancel can race a live answer — that human must get the abandon policy,
    never a bridge into a conference whose operator is gone."""
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(2), lines=2, vm_clip_id=None)
        await pd.agent_joined(s.id, "CAAGENT")
        sids = [sid for sid, _ in fake.originated]
        await pd.agent_left(s.id, "CAAGENT")
        xml = await pd.handle_answer(s.id, "0", sids[0], "human")
        assert "<Hangup/>" in xml and "Conference" not in xml
        assert s.humans_bridged == 0 and s.humans_abandoned == 1
        assert s.operator_call_sid is None
    asyncio.run(run())


def test_non_agent_participant_leave_is_ignored(fake):
    """Conference leave events fire for every participant — only the AGENT's own
    leg dropping may trip the dead-man switch."""
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(2), lines=2, vm_clip_id=None)
        await pd.agent_joined(s.id, "CAAGENT")
        await pd.agent_left(s.id, fake.originated[0][0])  # a lead leg left the conf
        assert s.state == "running"
        assert not fake.hungup
    asyncio.run(run())


def test_vm_drop_line_refills_next_lead_without_waiting(fake):
    """A machine-answered line drops the VM clip and must dial the NEXT queued lead
    immediately — not sit idle for the whole clip until the 'completed' status
    callback refills it. handle_answer schedules the refill; it runs on the next
    loop tick (here forced with sleep(0)), well before any completed webhook."""
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(3), lines=1, vm_clip_id=7)
        await pd.agent_joined(s.id)
        assert len(fake.originated) == 1  # line 1 dialing lead 0
        sid = fake.originated[0][0]

        xml = await pd.handle_answer(s.id, "0", sid, "machine_end_beep")
        assert "vm-clip/7" in xml and s.vm_dropped == 1
        assert len(fake.originated) == 1  # nothing dialed synchronously in the webhook

        # no 'completed' status callback yet — the scheduled refill fires next tick
        await asyncio.sleep(0)
        assert len(fake.originated) == 2  # next lead dialed mid-cycle, line stays busy
        assert [to for _, to in fake.originated] == ["+16623995200", "+16623995201"]
    asyncio.run(run())


def test_async_amd_bridges_instantly_then_corrects_machine(fake):
    """AsyncAmd: the answer webhook has no verdict yet — the person is bridged at
    once (no AMD dead air). A later machine verdict pulls the leg out to the VM
    clip, frees the operator and fixes the human counters."""
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(3), lines=2, vm_clip_id=7)
        await pd.agent_joined(s.id)
        assert fake.originate_kw[0]["async_amd_callback"].startswith("https://crm.test/api/twilio/hooks/pd/amd")
        sids = [sid for sid, _ in fake.originated]
        xml = await pd.handle_answer(s.id, "0", sids[0], None)
        assert "Conference" in xml and s.operator_call_sid == sids[0]

        phase = await pd.handle_amd(s.id, sids[0], "machine_end_beep")
        assert phase == "vm_dropped"
        assert fake.redirected and "pd/vm-twiml/7" in fake.redirected[-1][1]
        assert s.operator_call_sid is None and s.humans_bridged == 0 and s.vm_dropped == 1

        # a human verdict changes nothing; a second verdict for the same leg is ignored
        await pd.handle_answer(s.id, "1", sids[1], None)
        assert await pd.handle_amd(s.id, sids[1], "human") is None
        assert s.legs[sids[1]].phase == "bridged" and s.humans_bridged == 1
        assert await pd.handle_amd(s.id, sids[0], "machine_end_beep") is None
    asyncio.run(run())


def test_async_amd_machine_on_abandoned_leg_uncounts_abandon(fake):
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(2), lines=2, vm_clip_id=None)
        await pd.agent_joined(s.id)
        sids = [sid for sid, _ in fake.originated]
        await pd.handle_answer(s.id, "0", sids[0], None)
        await pd.handle_answer(s.id, "1", sids[1], None)  # operator busy → abandoned
        assert s.humans_abandoned == 1
        await pd.handle_amd(s.id, sids[1], "machine_end_silence")
        assert s.humans_abandoned == 0 and sids[1] in fake.hungup
    asyncio.run(run())


def test_gate_blocks_at_dial_time_and_refills(fake, monkeypatch):
    """The compliance gate runs per lead at ORIGINATE time; a blocked lead frees
    its line for the next one. A gate that errors blocks (fail closed)."""
    async def g(lead):
        if lead.lead_id == "1":
            return ["Outside 8am–8pm local (FL rule)"]
        if lead.lead_id == "2":
            raise RuntimeError("db down")
        return []
    monkeypatch.setattr(pd, "gate", g)

    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(4), lines=2, vm_clip_id=None)
        await pd.agent_joined(s.id)
        assert [to for _, to in fake.originated] == ["+16623995200", "+16623995203"]
        assert s.skipped == 2
        msgs = " ".join(a["msg"] for a in s.actions)
        assert "FL rule" in msgs and "compliance check failed" in msgs
    asyncio.run(run())


def test_caller_id_is_sticky_per_lead(fake):
    s = pd.start_session(agent_identity="a", caller_id="+17274985166", leads=[], lines=1,
                         vm_clip_id=None, caller_pool=["+17274985166", "+18135550000", "+16625550000"])
    local = pd.Lead(lead_id="x", phone="+18135551234")
    assert pd.caller_for(s, local) == "+18135550000"  # same area code wins
    far = pd.Lead(lead_id="y", phone="+12125551234")
    assert len({pd.caller_for(s, far) for _ in range(5)}) == 1  # stable, not rotating


def test_trailing_30_day_abandon_rate_starts_single_line(fake):
    s = pd.start_session(agent_identity="a", caller_id="+16623995216", leads=leads(3), lines=4,
                         vm_clip_id=None, prior_bridged=90, prior_abandoned=10)
    assert s.effective_lines == 1
    s2 = pd.start_session(agent_identity="a", caller_id="+16623995216", leads=leads(3), lines=4,
                          vm_clip_id=None, prior_bridged=990, prior_abandoned=10)
    assert s2.effective_lines == 4


def test_hangup_and_vm_only_touch_the_sessions_own_legs(fake):
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(1), lines=1, vm_clip_id=3)
        await pd.agent_joined(s.id)
        assert await pd.hangup_leg(s.id, "CA_SOMEONE_ELSES") is False
        assert await pd.drop_vm_on_leg(s.id, "CA_SOMEONE_ELSES") is False
        assert fake.hungup == [] and fake.redirected == []
        assert await pd.hangup_leg(s.id, fake.originated[0][0]) is True
    asyncio.run(run())


def test_stop_while_originating_hangs_up_the_orphan(fake):
    """A leg whose originate returns AFTER the session stopped must be hung up,
    not left ringing a person into a dead session."""
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(1), lines=1, vm_clip_id=None)
        real = fake.originate_call

        async def slow(to, from_, url, **kw):
            out = await real(to, from_, url, **kw)
            s.state = "stopping"  # the agent hit Stop mid-request
            return out
        fake.originate_call = slow
        await pd.agent_joined(s.id)
        assert fake.hungup == [fake.originated[0][0]]
    asyncio.run(run())


def test_serialize_restore_roundtrip(fake):
    async def run():
        s = pd.start_session(agent_identity="a", caller_id="+16623995216",
                             leads=leads(3), lines=1, vm_clip_id=None)
        await pd.agent_joined(s.id, "CAAGENT")
        sid = fake.originated[0][0]
        await pd.handle_answer(s.id, "0", sid, "human")
        data = pd.serialize(s)
        pd._sessions.clear()
        r = pd.restore(data)
        assert r.id == s.id and r.state == "running" and r.operator_call_sid == sid
        assert len(r.queue) == 2 and r.legs[sid].lead.name == "Lead 0"
        # the agent leg died while the CRM was down → recover trips the dead-man switch
        await pd.recover(r)
        assert r.state == "waiting_agent"
    asyncio.run(run())
