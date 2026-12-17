"""Vcard MMS send — the Podio (GlobiFlow) "send team card" button POSTs a lead
number here; we MMS the 360 Home Offers team contact card from the 727 number via
the CRM's own Twilio account.

Why the CRM sits in the middle (vs GlobiFlow calling Twilio directly): centralised
send, one place to log/rate-limit/extend, and Twilio creds stay server-side. The
endpoint is secret-gated (CRM_VCARD_SECRET) because every fire is a live, paid MMS
to a real person — the token is the only thing between a button and real spend.

Payload: the recipient can arrive as ?to= (query), or a JSON/form field named any
of to|To|phone|phone_number|number. Auth: ?token=<secret> or X-Vcard-Token header.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from app import twilio_telephony as tw
from app.config import get_settings

log = logging.getLogger("crm.vcard")
router = APIRouter()

# The card + sender are fixed for this flow (the team card lives at a stable URL,
# served as text/vcard by nginx; the 727 number is MMS-enabled in our Twilio acct).
VCARD_URL = "https://crm.360homeoffers.com/vcard/team.vcf"
FROM_NUMBER = "+17274985166"
DEFAULT_BODY = "Here's the 360 Home Offers team — tap to save all of our contacts."

# Recipient param names we accept (compared case-insensitively — see _params).
# "number" = GlobiFlow's [(Lead) Stripped Phone Numbers] (digits only, preferred);
# "numbermain" = [(Lead) PHONE NUMBER(S)] (formatted). Order = preference.
_TO_KEYS = ("number", "numbermain", "to", "phone", "phone_number", "phonenumber")


async def _params(request: Request) -> dict:
    """Merge query-string + body (JSON or form) into one flat dict of strings.

    GlobiFlow's webhook mangles URL query strings (it drops the '?' and folds the
    query into the path), so callers pass the token + recipient as POST BODY params
    with a clean URL. We still read query params as a fallback for manual testing.
    """
    data: dict[str, str] = {k.lower(): v for k, v in request.query_params.items()}
    ctype = request.headers.get("content-type", "")
    try:
        if "application/json" in ctype:
            body = await request.json()
            if isinstance(body, dict):
                data.update({k.lower(): str(v) for k, v in body.items() if v is not None})
        else:
            form = await request.form()
            data.update({k.lower(): str(v) for k, v in form.items()})
    except Exception:  # noqa: BLE001 — malformed body just means "no params in body"
        pass
    return data


@router.post("/api/vcard/send")
async def vcard_send(request: Request) -> dict:
    s = get_settings()
    secret = s.crm_vcard_secret
    params = await _params(request)
    token = params.get("token") or request.headers.get("x-vcard-token")
    if not secret or token != secret:
        raise HTTPException(status_code=401, detail="bad or missing token")

    raw_to = next((params[k] for k in _TO_KEYS if params.get(k)), None)
    if not raw_to:
        raise HTTPException(status_code=400, detail="no recipient; send ?to= or a {to:...} body")
    to_e164 = tw.normalize_e164(raw_to)
    if not to_e164 or len(to_e164) < 11:
        raise HTTPException(status_code=400, detail=f"bad recipient number: {raw_to!r}")

    try:
        out = await tw.send_sms(to_e164, DEFAULT_BODY, from_=FROM_NUMBER, media_url=VCARD_URL)
    except Exception as e:  # noqa: BLE001 — surface Twilio's message to the caller
        log.warning("vcard MMS failed to %s: %s", to_e164, e)
        raise HTTPException(status_code=502, detail=f"send failed: {e}")

    sid = out.get("sid")
    log.info("vcard MMS sent to=%s sid=%s", to_e164, sid)
    return {"ok": True, "to": to_e164, "sid": sid}
