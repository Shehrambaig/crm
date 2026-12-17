"""Advanced Twilio number management — the /admin Numbers Hub backend.

Layers on top of the basic inventory CRUD in phone_admin.py:

  * GET  /api/admin/numbers/overview          — inventory merged with E911 + geo,
        assignment, cached Trust Hub/A2P status and trailing-30-day cost
  * GET  /api/admin/numbers/telemetry         — per-number voice + messaging health
        computed from the CRM's own call/SMS logs (zero Twilio calls)
  * GET  /api/admin/numbers/{sid}/insights    — one number's drill-down: daily
        activity/cost series, SMS error-code breakdown, recent calls
  * GET  /api/admin/numbers/targets           — assignable agents / departments /
        previously used campaign labels
  * PUT  /api/admin/numbers/{sid}/assignment  — route to agent / department / campaign
  * PUT  /api/admin/numbers/{sid}/spam-flag   — manual "carrier-flagged" marker
        (Twilio has no per-number spam-score API; we don't fake one)
  * POST /api/admin/numbers/trust/refresh     — re-pull Trust Hub + A2P registrations
  * POST /api/admin/numbers/costs/sync        — re-walk recent call/message prices

Routing stays CRM-owned: an assignment is a routing-map row consulted by the
inbound webhook (twilio_routes.hooks_inbound); it never re-points a number's
webhooks anywhere. Everything here is read-only toward Twilio (Trust Hub, A2P,
Pricing and usage-record GETs are free API calls) — nothing buys, releases or
dials. main.py runs sync_costs()/refresh_trust_cache() on a slow background loop;
the POST endpoints exist for the UI's explicit "refresh now" buttons.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import date, timedelta
from email.utils import parsedate_to_datetime

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app import twilio_telephony as tw
from app.config import get_settings
from app.db import pool
from app.phone_admin import _require_rest, require_admin

router = APIRouter()
log = logging.getLogger("crm.number_admin")

_P10 = r"right(regexp_replace(%s, '\D', '', 'g'), 10)"
_SID_RE = r"PN[a-zA-Z0-9]{32}"


def p10(phone: str | None) -> str:
    return re.sub(r"\D", "", phone or "")[-10:]


# ---------------------------------------------------------------------------
# Geo fallback: NPA (area code) -> state. Twilio's owned-number resource drops
# locality/region after purchase (only the available-number search has them), so
# newly bought numbers persist theirs into crm.number_meta and older ones fall
# back to this static NANPA map (state-level only).
# ---------------------------------------------------------------------------

_AC_STATE_GROUPS = {
    "AL": "205 251 256 334 659 938", "AK": "907", "AZ": "480 520 602 623 928",
    "AR": "479 501 870",
    "CA": "209 213 279 310 323 341 350 408 415 424 442 510 530 559 562 619 626 628 "
          "650 657 661 669 707 714 747 760 805 818 820 831 840 858 909 916 925 949 951",
    "CO": "303 719 720 970 983", "CT": "203 475 860 959", "DE": "302", "DC": "202 771",
    "FL": "239 305 321 352 386 407 448 561 656 689 727 754 772 786 813 850 863 904 941 954",
    "GA": "229 404 470 478 678 706 762 770 912 943", "HI": "808", "ID": "208 986",
    "IL": "217 224 309 312 331 447 464 618 630 708 730 773 779 815 847 872",
    "IN": "219 260 317 463 574 765 812 930", "IA": "319 515 563 641 712",
    "KS": "316 620 785 913", "KY": "270 364 502 606 859", "LA": "225 318 337 504 985",
    "ME": "207", "MD": "240 301 410 443 667",
    "MA": "339 351 413 508 617 774 781 857 978",
    "MI": "231 248 269 313 517 586 616 679 734 810 906 947 989",
    "MN": "218 320 507 612 651 763 952", "MS": "228 601 662 769",
    "MO": "314 417 557 573 636 660 816 975", "MT": "406", "NE": "308 402 531",
    "NV": "702 725 775", "NH": "603",
    "NJ": "201 551 609 640 732 848 856 862 908 973", "NM": "505 575",
    "NY": "212 315 332 347 363 516 518 585 607 631 646 680 716 718 838 845 914 917 929 934",
    "NC": "252 336 704 743 828 910 919 980 984", "ND": "701",
    "OH": "216 220 234 283 326 330 380 419 440 513 567 614 740 937",
    "OK": "405 539 572 580 918", "OR": "458 503 541 971",
    "PA": "215 223 267 272 412 445 484 570 582 610 717 724 814 835 878", "RI": "401",
    "SC": "803 839 843 854 864", "SD": "605",
    "TN": "423 615 629 731 865 901 931",
    "TX": "210 214 254 281 325 346 361 409 430 432 469 512 682 713 726 737 806 817 "
          "830 903 915 936 940 945 956 972 979",
    "UT": "385 435 801", "VT": "802", "VA": "276 434 540 571 703 757 804 826 948",
    "WA": "206 253 360 425 509 564", "WV": "304 681",
    "WI": "262 274 414 534 608 715 920", "WY": "307",
}
AC_STATE = {ac: st for st, acs in _AC_STATE_GROUPS.items() for ac in acs.split()}
TOLLFREE_NPAS = {"800", "833", "844", "855", "866", "877", "888"}


def npa(e164: str | None) -> str:
    d = re.sub(r"\D", "", e164 or "")
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return d[:3]


def state_for(e164: str | None) -> str | None:
    return AC_STATE.get(npa(e164))


def number_type(e164: str | None) -> str:
    """Twilio Pricing API bucket for a US number."""
    return "toll free" if npa(e164) in TOLLFREE_NPAS else "local"


# ---------------------------------------------------------------------------
# Twilio REST helpers beyond twilio_telephony._rest (which is bound to the
# 2010 account subtree): absolute URLs, other hosts (trusthub/messaging/pricing),
# and list pagination.
# ---------------------------------------------------------------------------

async def _tw_get(url: str, params: dict | None = None) -> dict:
    async with httpx.AsyncClient(timeout=30.0, auth=tw._auth()) as client:
        r = await client.get(url, params=params or None)
    if r.status_code >= 400:
        where = url.split("twilio.com", 1)[-1][:80]
        raise tw.TwilioError(f"Twilio GET {where} -> {r.status_code}: {r.text[:200]}")
    return r.json() if r.content else {}


def _v1_list(resp: dict) -> list[dict]:
    """v1 list bodies are {<resource-plural>: [...], meta: {...}} with the key
    varying per API family (trusthub uses 'results') — take the first list."""
    for k, v in resp.items():
        if k != "meta" and isinstance(v, list):
            return v
    return []


async def _walk_2010(path: str, params: dict, list_key: str, max_pages: int = 60) -> list[dict]:
    """Page through a 2010-API list (Calls/Messages). Bounded: a runaway month of
    traffic gets truncated with a warning rather than hammering the API."""
    s = get_settings()
    out: list[dict] = []
    page = await _tw_get(
        f"{tw.API_BASE}/Accounts/{s.twilio_account_sid}{path}",
        {k: str(v) for k, v in params.items() if v is not None},
    )
    for _ in range(max_pages):
        out.extend(page.get(list_key) or [])
        nxt = page.get("next_page_uri")
        if not nxt:
            break
        page = await _tw_get("https://api.twilio.com" + nxt)
    else:
        log.warning("twilio %s walk truncated at %d pages", list_key, max_pages)
    return out


# ---------------------------------------------------------------------------
# Monthly lease pricing (Pricing API is free; prices change ~never — cache 24h)
# ---------------------------------------------------------------------------

_pricing_cache: dict = {"at": 0.0, "prices": {}}


async def monthly_prices() -> dict[str, float]:
    if _pricing_cache["prices"] and time.time() - _pricing_cache["at"] < 86400:
        return _pricing_cache["prices"]
    out = await _tw_get("https://pricing.twilio.com/v1/PhoneNumbers/Countries/US")
    prices: dict[str, float] = {}
    for p in out.get("phone_number_prices") or []:
        try:
            prices[str(p.get("number_type"))] = float(p.get("current_price"))
        except (TypeError, ValueError):
            continue
    if prices:
        _pricing_cache.update(at=time.time(), prices=prices)
    return prices


async def _owned_numbers() -> list[dict]:
    """Fresh full inventory (sid + e164 + everything) — the cached picker list in
    twilio_telephony strips fields the hub needs (E911, webhook URLs)."""
    out = await tw._rest("GET", "/IncomingPhoneNumbers.json", {"PageSize": 400})
    return out.get("incoming_phone_numbers", [])


# ---------------------------------------------------------------------------
# Overview: the hub table's single payload
# ---------------------------------------------------------------------------

@router.get("/api/admin/numbers/overview")
async def numbers_overview(user: dict = Depends(require_admin)) -> dict:
    _require_rest()
    try:
        incoming = await _owned_numbers()
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    try:
        prices = await monthly_prices()
    except tw.TwilioError:
        prices = {}
    inbound_url = None
    try:
        inbound_url = tw.public_url("/api/twilio/hooks/inbound")
    except tw.TwilioNotConfigured:
        pass

    async with pool().acquire() as conn:
        meta = {r["sid"]: r for r in await conn.fetch(
            "SELECT sid, notes, locality, region FROM crm.number_meta")}
        assigns = {r["phone_number"]: r for r in await conn.fetch(
            "SELECT phone_number, kind, target, assigned_by, updated_at FROM crm.number_assignments")}
        trust = {r["sid"]: r for r in await conn.fetch(
            "SELECT sid, shaken, cnam, voice_integrity, a2p_brand, a2p_campaign,"
            "       spam_flagged, checked_at FROM crm.number_trust")}
        caller_prefs = await conn.fetch(
            "SELECT email, caller_id FROM crm.agent_phone_prefs WHERE caller_id IS NOT NULL")
        costs = {r["phone_number"]: r for r in await conn.fetch(
            """
            SELECT phone_number,
                   SUM(voice_cost + sms_cost)   AS usage_30d,
                   SUM(calls_out + calls_in)    AS calls_30d,
                   SUM(sms_out + sms_in)        AS sms_30d,
                   SUM(voice_secs)              AS voice_secs_30d,
                   MAX(synced_at)               AS synced_at
              FROM crm.number_costs
             WHERE day > current_date - 30
             GROUP BY phone_number
            """)}

    callerid_users: dict[str, list[str]] = {}
    for r in caller_prefs:
        callerid_users.setdefault(tw.normalize_e164(r["caller_id"]), []).append(r["email"])

    numbers = []
    for n in incoming:
        e164 = n.get("phone_number")
        sid = n.get("sid")
        m = meta.get(sid)
        a = assigns.get(e164)
        t = trust.get(sid)
        c = costs.get(e164)
        numbers.append({
            "sid": sid,
            "phone_number": e164,
            "friendly_name": n.get("friendly_name"),
            "capabilities": n.get("capabilities") or {},
            "voice_url": n.get("voice_url"),
            "sms_url": n.get("sms_url"),
            "date_created": n.get("date_created"),
            "wired_to_crm": bool(inbound_url and n.get("voice_url") == inbound_url),
            "notes": m["notes"] if m else None,
            "locality": m["locality"] if m else None,
            "region": (m["region"] if m else None) or state_for(e164),
            "emergency_status": n.get("emergency_status"),
            "emergency_address_sid": n.get("emergency_address_sid"),
            "assigned_agents": callerid_users.get(e164, []),
            "is_default_caller_id": e164 == tw.normalize_e164(get_settings().twilio_from or ""),
            "assignment": {
                "kind": a["kind"], "target": a["target"],
                "assigned_by": a["assigned_by"], "updated_at": a["updated_at"],
            } if a else None,
            "trust": {
                "shaken": t["shaken"], "cnam": t["cnam"],
                "voice_integrity": t["voice_integrity"],
                "a2p_brand": t["a2p_brand"], "a2p_campaign": t["a2p_campaign"],
                "spam_flagged": t["spam_flagged"], "checked_at": t["checked_at"],
            } if t else None,
            "monthly_cost": prices.get(number_type(e164)),
            "usage_30d": float(c["usage_30d"]) if c else 0.0,
            "calls_30d": int(c["calls_30d"]) if c else 0,
            "sms_30d": int(c["sms_30d"]) if c else 0,
            "voice_secs_30d": int(c["voice_secs_30d"]) if c else 0,
            "costs_synced_at": c["synced_at"] if c else None,
        })
    return {"numbers": numbers}


# ---------------------------------------------------------------------------
# Telemetry: reputation/health computed from the CRM's own logs
# ---------------------------------------------------------------------------

def _blank_tele() -> dict:
    return {
        "dials": 0, "connected": 0, "human": 0, "screened": 0, "acd_secs": 0, "silent": 0,
        "inbound_calls": 0, "inbound_answered": 0,
        "sms_sent": 0, "sms_delivered": 0, "sms_failed": 0, "sms_filtered": 0,
        "sms_in": 0, "stops": 0,
    }


def finish_telemetry(tele: dict[str, dict]) -> dict[str, dict]:
    """Derive display rates from raw counts. Deliberately honest: answer_pct is the
    CONNECT rate (any pickup incl. voicemail); human_pct only exists once AMD has
    screened enough calls; there is no invented 0-100 'spam score'."""
    for t in tele.values():
        t["answer_pct"] = round(100 * t["connected"] / t["dials"]) if t["dials"] else None
        t["human_pct"] = round(100 * t["human"] / t["screened"]) if t["screened"] >= 5 else None
        t["silent_pct"] = round(100 * t["silent"] / t["connected"]) if t["connected"] else None
        t["delivered_pct"] = round(100 * t["sms_delivered"] / t["sms_sent"]) if t["sms_sent"] else None
        t["stop_pct"] = round(100 * t["stops"] / t["sms_sent"], 1) if t["sms_sent"] else None
    return tele


@router.get("/api/admin/numbers/telemetry")
async def numbers_telemetry(
    days: int = Query(30, ge=7, le=90), user: dict = Depends(require_admin)
) -> dict:
    async with pool().acquire() as conn:
        voice = await conn.fetch(
            f"""
            SELECT {_P10 % 'from_phone'} AS p10,
                   count(*)::int AS dials,
                   (count(*) FILTER (WHERE status='completed' AND COALESCE(duration_secs,0) > 0))::int AS connected,
                   (count(*) FILTER (WHERE answered_by = 'human'))::int AS human,
                   (count(*) FILTER (WHERE answered_by IS NOT NULL))::int AS screened,
                   COALESCE(round(avg(duration_secs) FILTER (WHERE status='completed' AND COALESCE(duration_secs,0) > 0)), 0)::int AS acd_secs,
                   (count(*) FILTER (WHERE status='completed' AND duration_secs BETWEEN 1 AND 5))::int AS silent
              FROM crm.call_logs
             WHERE created_at > now() - make_interval(days => $1)
               AND direction LIKE 'outbound%' AND COALESCE(from_phone,'') <> ''
             GROUP BY 1
            """, days)
        inbound = await conn.fetch(
            f"""
            SELECT {_P10 % 'to_phone'} AS p10, count(*)::int AS calls,
                   (count(*) FILTER (WHERE COALESCE(duration_secs,0) > 0))::int AS answered
              FROM crm.call_logs
             WHERE created_at > now() - make_interval(days => $1)
               AND direction = 'inbound' AND COALESCE(to_phone,'') <> ''
             GROUP BY 1
            """, days)
        sms = await conn.fetch(
            f"""
            SELECT {_P10 % 'from_phone'} AS p10, count(*)::int AS sent,
                   (count(*) FILTER (WHERE status = 'delivered'))::int AS delivered,
                   (count(*) FILTER (WHERE status IN ('undelivered','failed')))::int AS failed,
                   (count(*) FILTER (WHERE error_code = '30007'))::int AS filtered
              FROM crm.outbound_sms
             WHERE created_at > now() - make_interval(days => $1) AND COALESCE(from_phone,'') <> ''
             GROUP BY 1
            """, days)
        sms_in = await conn.fetch(
            f"""
            SELECT {_P10 % 'to_phone'} AS p10, count(*)::int AS received,
                   (count(*) FILTER (WHERE matched_stop))::int AS stops
              FROM crm.inbound_sms
             WHERE received_at > now() - make_interval(days => $1) AND COALESCE(to_phone,'') <> ''
             GROUP BY 1
            """, days)

    tele: dict[str, dict] = {}
    for r in voice:
        tele.setdefault(r["p10"], _blank_tele()).update(
            dials=r["dials"], connected=r["connected"], human=r["human"],
            screened=r["screened"], acd_secs=r["acd_secs"], silent=r["silent"])
    for r in inbound:
        tele.setdefault(r["p10"], _blank_tele()).update(
            inbound_calls=r["calls"], inbound_answered=r["answered"])
    for r in sms:
        tele.setdefault(r["p10"], _blank_tele()).update(
            sms_sent=r["sent"], sms_delivered=r["delivered"],
            sms_failed=r["failed"], sms_filtered=r["filtered"])
    for r in sms_in:
        tele.setdefault(r["p10"], _blank_tele()).update(sms_in=r["received"], stops=r["stops"])
    return {"days": days, "telemetry": finish_telemetry(tele)}


# ---------------------------------------------------------------------------
# Per-number drill-down
# ---------------------------------------------------------------------------

SMS_ERROR_LABELS = {
    "21610": "Recipient opted out (STOP)",
    "30003": "Handset unreachable / off",
    "30004": "Blocked by recipient",
    "30005": "Unknown destination number",
    "30006": "Landline or unreachable carrier",
    "30007": "Carrier filtered (spam)",
    "30008": "Unknown carrier error",
    "30034": "Number not on a registered A2P campaign",
}


@router.get("/api/admin/numbers/{sid}/insights")
async def number_insights(
    sid: str, days: int = Query(30, ge=7, le=90), user: dict = Depends(require_admin)
) -> dict:
    _require_rest()
    if not re.fullmatch(_SID_RE, sid):
        raise HTTPException(400, "bad number sid")
    try:
        current = await tw._rest("GET", f"/IncomingPhoneNumbers/{sid}.json")
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    e164 = current.get("phone_number") or ""
    ten = p10(e164)

    async with pool().acquire() as conn:
        series = await conn.fetch(
            """
            SELECT day, calls_out, calls_in, voice_secs, voice_cost, sms_out, sms_in, sms_cost
              FROM crm.number_costs
             WHERE phone_number = $1 AND day > current_date - $2::int
             ORDER BY day
            """, tw.normalize_e164(e164), days)
        errors = await conn.fetch(
            f"""
            SELECT error_code, count(*)::int AS n
              FROM crm.outbound_sms
             WHERE {_P10 % 'from_phone'} = $1 AND error_code IS NOT NULL
               AND created_at > now() - make_interval(days => $2)
             GROUP BY 1 ORDER BY 2 DESC LIMIT 12
            """, ten, days)
        recent = await conn.fetch(
            f"""
            SELECT direction, from_phone, to_phone, status, duration_secs, answered_by,
                   agent, created_at
              FROM crm.call_logs
             WHERE {_P10 % 'from_phone'} = $1 OR {_P10 % 'to_phone'} = $1
             ORDER BY created_at DESC LIMIT 12
            """, ten)

    return {
        "sid": sid,
        "phone_number": e164,
        "days": days,
        "series": [
            {
                "day": r["day"].isoformat(),
                "calls": r["calls_out"] + r["calls_in"],
                "sms": r["sms_out"] + r["sms_in"],
                "voice_secs": r["voice_secs"],
                "cost": float(r["voice_cost"]) + float(r["sms_cost"]),
            }
            for r in series
        ],
        "sms_errors": [
            {"code": r["error_code"], "label": SMS_ERROR_LABELS.get(r["error_code"], "Other carrier error"), "n": r["n"]}
            for r in errors
        ],
        "recent_calls": [dict(r) for r in recent],
    }


# ---------------------------------------------------------------------------
# Assignment (the CRM-owned routing map) + manual spam flag
# ---------------------------------------------------------------------------

@router.get("/api/admin/numbers/targets")
async def assignment_targets(user: dict = Depends(require_admin)) -> dict:
    async with pool().acquire() as conn:
        agents = await conn.fetch(
            """
            SELECT COALESCE(tm.name, p.email)  AS name,
                   COALESCE(tm.email, p.email) AS email,
                   tm.department
              FROM crm.team_members tm
              FULL OUTER JOIN crm.agent_phone_prefs p ON lower(p.email) = lower(tm.email)
             WHERE COALESCE(tm.email, p.email) IS NOT NULL AND COALESCE(tm.email, p.email) <> ''
             ORDER BY 1
            """)
        departments = await conn.fetch(
            "SELECT DISTINCT department FROM crm.team_members "
            "WHERE COALESCE(department,'') <> '' ORDER BY 1")
        campaigns = await conn.fetch(
            "SELECT DISTINCT target FROM crm.number_assignments WHERE kind='campaign' ORDER BY 1")
    return {
        "agents": [{"name": r["name"], "email": r["email"], "department": r["department"]} for r in agents],
        "departments": [r["department"] for r in departments],
        "campaigns": [r["target"] for r in campaigns],
    }


class AssignIn(BaseModel):
    kind: str  # agent | department | campaign | none
    target: str | None = None


@router.put("/api/admin/numbers/{sid}/assignment")
async def put_assignment(sid: str, body: AssignIn, user: dict = Depends(require_admin)) -> dict:
    _require_rest()
    if not re.fullmatch(_SID_RE, sid):
        raise HTTPException(400, "bad number sid")
    if body.kind not in ("agent", "department", "campaign", "none"):
        raise HTTPException(400, "kind must be agent, department, campaign or none")
    try:  # resolve the number server-side — also proves the sid is ours
        current = await tw._rest("GET", f"/IncomingPhoneNumbers/{sid}.json")
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
    e164 = tw.normalize_e164(current.get("phone_number") or "")

    async with pool().acquire() as conn:
        if body.kind == "none":
            await conn.execute("DELETE FROM crm.number_assignments WHERE phone_number=$1", e164)
            return {"ok": True, "phone_number": e164, "assignment": None}

        target = (body.target or "").strip()
        if not target:
            raise HTTPException(400, "target is required")
        if body.kind == "agent":
            target = target.lower()
            known = await conn.fetchval(
                """
                SELECT 1 FROM crm.team_members WHERE lower(email) = $1
                UNION SELECT 1 FROM crm.agent_phone_prefs WHERE lower(email) = $1
                """, target)
            if not known:
                raise HTTPException(400, f"{target} is not a known agent")
        elif body.kind == "department":
            known = await conn.fetchval(
                "SELECT department FROM crm.team_members WHERE lower(department) = lower($1) LIMIT 1",
                target)
            if not known:
                raise HTTPException(400, f"no team members in department {target!r}")
            target = known  # canonical casing
        else:  # campaign: a free-text label for now (per product decision 2026-07-11)
            target = target[:80]

        await conn.execute(
            """
            INSERT INTO crm.number_assignments(phone_number, sid, kind, target, assigned_by)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (phone_number) DO UPDATE SET
                sid = EXCLUDED.sid, kind = EXCLUDED.kind, target = EXCLUDED.target,
                assigned_by = EXCLUDED.assigned_by, updated_at = now()
            """, e164, sid, body.kind, target, user.get("email"))
    return {"ok": True, "phone_number": e164, "assignment": {"kind": body.kind, "target": target}}


class SpamFlagIn(BaseModel):
    flagged: bool


@router.put("/api/admin/numbers/{sid}/spam-flag")
async def put_spam_flag(sid: str, body: SpamFlagIn, user: dict = Depends(require_admin)) -> dict:
    if not re.fullmatch(_SID_RE, sid):
        raise HTTPException(400, "bad number sid")
    async with pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO crm.number_trust(sid, spam_flagged) VALUES ($1, $2)
            ON CONFLICT (sid) DO UPDATE SET spam_flagged = EXCLUDED.spam_flagged
            """, sid, body.flagged)
    return {"ok": True, "spam_flagged": body.flagged}


