"""Phone-system administration + agent communication surfaces.

Two routers:

  * admin_router (/api/admin/*) — the /admin UI's backend: number inventory +
    purchase/release, per-agent caller IDs, DNC/suppression management, SMS
    templates, account-wide phone settings, balance. Every route requires the
    caller's email to be on CRM_ADMIN_EMAILS (the session cookie alone is not
    enough — agents are not phone admins).

  * agent_router (/api/inbox/*, /api/monitor/*) — cookie-gated like the rest of
    the app: the unified SMS inbox (threads over crm.inbound_sms + crm.outbound_sms),
    voicemail read-state, and the live-calls board. VIEWING live calls is open to
    any signed-in agent; the coach actions (listen/whisper/barge) mint CRM-signed
    conference params and are admin-only.

Money/live-traffic note: numbers/buy and numbers/{sid} DELETE hit Twilio's paid
APIs. They only execute when an admin submits the action in the UI — nothing in
the CRM calls them autonomously.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qsl

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query
from pydantic import BaseModel

from app import auth, compliance, live_calls, phone_settings, telephony, twilio_dialer, twilio_telephony as tw
from app.config import get_settings
from app.db import pool

admin_router = APIRouter()
agent_router = APIRouter()

STOP_FOOTER = " Reply STOP to opt out."


# ---------------------------------------------------------------------------
# Admin gate
# ---------------------------------------------------------------------------

def admin_emails() -> set[str]:
    return {e.strip().lower() for e in (get_settings().crm_admin_emails or "").split(",") if e.strip()}


def is_admin(user: dict | None) -> bool:
    return bool(user and str(user.get("email") or "").lower() in admin_emails())


async def require_admin(crm_session: str | None = Cookie(default=None)) -> dict:
    user = auth.verify_jwt(crm_session)
    if not user:
        raise HTTPException(401, "not authenticated")
    if not is_admin(user):
        raise HTTPException(403, "phone administration is restricted (CRM_ADMIN_EMAILS)")
    return user


def _require_rest() -> None:
    if not tw.rest_configured():
        raise HTTPException(503, "Twilio is not configured — set the TWILIO_* keys")


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@admin_router.get("/api/admin/settings")
async def get_phone_settings(user: dict = Depends(require_admin)) -> dict:
    async with pool().acquire() as conn:
        return {"settings": await phone_settings.all_settings(conn), "admins": sorted(admin_emails())}


class SettingsIn(BaseModel):
    updates: dict


@admin_router.put("/api/admin/settings")
async def put_phone_settings(body: SettingsIn, user: dict = Depends(require_admin)) -> dict:
    try:
        async with pool().acquire() as conn:
            eff = await phone_settings.put(conn, body.updates, user.get("email"))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "settings": eff}


# ---------------------------------------------------------------------------
# Numbers: inventory, config, search, buy, release, balance
# ---------------------------------------------------------------------------

@admin_router.get("/api/admin/numbers")
async def list_numbers(user: dict = Depends(require_admin)) -> dict:
    """Full inventory straight from Twilio (not the cached picker list), merged
    with CRM-side notes and per-agent caller-ID assignments."""
    _require_rest()
    try:
        out = await tw._rest("GET", "/IncomingPhoneNumbers.json", {"PageSize": 400})
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    numbers = []
    async with pool().acquire() as conn:
        meta = {r["sid"]: r["notes"] for r in await conn.fetch("SELECT sid, notes FROM crm.number_meta")}
        assigns = await conn.fetch(
            "SELECT email, caller_id FROM crm.agent_phone_prefs WHERE caller_id IS NOT NULL"
        )
    by_number: dict[str, list[str]] = {}
    for a in assigns:
        by_number.setdefault(tw.normalize_e164(a["caller_id"]), []).append(a["email"])
    inbound_url = None
    try:
        inbound_url = tw.public_url("/api/twilio/hooks/inbound")
    except tw.TwilioNotConfigured:
        pass
    for n in out.get("incoming_phone_numbers", []):
        e164 = n.get("phone_number")
        numbers.append({
            "sid": n.get("sid"),
            "phone_number": e164,
            "friendly_name": n.get("friendly_name"),
            "capabilities": n.get("capabilities") or {},
            "voice_url": n.get("voice_url"),
            "sms_url": n.get("sms_url"),
            "date_created": n.get("date_created"),
            "wired_to_crm": bool(inbound_url and n.get("voice_url") == inbound_url),
            "notes": meta.get(n.get("sid")),
            "assigned_agents": by_number.get(e164, []),
            "is_default_caller_id": e164 == tw.normalize_e164(get_settings().twilio_from or ""),
        })
    return {"numbers": numbers}


@admin_router.get("/api/admin/balance")
async def account_balance(user: dict = Depends(require_admin)) -> dict:
    _require_rest()
    try:
        out = await tw._rest("GET", "/Balance.json")
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    return {"balance": out.get("balance"), "currency": out.get("currency")}


class NumberPatch(BaseModel):
    friendly_name: str | None = None
    notes: str | None = None
    wire_to_crm: bool = False  # point the number's voice+SMS webhooks at the CRM


@admin_router.patch("/api/admin/numbers/{sid}")
async def patch_number(sid: str, body: NumberPatch, user: dict = Depends(require_admin)) -> dict:
    _require_rest()
    if not re.fullmatch(r"PN[a-zA-Z0-9]{32}", sid):
        raise HTTPException(400, "bad number sid")
    updates: dict = {}
    if body.friendly_name is not None:
        updates["FriendlyName"] = body.friendly_name.strip()[:64]
    if body.wire_to_crm:
        updates["VoiceUrl"] = tw.public_url("/api/twilio/hooks/inbound")
        updates["VoiceMethod"] = "POST"
        updates["SmsUrl"] = tw.public_url("/api/twilio/hooks/sms")
        updates["SmsMethod"] = "POST"
    if updates:
        try:
            await tw._rest("POST", f"/IncomingPhoneNumbers/{sid}.json", updates)
        except tw.TwilioError as e:
            raise HTTPException(502, str(e))
        tw._numbers_cache.clear()  # friendly names feed the caller-ID picker
    if body.notes is not None:
        async with pool().acquire() as conn:
            await conn.execute(
                "INSERT INTO crm.number_meta(sid, notes) VALUES($1,$2) "
                "ON CONFLICT (sid) DO UPDATE SET notes=EXCLUDED.notes, updated_at=now()",
                sid, body.notes.strip() or None,
            )
    return {"ok": True}


_TYPE_PATHS = {"local": "Local", "tollfree": "TollFree", "mobile": "Mobile"}


@admin_router.get("/api/admin/numbers/available")
async def search_available(
    area_code: str | None = None,
    contains: str | None = None,
    number_type: str = Query("local", pattern="^(local|tollfree|mobile)$"),
    voice: bool = True,
    sms: bool = True,
    mms: bool = False,
    fax: bool = False,
    user: dict = Depends(require_admin),
) -> dict:
    """Search Twilio's available-number inventory (searching is free; buying isn't).
    Capability params are required-if-true filters; false means "don't care"."""
    _require_rest()
    path = f"/AvailablePhoneNumbers/US/{_TYPE_PATHS[number_type]}.json"
    params: dict = {"PageSize": 30}
    for flag, key in ((voice, "VoiceEnabled"), (sms, "SmsEnabled"),
                      (mms, "MmsEnabled"), (fax, "FaxEnabled")):
        if flag:
            params[key] = "true"
    if area_code and area_code.strip():
        if not re.fullmatch(r"\d{3}", area_code.strip()):
            raise HTTPException(400, "area code must be 3 digits")
        params["AreaCode"] = area_code.strip()
    if contains and contains.strip():
        params["Contains"] = re.sub(r"[^0-9A-Za-z*]", "", contains.strip())[:10]
    try:
        out = await tw._rest("GET", path, params)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    return {"numbers": [
        {
            "phone_number": n.get("phone_number"),
            "friendly_name": n.get("friendly_name"),
            "locality": n.get("locality"),
            "region": n.get("region"),
            "capabilities": n.get("capabilities") or {},
        }
        for n in out.get("available_phone_numbers", [])
    ], "price_note": "$1.15/mo per local number (Twilio US list price)"}


class BuyIn(BaseModel):
    phone_number: str
    friendly_name: str | None = None
    # from the search result row — Twilio drops locality once a number is owned,
    # so this is the only moment the CRM can capture it
    locality: str | None = None
    region: str | None = None


@admin_router.post("/api/admin/numbers/buy")
async def buy_number(body: BuyIn, user: dict = Depends(require_admin)) -> dict:
    """PURCHASE a number (recurring Twilio charge) and wire its webhooks to the CRM.
    Only ever runs from an explicit admin action in the /admin UI."""
    _require_rest()
    e164 = tw.normalize_e164(body.phone_number)
    if not re.fullmatch(r"\+1\d{10}", e164):
        raise HTTPException(400, "expected a US E.164 number")
    payload: dict = {"PhoneNumber": e164}
    if body.friendly_name:
        payload["FriendlyName"] = body.friendly_name.strip()[:64]
    try:
        payload["VoiceUrl"] = tw.public_url("/api/twilio/hooks/inbound")
        payload["VoiceMethod"] = "POST"
        payload["SmsUrl"] = tw.public_url("/api/twilio/hooks/sms")
        payload["SmsMethod"] = "POST"
    except tw.TwilioNotConfigured:
        pass  # buy anyway; wire the webhooks once a public base exists
    try:
        out = await tw._rest("POST", "/IncomingPhoneNumbers.json", payload)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    tw._numbers_cache.clear()
    if out.get("sid") and (body.locality or body.region):
        async with pool().acquire() as conn:
            await conn.execute(
                "INSERT INTO crm.number_meta(sid, locality, region) VALUES($1,$2,$3) "
                "ON CONFLICT (sid) DO UPDATE SET locality=EXCLUDED.locality, "
                "region=EXCLUDED.region, updated_at=now()",
                out["sid"], (body.locality or "").strip()[:64] or None,
                (body.region or "").strip()[:32] or None,
            )
    return {"ok": True, "sid": out.get("sid"), "phone_number": out.get("phone_number"),
            "wired_to_crm": "VoiceUrl" in payload}


@admin_router.delete("/api/admin/numbers/{sid}")
async def release_number(sid: str, confirm: str = "", user: dict = Depends(require_admin)) -> dict:
    """RELEASE (permanently give up) a number. Irreversible — the UI makes the admin
    type the number to confirm, and that value must match the sid's number here."""
    _require_rest()
    if not re.fullmatch(r"PN[a-zA-Z0-9]{32}", sid):
        raise HTTPException(400, "bad number sid")
    try:
        current = await tw._rest("GET", f"/IncomingPhoneNumbers/{sid}.json")
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    if compliance.last10(confirm) != compliance.last10(current.get("phone_number") or ""):
        raise HTTPException(409, "confirmation number does not match — nothing released")
    try:
        await tw._rest("DELETE", f"/IncomingPhoneNumbers/{sid}.json")
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    tw._numbers_cache.clear()
    return {"ok": True, "released": current.get("phone_number")}


