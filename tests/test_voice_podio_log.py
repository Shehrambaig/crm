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
    note = pl.note_text(call(), "https://crm.test").split("\n")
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
    assert f["call-notes"] == f"<p><b>{first_line}</b></p>" and pl.note_text(call(outcome=outcome, passoff=None)) == first_line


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


def test_item_one_carries_the_play_link_of_jakes_own_recording_when_there_is_one():
    assert "call-recording-text" not in pl.build_fields(call())
    assert pl.build_fields(call(recording_link="https://crm.test/play?exp=1&sig=s"))["call-recording-text"] == \
        '<a href="https://crm.test/play?exp=1&sig=s">Play the recording: Jake and the seller</a>'


def test_the_pass_off_item_is_the_specialists_call_with_their_recording_and_what_they_were_told(monkeypatch):
    monkeypatch.setattr(pl.pc, "recording_link", lambda sid: "https://crm.test/rec/" + sid)
    c = call(xfer_rec={"sid": "RE" + "a" * 32, "secs": 372, "call_sid": "CA2"})
    c["passoff"]["steps"][1:1] = [{"at": 1016.0, "kind": "transfer_brief_started", "text": "Jake is giving the specialist the summary", "bad": False},
                                  {"at": 1033.0, "kind": "transfer_brief_done", "text": "Summary finished", "bad": False}]
    f = pl.build_passoff_fields(c, "https://crm.test")
    assert f["call-id"] == "CA2" and f["duration"] == 372 and f["outbound-status"] == pl.pc.OUT_ANSWERED and f["type"] == pl.pc.TYPE_OUTGOING_CALL
    assert f["call-recording-text"] == '<a href="https://crm.test/rec/RE' + "a" * 32 + '">Play the recording: the summary, then Ali and the seller</a>'
    assert f["contact"] == [2890001] and f["smrtphone-number"] == "+18135550100"
    note = pl.passoff_note(c, "https://crm.test").split("\n")
    assert note[0] == "Pass-off from Jake (AI voice agent) to Ali"
    assert note[1].startswith('The recording starts with the summary Ali heard, 0:17 long: "Ali, it\'s Jake with a quick summary on Hassan.')
    assert note[2] == "After the summary the seller joins."
    assert "Note from Ali Hamza: Wants to close before the sale date." in note
    # the seller hung up during the summary: the item says so instead of reading like a completed hand-over
    c["passoff"].update(state="not_connected"); c["passoff"]["steps"] = c["passoff"]["steps"][:3] + [{"at": 1030.0, "kind": "transfer_seller_left", "text": "The seller hung up before joining", "bad": True}]
    first = pl.passoff_note(c).split("\n")[0]
    assert first == "Pass-off from Jake (AI voice agent) to Ali: the seller did not join (The seller hung up before joining)"
    assert "After the summary the seller joins." not in pl.passoff_note(c)
    # the specialist's voicemail picked up: recorded, but not an answered call
    c["passoff"]["steps"] = [{"at": 1010.0, "kind": "transfer_dialing", "text": "Ringing the specialist", "bad": False},
                             {"at": 1020.0, "kind": "transfer_voicemail", "text": "A voicemail answered, so the seller was kept with Jake", "bad": True}]
    vm = pl.build_passoff_fields(c)
    assert vm["outbound-status"] == pl.pc.OUT_BUSY_NOANSWER and vm["duration"] == 0
    assert pl.passoff_note(c).split("\n")[0] == "Pass-off from Jake (AI voice agent) to Ali: the seller did not join (A voicemail answered, so the seller was kept with Jake)"