# ---------------------------------------------------------------------------
# Trust Hub + A2P status cache
# ---------------------------------------------------------------------------

def classify_trust_product(name: str | None) -> str | None:
    n = (name or "").lower()
    if "shaken" in n or "stir" in n:
        return "shaken"
    if "cnam" in n or "branded" in n:
        return "cnam"
    if "integrity" in n:
        return "voice_integrity"
    return None


async def refresh_trust_cache() -> dict:
    """Pull Trust Hub trust products + A2P brand/campaign registrations and cache
    them per number sid. All free GETs; failures per source are reported, not fatal."""
    _require_rest()
    owned = await _owned_numbers()
    errors: list[str] = []
    products: list[dict] = []
    by_sid: dict[str, dict] = {}

    try:
        tp = await _tw_get("https://trusthub.twilio.com/v1/TrustProducts", {"PageSize": 100})
        for prod in _v1_list(tp):
            kind = classify_trust_product(prod.get("friendly_name"))
            pns: list[str] = []
            try:
                cea = await _tw_get(
                    f"https://trusthub.twilio.com/v1/TrustProducts/{prod['sid']}/ChannelEndpointAssignments",
                    {"PageSize": 500})
                pns = [a.get("channel_endpoint_sid") for a in _v1_list(cea)
                       if a.get("channel_endpoint_sid", "").startswith("PN")]
            except tw.TwilioError as e:
                errors.append(str(e))
            products.append({
                "sid": prod.get("sid"), "name": prod.get("friendly_name"),
                "status": prod.get("status"), "kind": kind, "numbers": len(pns),
            })
            if kind:
                for pn in pns:
                    by_sid.setdefault(pn, {})[kind] = prod.get("status")
    except (tw.TwilioError, httpx.HTTPError) as e:
        errors.append(f"trusthub: {e}")

    a2p_brand = None
    try:
        br = await _tw_get("https://messaging.twilio.com/v1/a2p/BrandRegistrations", {"PageSize": 20})
        brands = _v1_list(br)
        if brands:
            a2p_brand = brands[0].get("status")
    except (tw.TwilioError, httpx.HTTPError) as e:
        errors.append(f"a2p brands: {e}")

    camp_by_pn: dict[str, str] = {}
    try:
        svcs = await _tw_get("https://messaging.twilio.com/v1/Services", {"PageSize": 50})
        for svc in _v1_list(svcs):
            try:
                comp = await _tw_get(
                    f"https://messaging.twilio.com/v1/Services/{svc['sid']}/Compliance/Usa2p")
                camps = _v1_list(comp)
            except tw.TwilioError:
                continue  # service without an A2P campaign
            status = camps[0].get("campaign_status") if camps else None
            if not status:
                continue
            try:
                nums = await _tw_get(
                    f"https://messaging.twilio.com/v1/Services/{svc['sid']}/PhoneNumbers",
                    {"PageSize": 400})
                for pn in _v1_list(nums):
                    if pn.get("sid"):
                        camp_by_pn[pn["sid"]] = status
            except tw.TwilioError as e:
                errors.append(str(e))
    except (tw.TwilioError, httpx.HTTPError) as e:
        errors.append(f"a2p campaigns: {e}")

    async with pool().acquire() as conn:
        for n in owned:
            sid, e164 = n.get("sid"), n.get("phone_number")
            t = by_sid.get(sid, {})
            await conn.execute(
                """
                INSERT INTO crm.number_trust(sid, phone_number, shaken, cnam, voice_integrity,
                                             a2p_brand, a2p_campaign, detail, checked_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8, now())
                ON CONFLICT (sid) DO UPDATE SET
                    phone_number = EXCLUDED.phone_number, shaken = EXCLUDED.shaken,
                    cnam = EXCLUDED.cnam, voice_integrity = EXCLUDED.voice_integrity,
                    a2p_brand = EXCLUDED.a2p_brand, a2p_campaign = EXCLUDED.a2p_campaign,
                    detail = EXCLUDED.detail, checked_at = now()
                """,
                sid, e164, t.get("shaken"), t.get("cnam"), t.get("voice_integrity"),
                a2p_brand, camp_by_pn.get(sid), {"products": products},
            )
    return {"ok": True, "checked": len(owned), "a2p_brand": a2p_brand,
            "products": products, "errors": errors}