# ---------------------------------------------------------------------------
# Users & caller IDs
# ---------------------------------------------------------------------------

@admin_router.get("/api/admin/users")
async def list_users(user: dict = Depends(require_admin)) -> dict:
    async with pool().acquire() as conn:
        # FULL JOIN: Podio-roster members plus prefs-only users (added via the PUT
        # below without a Podio Team Members item) — the latter ring on inbound too.
        rows = await conn.fetch(
            """
            SELECT COALESCE(tm.name, p.email)  AS name,
                   COALESCE(tm.email, p.email) AS email,
                   p.caller_id, COALESCE(p.inbound_ring, true) AS inbound_ring
              FROM crm.team_members tm
              FULL OUTER JOIN crm.agent_phone_prefs p ON lower(p.email) = lower(tm.email)
             WHERE COALESCE(tm.email, p.email) IS NOT NULL AND COALESCE(tm.email, p.email) <> ''
             ORDER BY 1
            """
        )
    admins = admin_emails()
    return {"users": [
        {
            "name": r["name"], "email": r["email"],
            "identity": tw.identity_for_email(r["email"]),
            "caller_id": r["caller_id"], "inbound_ring": r["inbound_ring"],
            "is_admin": (r["email"] or "").lower() in admins,
        }
        for r in rows
    ]}


