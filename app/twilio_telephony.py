"""CRM-owned Twilio telephony — the first-party provider replacing smrtPhone's resale.

smrtPhone is a Twilio reseller: the CRM's browser dialer already registers a
@twilio/voice-sdk Device — smrtPhone only mints the tokens and owns the PSTN legs,
marked up and gated behind reverse-engineered session creds (app/smrtphone.py,
app/smrtdialer_campaign.py). This module talks to Twilio's public, documented API
with the CRM's OWN account instead:

  * Voice access tokens (plain PyJWT — same lib auth.py uses) register the existing
    browser Device; web/src/dialer.ts needs no changes.
  * A TwiML Application routes every Device.connect() through
    POST {public base}/api/twilio/hooks/voice, so call control lives in the CRM.
  * REST origination (Calls.json) + answering-machine detection powers the
    server-side multi-line power dialer (app/twilio_dialer.py) — real parallel
    dial-then-bridge, which the browser-leg smrtPhone dialer never could.
  * Every webhook is authenticated with X-Twilio-Signature.

Dormant until the TWILIO_* keys land in .env — run scripts/twilio_provision.py
once against a fresh account to create the API key + TwiML app and wire the
numbers' webhooks.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import time
import uuid
from xml.sax.saxutils import escape, quoteattr

import httpx
import jwt

from app.config import get_settings

API_BASE = "https://api.twilio.com/2010-04-01"


class TwilioError(RuntimeError):
    """A Twilio REST call failed (includes Twilio's error message when available)."""


class TwilioNotConfigured(TwilioError):
    """The CRM has no usable Twilio credentials for the attempted operation."""


# ---------------------------------------------------------------------------
# Configuration / provider selection
# ---------------------------------------------------------------------------

def rest_configured() -> bool:
    """True when REST calls (SMS, origination, call control) can authenticate."""
    s = get_settings()
    return bool(s.twilio_account_sid and (s.twilio_auth_token or (s.twilio_api_key_sid and s.twilio_api_key_secret)))


def voice_ready() -> bool:
    """True when the full browser-dialer path works: access tokens need an API key
    pair, Device.connect() needs the TwiML app, and outbound needs a caller ID."""
    s = get_settings()
    return bool(
        s.twilio_account_sid
        and s.twilio_api_key_sid
        and s.twilio_api_key_secret
        and s.twilio_twiml_app_sid
        and s.twilio_from
    )


def public_url(path: str) -> str:
    """Absolute URL Twilio can reach for a CRM path. Webhooks/TwiML callbacks all
    hang off CRM_PUBLIC_BASE_URL (prod domain or an ngrok tunnel in dev)."""
    base = (get_settings().crm_public_base_url or "").rstrip("/")
    if not base:
        raise TwilioNotConfigured("CRM_PUBLIC_BASE_URL is not set — Twilio can't reach the CRM's webhooks")
    return base + path


# ---------------------------------------------------------------------------
# Identity + phone normalization
# ---------------------------------------------------------------------------

def normalize_e164(phone: str | None) -> str:
    """Best-effort E.164 for US numbers (the CRM's market): 10 digits get +1."""
    d = re.sub(r"\D", "", phone or "")
    if len(d) == 10:
        return "+1" + d
    if len(d) == 11 and d.startswith("1"):
        return "+" + d
    return ("+" + d) if d and not (phone or "").startswith("+") else (phone or "")


def identity_for(user: dict | None) -> str:
    """Stable Twilio Client identity for a CRM user — EMAIL local part first (must
    match identity_for_email(), which inbound routing derives from crm.team_members;
    keying on employee_id here would mean a registered agent never rings), falling
    back to employee_id for JWTs without an email. Lowercased: Twilio identities are
    case-sensitive, and the registration side (employees.email via the JWT) and the
    inbound-dial side (team_members.email) don't agree on case."""
    user = user or {}
    raw = str(user.get("email") or "").split("@")[0] or str(user.get("employee_id") or "")
    slug = re.sub(r"[^A-Za-z0-9_]", "_", raw.lower()).strip("_")
    return f"agent_{slug}" if slug else "crm_agent"


def identity_for_email(email: str | None) -> str | None:
    """team_members rows carry no employee_id — derive the email-based identity
    (matches identity_for() for users whose JWT lacks employee_id). Lowercased for
    the same case-sensitivity reason as identity_for()."""
    local = (email or "").split("@")[0]
    slug = re.sub(r"[^A-Za-z0-9_]", "_", local.lower()).strip("_")
    return f"agent_{slug}" if slug else None


# ---------------------------------------------------------------------------
# Voice access token (JWT) — registers the browser Device
# ---------------------------------------------------------------------------

def mint_voice_token(identity: str, ttl_secs: int = 3600) -> str:
    """Twilio Voice access token (grant format "twilio-fpa;v=1"): allows outgoing
    calls through the TwiML app and incoming calls to `identity`."""
    s = get_settings()
    if not (s.twilio_api_key_sid and s.twilio_api_key_secret and s.twilio_account_sid):
        raise TwilioNotConfigured("TWILIO_API_KEY_SID/SECRET + TWILIO_ACCOUNT_SID are required to mint voice tokens")
    now = int(time.time())
    payload = {
        "jti": f"{s.twilio_api_key_sid}-{uuid.uuid4().hex[:12]}",
        "iss": s.twilio_api_key_sid,
        "sub": s.twilio_account_sid,
        "iat": now,
        "exp": now + ttl_secs,
        "grants": {
            "identity": identity,
            "voice": {
                "outgoing": {"application_sid": s.twilio_twiml_app_sid},
                "incoming": {"allow": True},
            },
        },
    }
    return jwt.encode(
        payload, s.twilio_api_key_secret, algorithm="HS256", headers={"cty": "twilio-fpa;v=1"}
    )


# ---------------------------------------------------------------------------
# Webhook authentication (X-Twilio-Signature)
# ---------------------------------------------------------------------------

def compute_signature(url: str, params: dict[str, str], auth_token: str) -> str:
    """Twilio's request signature: HMAC-SHA1 over url + sorted(key+value), base64."""
    payload = url + "".join(k + params[k] for k in sorted(params))
    digest = hmac.new(auth_token.encode(), payload.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def validate_signature(path_qs: str, params: dict[str, str], signature: str | None) -> bool:
    """Validate a webhook against the PUBLIC url (Twilio signs the URL it requested,
    which behind ngrok/a proxy differs from what uvicorn sees locally)."""
    s = get_settings()
    if not s.twilio_auth_token:
        return False
    if not signature:
        return False
    url = public_url(path_qs)
    expected = compute_signature(url, params, s.twilio_auth_token)
    return hmac.compare_digest(expected, signature)


def sign_path(path: str, ttl_secs: int = 7200) -> str:
    """CRM-signed public URL path (for <Play> clips etc. — Twilio fetches these with
    no cookie, so a short-lived HMAC in the query string stands in for auth)."""
    s = get_settings()
    secret = (s.crm_jwt_secret or s.twilio_auth_token or "").encode()
    exp = str(int(time.time()) + ttl_secs)
    sig = hmac.new(secret, f"{path}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{path}?exp={exp}&sig={sig}"


def sign_query(path: str, params: dict[str, str], ttl_secs: int = 600) -> str:
    """Like sign_path but covering query params too (e.g. a transfer target), so a
    forged param can't redirect a live call somewhere else."""
    from urllib.parse import urlencode

    s = get_settings()
    secret = (s.crm_jwt_secret or s.twilio_auth_token or "").encode()
    exp = str(int(time.time()) + ttl_secs)
    base = path + "|" + "|".join(f"{k}={params[k]}" for k in sorted(params)) + "|" + exp
    sig = hmac.new(secret, base.encode(), hashlib.sha256).hexdigest()[:32]
    return path + "?" + urlencode({**params, "exp": exp, "sig": sig})


def verify_signed_query(path: str, params: dict[str, str]) -> bool:
    """Verify a sign_query() URL from its parsed query params (exp/sig included)."""
    s = get_settings()
    secret = (s.crm_jwt_secret or s.twilio_auth_token or "").encode()
    exp, sig = params.get("exp"), params.get("sig")
    if not (exp and sig and exp.isdigit()) or int(exp) < time.time():
        return False
    payload = {k: v for k, v in params.items() if k not in ("exp", "sig")}
    base = path + "|" + "|".join(f"{k}={payload[k]}" for k in sorted(payload)) + "|" + exp
    expected = hmac.new(secret, base.encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(expected, sig)


def verify_signed_path(path: str, exp: str | None, sig: str | None) -> bool:
    s = get_settings()
    secret = (s.crm_jwt_secret or s.twilio_auth_token or "").encode()
    if not (exp and sig and exp.isdigit()):
        return False
    if int(exp) < time.time():
        return False
    expected = hmac.new(secret, f"{path}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(expected, sig)


# ---------------------------------------------------------------------------
# REST client (async httpx, basic auth — API key pair preferred, auth token fallback)
# ---------------------------------------------------------------------------

def _auth() -> tuple[str, str]:
    s = get_settings()
    if not s.twilio_account_sid:
        raise TwilioNotConfigured("TWILIO_ACCOUNT_SID is not set")
    if s.twilio_api_key_sid and s.twilio_api_key_secret:
        return (s.twilio_api_key_sid, s.twilio_api_key_secret)
    if s.twilio_auth_token:
        return (s.twilio_account_sid, s.twilio_auth_token)
    raise TwilioNotConfigured("no Twilio API key pair or auth token configured")


async def _rest(method: str, path: str, data: dict | None = None) -> dict:
    """One Twilio REST call. `path` is relative to the account, e.g. '/Calls.json'.
    None-valued params are dropped; errors raise TwilioError with Twilio's message."""
    s = get_settings()
    url = f"{API_BASE}/Accounts/{s.twilio_account_sid}{path}"
    payload = {k: str(v) for k, v in (data or {}).items() if v is not None}
    async with httpx.AsyncClient(timeout=30.0, auth=_auth()) as client:
        if method == "GET":
            r = await client.get(url, params=payload)
        elif method == "DELETE":
            r = await client.delete(url)
        else:
            r = await client.post(url, data=payload)
    if r.status_code >= 400:
        try:
            err = r.json()
            msg = f"{err.get('message')} (code {err.get('code')})"
        except Exception:  # noqa: BLE001
            msg = r.text[:200]
        raise TwilioError(f"Twilio {method} {path} -> {r.status_code}: {msg}")
    return r.json() if r.content else {}


async def send_sms(to: str, body: str, *, from_: str | None = None, status_callback: str | None = None) -> dict:
    """Send an SMS from the CRM's own number. NOTE: production traffic requires the
    number to be attached to a registered A2P 10DLC campaign or carriers filter it."""
    s = get_settings()
    sender = normalize_e164(from_ or s.twilio_from)
    if not sender:
        raise TwilioNotConfigured("TWILIO_FROM is not set (no SMS sender)")
    return await _rest("POST", "/Messages.json", {
        "To": normalize_e164(to),
        "From": sender,
        "Body": body,
        "StatusCallback": status_callback,
    })


async def originate_call(
    to: str,
    from_: str,
    url: str,
    *,
    status_callback: str | None = None,
    status_events: str = "initiated ringing answered completed",
    machine_detection: str | None = None,
    machine_detection_timeout: int | None = None,
    timeout_secs: int = 30,
) -> dict:
    """Server-side outbound call: when `to` answers, Twilio fetches `url` for TwiML.
    machine_detection="DetectMessageEnd" answers-webhook humans in ~4s and machines
    at greeting end (AnsweredBy=machine_end_beep) — exactly when a VM clip lands."""
    payload: dict = {
        "To": normalize_e164(to),
        "From": normalize_e164(from_),
        "Url": url,
        "Method": "POST",
        # 30s ring cap is company policy (matches the browser dialer) — do not raise.
        "Timeout": str(timeout_secs),
    }
    if status_callback:
        payload["StatusCallback"] = status_callback
        payload["StatusCallbackMethod"] = "POST"
        # httpx encodes a list value as repeated form keys — how Twilio wants events
        payload["StatusCallbackEvent"] = status_events.split()
    if machine_detection:
        payload["MachineDetection"] = machine_detection
        if machine_detection_timeout:
            payload["MachineDetectionTimeout"] = str(machine_detection_timeout)
    s = get_settings()
    async with httpx.AsyncClient(timeout=30.0, auth=_auth()) as client:
        r = await client.post(f"{API_BASE}/Accounts/{s.twilio_account_sid}/Calls.json", data=payload)
    if r.status_code >= 400:
        try:
            err = r.json()
            msg = f"{err.get('message')} (code {err.get('code')})"
        except Exception:  # noqa: BLE001
            msg = r.text[:200]
        raise TwilioError(f"Twilio originate -> {r.status_code}: {msg}")
    return r.json()


async def fetch_call(call_sid: str) -> dict:
    return await _rest("GET", f"/Calls/{call_sid}.json")


async def child_calls(parent_sid: str) -> list[dict]:
    """Legs dialed BY a call (e.g. the PSTN leg behind a browser Device call)."""
    out = await _rest("GET", "/Calls.json", {"ParentCallSid": parent_sid, "PageSize": 20})
    return out.get("calls", [])


async def hangup_call(call_sid: str) -> dict:
    return await _rest("POST", f"/Calls/{call_sid}.json", {"Status": "completed"})


async def list_calls(params: dict | None = None) -> list[dict]:
    """Live/recent calls (filter with Status= / ParentCallSid= etc.)."""
    res = await _rest("GET", "/Calls.json", {"PageSize": 50, **(params or {})})
    return res.get("calls", [])


async def redirect_call(call_sid: str, url: str) -> dict:
    """Live-move a call leg to new TwiML (transfers, VM drops, bridging)."""
    return await _rest("POST", f"/Calls/{call_sid}.json", {"Url": url, "Method": "POST"})


_numbers_cache: list[dict] = []


async def incoming_numbers(force: bool = False) -> list[dict]:
    """The account's number inventory (cached — it changes rarely). TWILIO_NUMBERS
    in .env overrides for a fixed caller-ID picker list."""
    s = get_settings()
    if s.twilio_numbers:
        return [{"phone_number": normalize_e164(n.strip()), "friendly_name": n.strip()}
                for n in s.twilio_numbers.split(",") if n.strip()]
    global _numbers_cache
    if _numbers_cache and not force:
        return _numbers_cache
    out = await _rest("GET", "/IncomingPhoneNumbers.json", {"PageSize": 200})
    _numbers_cache = [
        {"phone_number": n.get("phone_number"), "friendly_name": n.get("friendly_name"),
         "sid": n.get("sid"), "capabilities": n.get("capabilities")}
        for n in out.get("incoming_phone_numbers", [])
    ]
    return _numbers_cache


async def allowed_caller_id(callerid: str | None) -> str:
    """Resolve + enforce the outbound caller ID: must be a number the account owns
    (a browser could POST any value — the server is the trust boundary)."""
    s = get_settings()
    if not callerid:
        return normalize_e164(s.twilio_from or "")
    want = normalize_e164(callerid)
    if want == normalize_e164(s.twilio_from or ""):
        return want
    try:
        owned = {n["phone_number"] for n in await incoming_numbers()}
    except TwilioError:
        owned = set()
    if want in owned:
        return want
    raise TwilioError(f"caller ID {want} is not owned by the CRM's Twilio account")


# ---------------------------------------------------------------------------
# TwiML builders — small, explicit XML (the response bodies Twilio executes)
# ---------------------------------------------------------------------------

def _attrs(**kw) -> str:
    parts = []
    for k, v in kw.items():
        if v is None:
            continue
        name = k[:-1] if k.endswith("_") else k
        if isinstance(v, bool):
            v = "true" if v else "false"
        parts.append(f" {name}={quoteattr(str(v))}")
    return "".join(parts)


def twiml(*verbs: str) -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><Response>' + "".join(verbs) + "</Response>"


def verb_say(text: str, voice: str = "Polly.Matthew") -> str:
    return f"<Say{_attrs(voice=voice)}>{escape(text)}</Say>"


def verb_play(url: str) -> str:
    return f"<Play>{escape(url)}</Play>"


def verb_pause(secs: int) -> str:
    return f"<Pause{_attrs(length=secs)}/>"


def verb_hangup() -> str:
    return "<Hangup/>"


def verb_reject(reason: str | None = None) -> str:
    return f"<Reject{_attrs(reason=reason)}/>"


def verb_dial_number(
    to: str,
    caller_id: str,
    *,
    action: str | None = None,
    timeout_secs: int = 30,
    status_callback: str | None = None,
    record: bool = False,
    recording_callback: str | None = None,
) -> str:
    """Bridge the current call to a PSTN number (the manual click-to-dial path:
    browser Device -> TwiML app -> this verb dials the lead)."""
    number = (
        f"<Number{_attrs(statusCallback=status_callback, statusCallbackMethod='POST' if status_callback else None, statusCallbackEvent='initiated ringing answered completed' if status_callback else None)}>"
        f"{escape(normalize_e164(to))}</Number>"
    )
    return (
        f"<Dial{_attrs(callerId=normalize_e164(caller_id), timeout=timeout_secs, answerOnBridge=True, action=action, record='record-from-answer-dual' if record else None, recordingStatusCallback=recording_callback)}>"
        + number + "</Dial>"
    )


def verb_dial_targets(
    targets: list[dict],
    caller_id: str,
    *,
    action: str,
    timeout_secs: int = 20,
    record: bool = False,
    recording_callback: str | None = None,
) -> str:
    """Simul-ring a mix of browser Devices and PSTN numbers (inbound routing).
    targets: [{"client": identity} | {"number": e164}, ...] — first to answer wins.
    record=True records the bridged call from answer (dual-channel) so inbound
    calls flow through the same transcription pipeline as outbound ones."""
    inner = ""
    for t in targets:
        if t.get("client"):
            inner += f"<Client>{escape(t['client'])}</Client>"
        elif t.get("number"):
            inner += f"<Number>{escape(normalize_e164(t['number']))}</Number>"
    return (
        f"<Dial{_attrs(callerId=normalize_e164(caller_id), timeout=timeout_secs, action=action, answerOnBridge=True, record='record-from-answer-dual' if record else None, recordingStatusCallback=recording_callback)}>"
        f"{inner}</Dial>"
    )


def verb_conference(
    name: str,
    *,
    start_on_enter: bool = True,
    end_on_exit: bool = False,
    beep: bool = False,
    status_callback: str | None = None,
    wait_silence: bool = True,
    wait_url: str | None = None,
    muted: bool | None = None,
    coach_call_sid: str | None = None,
    record: str | None = None,
    recording_callback: str | None = None,
) -> str:
    """Park/bridge a leg into a named conference. The power dialer parks the agent
    with end_on_exit=True (agent hangs up -> session over) and bridges each won
    lead leg with end_on_exit=False. Manual calls park the agent on a ringback
    wait_url until the lead's leg starts the conference. Monitoring joins with
    muted=True (listen) or coach_call_sid=<agent leg> (whisper: everyone is heard,
    only the coached leg hears you); an unmuted plain join is a barge."""
    conf = (
        f"<Conference{_attrs(startConferenceOnEnter=start_on_enter, endConferenceOnExit=end_on_exit, beep=beep, statusCallback=status_callback, statusCallbackMethod='POST' if status_callback else None, statusCallbackEvent='start end join leave' if status_callback else None, waitUrl=(wait_url if wait_url is not None else ('' if wait_silence else None)), muted=muted, coach=coach_call_sid, record=record, recordingStatusCallback=recording_callback)}>"
        f"{escape(name)}</Conference>"
    )
    return f"<Dial>{conf}</Dial>"


def verb_record_voicemail(action: str, *, max_secs: int = 120, transcribe_callback: str | None = None) -> str:
    return (
        f"<Record{_attrs(action=action, method='POST', maxLength=max_secs, playBeep=True, transcribeCallback=transcribe_callback, transcribe=bool(transcribe_callback))}/>"
    )
