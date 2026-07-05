"""smrtDialer campaign puppet — drives smrtPhone's *web-app* multi-line power dialer.

This is a DIFFERENT surface from `app/smrtphone.py` (the chromeapi click-to-call
client). The concurrent ("run3") campaign dialer lives on phone.smrt.studio's own
Symfony API and is authenticated by the browser SESSION cookies, not the chromeapi
token. We drive it server-side so the CRM can run a multi-line power dialer over CRM
leads without a browser extension.

VERIFIED PROTOCOL
-----------------
Auth (spike 2026-07-01): raw Cookie header (smrtTrusted 60d + smrtPhone + Cloudflare
cf_clearance) + browser-ish headers (origin/referer/x-requested-with). NO CSRF token.
A plain server-side POST passes Cloudflare (passive here) and is accepted:
    POST /dialer/session/fetchTimers/{session} -> 200
    {"sessionStats":{"lastState":"idle",...},"error":false,"message":""}

Run sequence (captured from run3.har of a real dialing run, campaign 181408 /
session 2427677 / lead 211409851) — three DISTINCT id kinds:
  * campaign id  -> start / pause / statistics / recallsPending, and the FIRST
                    segment of terminateCallOnLine
  * session id   -> fetchTimers / fetchLogs / setCallSid / (new / close)
  * lead id      -> fetchLead / fetchScript / fetchExtraFields, and the SECOND
                    segment of terminateCallOnLine  (this is the per-LINE handle)

  setCallSid/{session}   body: callSid=CA...     (bind the agent's Twilio Device leg)
  campaign/{cid}/start                            <-- THE DIAL TRIGGER (auto-dials the
                                                      campaign queue across its configured
                                                      line count; concurrency = a CAMPAIGN
                                                      setting, not a param here)
  campaign/{cid}/pause                            <-- stop dialing

Auth caveat: cf_clearance is bound to IP+UA+TLS and rotates ~hourly. Set
SMRTSTUDIO_COOKIE to a freshly-copied Cookie header; the durable fix is programmatic
login + minting the server's own cf_clearance (out of scope until needed).

`# TODO(capture)` marks calls whose exact body/response is not yet confirmed from a
live run (the captured HAR had no response bodies).
"""
from __future__ import annotations

import re

import httpx

from app.config import get_settings

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
)
TIMEOUT = 30.0


# Verified 2026-07-01 from a real fieldsMapping/save submission (campaign 181450).
# The Seller Leads app's field ids for the Model-A lead-scoping mapping. `filter_field_id`
# is the CATEGORY field the campaign filters on; the CRM tags selected leads with a batch
# value in that field, then the campaign dials whatever matches. map_* are the display
# fields smrtPhone reads per lead.
SELLER_LEADS_MAP = {
    "workspace_id": "7707520",
    "app_id": "26741112",       # config.app_seller_leads
    "filter_field_id": "230871622",
    "map_name": "230673628",
    "map_last_name": "230673629",
    "map_phone": "230673631",
}


class SmrtDialerError(RuntimeError):
    """A run3 call failed (non-2xx, or the app returned error:true)."""


class SmrtDialerAuthError(SmrtDialerError):
    """The web session was rejected (redirect to /login or 401/403). Refresh SMRTSTUDIO_COOKIE."""


def _base() -> str:
    return get_settings().smrtstudio_base.rstrip("/")


def _campaign_id() -> str | None:
    return get_settings().smrtstudio_campaign_id


def _headers() -> dict[str, str]:
    s = get_settings()
    if not s.smrtstudio_cookie:
        raise SmrtDialerError("SMRTSTUDIO_COOKIE not set (paste the Cookie header from a logged-in smrtPhone tab)")
    referer = f"{_base()}/dialer/campaign/{_campaign_id() or ''}/run3"
    return {
        "accept": "application/json, text/javascript, */*; q=0.01",
        "accept-language": "en-US,en;q=0.9",
        "origin": _base(),
        "referer": referer,
        "user-agent": UA,
        "x-requested-with": "XMLHttpRequest",
        "cookie": s.smrtstudio_cookie,
    }