class UserPrefsIn(BaseModel):
    caller_id: str | None = None
    inbound_ring: bool | None = None


@admin_router.put("/api/admin/users/{email}")
async def put_user_prefs(email: str, body: UserPrefsIn, user: dict = Depends(require_admin)) -> dict:
    email = email.strip().lower()
    caller = None
    if body.caller_id:
        caller = tw.normalize_e164(body.caller_id)
        try:
            owned = {n["phone_number"] for n in await tw.incoming_numbers()}
        except tw.TwilioError:
            owned = set()
        if owned and caller not in owned:
            raise HTTPException(400, f"{caller} is not a number this account owns")
    async with pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO crm.agent_phone_prefs(email, caller_id, inbound_ring)
            VALUES ($1, $2, COALESCE($3, true))
            ON CONFLICT (email) DO UPDATE SET
                caller_id    = CASE WHEN $4 THEN EXCLUDED.caller_id ELSE crm.agent_phone_prefs.caller_id END,
                inbound_ring = COALESCE($3, crm.agent_phone_prefs.inbound_ring),
                updated_at   = now()
            """,
            email, caller, body.inbound_ring, body.caller_id is not None,
        )
    return {"ok": True}


async def caller_id_for_email(email: str | None) -> str | None:
    """The agent's assigned outbound caller ID, if set (dialer config consumes this)."""
    if not email:
        return None
    try:
        async with pool().acquire() as conn:
            return await conn.fetchval(
                "SELECT caller_id FROM crm.agent_phone_prefs WHERE lower(email)=lower($1)", email
            )
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# DNC / suppression list
# ---------------------------------------------------------------------------

