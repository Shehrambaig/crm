"""Unit tests for the CRM-owned Twilio layer (no network, no DB).

Locks down the things that MUST not drift: the access-token JWT shape the Voice
SDK accepts, the X-Twilio-Signature algorithm (against Twilio's documented test
vector), the CRM's own signed-URL scheme, and TwiML escaping.
"""
from __future__ import annotations

import jwt
import pytest

from app import telephony, twilio_telephony as tt
from app.config import get_settings

TWILIO_ENV = {
    "TWILIO_ACCOUNT_SID": "AC" + "0" * 32,
    "TWILIO_AUTH_TOKEN": "tok_test_123",
    "TWILIO_API_KEY_SID": "SK" + "1" * 32,
    "TWILIO_API_KEY_SECRET": "secret_test",
    "TWILIO_TWIML_APP_SID": "AP" + "2" * 32,
    "TWILIO_FROM": "+16623995216",
    "CRM_PUBLIC_BASE_URL": "https://crm.example.com",
}


@pytest.fixture()
def twilio_env(monkeypatch):
    for k, v in TWILIO_ENV.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_provider_is_twilio_only(twilio_env):
    # The smrtPhone integration was removed 2026-07-02 — the facade is Twilio-only.
    assert telephony.provider() == "twilio"
    assert telephony.sms_provider() == "twilio"


def test_voice_token_shape(twilio_env):
    tok = tt.mint_voice_token("agent_shehram", ttl_secs=600)
    header = jwt.get_unverified_header(tok)
    assert header["cty"] == "twilio-fpa;v=1"
    assert header["alg"] == "HS256"
    claims = jwt.decode(tok, TWILIO_ENV["TWILIO_API_KEY_SECRET"], algorithms=["HS256"])
    assert claims["iss"] == TWILIO_ENV["TWILIO_API_KEY_SID"]
    assert claims["sub"] == TWILIO_ENV["TWILIO_ACCOUNT_SID"]
    v = claims["grants"]["voice"]
    assert v["outgoing"]["application_sid"] == TWILIO_ENV["TWILIO_TWIML_APP_SID"]
    assert v["incoming"]["allow"] is True
    assert claims["grants"]["identity"] == "agent_shehram"
    assert claims["exp"] - claims["iat"] == 600


def test_webhook_signature_matches_official_validator():
    # Expected value produced by twilio-python's RequestValidator on the docs
    # example (verified 2026-07-02, plus a 50-case fuzz against the official lib).
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+14158675310",
        "Digits": "1234",
        "From": "+14158675310",
        "To": "+18005551212",
    }
    assert tt.compute_signature(url, params, "12345") == "GvWf1cFY/Q7PnoempGyD5oXAezc="


def test_validate_signature_roundtrip(twilio_env):
    params = {"CallSid": "CA1", "From": "client:agent_x", "To": "+16624015190"}
    path = "/api/twilio/hooks/voice"
    good = tt.compute_signature("https://crm.example.com" + path, params, TWILIO_ENV["TWILIO_AUTH_TOKEN"])
    assert tt.validate_signature(path, params, good)
    assert not tt.validate_signature(path, params, good[:-2] + "==")
    assert not tt.validate_signature(path, {**params, "To": "+15550001111"}, good)
    assert not tt.validate_signature(path, params, None)


def test_signed_path_roundtrip(twilio_env):
    signed = tt.sign_path("/api/twilio/hooks/vm-clip/7", ttl_secs=60)
    path, qs = signed.split("?")
    q = dict(kv.split("=") for kv in qs.split("&"))
    assert tt.verify_signed_path(path, q["exp"], q["sig"])
    assert not tt.verify_signed_path("/api/twilio/hooks/vm-clip/8", q["exp"], q["sig"])
    assert not tt.verify_signed_path(path, "0", q["sig"])  # expired


def test_signed_query_roundtrip(twilio_env):
    from urllib.parse import parse_qsl, urlsplit

    signed = tt.sign_query("/api/twilio/hooks/transfer-twiml", {"to": "+16624015190", "callerid": "+16623995216"})
    parts = urlsplit(signed)
    params = dict(parse_qsl(parts.query))
    assert tt.verify_signed_query(parts.path, params)
    tampered = {**params, "to": "+19998887777"}
    assert not tt.verify_signed_query(parts.path, tampered)


def test_normalize_e164():
    assert tt.normalize_e164("6623995216") == "+16623995216"
    assert tt.normalize_e164("(662) 399-5216") == "+16623995216"
    assert tt.normalize_e164("16623995216") == "+16623995216"
    assert tt.normalize_e164("+16623995216") == "+16623995216"


def test_identity_sanitization():
    assert tt.identity_for({"employee_id": 42}) == "agent_42"  # no email → fallback
    assert tt.identity_for({"email": "dev+crm@360homeoffers.com"}) == "agent_dev_crm"
    assert tt.identity_for({}) == "crm_agent"
    assert tt.identity_for_email("oscar.m@360homeoffers.com") == "agent_oscar_m"
    # THE invariant inbound routing depends on: JWT-derived identity == roster-derived
    assert tt.identity_for({"email": "oscar.m@360homeoffers.com", "employee_id": 7}) \
        == tt.identity_for_email("oscar.m@360homeoffers.com")


def test_rest_encoding_preserves_list_params():
    """Guards the pass-off add-teammate 400 (first live exercise 2026-07-21):
    _rest used to str() every param, so add_participant's
    StatusCallbackEvent=["answered", "completed"] reached Twilio as the literal
    text "['answered', 'completed']" -> 400 code 16002 and the teammate was
    never dialed. Lists must survive as string-lists (httpx -> repeated keys)."""
    out = tt._encode({
        "To": "+16623995216",
        "Timeout": 25,
        "Beep": "false",
        "Label": None,
        "StatusCallback": "https://crm.test/hook",
        "StatusCallbackMethod": "POST",
        "StatusCallbackEvent": ["answered", "completed"],
    })
    assert out["StatusCallbackEvent"] == ["answered", "completed"]
    assert out["Timeout"] == "25"
    assert "Label" not in out  # Nones dropped
    assert tt._encode(None) == {} and tt._encode({}) == {}


def test_twiml_escaping_and_shape():
    xml = tt.twiml(tt.verb_say('Hi "there" & <friends>'), tt.verb_hangup())
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?><Response>')
    assert "&amp;" in xml and "&lt;friends&gt;" in xml and "<Hangup/>" in xml

    dial = tt.verb_dial_number("6624015190", "+16623995216", status_callback="https://x/cb")
    assert 'callerId="+16623995216"' in dial
    assert "<Number" in dial and "+16624015190" in dial
    assert 'statusCallback="https://x/cb"' in dial

    conf = tt.verb_conference("pd-abc", start_on_enter=True, end_on_exit=True)
    assert 'endConferenceOnExit="true"' in conf and ">pd-abc</Conference>" in conf

    targets = tt.verb_dial_targets(
        [{"client": "agent_a"}, {"number": "6624015190"}], "+16623995216", action="https://x/done"
    )
    assert "<Client>agent_a</Client>" in targets and "<Number>+16624015190</Number>" in targets
