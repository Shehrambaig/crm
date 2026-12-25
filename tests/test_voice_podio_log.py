"""A voice-agent call in the Podio Communications app: what is written, that it is written once, and
that nothing is written while the switch is off. Podio and the database are small fakes."""
import asyncio

import pytest

from app.voice_agent import podio_log as pl


def call(**extra):
    base = {"id": "abc123", "call_sid": "CA1", "to_number": "+17275550159", "from_number": "+18135550100", "lead_id": 2890001,
            "outcome": {"outcome": "transferred", "answers": {"condition_1_10": "7"}}, "metrics": {"duration_s": 95.4},
            "passoff": {"id": "abc123", "at": 1000.0, "state": "joined", "hbs": "Ali",
                        "card": {"agent": "Jake", "seller": "Hassan", "answers": {"decision_maker": "owner", "total_owed": "148000", "email": ""},
                                 "decision": {"band": "pass", "note": "Deal check: PASS - owed + repairs + costs = 60% of sell price"}},
                        "steps": [{"at": 1010.0, "kind": "transfer_dialing", "text": "Ringing the specialist", "bad": False},
                                  {"at": 1033.0, "kind": "transfer_joined", "text": "The seller joined the specialist", "bad": False}],
                        "notes": [{"at": 1100.0, "by": "Ali Hamza", "text": "Wants to close before the sale date."}]}}
    base.update(extra)
    return base


def test_a_passed_call_reads_like_an_answered_outgoing_call_with_the_whole_story_in_the_note():
    f = pl.build_fields(call(), "https://crm.test")
    assert f["type"] == pl.pc.TYPE_OUTGOING_CALL and f["outbound-status"] == pl.pc.OUT_ANSWERED and f["duration"] == 95
    assert f["call-id"] == "CA1" and f["smrtphone-number"] == "+18135550100" and f["contact"] == [2890001]
    assert f["contact-number"] == [{"type": "mobile", "value": "+17275550159"}]
    note = f["call-notes"].split("\n")
    assert note[0] == "AI voice agent (Jake) - Passed to Ali, the seller joined at 0:33 into the transfer"
    assert note[1] == "Deal check: PASS - owed + repairs + costs = 60% of sell price"
    assert "Owner / decision maker: owner" in note and "Owes in total: 148000" in note and "Condition (1-10): 7" in note
    assert not any(line.startswith("Email") for line in note), "an empty answer is left out"
    assert "Transfer steps: Ringing the specialist (0:10) / The seller joined the specialist (0:33)" in note
    assert "Note from Ali Hamza: Wants to close before the sale date." in note
    assert note[-1] == "Notes, steps and recording (CRM sign-in needed): https://crm.test/api/voice-agent/passoffs/page?id=abc123"


def test_the_careful_after_call_answers_replace_what_was_heard_live():
    c = call(); c["outcome"]["extracted"] = {"answers": {"condition_1_10": "6", "months_behind": "5"}}
    note = pl.note_text(c)
    assert "Condition (1-10): 6" in note and "Condition (1-10): 7" not in note and "Months behind: 5" in note


@pytest.mark.parametrize("outcome,first_line", [
    ({"outcome": "voicemail"}, "AI voice agent (Jake) - Reached voicemail, no message left"),
    ({"outcome": "no_answer"}, "AI voice agent (Jake) - No answer"),
    ({"kind": "voicemail", "outcome": "voicemail"}, "AI voice agent (Jake) - Reached voicemail, no message left"),
])
def test_a_call_nobody_answered_is_not_shown_as_answered(outcome, first_line):
    f = pl.build_fields(call(outcome=outcome, passoff=None, metrics={"duration_s": 8.5}))
    assert f["outbound-status"] == pl.pc.OUT_BUSY_NOANSWER and f["duration"] == 0
    assert f["call-notes"] == first_line


def test_a_pass_off_that_did_not_connect_says_why_and_marks_the_failed_step():
    c = call()
    c["passoff"].update(state="not_connected", steps=[{"at": 1010.0, "kind": "transfer_dialing", "text": "Ringing the specialist", "bad": False},
                                                       {"at": 1040.0, "kind": "transfer_no_answer", "text": "The specialist did not answer", "bad": True}])
    note = pl.note_text(c).split("\n")
    assert note[0] == "AI voice agent (Jake) - Pass-off to Ali did not connect: The specialist did not answer"
    assert "The specialist did not answer (0:40) - FAILED" in "\n".join(note)