@admin_router.get("/api/admin/dnc")
async def list_dnc(
    q: str = "", limit: int = Query(50, le=200), offset: int = 0,
    user: dict = Depends(require_admin),
) -> dict:
    qn = re.sub(r"\D", "", q or "")
    async with pool().acquire() as conn:
        if qn:
            rows = await conn.fetch(
                "SELECT phone, reason, added_by, created_at FROM crm.suppression "
                "WHERE phone LIKE '%' || $1 || '%' ORDER BY created_at DESC LIMIT $2 OFFSET $3",
                qn, limit, offset,
            )
            total = await conn.fetchval(
                "SELECT count(*) FROM crm.suppression WHERE phone LIKE '%' || $1 || '%'", qn
            )
        else:
            rows = await conn.fetch(
                "SELECT phone, reason, added_by, created_at FROM crm.suppression "
                "ORDER BY created_at DESC LIMIT $1 OFFSET $2",
                limit, offset,
            )
            total = await conn.fetchval("SELECT count(*) FROM crm.suppression")
    return {"total": total, "entries": [dict(r) for r in rows]}


class DncIn(BaseModel):
    phone: str
    reason: str | None = None


@admin_router.post("/api/admin/dnc")
async def add_dnc(body: DncIn, user: dict = Depends(require_admin)) -> dict:
    p = compliance.last10(body.phone)
    if len(p) != 10:
        raise HTTPException(400, "need a 10-digit US number")
    async with pool().acquire() as conn:
        await compliance.add_suppression(
            conn, body.phone, body.reason or "Added via admin", user.get("email")
        )
    return {"ok": True, "phone": p}


@admin_router.delete("/api/admin/dnc/{phone}")
async def remove_dnc(phone: str, user: dict = Depends(require_admin)) -> dict:
    """Removing a suppression re-enables calls AND texts to the number — the UI warns.
    STOP-sourced entries should generally stay."""
    p = compliance.last10(phone)
    async with pool().acquire() as conn:
        n = await conn.execute("DELETE FROM crm.suppression WHERE phone=$1", p)
    if n.endswith("0"):
        raise HTTPException(404, "not on the list")
    return {"ok": True}


# ---------------------------------------------------------------------------
# SMS templates (first-party — crm.sms_templates)
# ---------------------------------------------------------------------------

@admin_router.get("/api/admin/sms-templates")
async def admin_list_templates(user: dict = Depends(require_admin)) -> dict:
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, name, body, enabled, created_at, updated_at FROM crm.sms_templates ORDER BY name"
        )
    return {"templates": [dict(r) for r in rows]}


class TemplateIn(BaseModel):
    name: str
    body: str
    enabled: bool = True


@admin_router.post("/api/admin/sms-templates")
async def create_template(body: TemplateIn, user: dict = Depends(require_admin)) -> dict:
    if not body.name.strip() or not body.body.strip():
        raise HTTPException(400, "name and body are required")
    async with pool().acquire() as conn:
        try:
            row = await conn.fetchrow(
                "INSERT INTO crm.sms_templates(name, body, enabled) VALUES($1,$2,$3) RETURNING id",
                body.name.strip(), body.body.strip(), body.enabled,
            )
        except Exception as e:  # noqa: BLE001 — unique name
            raise HTTPException(409, f"could not create: {str(e)[:120]}")
    return {"ok": True, "id": row["id"]}


@admin_router.put("/api/admin/sms-templates/{tid}")
async def update_template(tid: int, body: TemplateIn, user: dict = Depends(require_admin)) -> dict:
    async with pool().acquire() as conn:
        n = await conn.execute(
            "UPDATE crm.sms_templates SET name=$2, body=$3, enabled=$4, updated_at=now() WHERE id=$1",
            tid, body.name.strip(), body.body.strip(), body.enabled,
        )
    if n.endswith("0"):
        raise HTTPException(404, "no such template")
    return {"ok": True}