async def _post(path: str, body: dict | list[tuple[str, str]] | None = None) -> dict:
    """POST a run3 route (form-encoded body; dict or repeated-key tuple list) and return
    the parsed JSON envelope.
    Raises SmrtDialerAuthError on a login redirect / 401 / 403, SmrtDialerError otherwise."""
    url = f"{_base()}{path}"
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        r = await client.post(url, headers=_headers(), data=body or {})
    if r.status_code in (301, 302, 303, 307, 308):
        loc = r.headers.get("location", "")
        if "/login" in loc:
            raise SmrtDialerAuthError(f"session rejected (redirect to {loc}) — refresh SMRTSTUDIO_COOKIE")
        raise SmrtDialerError(f"unexpected redirect {r.status_code} -> {loc}")
    if r.status_code in (401, 403):
        raise SmrtDialerAuthError(f"auth/Cloudflare rejected ({r.status_code})")
    if r.status_code >= 400:
        raise SmrtDialerError(f"{path} -> HTTP {r.status_code}: {r.text[:200]}")
    try:
        data = r.json()
    except ValueError:
        raise SmrtDialerError(f"{path} -> non-JSON response: {r.text[:200]}")
    if isinstance(data, dict) and data.get("error"):
        raise SmrtDialerError(f"{path} -> app error: {data.get('message') or data}")
    return data