@router.post("/api/admin/numbers/trust/refresh")
async def trust_refresh(user: dict = Depends(require_admin)) -> dict:
    try:
        return await refresh_trust_cache()
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))


# ---------------------------------------------------------------------------
# Per-number cost sync (Twilio call/message records carry their actual price)
# ---------------------------------------------------------------------------

def _price(v) -> float:
    try:
        return abs(float(v))
    except (TypeError, ValueError):
        return 0.0  # price is null while Twilio is still rating a fresh record


def _rec_day(rfc2822: str | None) -> str | None:
    try:
        return parsedate_to_datetime(rfc2822).date().isoformat()
    except (TypeError, ValueError):
        return None


def bucket_usage(owned_p10: dict[str, str], calls: list[dict], messages: list[dict]) -> dict[tuple[str, str], dict]:
    """Fold raw Twilio call/message records into (e164, iso-day) counter rows.
    Attribution: whichever end of the record is one of our numbers (browser-client
    legs have no number on their 'from' and land on the lead-side match instead)."""
    rows: dict[tuple[str, str], dict] = {}

    def slot(num: str, day: str) -> dict:
        return rows.setdefault((num, day), {
            "calls_out": 0, "calls_in": 0, "voice_secs": 0, "voice_cost": 0.0,
            "sms_out": 0, "sms_in": 0, "sms_cost": 0.0,
        })

    for c in calls:
        day = _rec_day(c.get("start_time"))
        if not day:
            continue
        frm, to = p10(c.get("from")), p10(c.get("to"))
        if frm in owned_p10:
            r = slot(owned_p10[frm], day)
            r["calls_out"] += 1
        elif to in owned_p10:
            r = slot(owned_p10[to], day)
            r["calls_in"] += 1
        else:
            continue
        r["voice_secs"] += int(c.get("duration") or 0)
        r["voice_cost"] += _price(c.get("price"))

    for m in messages:
        day = _rec_day(m.get("date_sent") or m.get("date_created"))
        if not day:
            continue
        frm, to = p10(m.get("from")), p10(m.get("to"))
        if frm in owned_p10:
            r = slot(owned_p10[frm], day)
            r["sms_out"] += 1
        elif to in owned_p10:
            r = slot(owned_p10[to], day)
            r["sms_in"] += 1
        else:
            continue
        r["sms_cost"] += _price(m.get("price"))
    return rows