@admin_router.delete("/api/admin/sms-templates/{tid}")
async def delete_template(tid: int, user: dict = Depends(require_admin)) -> dict:
    async with pool().acquire() as conn:
        n = await conn.execute("DELETE FROM crm.sms_templates WHERE id=$1", tid)
    if n.endswith("0"):
        raise HTTPException(404, "no such template")
    return {"ok": True}


# Team-level template management (the Set Strategy page's inline editor).
# Templates are shared team assets exactly like VM drop clips (/api/vm/recordings),
# so any signed-in agent may manage them — deliberate opening 2026-07-11. Compliance
# is unaffected: the STOP footer + suppression gates run at SEND time, not here.
# The /api/admin/sms-templates routes stay for the /admin page; these delegate.

@agent_router.get("/api/sms/templates/manage")
async def team_list_templates() -> dict:
    return await admin_list_templates(user={})


@agent_router.post("/api/sms/templates")
async def team_create_template(body: TemplateIn) -> dict:
    return await create_template(body, user={})


@agent_router.put("/api/sms/templates/{tid}")
async def team_update_template(tid: int, body: TemplateIn) -> dict:
    return await update_template(tid, body, user={})


@agent_router.delete("/api/sms/templates/{tid}")
async def team_delete_template(tid: int) -> dict:
    return await delete_template(tid, user={})


# ---------------------------------------------------------------------------
# Inbox: unified SMS threads + voicemail read-state (agent-facing)
# ---------------------------------------------------------------------------

_P10 = r"right(regexp_replace(%s, '\D', '', 'g'), 10)"


async def _visible_numbers(conn, user: dict | None) -> list[str] | None:
    """Mailbox scope for this user: the E.164 numbers whose traffic they may see.

    None  = unrestricted — admins (CRM_ADMIN_EMAILS) see the whole company inbox.
    []    = nothing assigned — a non-admin with no numbers sees an empty inbox.
    Scope = numbers assigned to them directly (kind='agent', target=email) plus
    their department's numbers (kind='department', department from team_members).
    Legacy rows whose receiving number was never recorded stay admin-only."""
    if is_admin(user):
        return None
    email = str((user or {}).get("email") or "").strip().lower()
    if not email:
        return []
    rows = await conn.fetch(
        """
        SELECT phone_number FROM crm.number_assignments
         WHERE (kind = 'agent' AND lower(target) = $1)
            OR (kind = 'department' AND lower(target) IN (
                  SELECT lower(department) FROM crm.team_members
                   WHERE lower(COALESCE(email, '')) = $1 AND COALESCE(department, '') <> ''))
        """,
        email,
    )
    return [r["phone_number"] for r in rows]


def _last10s(numbers: list[str]) -> list[str]:
    return [t for t in (compliance.last10(n) for n in numbers) if len(t) == 10]


@agent_router.get("/api/inbox/threads")
async def inbox_threads(
    limit: int = Query(50, le=100), offset: int = 0,
    crm_session: str | None = Cookie(default=None),
) -> dict:
    """SMS conversations grouped by counterpart number (last-10), newest first,
    with the linked seller lead when one of its phones matches. Admins see the
    whole company inbox; everyone else only threads on their assigned numbers."""
    async with pool().acquire() as conn:
        nums = await _visible_numbers(conn, auth.verify_jwt(crm_session))
        scoped = nums is not None
        if scoped and not nums:
            return {"threads": [], "scope": {"numbers": []}}
        # our-number filter: inbound = the CRM number texted, outbound = the sender
        in_f = f"AND {_P10 % 'to_phone'} = ANY($3::text[])" if scoped else ""
        out_f = f"AND {_P10 % 'from_phone'} = ANY($3::text[])" if scoped else ""
        args: list = [limit, offset] + ([_last10s(nums)] if scoped else [])
        rows = await conn.fetch(
            f"""
            WITH msgs AS (
                SELECT {_P10 % 'from_phone'} AS p10, from_phone AS raw, body,
                       received_at AS at, 'in' AS dir, read_at
                  FROM crm.inbound_sms
                 WHERE from_phone IS NOT NULL AND from_phone <> '' {in_f}
                UNION ALL
                SELECT {_P10 % 'to_phone'}, to_phone, body, created_at, 'out', created_at
                  FROM crm.outbound_sms
                 WHERE to_phone IS NOT NULL {out_f}
            )
            SELECT p10,
                   (array_agg(raw ORDER BY at DESC))[1]  AS phone,
                   (array_agg(body ORDER BY at DESC))[1] AS last_body,
                   (array_agg(dir ORDER BY at DESC))[1]  AS last_dir,
                   max(at)                               AS last_at,
                   count(*)                              AS total,
                   count(*) FILTER (WHERE dir='in' AND read_at IS NULL) AS unread
              FROM msgs
             WHERE length(p10) = 10
             GROUP BY p10
             ORDER BY last_at DESC
             LIMIT $1 OFFSET $2
            """,
            *args,
        )
        p10s = [r["p10"] for r in rows]
        leads: dict[str, dict] = {}
        if p10s:
            lead_rows = await conn.fetch(
                f"""
                SELECT DISTINCT ON (p10) p10, podio_item_id, title FROM (
                    SELECT {_P10 % "(v->>'value')"} AS p10, i.podio_item_id, i.title
                      FROM crm.items i, jsonb_array_elements(i.slim->'phone-numbers') v
                     WHERE NOT i.deleted AND jsonb_typeof(i.slim->'phone-numbers') = 'array'
                ) m WHERE p10 = ANY($1::text[])
                """,
                p10s,
            )
            leads = {r["p10"]: {"podio_item_id": r["podio_item_id"], "title": r["title"]} for r in lead_rows}
    return {"threads": [
        {
            "phone10": r["p10"], "phone": r["phone"], "last_body": r["last_body"],
            "last_dir": r["last_dir"], "last_at": r["last_at"],
            "total": r["total"], "unread": r["unread"], "lead": leads.get(r["p10"]),
        }
        for r in rows
    ], "scope": {"numbers": nums} if scoped else None}