def test_a_made_up_lead_or_no_lead_leaves_the_contact_out_instead_of_breaking_the_item():
    assert "contact" not in pl.build_fields(call(lead_id=None))
    assert "contact" not in pl.build_fields(call(lead_id=9_999_999_123))        # a CRM-only test lead: Podio would refuse the whole item
    assert "contact" not in pl.build_fields(call(lead_id="not a number"))


# ---- the write itself: once, updated after, and never while off -------------------------------------
class FakeDb:
    def __init__(self, row): self.row = row; self.lead = None
    def acquire(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def execute(self, q, *a):
        if "podio_item=NULL" in q and self.row["podio_item"] == 0: self.row["podio_item"] = None
        elif "SET podio_item=$2" in q: self.row["podio_item"] = a[1]
    async def fetchrow(self, q, *a): return dict(self.row) if a[0] == self.row["id"] else None
    async def fetchval(self, q, *a):
        if "podio_item=0" in q:
            if self.row["podio_item"] is None: self.row["podio_item"] = 0; return self.row["id"]
            return None
        return self.lead


class FakePodio:
    def __init__(self, fail=False): self.posts, self.puts, self.fail = [], [], fail
    async def post(self, path, json=None):
        await asyncio.sleep(0.01)                           # Podio takes time: a second run can arrive meanwhile
        if self.fail: raise RuntimeError("Podio said 500")
        self.posts.append((path, json)); return {"item_id": 777}
    async def request(self, method, path, json=None): self.puts.append((method, path, json))


@pytest.fixture
def rig(monkeypatch):
    row = {k: v for k, v in call().items() if k not in ("from_number", "lead_id")} | {"podio_item": None}
    fdb, podio = FakeDb(row), FakePodio()
    monkeypatch.setattr(pl.db, "pool", lambda: fdb)
    monkeypatch.setattr(pl, "_ddl_done", True)
    monkeypatch.setattr(pl, "enabled", lambda: True)
    async def comms(): return podio
    async def by_phone(conn, phone): return fdb.lead
    monkeypatch.setattr(pl.pc, "_comms", comms); monkeypatch.setattr(pl.pc, "_lead_by_phone", by_phone)
    monkeypatch.setattr(pl.tw, "public_url", lambda p: "https://crm.test" + p)
    return fdb, podio


def test_one_item_per_call_then_only_its_note_is_updated(rig):
    fdb, podio = rig
    fdb.lead = 2890001                                   # no lead given: found by the seller's phone
    assert asyncio.run(pl.log_call("abc123", "+18135550100")) == "created"
    assert len(podio.posts) == 1 and podio.posts[0][1]["fields"]["contact"] == [2890001] and fdb.row["podio_item"] == 777
    assert asyncio.run(pl.log_call("abc123")) == "updated"
    assert len(podio.posts) == 1, "a second run never makes a second item"
    assert podio.puts[0][:2] == ("PUT", "/item/777") and list(podio.puts[0][2]["fields"]) == ["call-notes"]


def test_two_runs_at_the_same_moment_make_one_item(rig):
    fdb, podio = rig
    async def both(): return await asyncio.gather(pl.log_call("abc123"), pl.log_call("abc123"))
    assert sorted(asyncio.run(both())) == ["busy", "created"] and len(podio.posts) == 1


def test_a_podio_failure_is_swallowed_and_the_call_can_be_logged_later(rig, monkeypatch):
    fdb, podio = rig
    podio.fail = True
    assert asyncio.run(pl.log_call("abc123")) == "failed" and fdb.row["podio_item"] is None
    podio.fail = False
    assert asyncio.run(pl.log_call("abc123")) == "created"
    assert asyncio.run(pl.log_call("nope")) == "missing"


def test_nothing_is_written_while_the_switch_is_off(rig, monkeypatch):
    fdb, podio = rig
    monkeypatch.undo()                                    # the real switch: off unless both settings say on
    monkeypatch.delenv("VOICE_AGENT_PODIO_LOG", raising=False)
    assert pl.enabled() is False
    assert asyncio.run(pl.log_call("abc123")) == "off" and not podio.posts and not podio.puts
    monkeypatch.setenv("VOICE_AGENT_PODIO_LOG", "1")
    monkeypatch.setattr(pl, "get_settings", lambda: type("S", (), {"crm_podio_comm_log": False, "podio_communications_app_token": "t"})())
    assert pl.enabled() is False, "the voice switch alone is not enough: the CRM's own Podio logging must be on too"
