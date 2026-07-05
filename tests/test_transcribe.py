"""Unit tests for the transcription pipeline's pure pieces (no network, no DB):
transcript formatting, the notes prompt, agent/AI notes composition, and the
webhook token shape."""
from __future__ import annotations

import pytest

from app.config import get_settings
from app.podio_comms import (
    TYPE_INCOMING_TEXT,
    TYPE_OUTGOING_TEXT,
    build_sms_fields,
    compose_call_notes,
)
from app.transcribe import TRANSCRIPT_LLM_CAP, build_notes_prompt, format_transcript, webhook_token


def test_format_transcript_prefers_utterances():
    payload = {
        "text": "flat text fallback",
        "utterances": [
            {"speaker": "A", "text": "Hi, this is Kristen with 360 Home Offers."},
            {"speaker": "B", "text": "  Oh hey, I was expecting your call.  "},
            {"speaker": "A", "text": ""},  # empty -> dropped
        ],
    }
    out = format_transcript(payload)
    assert out == (
        "Speaker A: Hi, this is Kristen with 360 Home Offers.\n"
        "Speaker B: Oh hey, I was expecting your call."
    )


def test_format_transcript_falls_back_to_text():
    assert format_transcript({"text": " plain text "}) == "plain text"
    assert format_transcript({}) == ""


def test_build_notes_prompt_includes_metadata_and_caps_transcript():
    row = {
        "direction": "outbound-conf", "duration_secs": 240, "agent": "kristen",
        "from_phone": "+16624304416", "to_phone": "+14129323555",
    }
    prompt = build_notes_prompt(row, "Speaker A: hello")
    assert "outbound conf" in prompt
    assert "240 seconds" in prompt
    assert "kristen" in prompt
    assert prompt.endswith("Speaker A: hello")
    # very long transcripts are capped, prompt metadata survives
    long = build_notes_prompt(row, "x" * (TRANSCRIPT_LLM_CAP + 999))
    assert len(long) < TRANSCRIPT_LLM_CAP + 500


def test_compose_call_notes():
    assert compose_call_notes(None, None) == ""
    assert compose_call_notes("agent said hi", None) == "agent said hi"
    assert compose_call_notes(None, "# CALL NOTES\n...") == "# CALL NOTES\n..."
    both = compose_call_notes("agent said hi", "# CALL NOTES\n...")
    assert both.startswith("## AGENT NOTES\nagent said hi")
    assert both.endswith("# CALL NOTES\n...")
    assert "\n\n---\n\n" in both


def test_build_sms_fields_inbound():
    f = build_sms_fields("inbound", "+16624304416", "+14129323555",
                         "yes I'm still interested", "SM" + "0" * 32, 123456789)
    assert f["type"] == TYPE_INCOMING_TEXT
    assert f["text-message"] == "yes I'm still interested"
    assert f["call-id"].startswith("SM")
    assert f["smrtphone-number"] == "+16624304416"
    assert f["contact-number"] == [{"type": "mobile", "value": "+14129323555"}]
    assert f["contact"] == [123456789]


def test_build_sms_fields_outbound_minimal():
    f = build_sms_fields("outbound", None, "+14129323555", "x" * 20_000, None, None)
    assert f["type"] == TYPE_OUTGOING_TEXT
    assert len(f["text-message"]) == 10_000  # Podio payload cap
    assert "call-id" not in f and "smrtphone-number" not in f and "contact" not in f


@pytest.fixture()
def signed_env(monkeypatch):
    monkeypatch.setenv("CRM_JWT_SECRET", "test_secret_123")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_webhook_token_deterministic_and_opaque(signed_env):
    t1, t2 = webhook_token(), webhook_token()
    assert t1 == t2
    assert len(t1) == 40
    assert "test_secret_123" not in t1