@agent_router.get("/api/inbox/threads/{phone}")
async def inbox_thread(
    phone: str, limit: int = Query(200, le=500),
    crm_session: str | None = Cookie(default=None),
) -> dict:
    p10 = compliance.last10(phone)
    if len(p10) != 10:
        raise HTTPException(400, "need a 10-digit number")
    async with pool().acquire() as conn:
        nums = await _visible_numbers(conn, auth.verify_jwt(crm_session))
        scoped = nums is not None
        if scoped and not nums:
            raise HTTPException(403, "no numbers are assigned to you")
        in_f = f"AND {_P10 % 'to_phone'} = ANY($3::text[])" if scoped else ""
        out_f = f"AND {_P10 % 'from_phone'} = ANY($3::text[])" if scoped else ""
        args: list = [p10, limit] + ([_last10s(nums)] if scoped else [])
        rows = await conn.fetch(
            f"""
            SELECT * FROM (
                SELECT id, 'in' AS dir, from_phone AS other, body, received_at AS at,
                       NULL AS status, NULL AS agent, read_at
                  FROM crm.inbound_sms WHERE {_P10 % 'from_phone'} = $1 {in_f}
                UNION ALL
                SELECT id, 'out', to_phone, body, created_at, status, agent, created_at
                  FROM crm.outbound_sms WHERE {_P10 % 'to_phone'} = $1 {out_f}
            ) t ORDER BY at ASC LIMIT $2
            """,
            *args,
        )
        supp = await compliance.is_suppressed(conn, [p10])
    return {
        "phone10": p10,
        "suppressed": supp,
        "messages": [dict(r) for r in rows],
    }


class ReplyIn(BaseModel):
    message: str


@agent_router.post("/api/inbox/threads/{phone}/reply")
async def inbox_reply(
    phone: str, body: ReplyIn, crm_session: str | None = Cookie(default=None)
) -> dict:
    """Reply inside a thread — same hard gates as every outbound SMS path. The
    reply goes out from the CRM number the counterpart last texted (falling back
    to the sender's first assigned number / TWILIO_FROM), so conversations stay
    on one number. Non-admins may only reply in threads on their numbers."""
    user = auth.verify_jwt(crm_session)
    agent = (user or {}).get("name")
    if not body.message.strip():
        raise HTTPException(400, "empty message")
    if compliance.test_blocked(phone):
        raise HTTPException(409, "test mode: only allowlisted test numbers may be contacted")
    p10 = compliance.last10(phone)
    async with pool().acquire() as conn:
        supp = {p10} if await compliance.is_suppressed(conn, [phone]) else set()
        cfg = await phone_settings.get_cached(conn)
        nums = await _visible_numbers(conn, user)
        scoped = nums is not None
        if scoped and not nums:
            raise HTTPException(403, "no numbers are assigned to you")
        vis_f = f"AND {_P10 % 'to_phone'} = ANY($2::text[])" if scoped else ""
        vis_args = [_last10s(nums)] if scoped else []
        thread_from = await conn.fetchval(
            f"SELECT to_phone FROM crm.inbound_sms "
            f"WHERE {_P10 % 'from_phone'} = $1 AND to_phone IS NOT NULL {vis_f} "
            f"ORDER BY received_at DESC LIMIT 1",
            p10, *vis_args,
        )
        if scoped and not thread_from:
            # never texted one of their numbers — this thread isn't theirs to answer
            raise HTTPException(403, "this conversation is not on your numbers")
    verdict = compliance.evaluate([phone], None, supp)
    if not verdict["callable"]:
        raise HTTPException(409, f"Blocked by compliance gate: {', '.join(verdict['reasons'])}")
    msg = body.message.strip()
    if cfg.get("sms_stop_footer", True) and STOP_FOOTER.strip().lower() not in msg.lower():
        msg += STOP_FOOTER
    reply_from = thread_from or (nums[0] if scoped else None)
    try:
        res = await telephony.send_sms(phone, msg, agent=agent, from_=reply_from)
    except telephony.TelephonyError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "result": res}