# ---- the write itself: once, updated after, and never while off -------------------------------------
class FakeDb:
    def __init__(self, row): self.row = row; self.lead = None
    def acquire(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    def _col(self, q): return "podio_item2" if "podio_item2=" in q else "podio_item"
    async def execute(self, q, *a):
        if "SET xfer_rec=$2" in q: self.row["xfer_rec"] = a[1]
        elif "SET podio_ctx=$2" in q: self.row["podio_ctx"] = a[1]
        elif "=NULL" in q:
            if self.row[self._col(q)] == 0: self.row[self._col(q)] = None
        elif "=$2" in q: self.row[self._col(q)] = a[1]
    async def fetchrow(self, q, *a): return dict(self.row) if a[0] == self.row["id"] else None
    async def fetchval(self, q, *a):
        col = self._col(q)
        if self.row[col] is None: self.row[col] = 0; return self.row["id"]
        return None


class FakePodio:
    def __init__(self, fail=False): self.posts, self.puts, self.fail, self.n = [], [], fail, 776
    async def post(self, path, json=None):
        await asyncio.sleep(0.01)                           # Podio takes time: a second run can arrive meanwhile
        if self.fail: raise RuntimeError("Podio said 500")
        self.n += 1; self.posts.append((path, json)); return {"item_id": self.n}
    async def request(self, method, path, json=None, params=None): self.puts.append((method, path, json, params))


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(pl, "_written", {})          # what was last sent is remembered per process: each test starts clean
    row = {k: v for k, v in call().items() if k not in ("from_number", "lead_id")} | {"podio_item": None, "podio_item2": None, "xfer_rec": None,
                                                                                         "podio_ctx": {"from": "+18135550100", "lead": "", "on": True}, "recording": None}
    fdb, podio = FakeDb(row), FakePodio()
    monkeypatch.setattr(pl.db, "pool", lambda: fdb)
    monkeypatch.setattr(pl, "_ddl_done", True)
    monkeypatch.setattr(pl, "enabled", lambda: True); monkeypatch.setenv("VOICE_AGENT_PODIO_LOG", "1")
    async def comms(): return podio
    async def by_phone(conn, phone): return fdb.lead
    monkeypatch.setattr(pl.pc, "_comms", comms); monkeypatch.setattr(pl.pc, "_lead_by_phone", by_phone)
    monkeypatch.setattr(pl.pc, "recording_link", lambda sid: "https://crm.test/rec/" + sid)
    monkeypatch.setattr(pl.tw, "public_url", lambda p: "https://crm.test" + p)
    monkeypatch.setattr(pl.tw, "sign_path", lambda p, ttl_secs=0: p + "?exp=1&sig=s")
    return fdb, podio


def test_one_item_per_call_then_only_its_note_is_updated(rig):
    fdb, podio = rig
    fdb.lead = 2890001                                   # no lead given: found by the seller's phone
    assert asyncio.run(pl.log_call("abc123")) == "created"
    f = podio.posts[0][1]["fields"]
    assert len(podio.posts) == 1 and f["contact"] == [2890001] and fdb.row["podio_item"] == 777
    assert f["smrtphone-number"] == "+18135550100", "our number comes from what was saved when the call started"
    assert asyncio.run(pl.log_call("abc123")) == "unchanged" and not podio.puts, "the same words are not sent to Podio again (it was four times in two minutes, live)"
    fdb.row["outcome"] = {**(fdb.row.get("outcome") or {}), "extracted": {"answers": {"months_behind": "5"}}}     # the careful answers arrive
    assert asyncio.run(pl.log_call("abc123")) == "updated"
    assert len(podio.posts) == 1, "a later run never makes a second item"
    assert podio.puts[0][:2] == ("PUT", "/item/777") and list(podio.puts[0][2]["fields"]) == ["call-notes"]
    assert podio.puts[0][3] == {"hook": "false", "silent": "true"}, "our own rewrite fires no Podio flow and notifies nobody"
    assert asyncio.run(pl.log_call("abc123")) == "unchanged" and len(podio.puts) == 1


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


def test_the_pass_off_item_waits_for_its_recording_and_is_made_once(rig, tmp_path):
    fdb, podio = rig
    wav = tmp_path / "abc123.wav"; wav.write_bytes(b"RIFF")
    fdb.row["recording"] = str(wav)
    assert asyncio.run(pl.log_all("abc123")) == ("created", "none"), "no pass-off recording yet: only the call's own item"
    assert 'href="https://crm.test/api/voice-agent/rec-play/abc123?exp=1&sig=s"' in podio.posts[0][1]["fields"]["call-recording-text"]
    asyncio.run(pl.save_passoff_recording("abc123", {"sid": "RE" + "b" * 32, "secs": 300, "call_sid": "CA2"}))
    assert asyncio.run(pl.log_all("abc123")) == ("updated", "created")
    two = podio.posts[1][1]["fields"]
    assert len(podio.posts) == 2 and two["call-id"] == "CA2" and two["duration"] == 300 and ("RE" + "b" * 32 + '">') in two["call-recording-text"]
    assert fdb.row["podio_item"] == 777 and fdb.row["podio_item2"] == 778
    n = len(podio.puts)
    assert asyncio.run(pl.log_all("abc123")) == ("unchanged", "unchanged") and len(podio.posts) == 2 and len(podio.puts) == n, "Twilio telling us twice makes no third item and no rewrite"


def test_with_the_switch_on_only_a_call_that_asked_is_written_unless_the_switch_says_all(rig, monkeypatch):
    fdb, podio = rig
    fdb.row["podio_ctx"] = {"from": "+18135550100", "lead": "", "on": False}      # somebody else's test call
    fdb.row["xfer_rec"] = {"sid": "RE" + "e" * 32, "secs": 9}
    assert asyncio.run(pl.log_all("abc123")) == ("off", "off") and not podio.posts
    monkeypatch.setenv("VOICE_AGENT_PODIO_LOG", "all")
    assert asyncio.run(pl.log_all("abc123")) == ("created", "created")


def test_nothing_is_written_while_the_switch_is_off(rig, monkeypatch):
    fdb, podio = rig
    fdb.row["xfer_rec"] = {"sid": "RE" + "c" * 32, "secs": 9}
    monkeypatch.undo()                                    # the real switch: off unless both settings say on
    monkeypatch.delenv("VOICE_AGENT_PODIO_LOG", raising=False)
    assert pl.enabled() is False
    assert asyncio.run(pl.log_all("abc123")) == ("off", "off") and not podio.posts and not podio.puts
    monkeypatch.setenv("VOICE_AGENT_PODIO_LOG", "1")
    monkeypatch.setattr(pl, "get_settings", lambda: type("S", (), {"crm_podio_comm_log": False, "podio_communications_app_token": "t"})())
    assert pl.enabled() is False, "the voice switch alone is not enough: the CRM's own Podio logging must be on too"


# ---- the recording of the specialist's line, and the two addresses ------------------------------------
def test_the_specialists_line_is_recorded_and_twilio_is_told_where_to_report(monkeypatch):
    from app.voice_agent import transfer as xfer
    monkeypatch.setattr(xfer.tw, "public_url", lambda p: "https://crm.test" + p)
    monkeypatch.setattr(xfer.tw, "sign_path", lambda p, ttl_secs=0: p + "?exp=1&sig=s")
    monkeypatch.setattr(xfer, "RECORD_PASSOFF", True)
    p = xfer.recording_params("jake-abc123")
    assert p == {"Record": "true", "RecordingChannels": "mono", "RecordingStatusCallback": "https://crm.test/api/voice-agent/recording/abc123?exp=1&sig=s",
                 "RecordingStatusCallbackMethod": "POST", "RecordingStatusCallbackEvent": "completed"}
    def boom(p): raise RuntimeError("no public address")
    monkeypatch.setattr(xfer.tw, "public_url", boom)
    assert xfer.recording_params("jake-abc123") == {"Record": "true", "RecordingChannels": "mono"}, "still recorded when there is nowhere to report to"
    monkeypatch.setattr(xfer, "RECORD_PASSOFF", False)
    assert xfer.recording_params("jake-abc123") == {}


def test_recording_ready_and_play_link_take_only_a_link_we_signed(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.voice_agent import routes
    saved, started = [], []
    async def save(cid, rec): saved.append((cid, rec))
    monkeypatch.setattr(routes.podio_log, "save_passoff_recording", save)
    monkeypatch.setattr(routes.podio_log, "start", lambda cid, *a: started.append(cid))
    monkeypatch.setattr(routes.tw, "verify_signed_path", lambda path, exp, sig: sig == "good" and path.endswith("/abc123"))
    monkeypatch.setattr(routes, "REC_DIR", tmp_path)
    (tmp_path / "abc123.wav").write_bytes(b"RIFFdata")
    app = FastAPI(); app.include_router(routes.router)
    c = TestClient(app)
    form = {"RecordingSid": "RE" + "d" * 32, "RecordingStatus": "completed", "RecordingDuration": "372", "CallSid": "CA2"}
    assert c.post("/api/voice-agent/recording/abc123?exp=9&sig=bad", data=form).status_code == 403 and not saved
    assert c.post("/api/voice-agent/recording/other?exp=9&sig=good", data=form).status_code == 403, "a link signed for one call does not open another"
    assert c.post("/api/voice-agent/recording/abc123?exp=9&sig=good", data=form).status_code == 200
    assert saved == [("abc123", {"sid": "RE" + "d" * 32, "secs": 372, "call_sid": "CA2"})] and started == ["abc123"]
    assert c.post("/api/voice-agent/recording/abc123?exp=9&sig=good", data={**form, "RecordingStatus": "absent"}).status_code == 200 and len(saved) == 1
    assert c.post("/api/voice-agent/recording/abc123?exp=9&sig=good", data={**form, "RecordingSid": "../../etc"}).status_code == 200 and len(saved) == 1
    assert c.get("/api/voice-agent/rec-play/abc123?exp=9&sig=bad").status_code == 403
    assert c.get("/api/voice-agent/rec-play/abc123").status_code == 403
    r = c.get("/api/voice-agent/rec-play/abc123?exp=9&sig=good")
    assert r.status_code == 200 and r.content == b"RIFFdata" and r.headers["content-type"].startswith("audio/wav")
    assert c.get("/api/voice-agent/rec-play/..%2Fsecret?exp=9&sig=good").status_code in (403, 404)


def test_the_two_addresses_are_open_to_callers_without_a_sign_in():
    """The CRM's gate answers 401 to anything under /api/ that is not listed. Twilio and a Podio link have
    no cookie, so without these two entries the recording was never reported and no link played (seen live)."""
    import re
    from pathlib import Path
    src = Path(__file__).resolve().parents[1].joinpath("app/main.py").read_text()
    block = src[src.index("_OPEN_PREFIX = ("):src.index('@app.middleware("http")')]
    assert '"/api/voice-agent/recording/",' in block and '"/api/voice-agent/rec-play/",' in block


def _cells(h):
    """The note's tables as rows of plain cell text, so a test reads like the screen."""
    import html, re
    return [[html.unescape(re.sub(r"<[^>]+>", "", c)) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r)] for r in re.findall(r"<tr>(.*?)</tr>", h)]


def test_the_note_goes_to_podio_as_a_table_with_the_problem_checks_folded_into_one_row():
    c = call()
    c["outcome"]["extracted"] = {"answers": {"bp_roof": "no", "bp_mold": "no", "bp_fire": "No.", "last_inside": "n/a", "big_problems": "none"}}
    h = pl.build_fields(c, "https://crm.test")["call-notes"]
    assert h.startswith("<p><b>AI voice agent (Jake) - Passed to Ali, the seller joined at 0:33 into the transfer</b></p><table border=\"1\"")
    rows = _cells(h)
    assert rows[0] == ["", "Details"] and ["Deal check", "PASS - owed + repairs + costs = 60% of sell price"] in rows
    assert ["Condition (1-10)", "7"] in rows and ["Big problems", "none"] in rows
    assert "Bp " not in h and "bp_" not in h and "Last time inside" not in h, "eleven 'no' rows and an n/a row are noise"
    i = rows.index(["Time", "Transfer step"])
    assert rows[i + 1:i + 3] == [["0:10", "Ringing the specialist"], ["0:33", "The seller joined the specialist"]]
    assert ["Note from Ali Hamza", "Wants to close before the sale date."] in rows
    assert rows[-2:] == [["Links", ""], ["Notes, steps and recording in the CRM (sign-in needed)", "Open"]], "the CRM link is a row of a table, not a loose line under it (asked for live)"
    assert '<a href="https://crm.test/api/voice-agent/passoffs/page?id=abc123">Open</a></td></tr></tbody></table>' in h and h.endswith("</table>")
    # Podio draws a bare <table> with no lines at all (seen live): every table carries the bordered markup of the "(Auto)" tables
    assert h.count("<table") == h.count('<table border="1" cellpadding="8" cellspacing="0" style="border-collapse:collapse;border:1px solid #d0d5dd">') >= 2
    assert h.count("<td") == h.count('<td style="padding:8px 14px;border:1px solid #d0d5dd;') and "background:#f2f4f7" in h
    assert h.count("white-space:nowrap") == h.count("<tr>") - h.count("<thead>"), "the label cell of every row never wraps"
    assert "</table><table" not in h and h.count("</table><p>&nbsp;</p><table") >= 1, "two tables never touch"
    # a problem the seller said yes to is named, with what they said
    c["outcome"]["extracted"]["answers"]["bp_roof"] = "leaks over the kitchen"
    assert ["Problems named", "roof (leaks over the kitchen)"] in _cells(pl.build_fields(c)["call-notes"])


def test_both_items_carry_both_recordings(monkeypatch):
    """Asked for live: someone on the pass-off item looked for Jake's part of the call and it was only on the other item."""
    monkeypatch.setattr(pl.pc, "recording_link", lambda sid: "https://crm.test/rec/" + sid + "?exp=1&sig=s")
    c = call(recording_link="https://crm.test/own?exp=1&sig=o", xfer_rec={"sid": "RE" + "a" * 32, "secs": 60, "call_sid": "CA2"})
    for h in (pl.build_fields(c, "https://crm.test")["call-notes"], pl.build_passoff_fields(c, "https://crm.test")["call-notes"]):
        rows = _cells(h)
        i = rows.index(["Links", ""])
        assert rows[i + 1:i + 3] == [["Recording 1: Jake and the seller", "Play"], ["Recording 2: Jake's summary to Ali, then Ali and the seller", "Play"]]
        assert rows[i + 3][1] == "Open" and len(rows) == i + 4
        assert '<a href="https://crm.test/own?exp=1&sig=o">Play</a>' in h and '<a href="https://crm.test/rec/RE' + "a" * 32 + '?exp=1&sig=s">Play</a>' in h
    # before the pass-off recording has arrived, item 1 lists the one there is; with none, no table at all
    c["xfer_rec"] = None
    assert _cells(pl.build_fields(c)["call-notes"])[-1] == ["Recording 1: Jake and the seller", "Play"]
    assert "Links" not in pl.build_fields(call())["call-notes"]


def test_what_the_seller_said_cannot_break_the_table():
    c = call(); c["outcome"]["answers"] = {"motivation": 'lost my job <b>& "more"</b></td></tr>'}
    h = pl.build_fields(c)["call-notes"]
    assert "<b>Why selling</b></td>" in h and ">lost my job &lt;b&gt;&amp; &quot;more&quot;&lt;/b&gt;&lt;/td&gt;&lt;/tr&gt;</td></tr>" in h


def test_a_recording_link_is_a_named_link_with_its_address_untouched():
    """Seen live: a bare address in the field was stored as "...&amp;amp;sig=" and opened as "&amp;sig=", which the CRM refused."""
    assert pl.link_html("https://crm.test/p?exp=1&sig=ab", "Play <it>") == '<a href="https://crm.test/p?exp=1&sig=ab">Play &lt;it&gt;</a>'


def test_both_play_addresses_read_the_signature_from_a_link_podio_stored_with_its_ampersand_escaped(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.voice_agent import routes
    from app import twilio_routes
    seen = []
    monkeypatch.setattr(routes.tw, "verify_signed_path", lambda path, exp, sig: seen.append((exp, sig)) or sig == "good")
    monkeypatch.setattr(routes, "REC_DIR", tmp_path); (tmp_path / "abc123.wav").write_bytes(b"RIFF")
    req = lambda q: SimpleNamespace(query_params=q)  # noqa: E731
    assert str(asyncio.run(routes.rec_play("abc123", req({"exp": "9", "amp;sig": "good"}), exp="9", sig=None)).path) == str(tmp_path / "abc123.wav")
    assert seen[-1] == ("9", "good")
    with pytest.raises(HTTPException):
        asyncio.run(routes.rec_play("abc123", req({"exp": "9", "amp;sig": "bad"}), exp="9", sig=None))
    with pytest.raises(HTTPException):
        asyncio.run(routes.rec_play("abc123", req({"exp": "9"}), exp="9", sig=None))
    seen.clear()
    with pytest.raises(HTTPException):          # the ordinary-call address: reads it too, and still refuses a wrong one
        asyncio.run(twilio_routes.hooks_rec_play("RE" + "a" * 32, req({"exp": "9", "amp;sig": "bad"}), exp="9", sig=None))
    assert seen == [("9", "bad")], "the escaped name reached the signature check"
