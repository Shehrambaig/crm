"""Slack bridge: the security-critical pure logic — request signature verification,
the echo-loop guard, OAuth-state CSRF, and at-rest token encryption.

These are the parts where a regression would either let a forged Slack request in,
duplicate messages, or expose a stored credential — so they get direct tests.
"""
import base64
import hashlib
import hmac
import time

from app import slack_bridge


def _sign(secret: str, timestamp: str, body: bytes) -> str:
    base = b"v0:" + timestamp.encode() + b":" + body
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


# --------------------------------------------------------------------------- #
# request signature verification (inbound Events API)
# --------------------------------------------------------------------------- #
def test_valid_signature_passes():
    secret, ts, body = "s3cr3t", str(int(time.time())), b'{"type":"event_callback"}'
    assert slack_bridge.verify_signature(secret, ts, _sign(secret, ts, body), body) is True


def test_tampered_body_fails():
    secret, ts = "s3cr3t", str(int(time.time()))
    sig = _sign(secret, ts, b'{"type":"event_callback"}')
    assert slack_bridge.verify_signature(secret, ts, sig, b'{"type":"HACKED"}') is False


def test_missing_signature_or_secret_fails():
    ts, body = str(int(time.time())), b"{}"
    assert slack_bridge.verify_signature("s", ts, None, body) is False
    assert slack_bridge.verify_signature(None, ts, "v0=deadbeef", body) is False
    assert slack_bridge.verify_signature("s", None, "v0=deadbeef", body) is False


def test_stale_timestamp_is_rejected_replay():
    secret, body = "s3cr3t", b"{}"
    old = str(int(time.time()) - 60 * 10)  # 10 minutes old
    assert slack_bridge.verify_signature(secret, old, _sign(secret, old, body), body) is False


def test_wrong_secret_fails():
    ts, body = str(int(time.time())), b"{}"
    sig = _sign("real-secret", ts, body)
    assert slack_bridge.verify_signature("attacker-guess", ts, sig, body) is False


# --------------------------------------------------------------------------- #
# echo-loop guard / event parsing
# --------------------------------------------------------------------------- #
def test_parse_plain_message():
    evt = {"type": "message", "channel": "C1", "ts": "123.45", "user": "U9", "text": "hi team"}
    row = slack_bridge.parse_message_event(evt)
    assert row and row["channel_id"] == "C1" and row["slack_ts"] == "123.45" and row["body"] == "hi team"


def test_bot_and_subtype_messages_are_skipped():
    assert slack_bridge.parse_message_event(
        {"type": "message", "channel": "C1", "ts": "1", "text": "x", "bot_id": "B1"}) is None
    assert slack_bridge.parse_message_event(
        {"type": "message", "subtype": "message_changed", "channel": "C1", "ts": "1", "text": "x"}) is None
    assert slack_bridge.parse_message_event(
        {"type": "message", "subtype": "channel_join", "channel": "C1", "ts": "1", "text": "x"}) is None


def test_empty_or_nonmessage_skipped():
    assert slack_bridge.parse_message_event({"type": "reaction_added"}) is None
    assert slack_bridge.parse_message_event({"type": "message", "channel": "C1", "ts": "1", "text": "   "}) is None
    assert slack_bridge.parse_message_event({"type": "message", "ts": "1", "text": "hi"}) is None  # no channel


# --------------------------------------------------------------------------- #
# channel allowlist
# --------------------------------------------------------------------------- #
def test_channel_allowlist(monkeypatch):
    class S:
        slack_bridge_channels = "C111, C222"
    monkeypatch.setattr(slack_bridge, "get_settings", lambda: S)
    assert slack_bridge.channel_allowed("C111") is True
    assert slack_bridge.channel_allowed("C999") is False

    class SEmpty:
        slack_bridge_channels = None
    monkeypatch.setattr(slack_bridge, "get_settings", lambda: SEmpty)
    assert slack_bridge.channel_allowed("C999") is True  # empty = allow all


# --------------------------------------------------------------------------- #
# OAuth state CSRF
# --------------------------------------------------------------------------- #
def test_state_roundtrip_and_tamper():
    st = slack_bridge.sign_state("agent@360homeoffers.com")
    assert slack_bridge.verify_state(st) == "agent@360homeoffers.com"
    # forge: swap in a different email but keep the original (now-stale) signature
    raw = base64.urlsafe_b64decode(st.encode()).decode()
    _email, exp, sig = raw.rsplit("|", 2)
    forged = base64.urlsafe_b64encode(f"attacker@evil.com|{exp}|{sig}".encode()).decode()
    assert slack_bridge.verify_state(forged) is None
    assert slack_bridge.verify_state("garbage") is None


def test_state_expiry(monkeypatch):
    st = slack_bridge.sign_state("agent@x.com")
    real = time.time
    # jump 11 minutes into the future -> expired (TTL is 10 min)
    monkeypatch.setattr(slack_bridge.time, "time", lambda: real() + 660)
    assert slack_bridge.verify_state(st) is None


# --------------------------------------------------------------------------- #
# token encryption at rest
# --------------------------------------------------------------------------- #
def test_token_encrypts_at_rest_and_roundtrips():
    tok = "xoxp-REAL-USER-TOKEN-do-not-store-plaintext"
    enc = slack_bridge.encrypt_token(tok)
    assert enc != tok
    assert tok not in enc  # plaintext must not appear in the stored form
    assert slack_bridge.decrypt_token(enc) == tok