class ReadIn(BaseModel):
    phone: str


@agent_router.post("/api/inbox/read")
async def inbox_mark_read(body: ReadIn, crm_session: str | None = Cookie(default=None)) -> dict:
    p10 = compliance.last10(body.phone)
    async with pool().acquire() as conn:
        nums = await _visible_numbers(conn, auth.verify_jwt(crm_session))
        vis_f = f"AND {_P10 % 'to_phone'} = ANY($2::text[])" if nums is not None else ""
        vis_args = [_last10s(nums)] if nums is not None else []
        await conn.execute(
            f"UPDATE crm.inbound_sms SET read_at = now() "
            f"WHERE read_at IS NULL AND {_P10 % 'from_phone'} = $1 {vis_f}",
            p10, *vis_args,
        )
    return {"ok": True}


@agent_router.get("/api/inbox/voicemails")
async def inbox_voicemails(
    limit: int = Query(50, le=200), unread_only: bool = False,
    crm_session: str | None = Cookie(default=None),
) -> dict:
    async with pool().acquire() as conn:
        nums = await _visible_numbers(conn, auth.verify_jwt(crm_session))
        scoped = nums is not None
        if scoped and not nums:
            return {"voicemails": [], "unread": 0}
        conds = (["read_at IS NULL"] if unread_only else []) + (
            [f"{_P10 % 'to_phone'} = ANY($2::text[])"] if scoped else [])
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        vis_args = [_last10s(nums)] if scoped else []
        rows = await conn.fetch(
            f"""
            SELECT id, call_sid, from_phone, to_phone, recording_url, duration_secs,
                   transcription, created_at, read_at, read_by
              FROM crm.inbound_voicemails {where}
             ORDER BY created_at DESC LIMIT $1
            """,
            limit, *vis_args,
        )
        vis_f = f"AND {_P10 % 'to_phone'} = ANY($1::text[])" if scoped else ""
        unread = await conn.fetchval(
            f"SELECT count(*) FROM crm.inbound_voicemails WHERE read_at IS NULL {vis_f}",
            *vis_args,
        )
    return {"voicemails": [dict(r) for r in rows], "unread": unread}


async def _visible_voicemail(conn, vid: int, user: dict | None) -> dict | None:
    """The voicemail row, or None when it's outside the user's mailbox scope."""
    row = await conn.fetchrow(
        "SELECT id, to_phone, recording_url FROM crm.inbound_voicemails WHERE id=$1", vid)
    if not row:
        return None
    nums = await _visible_numbers(conn, user)
    if nums is None:
        return dict(row)
    if compliance.last10(row["to_phone"] or "") in _last10s(nums):
        return dict(row)
    return None


@agent_router.get("/api/inbox/voicemails/{vid}/audio")
async def voicemail_audio(vid: int, crm_session: str | None = Cookie(default=None)):
    """Stream a voicemail recording through the CRM (Twilio recording URLs need
    account auth — the browser has the CRM cookie, not Twilio creds)."""
    import httpx
    from fastapi.responses import Response as RawResponse

    async with pool().acquire() as conn:
        vm = await _visible_voicemail(conn, vid, auth.verify_jwt(crm_session))
    url = (vm or {}).get("recording_url")
    if not url:
        raise HTTPException(404, "no recording")
    _require_rest()
    async with httpx.AsyncClient(timeout=30.0, auth=tw._auth()) as client:
        r = await client.get(url + ".mp3", follow_redirects=True)
    if r.status_code >= 400:
        raise HTTPException(502, f"recording fetch failed ({r.status_code})")
    return RawResponse(content=r.content, media_type="audio/mpeg")