async def _get(path: str) -> tuple[int, str, str]:
    """GET a web-app HTML page (same cookie auth). Returns (status, text, location).
    Used to scrape the CSRF token out of the campaign form."""
    url = f"{_base()}{path}"
    headers = {**_headers(), "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        r = await client.get(url, headers=headers)
    loc = r.headers.get("location", "")
    if r.status_code in (301, 302, 303, 307, 308) and "/login" in loc:
        raise SmrtDialerAuthError(f"session rejected (redirect to {loc}) — refresh SMRTSTUDIO_COOKIE")
    if r.status_code in (401, 403):
        raise SmrtDialerAuthError(f"auth/Cloudflare rejected ({r.status_code})")
    return r.status_code, r.text, loc


# The Symfony CSRF token is the ONLY thing gating campaignv2/new. It's rendered into the
# form as a hidden input; scrape it, then post the create form. UNVERIFIED regex (the exact
# input name may be `dialerbundle_dialercampaign[_token]` or a bare `_token`) — probe both.
_TOKEN_RES = (
    re.compile(r'name="dialerbundle_dialercampaign\[_token\]"[^>]*\bvalue="([^"]+)"'),
    re.compile(r'\bvalue="([^"]+)"[^>]*name="dialerbundle_dialercampaign\[_token\]"'),
    re.compile(r'name="_token"[^>]*\bvalue="([^"]+)"'),
)


async def new_campaign_token() -> str:
    """Scrape the CSRF `_token` from the new-campaign form (`GET /dialer/campaignv2/new`)."""  # TODO(capture) confirm input name
    _status, html, _loc = await _get("/dialer/campaignv2/new")
    for rx in _TOKEN_RES:
        m = rx.search(html)
        if m:
            return m.group(1)
    raise SmrtDialerError("could not find CSRF _token on campaignv2/new (form shape changed, or not authed)")


# === Read-only ==============================================================
async def session_state(session_id: str | int) -> dict:
    """fetchTimers -> {"sessionStats":{lastState, idle, break, connected, dialing, total}}.
    VERIFIED live 2026-07-01. `lastState` is the session's dialer state machine."""
    return await _post(f"/dialer/session/fetchTimers/{session_id}")


async def campaign_statistics(campaign_id: str | int | None = None) -> dict:
    """Per-campaign run stats (the run3 UI polls this while dialing)."""  # TODO(capture) resp shape
    return await _post(f"/dialer/campaign/{campaign_id or _campaign_id()}/statistics")


async def fetch_logs(session_id: str | int) -> dict:
    return await _post(f"/dialer/session/fetchLogs/{session_id}")  # TODO(capture) resp shape


async def recalls_pending(campaign_id: str | int | None = None) -> dict:
    return await _post(f"/dialer/campaign/{campaign_id or _campaign_id()}/recallsPending")  # TODO(capture)


async def sessions_get(campaign_id: str | int | None = None) -> dict:
    """List the campaign's dialer sessions (the Overview page's data source). Captured
    2026-07-01: `POST /dialer/campaign/{cid}/sessions/get` (empty body). Lets us resolve
    the live session id FROM the campaign id — no hand-copied session id."""  # TODO(capture) resp shape
    return await _post(f"/dialer/campaign/{campaign_id or _campaign_id()}/sessions/get")


# per-line display data — {id} here is the LEAD id (the line handle), NOT the session
async def fetch_lead(lead_id: str | int) -> dict:
    return await _post(f"/dialer/campaign/fetchLead/{lead_id}")  # TODO(capture) resp shape


async def fetch_script(lead_id: str | int) -> dict:
    return await _post(f"/dialer/campaign/fetchScript/{lead_id}")  # TODO(capture)


async def fetch_extra_fields(lead_id: str | int) -> dict:
    return await _post(f"/dialer/campaign/fetchExtraFields/{lead_id}")  # TODO(capture)


# === Run control (VERIFIED request sequence from run3.har) ==================
async def set_call_sid(session_id: str | int, call_sid: str) -> dict:
    """Bind the agent's Twilio Device leg to the session (done before `start`)."""
    return await _post(f"/dialer/session/setCallSid/{session_id}", {"callSid": call_sid})


async def start_campaign(campaign_id: str | int | None = None) -> dict:
    """THE DIAL TRIGGER — begins dialing the campaign's queue across its configured line
    count. NOTE: concurrency (# lines) is a CAMPAIGN setting, not a param here."""
    return await _post(f"/dialer/campaign/{campaign_id or _campaign_id()}/start")


async def pause_campaign(campaign_id: str | int | None = None) -> dict:
    """Stop dialing."""
    return await _post(f"/dialer/campaign/{campaign_id or _campaign_id()}/pause")


async def terminate_line(campaign_id: str | int, lead_id: str | int, *, twilio: bool = False) -> dict:
    """Hang up one line. `lead_id` is the per-line handle. The run3 UI fires BOTH the
    plain and the `...Twilio` variant back-to-back (twilio=True for the latter)."""
    verb = "terminateCallOnLineTwilio" if twilio else "terminateCallOnLine"
    return await _post(f"/dialer/campaign/calls/{campaign_id}/{verb}/{lead_id}")


async def push_voicemail(campaign_id: str | int, lead_id: str | int, *, recording_id: str | int | None = None) -> dict:
    """Drop a voicemail on ONE line (`lead_id` = the per-line handle). Used for
    unanswered/machine lines AND for surplus live-answers the single operator can't take
    (concurrent-dial overflow). With no `recording_id` this triggers the campaign's
    configured `voicemailRecording`; the audio is smrtPhone's server-side recording, NOT
    the browser WebRTC clip-injection (that only works on the one line the agent Device is
    bridged to)."""  # TODO(capture) confirm body/param name
    body = {"recording": str(recording_id)} if recording_id is not None else {}
    return await _post(f"/dialer/campaign/calls/{campaign_id}/pushVoicemail/{lead_id}", body)


# === Not yet observed — needed for a fully headless drive (TODO capture) ====
async def new_session(campaign_id: str | int | None = None) -> dict:
    """session/new — creates a dialer session. In the browser this happens on the run3
    page load; a headless driver must create one before setCallSid/start. Shape TBD."""  # TODO(capture)
    return await _post(f"/dialer/session/new/{campaign_id or _campaign_id()}")


async def close_session(session_id: str | int) -> dict:
    return await _post(f"/dialer/session/close/{session_id}")  # TODO(capture) confirm


async def capability_token() -> dict:
    """The Twilio capability token the CRM frontend registers a Voice Device with (client
    user_<id>) to receive bridged audio. Not seen as a POST in the HAR — likely embedded
    in the run3 page HTML or fetched at load; must be located before wiring the frontend."""  # TODO(capture)
    return await _post("/getCapabilityToken")


# === Campaign CRUD (campaignv2 forms) =======================================
# NOTE: unlike the run3 control calls above, these forms DO carry a Symfony CSRF
# `_token`, rendered into the (JS-fetched) new/configure form. Until we wire token
# extraction, the caller passes a fresh token. Field set verified from a real
# create submission (2026-07-01): linesNr=concurrency, numberDepth=phone-numbers-per-lead.
async def create_campaign(
    *,
    title: str,
    caller_ids: list[str],
    csrf_token: str,
    lines: int = 4,
    number_depth: int = 1,
    ringtime: int = 35,
    leads_app_id: str = "",
    filter_field_id: str = "",
    filter_field_value: str = "",
    voicemail_recording: str = "",
    callback_recording: str = "",
    recording_enabled: int = 1,
) -> dict:
    """POST /dialer/campaignv2/new — create a power-dialer campaign.
    `lines` (linesNr) is the concurrency; `number_depth` is phone numbers dialed per lead
    (1 = top number only). `leads_app_id`+`filter_field_id`/`filter_field_value` scope the
    lead queue (Podio app + field filter). Requires a fresh Symfony `csrf_token`."""
    p = "dialerbundle_dialercampaign"
    form: list[tuple[str, str]] = [
        (f"{p}[title]", title),
        (f"{p}[details]", ""),
        (f"{p}[linesNr]", str(lines)),
        (f"{p}[ringtime]", str(ringtime)),
        (f"{p}[numberDepth]", str(number_depth)),
        (f"{p}[voicemailRecording]", str(voicemail_recording)),
        (f"{p}[callbackRecording]", str(callback_recording)),
        (f"{p}[holdMusic]", "0"),
        (f"{p}[recordingEnabled]", str(recording_enabled)),
        (f"{p}[workspace]", ""),
        (f"{p}[dialerLeadsAppId]", str(leads_app_id)),
        (f"{p}[filterLeadFieldId]", str(filter_field_id)),
        (f"{p}[filterLeadFieldValue]", str(filter_field_value)),
        (f"{p}[callScript]", ""),
        (f"{p}[callScriptRefField]", ""),
        (f"{p}[_token]", csrf_token),
    ]
    form += [(f"{p}[callerIds][]", c) for c in caller_ids]  # repeated key for the list field
    # Unlike run3 control calls, create issues a 302 -> /dialer/campaignv2/{newId}/configure.
    # Post raw (don't follow) and pull the new campaign id out of the Location.  # TODO(capture) confirm redirect shape
    url = f"{_base()}/dialer/campaignv2/new"
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        r = await client.post(url, headers=_headers(), data=form)
    loc = r.headers.get("location", "")
    if r.status_code in (301, 302, 303, 307, 308) and "/login" in loc:
        raise SmrtDialerAuthError(f"session rejected (redirect to {loc}) — refresh SMRTSTUDIO_COOKIE")
    if r.status_code in (401, 403):
        raise SmrtDialerAuthError(f"auth/Cloudflare rejected ({r.status_code})")
    if r.status_code >= 400:
        raise SmrtDialerError(f"campaignv2/new -> HTTP {r.status_code}: {r.text[:200]}")
    new_id = None
    m = re.search(r"/campaignv2/(\d+)", loc)
    if m:
        new_id = m.group(1)
    else:  # some builds may answer JSON with the id instead of redirecting
        try:
            j = r.json()
            new_id = str(j.get("id") or j.get("campaignId") or j.get("campaign_id") or "") or None
            if isinstance(j, dict) and j.get("error"):
                raise SmrtDialerError(f"campaignv2/new -> app error: {j.get('message') or j}")
        except ValueError:
            pass
    if not new_id:
        raise SmrtDialerError(f"campaign created but new id not found (status {r.status_code}, location {loc!r})")
    return {"campaign_id": new_id, "status": r.status_code, "location": loc}


# Create wizard, steps 2-3 (one-time setup; usually done in the dashboard). Full flow:
#   new (linesNr/numberDepth/callerIds) -> saveConfiguration(campaignType=podio|excel)
#   -> getWorkspaces -> [get Podio apps -> get fields] -> fieldsMapping + Finish Setup.
# Lead scoping (which leads dial) = Podio App + a Category filter (field+value) OR a
# Podio View, then a lead sync. This is FILTER-based, not a lead-id list.
async def save_campaign_type(campaign_id: str | int, campaign_type: str = "podio") -> dict:
    """Wizard step 2 — set the lead-source type (podio|excel)."""
    return await _post(f"/dialer/campaignv2/{campaign_id}/saveConfiguration", {"campaignType": campaign_type})


async def get_workspaces() -> dict:
    """Wizard step 3 — list Podio workspaces for the lead-source picker."""
    return await _post("/dialer/campaignv2/v2/getWorkspaces", {"selectedWorkspace": ""})


async def get_fields_for_app(app_id: str | int) -> dict:
    """List a Podio app's fields (to pick the filter field + map name/phone). Read-only."""
    return await _post(f"/configuration/getFieldsForApp/{app_id}")


async def get_views_for_app(app_id: str | int) -> dict:
    """List a Podio app's saved Views (alternative to a category-field filter). Read-only."""
    return await _post(f"/configuration/getViewsForApp/{app_id}")


# === Lead scoping (Model A) — VERIFIED, and CSRF-FREE =======================
# This is how the campaign's dial queue is scoped to specific CRM leads:
#   1. (CRM sets a Podio CATEGORY field to a batch value on the selected leads)
#   2. save_fields_mapping(...) — point the campaign at the app + filter on that value
#   3. resync_leads(...) — import the filtered leads (paginate until done)
#   4. start_campaign(...) — dial them across `linesNr` lines
# Verified example: app 26741112 (Seller Leads), filter field 230871622 = "ULTRA".
async def save_fields_mapping(
    campaign_id: str | int,
    *,
    workspace_id: str | int,
    app_id: str | int,
    filter_field_id: str | int,
    filter_field_value: str,
    map_name: str | int,
    map_phone: str | int,
    map_last_name: str | int = "",
    map_email: str | int = "",
    map_address: str | int = "",
) -> dict:
    """Set the campaign's lead source + CATEGORY filter + field mapping. The
    (filter_field_id → filter_field_value) pair is what scopes which leads dial."""
    return await _post(f"/dialer/campaignv2/{campaign_id}/fieldsMapping/save", {
        "selectWorkspace": str(workspace_id),
        "selectPodioApp": str(app_id),
        "selectField": str(filter_field_id),
        "selectFieldValue": filter_field_value,
        "map_name": str(map_name),
        "map_lastName": str(map_last_name),
        "map_phone": str(map_phone),
        "map_email": str(map_email),
        "map_address": str(map_address),
    })


async def resync_leads(campaign_id: str | int, *, offset: int = 0, skipped: int = 0, imported: int = 0) -> dict:
    """Import the filtered Podio leads into the campaign queue. Paginated — call
    repeatedly, carrying forward the returned offset/skipped/imported, until done."""
    return await _post(f"/dialer/campaign/leads/resyncLeads/{campaign_id}", {
        "campaign_id": str(campaign_id),
        "offset": str(offset),
        "skipped": str(skipped),
        "imported": str(imported),
    })


def _as_int(v, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


async def resync_all(campaign_id: str | int, *, max_pages: int = 200) -> dict:
    """Drive `resync_leads` to completion — paginate, carrying forward the returned
    offset/skipped/imported, until the run stops advancing (or a done/finished flag).

    The exact response shape is UNVERIFIED (the HAR had no body), so this is defensive:
    it reads offset/skipped/imported from the response when present, treats any truthy
    `done|finished|completed|complete` key as terminal, and STOPS when a page fails to
    advance the offset — with a hard `max_pages` backstop so it can never loop forever.
    Returns `{imported, skipped, offset, pages, done}`."""
    offset = skipped = imported = 0
    pages = 0
    done = False
    for _ in range(max_pages):
        resp = await resync_leads(campaign_id, offset=offset, skipped=skipped, imported=imported)
        pages += 1
        prev_offset = offset
        if isinstance(resp, dict):
            offset = _as_int(resp.get("offset"), offset)
            skipped = _as_int(resp.get("skipped"), skipped)
            imported = _as_int(resp.get("imported"), imported)
            if any(resp.get(k) for k in ("done", "finished", "completed", "complete")):
                done = True
                break
        # No forward progress (offset didn't move) => the queue is fully imported.
        if offset <= prev_offset:
            done = True
            break
    return {"imported": imported, "skipped": skipped, "offset": offset, "pages": pages, "done": done}


def session_id_from(sessions: dict | list) -> str | None:
    """Best-effort: pull a session id out of a `sessions_get` response. Shape UNVERIFIED,
    so probe the common envelopes: a top-level list, or a `sessions`/`data`/`rows` list of
    dicts carrying `id`/`sessionId`/`session_id`. Returns the newest-looking id or None."""
    rows: list = []
    if isinstance(sessions, list):
        rows = sessions
    elif isinstance(sessions, dict):
        for k in ("sessions", "data", "rows", "items", "result"):
            v = sessions.get(k)
            if isinstance(v, list):
                rows = v
                break
    ids: list[str] = []
    for r in rows:
        if isinstance(r, dict):
            for k in ("id", "sessionId", "session_id", "sessionID"):
                if r.get(k) is not None:
                    ids.append(str(r[k]))
                    break
        elif r is not None:
            ids.append(str(r))
    # sessions_get isn't guaranteed ordered; the largest numeric id is the newest session.
    numeric = [i for i in ids if i.isdigit()]
    if numeric:
        return max(numeric, key=int)
    return ids[-1] if ids else None
