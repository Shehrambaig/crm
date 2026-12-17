"""Regression tests for the 2026-12-10 telephony hardening pass: compliance
time-zone/state rules, SMS keyword parsing, Twilio retry safety, and the new
TwiML (forward screening, abandonment message)."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app import compliance as c
from app import twilio_dialer as pd
from app import twilio_telephony as tt
from app.config import get_settings

ET = ZoneInfo("America/New_York")


def at(h: int, m: int = 0) -> datetime:
    return datetime(2026, 12, 10, h, m, tzinfo=ET)


# --- area codes / zones -------------------------------------------------------

def test_no_area_code_maps_to_two_zones():
    groups = re.findall(r'"((?:America|Pacific)/\w+)": "([\d ]+)"', open(c.__file__).read())
    seen: dict[str, str] = {}
    for tz, acs in groups:
        for ac in acs.split():
            assert ac not in seen, f"{ac} in both {seen[ac]} and {tz}"
            seen[ac] = tz


def test_atlanta_678_is_eastern():
    # 9:30pm ET: Atlanta must be OUT (it was mis-mapped to Central = 8:30pm)
    v = c.evaluate(["+16785551234"], None, set(), now=at(21, 30))
    assert v["tz"] == "America/New_York" and not v["callable"]


def test_unknown_recipient_uses_strictest_window():
    # unknown area code + no state: 9am ET is 6am Pacific -> blocked
    assert not c.evaluate(["+19995551234"], None, set(), now=at(9))["callable"]
    assert c.evaluate(["+19995551234"], None, set(), now=at(12))["callable"]


def test_multi_zone_state_and_area_code():
    # 850 (FL panhandle) at 8:30am ET = 7:30am CT -> blocked
    assert not c.evaluate(["+18505551234"], None, set(), now=at(8, 30))["callable"]
    # phone says Eastern, property in Texas (CT/MT): 9am ET = 7am MT -> blocked
    assert not c.evaluate(["+12125551234"], "Texas", set(), now=at(9))["callable"]


# --- state rules ----------------------------------------------------------------

def test_florida_8pm_cutoff_and_daily_cap():
    # 8:15pm ET: federal 9pm would allow, FL's 8pm does not (727 = FL presumption)
    v = c.evaluate(["+17275551234"], None, set(), now=at(20, 15))
    assert not v["callable"] and "FL rule" in v["reasons"][0]
    assert c.evaluate(["+12125551234"], None, set(), now=at(20, 15))["callable"]  # NY: federal 9pm
    # property in Florida, out-of-state phone -> FL rule still applies
    assert not c.evaluate(["+12125551234"], "FL", set(), now=at(20, 15))["callable"]
    # 3 attempts in 24h = the FL cap
    v = c.evaluate(["+17275551234"], None, set(), recent_attempts=3, now=at(12))
    assert v["over_daily_cap"] and not v["callable"]
    assert c.evaluate(["+17275551234"], None, set(), recent_attempts=2, now=at(12))["callable"]
    # no cap outside rule states
    assert c.evaluate(["+12125551234"], None, set(), recent_attempts=50, now=at(12))["callable"]


# --- SMS keywords -----------------------------------------------------------------

@pytest.mark.parametrize("body,stop", [
    ("STOP", True), ("Stop.", True), ("please stop texting me", True), ("unsubscribe", True),
    ("END", True), ("Cancel", True), ("remove me from your list", True), ("Do not text me", True),
    ("end of the month works", False), ("can we cancel the appointment and redo", False),
    ("yes I'm interested", False),
])
def test_opt_out_parsing(body, stop):
    assert c.is_opt_out(body) is stop


def test_opt_in_and_help():
    assert c.is_opt_in("START") and c.is_opt_in("unstop") and not c.is_opt_in("start the offer")
    assert c.is_help("HELP") and not c.is_help("help me sell my house")


# --- Twilio REST retry safety -------------------------------------------------------

@pytest.fixture()
def tw_env(monkeypatch):
    for k, v in {"TWILIO_ACCOUNT_SID": "AC" + "0" * 32, "TWILIO_AUTH_TOKEN": "tok",
                 "CRM_PUBLIC_BASE_URL": "https://crm.example.com"}.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    monkeypatch.setattr(tt, "_RETRY_DELAYS", (0, 0, 0))
    yield
    get_settings.cache_clear()
    tt._client = None


def _mock(monkeypatch, statuses):
    calls = []

    def handler(req):
        calls.append(req.method)
        code = statuses[min(len(calls) - 1, len(statuses) - 1)]
        return httpx.Response(code, json={"sid": "CA1", "message": "x", "code": 1})
    monkeypatch.setattr(tt, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return calls


def test_post_retries_429_but_never_5xx(tw_env, monkeypatch):
    calls = _mock(monkeypatch, [429, 200])
    assert asyncio.run(tt.originate_call("+16625550000", "+16625550001", "https://x"))["sid"] == "CA1"
    assert calls == ["POST", "POST"]
    calls = _mock(monkeypatch, [503, 200])
    with pytest.raises(tt.TwilioError):  # a 5xx POST may have dialed — never re-send
        asyncio.run(tt.originate_call("+16625550000", "+16625550001", "https://x"))
    assert calls == ["POST"]


def test_get_retries_5xx(tw_env, monkeypatch):
    calls = _mock(monkeypatch, [503, 502, 200])
    assert asyncio.run(tt.fetch_call("CA1"))["sid"] == "CA1"
    assert calls == ["GET", "GET", "GET"]


def test_async_amd_params(tw_env, monkeypatch):
    seen = {}

    def handler(req):
        seen.update(dict(httpx.QueryParams(req.content.decode())))
        return httpx.Response(201, json={"sid": "CA1"})
    monkeypatch.setattr(tt, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    asyncio.run(tt.originate_call("+16625550000", "+16625550001", "https://x",
                                  machine_detection="DetectMessageEnd", async_amd_callback="https://x/amd"))
    assert seen["AsyncAmd"] == "true" and seen["AsyncAmdStatusCallback"] == "https://x/amd"


def test_signing_refuses_empty_secret(monkeypatch):
    monkeypatch.delenv("CRM_JWT_SECRET", raising=False)
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
    get_settings.cache_clear()
    s = get_settings()
    monkeypatch.setattr(s, "crm_jwt_secret", None, raising=False)
    monkeypatch.setattr(s, "twilio_auth_token", None, raising=False)
    try:
        with pytest.raises(tt.TwilioNotConfigured):
            tt.sign_path("/x")
        assert tt.verify_signed_path("/x", "9999999999", "abc") is False
    finally:
        get_settings.cache_clear()


# --- TwiML ---------------------------------------------------------------------------

def test_forward_numbers_are_screened_clients_are_not():
    xml = tt.verb_dial_targets([{"client": "agent_a"}, {"number": "6625550000"}], "+16625550001",
                               action="https://x/done", screen_url="https://x/screen")
    assert '<Number url="https://x/screen" method="POST">+16625550000</Number>' in xml
    assert "<Client>agent_a</Client>" in xml


def test_abandon_message_identifies_and_offers_optout(monkeypatch):
    monkeypatch.setattr(pd, "tw", tt)
    monkeypatch.setattr(tt, "public_url", lambda p: "https://crm.example.com" + p)
    xml = pd.abandon_twiml("+17274985166")
    assert "360 Home Offers" in xml and "7 2 7, 4 9 8, 5 1 6 6" in xml
    assert '<Gather action="https://crm.example.com/api/twilio/hooks/pd/optout"' in xml and "press 9" in xml
    assert xml.endswith("<Hangup/></Response>")