@agent_router.post("/api/inbox/voicemails/{vid}/read")
async def voicemail_mark_read(vid: int, crm_session: str | None = Cookie(default=None)) -> dict:
    user = auth.verify_jwt(crm_session)
    async with pool().acquire() as conn:
        if not await _visible_voicemail(conn, vid, user):
            raise HTTPException(404, "no such voicemail")
        n = await conn.execute(
            "UPDATE crm.inbound_voicemails SET read_at=now(), read_by=$2 WHERE id=$1",
            vid, (user or {}).get("name"),
        )
    if n.endswith("0"):
        raise HTTPException(404, "no such voicemail")
    return {"ok": True}


@agent_router.get("/api/inbox/unread")
async def inbox_unread(crm_session: str | None = Cookie(default=None)) -> dict:
    """Badge counts for the sidebar (threads with unread inbound + unheard VMs),
    scoped exactly like the inbox so the badge never counts invisible traffic."""
    async with pool().acquire() as conn:
        nums = await _visible_numbers(conn, auth.verify_jwt(crm_session))
        scoped = nums is not None
        if scoped and not nums:
            return {"sms_threads": 0, "voicemails": 0}
        vis_f = f"AND {_P10 % 'to_phone'} = ANY($1::text[])" if scoped else ""
        vis_args = [_last10s(nums)] if scoped else []
        sms = await conn.fetchval(
            "SELECT count(DISTINCT " + (_P10 % "from_phone") + ") FROM crm.inbound_sms "
            f"WHERE read_at IS NULL AND from_phone IS NOT NULL {vis_f}",
            *vis_args,
        )
        vms = await conn.fetchval(
            f"SELECT count(*) FROM crm.inbound_voicemails WHERE read_at IS NULL {vis_f}",
            *vis_args,
        )
    return {"sms_threads": sms or 0, "voicemails": vms or 0}


# ---------------------------------------------------------------------------
# Live monitoring
# ---------------------------------------------------------------------------

@agent_router.get("/api/monitor/live")
async def monitor_live(crm_session: str | None = Cookie(default=None)) -> dict:
    """Every live call the CRM knows about: manual conference calls + inbound rings
    (from the registry) and power-dialer sessions (from the PD engine)."""
    user = auth.verify_jwt(crm_session) or {}
    calls = live_calls.snapshot()
    for sess in twilio_dialer.all_sessions():
        if sess.state not in ("running", "waiting_agent"):
            continue
        snap = twilio_dialer.snapshot(sess)
        for leg in snap["legs"]:
            if leg["phase"] in ("bridged", "answered", "ringing", "dialing", "vm_dropping"):
                calls.append({
                    "key": f"pd-{sess.id}-{leg['call_sid']}",
                    "kind": "pd",
                    "conference": snap["conference"],
                    "agent": sess.agent_identity,
                    "agent_call_sid": sess.agent_call_sid,
                    "lead_call_sid": leg["call_sid"],
                    "lead_phone": leg["phone"],
                    "lead_name": leg["name"],
                    "podio_item_id": None,
                    "direction": "outbound",
                    "caller_id": snap["caller_id"],
                    "status": "live" if leg["phase"] == "bridged" else leg["phase"],
                    "secs": leg["secs"],
                    "coachable": leg["phase"] == "bridged",
                })
    return {"calls": calls, "can_coach": is_admin(user)}


class CoachIn(BaseModel):
    conference: str
    role: str  # listen | whisper | barge
    coach_call_sid: str | None = None  # the agent leg a whisper speaks to


@agent_router.post("/api/monitor/coach")
async def monitor_coach(body: CoachIn, user: dict = Depends(require_admin)) -> dict:
    """Mint CRM-signed Device.connect() params for a coach leg. Admin-only: the voice
    webhook re-verifies the signature, so a non-admin can't forge the params."""
    if body.role not in ("listen", "whisper", "barge"):
        raise HTTPException(400, "role must be listen, whisper or barge")
    if not re.fullmatch(r"(call|pd)-[A-Za-z0-9-]+", body.conference):
        raise HTTPException(400, "bad conference name")
    if body.role == "whisper" and not body.coach_call_sid:
        raise HTTPException(400, "whisper needs the agent leg's call sid")
    signed = tw.sign_query("coach", {
        "Conf": body.conference,
        "Role": body.role,
        "Coach": body.coach_call_sid or "",
    })
    params = dict(parse_qsl(signed.split("?", 1)[1], keep_blank_values=True))
    params["Mode"] = "coach"
    return {"ok": True, "connect_params": params}
