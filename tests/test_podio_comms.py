"""Unit tests for the Podio Communications mirror (no network, no DB).

Locks the crm.call_logs -> Podio field mapping: category option ids, direction
handling, the inbound Answered/Voicemail/Missed precedence, and the payload
shapes Podio accepts (category = bare int, phone = [{type,value}],
app-ref = [item_id]).
"""
from __future__ import annotations

from app.podio_comms import (
    IN_ANSWERED,
    IN_MISSED,
    IN_VOICEMAIL,
    OUT_ANSWERED,
    OUT_BUSY_NOANSWER,
    TYPE_INCOMING_CALL,
    TYPE_OUTGOING_CALL,
    _build_fields,
)


def _row(**over) -> dict:
    base = {
        "call_sid": "CA" + "0" * 32,
        "direction": "outbound-conf",
        "from_phone": "+16624304416",
        "to_phone": "+14129323555",
        "status": "completed",
        "duration_secs": 42,
        "answered_by": None,
        "agent": "agent_dev",
        "podio_item_id": 1234567890,
        "notes": None,
        "disposition": None,
        "recording_url": None,
    }
    base.update(over)
    return base


def test_outbound_answered():
    f = _build_fields(_row())
    assert f["type"] == TYPE_OUTGOING_CALL
    assert f["outbound-status"] == OUT_ANSWERED
    assert "inbound-status" not in f
    assert f["duration"] == 42
    assert f["call-id"].startswith("CA")
    # our number vs the other party, by direction
    assert f["smrtphone-number"] == "+16624304416"
    assert f["contact-number"] == [{"type": "mobile", "value": "+14129323555"}]
    # app reference = bare item-id list
    assert f["contact"] == [1234567890]


def test_outbound_no_answer_and_zero_duration():
    assert _build_fields(_row(status="no-answer", duration_secs=0))["outbound-status"] == OUT_BUSY_NOANSWER
    # completed but 0s (e.g. AMD hangup) still counts as not answered
    assert _build_fields(_row(duration_secs=0))["outbound-status"] == OUT_BUSY_NOANSWER


def test_outbound_pd_direction_counts_as_outbound():
    f = _build_fields(_row(direction="outbound-pd"))
    assert f["type"] == TYPE_OUTGOING_CALL


def test_inbound_swaps_numbers():
    f = _build_fields(_row(direction="inbound",
                           from_phone="+14129323555", to_phone="+16624304416"))
    assert f["type"] == TYPE_INCOMING_CALL
    assert f["smrtphone-number"] == "+16624304416"
    assert f["contact-number"] == [{"type": "mobile", "value": "+14129323555"}]


def test_inbound_status_precedence():
    inbound = dict(direction="inbound", from_phone="+14129323555", to_phone="+16624304416")
    # agent answered wins even if a VM row somehow exists
    f = _build_fields(_row(**inbound, answered_by="agent", has_vm=True))
    assert f["inbound-status"] == IN_ANSWERED
    # voicemail beats missed
    f = _build_fields(_row(**inbound, has_vm=True))
    assert f["inbound-status"] == IN_VOICEMAIL
    # neither -> missed, regardless of duration (greeting time is not an answer)
    f = _build_fields(_row(**inbound, duration_secs=25))
    assert f["inbound-status"] == IN_MISSED
    assert "outbound-status" not in f


def test_optional_fields_omitted_when_absent():
    f = _build_fields(_row(podio_item_id=None, notes=None, recording_url=None,
                           from_phone=None))
    assert "contact" not in f
    assert "call-notes" not in f
    assert "call-recording-text" not in f
    assert "smrtphone-number" not in f


def test_notes_and_recording_pass_through():
    f = _build_fields(_row(notes="left a callback window", recording_url="https://api.twilio.com/rec/RE1"))
    assert f["call-notes"] == "left a callback window"
    assert f["call-recording-text"] == "https://api.twilio.com/rec/RE1"
