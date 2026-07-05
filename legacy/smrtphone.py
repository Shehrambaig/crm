"""smrtPhone integration — calls, call-status tracking, and SMS.

smrtPhone's dialer is driven by the Chrome-extension "chromeapi" surface. We talk
to it directly with the extension's session token, so the backend can originate
real calls (``voiceout``), watch their status over Pusher, and send SMS —
including templates rendered from the smrtPhone inbox.

API surfaces
------------
``callengine.smrt.studio/chromeapi/``  calls, SMS send, call status, recent calls
``phone.smrt.studio/chromeapi/``       token refresh, SMS templates

Auth (every request)
--------------------
    X-SMRTPHONE-AUTH:    <accessToken>     # session token, expires
    X-SMRTPHONE-ACCOUNT: <accountId>       # 10905 = "360 Home Offers LLC"

The accessToken expires; :func:`refresh_tokens` rotates the pair via
``/chromeapi/refreshToken`` (which itself authenticates with the access token,
so it can only rotate while that token is still valid). :func:`_post` attempts
this transparently — a 200/400 body carrying ``{"error": "Invalid Token"}`` (the
API does NOT use HTTP 401 for auth) triggers one refresh + retry. A genuinely
EXPIRED access token cannot be recovered automatically and must be re-captured
from the Chrome extension; the raised :class:`SmrtPhoneAuthError` says so.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from enum import Enum

import httpx

from app.config import get_settings

CALL_BASE = "https://callengine.smrt.studio/chromeapi"
PHONE_BASE = "https://phone.smrt.studio/chromeapi"


class SmrtPhoneError(RuntimeError):
    pass


class SmrtPhoneAuthError(SmrtPhoneError):
    pass


def _digits(phone: str) -> str:
    return re.sub(r"[^\d+]", "", phone or "")


def tel_link(phone: str) -> str:
    """A click-to-call URI the browser hands to the OS/smrtPhone dialer.

    Retained for callers that prefer the agent's softphone to originate the call;
    :func:`place_call` originates server-side instead.
    """
    return f"tel:{_digits(phone)}"


# ── Token management ─────────────────────────────────────────────────────────
# The .env (settings) is the single source of truth for the token pair; this
# module-level dict only holds within-process rotations so a mid-process refresh
# is visible to every subsequent request without busting get_settings()'s
# lru_cache. On restart we re-seed from .env — there's no on-disk cache, so a
# freshly re-captured .env token is never shadowed by a stale persisted one.
_tokens: dict[str, str | None] = {"access": None, "refresh": None}


def _load_tokens() -> dict[str, str | None]:
    if _tokens["access"] or _tokens["refresh"]:
        return _tokens
    s = get_settings()
    _tokens["access"] = s.smrtphone_access_token
    _tokens["refresh"] = s.smrtphone_refresh_token
    return _tokens


def _headers() -> dict[str, str]:
    toks = _load_tokens()
    if not toks["access"]:
        raise SmrtPhoneAuthError(
            "smrtPhone access token not configured (set SMRTPHONE_ACCESS_TOKEN)"
        )
    return {
        "X-SMRTPHONE-AUTH": toks["access"],
        "X-SMRTPHONE-ACCOUNT": str(get_settings().smrtphone_account_id),
        "Content-Type": "application/x-www-form-urlencoded",
    }


async def refresh_tokens() -> tuple[str, str]:
    """Refresh the session pair against ``/chromeapi/refreshToken``.

    VERIFIED CONTRACT (2026-06-24): the endpoint requires BOTH the standard auth
    headers (``X-SMRTPHONE-AUTH`` + ``X-SMRTPHONE-ACCOUNT``) AND the ``refreshToken``
    in the body. Because it authenticates with the access token, it can rotate the
    pair only while the access token is still valid — a genuinely EXPIRED access
    token cannot be recovered here and must be re-captured from the Chrome
    extension. Updates the in-memory tokens and the on-disk cache.
    """
    toks = _load_tokens()
    if not toks["refresh"]:
        raise SmrtPhoneAuthError("no smrtPhone refresh token to refresh with")
    if not toks["access"]:
        raise SmrtPhoneAuthError(
            "smrtPhone access token missing — refreshToken authenticates with it; "
            "re-capture SMRTPHONE_ACCESS_TOKEN + SMRTPHONE_REFRESH_TOKEN from the "
            "Chrome extension."
        )
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{PHONE_BASE}/refreshToken",
            data={"refreshToken": toks["refresh"]},
            headers=_headers(),  # auth headers are REQUIRED by this endpoint
        )
    payload = _decode(resp)
    access = payload.get("accessToken")
    if not access:
        raise SmrtPhoneAuthError(
            f"token refresh rejected ({resp.status_code}): {json.dumps(payload)[:160]}. "
            "The access token is likely expired — re-capture SMRTPHONE_ACCESS_TOKEN and "
            "SMRTPHONE_REFRESH_TOKEN from the smrtPhone Chrome extension."
        )
    _tokens["access"] = access
    # some refreshes don't rotate the refresh token — keep the old one if absent
    _tokens["refresh"] = payload.get("refreshToken") or toks["refresh"]
    return _tokens["access"], _tokens["refresh"]


def _decode(resp: httpx.Response) -> dict:
    try:
        out = resp.json()
    except Exception:  # noqa: BLE001
        return {"raw": resp.text[:200]}
    return out if isinstance(out, dict) else {"data": out}


def _looks_invalid_token(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    for key in ("error", "message"):
        val = payload.get(key)
        if isinstance(val, str) and "invalid token" in val.lower():
            return True
    return False


async def _post(url: str, data: dict | None = None) -> dict:
    """POST ``data`` (form-encoded) with auth headers.

    On an auth failure — HTTP 401 or a 200 body carrying ``{"error": "Invalid
    Token"}`` — refresh the session token once and retry. Returns the decoded
    JSON dict (or ``{"raw": ...}`` if the body isn't JSON).
    """
    body = {k: v for k, v in (data or {}).items() if v is not None}
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(url, headers=_headers(), data=body)
        payload = _decode(resp)
        if resp.status_code == 401 or _looks_invalid_token(payload):
            await refresh_tokens()
            resp = await client.post(url, headers=_headers(), data=body)
            payload = _decode(resp)
            if resp.status_code == 401 or _looks_invalid_token(payload):
                raise SmrtPhoneAuthError(
                    f"smrtPhone auth failed after refresh: {json.dumps(payload)[:200]}"
                )
    if resp.status_code >= 400:
        raise SmrtPhoneError(f"smrtPhone {resp.status_code}: {resp.text[:200]}")
    return payload


# ── Calls ────────────────────────────────────────────────────────────────────
async def place_call(
    to: str,
    *,
    callerid: str | None = None,
    podio_item_id: int | None = None,
    contact_id: str | None = None,
    contact_type: str | None = None,
) -> str:
    """Originate an outbound call via the dialer (``voiceout``). Returns the CallSid.

    Raises :class:`SmrtPhoneError` if smrtPhone doesn't return a CallSid (missing
    required fields surface as a SQL error in the response body).
    """
    s = get_settings()
    caller = _digits(callerid or s.smrtphone_from or "")
    if not caller:
        raise SmrtPhoneError("no caller id (set SMRTPHONE_FROM or pass callerid)")
    # voiceout requires a CLIENT-generated CallSid (verified 2026-06-24: the DB rejects a
    # null `sid` column, and the param name is `CallSid`). smrtPhone stores it and we reuse
    # it to poll the call's result via getRecentCalls. Twilio-style "CA" + 32 hex. The
    # success response is just {"error": false} — it does NOT echo the id, so we return ours.
    call_sid = "CA" + uuid.uuid4().hex
    data = {
        "CallSid": call_sid,
        "to": _digits(to),
        "callerid": caller,
        "Digits": "1",
        "online": "online",
        "dialerV2": "true",
        "contactId": str(contact_id) if contact_id is not None else None,
        "contactType": contact_type,
        "podioItemId": str(podio_item_id) if podio_item_id is not None else None,
    }
    payload = await _post(f"{CALL_BASE}/voiceout", data)
    if payload.get("error"):  # success is {"error": false}; a truthy error means it failed
        raise SmrtPhoneError(f"voiceout failed: {json.dumps(payload)[:200]}")
    return call_sid


async def get_call_channel(call_sid: str) -> str:
    """Resolve the Pusher channel carrying a live call's status events.

    Only works while the call is active; historical CallSids return an error.
    """
    payload = await _post(f"{CALL_BASE}/getPusherEventChannel", {"CallSid": call_sid})
    channel = payload.get("pusherChannel")
    if payload.get("error") or not channel:
        raise SmrtPhoneError(f"no Pusher channel for {call_sid}: {json.dumps(payload)[:200]}")
    return channel


async def get_recent_calls() -> list[dict]:
    """Recent call records (outbound / inbound / missed) for the account."""
    payload = await _post(f"{CALL_BASE}/getRecentCalls")
    calls = payload.get("recentCalls")
    return calls if isinstance(calls, list) else []


# ── In-browser Twilio dialer (the working dial path) ─────────────────────────
# Real calls originate from a Twilio.Device (WebRTC) registered in the browser —
# a backend voiceout can't carry audio. These two endpoints mint what the browser
# Device needs, exactly as the smrtPhone Chrome extension does:
#   getChromeDialerConfigs -> twilioToken (register the Device) + caller IDs
#   getToken(dial params)  -> rest_access_token + call_identity_token (per call)
# then the browser calls device.connect({params: {...dial, rest_access, call_identity_token}}).
async def get_dialer_config() -> dict:
    """getChromeDialerConfigs → the Twilio capability token + caller-id config."""
    return await _post(f"{CALL_BASE}/getChromeDialerConfigs", {})


async def save_call_notes(call_sid: str, notes: str) -> dict:
    """saveCallNotes → attach free-text notes to a call record (syncs to Podio comms)."""
    return await _post(f"{CALL_BASE}/saveCallNotes", {"CallSid": call_sid, "Notes": notes})


async def set_outbound_status(call_sid: str, status_id: int, status_text: str) -> dict:
    """setOutboundStatus → set an outbound call's disposition (Answered / Busy-No-Answer)."""
    return await _post(
        f"{CALL_BASE}/setOutboundStatus",
        {"CallSid": call_sid, "Status": status_id, "StatusText": status_text},
    )


async def transfer_call(
    call_sid: str,
    to_number: str,
    *,
    caller_id: str | None = None,
    in_call_number: str | None = None,
    warm: bool = False,
) -> dict:
    """tranferCall → hand a live call to `to_number`. warm=False is a blind/cold transfer
    (the agent drops, lead↔target bridged); warm=True completes a warm transfer that was
    started with add_participant. Params reverse-engineered from the extension; the exact
    `inCallNumber`/`id` semantics may need a live-test tweak."""
    s = get_settings()
    payload = {
        "CallSid": call_sid,
        "PhoneNumber": _digits(to_number),
        "CallerId": _digits(caller_id or s.smrtphone_from or ""),
        "inCallNumber": _digits(in_call_number) if in_call_number else "",
        "inCallPart": "true" if warm else "false",
    }
    return await _post(f"{CALL_BASE}/tranferCall", payload)


async def add_participant(
    call_sid: str,
    to_number: str,
    *,
    caller_id: str | None = None,
    in_call_number: str | None = None,
    other_call_sid: str | None = None,
) -> dict:
    """addIncomingParticipant → dial `to_number` into the call as a conference participant
    (the warm-transfer / 3-way step). The lead can be put on hold first; the agent briefs
    the new party, then either stays (conference) or completes via transfer_call(warm=True)."""
    s = get_settings()
    payload = {
        "CallSid": call_sid,
        "PhoneNumber": _digits(to_number),
        "CallerId": _digits(caller_id or s.smrtphone_from or ""),
        "inCallNumber": _digits(in_call_number) if in_call_number else "",
        "inCallPart": "false",
        "otherCallSid": other_call_sid or "",
    }
    return await _post(f"{CALL_BASE}/addIncomingParticipant", payload)


async def get_call_token(
    to: str,
    *,
    callerid: str | None = None,
    podio_item_id: int | None = None,
    contact_id: str | None = None,
    contact_type: str | None = None,
) -> dict:
    """getToken → the per-call ``rest_access_token`` + ``call_identity_token`` and the
    full ``params`` object the browser must hand to ``device.connect``. NOTE: this only
    mints tokens — no call is placed until the browser Device connects."""
    s = get_settings()
    caller = _digits(callerid or s.smrtphone_from or "")
    params = {
        "to": _digits(to),
        "callerid": caller,
        "Digits": "1",
        "online": "online",
        "dialerV2": "true",
        "contactId": str(contact_id) if contact_id is not None else None,
        "contactType": contact_type,
        "podioItemId": str(podio_item_id) if podio_item_id is not None else "",
    }
    tok = await _post(f"{CALL_BASE}/getToken", params)
    if tok.get("error"):
        raise SmrtPhoneError(f"getToken failed: {json.dumps(tok)[:200]}")
    # the connect-param keys the extension uses: `rest_access` (value = rest_access_token)
    connect_params = {k: v for k, v in params.items() if v is not None}
    connect_params["rest_access"] = tok.get("rest_access_token")
    connect_params["call_identity_token"] = tok.get("call_identity_token")
    return {"params": connect_params, "rest_access_token": tok.get("rest_access_token"),
            "call_identity_token": tok.get("call_identity_token")}


# ── Call status via Pusher ───────────────────────────────────────────────────
class CallStatus(str, Enum):
    ANSWERED = "answered"
    NO_ANSWER = "no_answer"
    FAILED = "failed"
    COMPLETED = "completed"


_EVENT_MAP = {
    "call-answered": CallStatus.ANSWERED,
    "call-busy-no-answered": CallStatus.NO_ANSWER,
    "call-failed": CallStatus.FAILED,
    "call-completed": CallStatus.COMPLETED,
}


async def watch_call(
    call_sid: str,
    on_status: Callable[[CallStatus, dict], Awaitable[None]],
    timeout: float = 120.0,
) -> None:
    """Subscribe to a call's Pusher channel and invoke ``on_status`` per event.

    Resolves the channel via :func:`get_call_channel`, subscribes with ``pysher``,
    and bridges pysher's threaded callbacks onto this event loop through an
    :class:`asyncio.Queue`. Returns when the call reaches a terminal state
    (COMPLETED / FAILED) or after ``timeout`` seconds.

    NOTE: smrtPhone hands back a ``presence-*`` channel. Presence/private channels
    normally require an auth signature; if smrtPhone enforces that, subscription
    will silently fail and this call will time out — the channel-auth endpoint then
    needs wiring into pysher's auth hook. Calls, SMS, and templates work without it.
    """
    try:
        import pysher  # lazy: the rest of the module is usable without the dep
    except ImportError as e:  # pragma: no cover
        raise SmrtPhoneError("watch_call needs `pysher` (pip install pysher)") from e

    channel_name = await get_call_channel(call_sid)
    s = get_settings()
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue()

    try:  # modern pysher accepts cluster=; older needs an explicit host
        pusher = pysher.Pusher(s.smrtphone_pusher_key, cluster=s.smrtphone_pusher_cluster, secure=True)
    except TypeError:  # pragma: no cover
        pusher = pysher.Pusher(
            s.smrtphone_pusher_key,
            custom_host=f"ws-{s.smrtphone_pusher_cluster}.pusher.com",
            secure=True,
        )

    def _emit(event_name: str):
        def _cb(raw):
            try:
                data = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except Exception:  # noqa: BLE001
                data = {"raw": raw}
            loop.call_soon_threadsafe(queue.put_nowait, (event_name, data))
        return _cb

    def _on_connect(_data):
        channel = pusher.subscribe(channel_name)
        for evt in _EVENT_MAP:
            channel.bind(evt, _emit(evt))

    pusher.connection.bind("pusher:connection_established", _on_connect)
    pusher.connect()
    try:
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                event_name, data = await asyncio.wait_for(queue.get(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            status = _EVENT_MAP.get(event_name)
            if status is None:
                continue
            await on_status(status, data)
            if status in (CallStatus.COMPLETED, CallStatus.FAILED):
                break
    finally:
        try:
            pusher.disconnect()
        except Exception:  # noqa: BLE001
            pass


# ── SMS ──────────────────────────────────────────────────────────────────────
async def send_sms(
    to: str,
    message: str,
    *,
    from_: str | None = None,
    podio_item_id: int | None = None,
) -> dict:
    """Send an SMS through the smrtPhone dialer. Raises SmrtPhoneError on failure."""
    s = get_settings()
    # sendSmsFromDialer reads the body from `content` (verified from the extension —
    # `message` is silently treated as empty → "Message body is required").
    data = {
        "to": _digits(to),
        "content": message,
        "from": _digits(from_ or s.smrtphone_from or "") or None,
        "podioItemId": str(podio_item_id) if podio_item_id is not None else None,
    }
    payload = await _post(f"{CALL_BASE}/sendSmsFromDialer", data)
    if payload.get("error"):
        raise SmrtPhoneError(
            f"sendSms failed: {payload.get('message') or json.dumps(payload)[:200]}"
        )
    return payload


async def get_templates() -> list[dict]:
    """SMS templates configured in the smrtPhone inbox.

    Each: ``{"id": int, "title": str, "contentText": str}``.
    """
    payload = await _post(f"{PHONE_BASE}/inbox/getTemplates")
    tpls = payload.get("templates")
    return tpls if isinstance(tpls, list) else []


async def render_template(
    template_id: int,
    *,
    contact_name: str | None = None,
    to_number: str | None = None,
) -> str:
    """Render a smrtPhone template server-side, filling its variables."""
    data = {
        "templateId": str(template_id),
        "contactName": contact_name,
        "toNumber": _digits(to_number) if to_number else None,
    }
    payload = await _post(f"{PHONE_BASE}/inbox/renderTemplate", data)
    rendered = payload.get("renderedTemplate")
    if rendered is None:
        raise SmrtPhoneError(f"renderTemplate returned nothing: {json.dumps(payload)[:200]}")
    return rendered


async def send_templated_sms(
    to: str,
    template_id: int,
    *,
    contact_name: str | None = None,
    from_: str | None = None,
    podio_item_id: int | None = None,
) -> dict:
    """Render a template, then send it. Returns the :func:`send_sms` result."""
    message = await render_template(template_id, contact_name=contact_name, to_number=to)
    return await send_sms(to, message, from_=from_, podio_item_id=podio_item_id)