async def sync_costs(days: int | None = None) -> dict:
    """Recompute crm.number_costs from `since` forward. Whole days are replaced, so
    re-running any window is idempotent; the default incremental window re-walks the
    last synced day minus 2 (records get priced/updated late)."""
    _require_rest()
    owned = await _owned_numbers()
    owned_p10 = {p10(n.get("phone_number")): tw.normalize_e164(n.get("phone_number"))
                 for n in owned if n.get("phone_number")}
    async with pool().acquire() as conn:
        last = await conn.fetchval("SELECT max(day) FROM crm.number_costs")
    if days:
        since = date.today() - timedelta(days=days)
    elif last:
        since = min(last - timedelta(days=2), date.today())
    else:
        since = date.today() - timedelta(days=30)

    calls = await _walk_2010("/Calls.json", {"StartTime>": since.isoformat(), "PageSize": 200}, "calls")
    messages = await _walk_2010("/Messages.json", {"DateSent>": since.isoformat(), "PageSize": 400}, "messages")
    rows = bucket_usage(owned_p10, calls, messages)

    async with pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM crm.number_costs WHERE day >= $1", since)
            await conn.executemany(
                """
                INSERT INTO crm.number_costs(phone_number, day, calls_out, calls_in,
                    voice_secs, voice_cost, sms_out, sms_in, sms_cost, synced_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, now())
                """,
                [
                    (num, date.fromisoformat(day), r["calls_out"], r["calls_in"], r["voice_secs"],
                     round(r["voice_cost"], 4), r["sms_out"], r["sms_in"], round(r["sms_cost"], 4))
                    for (num, day), r in rows.items()
                ],
            )
    log.info("number cost sync: since %s — %d calls, %d messages -> %d day-rows",
             since, len(calls), len(messages), len(rows))
    return {"ok": True, "since": since.isoformat(), "calls": len(calls),
            "messages": len(messages), "rows": len(rows)}


class CostSyncIn(BaseModel):
    days: int | None = None  # explicit backfill window; None = incremental


@router.post("/api/admin/numbers/costs/sync")
async def costs_sync(body: CostSyncIn | None = None, user: dict = Depends(require_admin)) -> dict:
    days = body.days if body else None
    if days is not None and not 1 <= days <= 90:
        raise HTTPException(400, "days must be 1-90")
    try:
        return await sync_costs(days)
    except tw.TwilioError as e:
        raise HTTPException(502, str(e))
