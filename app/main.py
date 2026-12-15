"""CRM API — the standalone FastAPI service for the dialer/agenda CRM.

Reads the CRM-owned read-model (crm.items on Neon), receives live Podio webhooks
(app/webhooks.py), and streams changes to the browser over SSE. Will also write
back to Podio + drive smrtPhone. First slice: the agent's daily Seller-Lead agenda
bucketed past-due / today / future.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import asyncpg
import httpx
from fastapi import (
    Cookie, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile,
    WebSocket, WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.voice_agent import routes as voice_agent_routes
from app import ai, auth, coach, compliance, crm_store, mirror, phone_admin, phone_settings, podio_comms, presence, reconcile, reports, slack, strategy, tasks, team, telephony, transcribe, twilio_routes, twilio_telephony, webhooks
from app import calendar as gcal

COOKIE = "crm_session"
from app.config import get_settings
from app.db import close_pool, init_pool, pool
from app.podio import service as podio_service
from app.podio_fields import _extract, index_fields, project_lead, strip_html
from app.realtime import broadcaster

# free-text fields on comms/inbound rows that can contain Podio HTML
_TEXT_FIELDS = ("transcription", "call_notes", "ai_notes", "text_message", "voicemail", "follow_up_notes")


def _clean(row: dict) -> dict:
    for f in _TEXT_FIELDS:
        if f in row and row[f]:
            row[f] = strip_html(row[f])
    return row

# Lead statuses that mean the deal is closed/dead/uncallable — excluded from the
# working agenda so it isn't buried under finished deals. Lowercased compare.
# (Derived from the live Seller Leads status distribution.)
CLOSED_STATUSES: set[str] = {
    "dead deal",
    "already sold",
    "closed",
    "contract signed",
    "duplicate lead",
    "dnc",
    "spam",
    "bad number",
    "lost deal - (set lost deal section)",
    "contract lost (pd unsuccessful - fu)",
    "refer to realtor - (set realtor section)",
}

# Agenda list reads the MATERIALIZED slim + follow_up columns — no 500-field blob
# expansion per row, so the query is a small indexed read.
LIST_COLS = "podio_item_id, app_item_id, title, status, link, podio_updated, slim, follow_up"

# List-view slim: measured 2026-07-02, two keys were ~85% of the agenda payload —
# 'acquisition-manager-2' ships full Podio app-reference blobs (~4KB/lead; the grid
# uses only item_id+title) and 'latest-conv-notes' full call notes (~2.8KB/lead; the
# grid shows a preview). Reducing them in SQL cut the 500-row response ~5-10x. The
# detail endpoints keep full slim; the stored column (and the @>-based manager
# filter) are untouched — this only reshapes the SELECT output.
LIST_SLIM = (
    "((slim - 'acquisition-manager-2' - 'latest-conv-notes')"
    " || (CASE WHEN jsonb_typeof(slim->'acquisition-manager-2') = 'array' THEN "
    "jsonb_build_object('acquisition-manager-2', (SELECT COALESCE(jsonb_agg("
    "jsonb_build_object('value', jsonb_build_object('item_id', e->'value'->'item_id', "
    "'title', e->'value'->'title'))), '[]'::jsonb) "
    "FROM jsonb_array_elements(slim->'acquisition-manager-2') e)) ELSE '{}'::jsonb END)"
    " || (CASE WHEN slim#>>'{latest-conv-notes,0,value}' IS NOT NULL THEN "
    "jsonb_build_object('latest-conv-notes', jsonb_build_array(jsonb_build_object("
    "'value', left(slim#>>'{latest-conv-notes,0,value}', 400)))) ELSE '{}'::jsonb END)"
    ") AS slim"
)
LIST_COLS_TRIMMED = LIST_COLS.replace("slim,", LIST_SLIM + ",")
# Detail query: a single row, so the full blob is fine.
DETAIL_COLS = "podio_item_id, app_item_id, title, status, link, podio_updated, fields_json"

# --- Outbound SMS policy (applies to every SMS path so the footer can't be bypassed) ---
SMS_DROP_CAP = 500           # max recipients per bulk drop (A2P-10DLC / DNC exposure)
SMS_DROP_DELAY = 0.4         # seconds between sends (throughput)
STOP_FOOTER = " Reply STOP to opt out."
# CTIA standard opt-out keywords (+ remove). Matched as standalone tokens anywhere in the
# message so "please stop", "stop texting me", "STOP." all opt out. Permissive by design:
# a false positive only costs a suppression, which is always legally safe.
STOP_WORDS = compliance.STOP_WORDS  # shared with the Twilio inbound-SMS hook


import logging

# uvicorn only configures ITS OWN loggers — without this, every crm.* log.info()
# (reconcile sweeps, webhook processing, mirror refreshes) is silently dropped,
# which is precisely how the June mirror-staleness incident went unnoticed.
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)

log = logging.getLogger("crm.main")


async def _mirror_refresh_loop(interval: int) -> None:
    """Periodically REFRESH the crm.*_mv mirrors (no Podio webhooks drive those tables).
    Self-healing: re-runs ensure_mirror each tick so a transient outage or a freshly
    created source table recovers without a restart. Never raises out of the loop."""
    while True:
        try:
            await asyncio.sleep(interval)
            async with pool().acquire() as conn:
                await mirror.ensure_mirror(conn)
                errs = await mirror.refresh_mirror(conn)
            mirror.set_ready(not errs)
            if errs:
                log.warning("mirror refresh had errors: %s", "; ".join(errs))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a refresh blip must not kill the loop
            mirror.set_ready(False)
            log.exception("mirror refresh loop tick failed")


async def _reconcile_loop(interval: int) -> None:
    """Freshness backstop: sweep changed Podio items into crm.items. First tick
    runs shortly after boot so a stale mirror (e.g. hooks were down) catches up
    immediately instead of waiting a full interval."""
    await asyncio.sleep(20)
    while True:
        try:
            await reconcile.sweep_all()
        except Exception:  # noqa: BLE001 - a failed sweep must not kill the loop
            log.exception("reconcile sweep failed")
        await asyncio.sleep(interval)


async def _hook_health_loop(interval: int) -> None:
    """Detect + heal Podio's documented webhook death modes (suspension, silent
    unverified reversion, permanent disable)."""
    await asyncio.sleep(60)
    while True:
        try:
            await reconcile.check_hooks()
        except Exception:  # noqa: BLE001
            log.exception("hook health check failed")
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_pool()
    async with pool().acquire() as conn:  # idempotent — keeps crm.* schema self-applying
        await conn.execute(crm_store.DDL)
    s = get_settings()
    refresh_task: asyncio.Task | None = None
    reconcile_task: asyncio.Task | None = None
    hook_task: asyncio.Task | None = None
    podio_creds = bool(s.podio_username or s.podio_transactions_app_token)
    if podio_creds and s.crm_reconcile_secs > 0:
        reconcile_task = asyncio.create_task(_reconcile_loop(s.crm_reconcile_secs))
    if podio_creds and s.crm_hook_health_secs > 0:
        hook_task = asyncio.create_task(_hook_health_loop(s.crm_hook_health_secs))
    if s.crm_mirror_enabled:
        # Build + warm the mirrors once on startup so reads hit the fast crm.*_mv path
        # immediately; fall back to public.* (MIRROR_READY stays False) if it can't.
        try:
            async with pool().acquire() as conn:
                await mirror.ensure_mirror(conn)
                errs = await mirror.refresh_mirror(conn)
            mirror.set_ready(not errs)
            if errs:
                log.warning("initial mirror refresh had errors (using public.* fallback): %s", "; ".join(errs))
            else:
                log.info("crm.*_mv mirrors ready")
        except Exception:  # noqa: BLE001 - degrade to live public.* reads, never block startup
            mirror.set_ready(False)
            log.exception("mirror setup failed; falling back to public.* live reads")
        refresh_task = asyncio.create_task(_mirror_refresh_loop(s.crm_mirror_refresh_secs))
    yield
    for t in (refresh_task, reconcile_task, hook_task):
        if t is not None:
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
    await podio_service.close_podio()
    await close_pool()


app = FastAPI(title="360 CRM API", version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # tighten to the web app origin before production
    allow_methods=["*"],
    allow_headers=["*"],
)
# The agenda's jsonb payload compresses ~10x — this covers the backend→browser hop
# (SSE responses stream and are skipped automatically by content-length absence).
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.include_router(webhooks.router)
app.include_router(twilio_routes.router)
app.include_router(phone_admin.admin_router)   # /api/admin/* — CRM_ADMIN_EMAILS only
app.include_router(phone_admin.agent_router)   # /api/inbox/* + /api/monitor/* — any signed-in agent
app.include_router(team.router)                # /api/team/* + /api/chat/* — presence, metrics, chat
app.include_router(voice_agent_routes.router)  # /api/voice-agent/* — our own Sam (raw ElevenLabs APIs), test-only

# --- Session gate: every /api/* route needs a valid login EXCEPT the auth handshake
# and the inbound webhooks (Podio/smrtPhone call those with no cookie). Without this,
# the lead data would be readable by anyone once the dashboard is publicly served.
_OPEN_EXACT = {
    "/api/auth/login", "/api/auth/me", "/api/auth/logout", "/api/auth/dev-login",
    "/api/voice-agent/status",  # Twilio status callback — verifies X-Twilio-Signature instead
}
_OPEN_PREFIX = (
    "/api/twilio/hooks/",  # Twilio hooks verify X-Twilio-Signature instead of the cookie
    "/api/assembly/",      # AssemblyAI webhook verifies the static X-CRM-Token header
)


@app.middleware("http")
async def require_session(request: Request, call_next):
    p = request.url.path
    if (
        request.method != "OPTIONS"
        and p.startswith("/api/")
        and p not in _OPEN_EXACT
        and not any(p.startswith(x) for x in _OPEN_PREFIX)
    ):
        if not auth.verify_jwt(request.cookies.get(COOKIE)):
            return JSONResponse({"detail": "not authenticated"}, status_code=401)
    return await call_next(request)


# TEST-MODE allowlist — single implementation in app/compliance.py (exact digit
# matching; the old duplicated last-10 logic let +92... unlock a +1... stranger).
_test_allowlist = compliance.test_allowlist
_test_blocked = compliance.test_blocked


_TEST_REASON = "test mode: only allowlisted test numbers may be contacted"


def _bucket(follow_up: str | None, today) -> str:
    if not follow_up:
        return "none"
    try:
        d = datetime.fromisoformat(follow_up.replace("Z", "+00:00")).date()
    except ValueError:
        return "none"
    if d < today:
        return "past_due"
    if d == today:
        return "today"
    return "future"


@app.get("/health")
async def health() -> dict:
    s = get_settings()
    async with pool().acquire() as conn:
        n = await conn.fetchval(
            "SELECT count(*) FROM crm.items WHERE app_id=$1 AND NOT deleted",
            s.app_seller_leads,
        )
    return {"ok": True, "seller_leads": n, "sse_listeners": broadcaster.listeners}


@app.get("/api/auth/login")
async def auth_login() -> RedirectResponse:
    return RedirectResponse(auth.authorize_url())


@app.get("/auth/callback")
async def auth_callback(code: str | None = None, error: str | None = None) -> RedirectResponse:
    s = get_settings()
    if error or not code:
        return RedirectResponse(f"{s.crm_app_url}/?auth_error=1")
    try:
        tok = await auth.exchange_code(code)
        ref = tok.get("ref") or {}
        prof = await auth.fetch_podio_profile(tok["access_token"])
        async with pool().acquire() as conn:
            user = await auth.map_employee(
                conn, ref.get("id") or prof.get("podio_user_id"), prof.get("email"), prof.get("name")
            )
        session = auth.issue_jwt(user)
    except Exception:
        return RedirectResponse(f"{s.crm_app_url}/?auth_error=1")
    resp = RedirectResponse(s.crm_app_url)
    resp.set_cookie(COOKIE, session, httponly=True, samesite="lax",
                    secure=s.crm_app_url.startswith("https"), max_age=auth.SESSION_DAYS * 86400, path="/")
    return resp


@app.get("/api/auth/me")
async def auth_me(crm_session: str | None = Cookie(default=None)) -> dict:
    user = auth.verify_jwt(crm_session)
    if not user:
        raise HTTPException(401, "not authenticated")
    return {**user, "is_admin": phone_admin.is_admin(user)}


@app.post("/api/auth/logout")
async def auth_logout(response: Response) -> dict:
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/auth/dev-login")
async def auth_dev_login(name: str = Query(...)) -> RedirectResponse:
    """Dev-only: log in as an employee by name (CRM_DEV_AUTH=1). Real auth = Podio."""
    s = get_settings()
    if not s.crm_dev_auth:
        raise HTTPException(403, "dev auth disabled")
    async with pool().acquire() as conn:
        user = await auth.map_employee(conn, None, None, name)
    resp = RedirectResponse(s.crm_app_url)
    resp.set_cookie(COOKIE, auth.issue_jwt(user), httponly=True, samesite="lax",
                    secure=False, max_age=auth.SESSION_DAYS * 86400, path="/")
    return resp


@app.get("/api/agenda")
async def agenda(
    limit: int = Query(500, le=2000),
    bucket: str | None = Query(None, pattern="^(past_due|today|future|none)$"),
    manager: str | None = Query(None),
    status: str | None = Query(None),
) -> dict:
    """Seller-lead agenda: projected leads bucketed by follow-up date.

    Filters (all optional, AND-combined; mirror the Podio Seller-Leads filters):
      * `manager=<name>` — leads whose multi-value `acquisition-manager-2` contains
        that team member (resolved via crm.team_members).
      * `status=<substr>` — lead_status ILIKE %substr% (e.g. "Offer Follow Up").
      * `bucket=past_due` — follow-up date in the past (Podio's "all past dates").
    Combine them (e.g. manager=Oscar + status=Offer Follow Up + bucket=past_due) to
    reproduce a saved Podio view. Synthetic test leads (podio_item_id >= 9999999000)
    are always included and pinned to the top, exempt from every filter."""
    s = get_settings()
    today = datetime.now(timezone.utc).date()
    closed = [x.lower() for x in CLOSED_STATUSES]  # empty => no filtering
    TEST = 9999999000  # test-lead floor — always shown + pinned, exempt from filters
    async with pool().acquire() as conn:
        scope, extra = "", []
        ph = 4  # $1 app_id, $2 today/limit, $3 closed are fixed; filters bind from $4 up
        if manager:
            mid = await conn.fetchval(
                "SELECT item_id FROM crm.team_members WHERE lower(name) LIKE lower($1) ORDER BY name LIMIT 1",
                f"%{manager}%",
            )
            if mid:  # pass a Python obj (NOT json.dumps): the pool's jsonb codec serializes it
                # When a manager/status filter is active, test leads are NOT exempt — a
                # filtered view (e.g. manager=Oscar) shows ONLY the real matching leads.
                scope += f" AND slim->'acquisition-manager-2' @> ${ph}::jsonb "
                extra.append([{"value": {"item_id": mid}}])
                ph += 1
        if status:
            scope += f" AND lower(lead_status) LIKE lower(${ph}) "
            extra.append(f"%{status}%")
            ph += 1
        base = (
            "FROM crm.items WHERE app_id=$1 AND NOT deleted "
            "AND (lead_status IS NULL OR lower(lead_status) <> ALL($3::text[]))" + scope
        )

    # The three reads are independent — run them concurrently on separate pool
    # connections (the DB executes each in ~10ms; the win is not paying the
    # backend↔Neon round-trip + transfer three times in sequence).
    async def _counts():
        async with pool().acquire() as c:
            return await c.fetch(
                "SELECT CASE WHEN follow_up IS NULL THEN 'none' "
                "WHEN follow_up < $2 THEN 'past_due' WHEN follow_up = $2 THEN 'today' "
                "ELSE 'future' END AS bucket, count(*) AS n " + base + " GROUP BY 1",
                s.app_seller_leads, today, closed, *extra,
            )

    async def _rows():
        async with pool().acquire() as c:
            # Pin synthetic test leads on top, then most-recent activity first.
            return await c.fetch(
                f"SELECT {LIST_COLS_TRIMMED} " + base
                + " ORDER BY (podio_item_id >= 9999999000) DESC, podio_updated DESC NULLS LAST LIMIT $2",
                s.app_seller_leads, limit, closed, *extra,
            )

    async def _supp():
        async with pool().acquire() as c:
            return await compliance.suppressed_set(c)

    crows, rows, supp = await asyncio.gather(_counts(), _rows(), _supp())
    counts = {"past_due": 0, "today": 0, "future": 0, "none": 0}
    for r in crows:
        counts[r["bucket"]] = r["n"]
    leads = []
    for r in rows:
        d = dict(r)
        lead = project_lead(d)
        fu = d.get("follow_up")
        lead["bucket"] = (
            "none" if fu is None else "past_due" if fu < today else "today" if fu == today else "future"
        )
        lead["compliance"] = compliance.evaluate(lead.get("phones") or [], lead.get("market_state"), supp)
        if bucket is None or lead["bucket"] == bucket or (lead.get("podio_item_id") or 0) >= TEST:
            leads.append(lead)
    return {"counts": counts, "returned": len(leads), "leads": leads}


@app.get("/api/agenda/item/{podio_item_id}")
async def agenda_item(podio_item_id: int) -> dict:
    """One agenda-projected lead (identical shape to /api/agenda's leads[]), or
    {"lead": null} if it should NOT appear in the agenda (deleted, closed/dead status,
    or not a seller lead). The SSE client calls this to patch a single changed row
    instead of re-pulling the whole list — cheap indexed single-row read."""
    s = get_settings()
    today = datetime.now(timezone.utc).date()
    closed = {x.lower() for x in CLOSED_STATUSES}
    TEST = 9999999000  # synthetic test leads are always shown, exempt from the filters
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {LIST_COLS}, app_id, deleted, lead_status "
            "FROM crm.items WHERE podio_item_id=$1",
            podio_item_id,
        )
        if not row:
            return {"lead": None}
        d = dict(row)
        if podio_item_id < TEST:  # apply the same exclusions the list query uses
            if d.get("deleted") or d.get("app_id") != s.app_seller_leads:
                return {"lead": None}
            ls = (d.get("lead_status") or "").lower()
            if ls and ls in closed:
                return {"lead": None}
        supp = await compliance.suppressed_set(conn)
    lead = project_lead(d)
    fu = d.get("follow_up")
    lead["bucket"] = (
        "none" if fu is None else "past_due" if fu < today else "today" if fu == today else "future"
    )
    lead["compliance"] = compliance.evaluate(lead.get("phones") or [], lead.get("market_state"), supp)
    return {"lead": lead}


# ---------------------------------------------------------------------------
# Leads Database (the filterable Apollo-style grid over ALL open seller leads).
# All open leads are projected once and cached in-process for 60s; filtering,
# faceting and pagination happen in Python so the semantics exactly match the
# frontend's dev stub (leadsData.ts). ~13k slim rows ≈ a few MB — cheap.
# ---------------------------------------------------------------------------

_LEADS_DB_CACHE: dict[str, Any] = {"at": 0.0, "rows": []}


async def _leads_universe() -> list[dict]:
    import time as _time

    if _LEADS_DB_CACHE["rows"] and _time.monotonic() - _LEADS_DB_CACHE["at"] < 60:
        return _LEADS_DB_CACHE["rows"]
    s = get_settings()
    today = datetime.now(timezone.utc).date()
    closed = [x.lower() for x in CLOSED_STATUSES]
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            f"SELECT {LIST_COLS_TRIMMED} FROM crm.items WHERE app_id=$1 AND NOT deleted "
            "AND (lead_status IS NULL OR lower(lead_status) <> ALL($2::text[])) "
            "AND podio_item_id < 9999999000",
            s.app_seller_leads,
            closed,
        )
        supp = await compliance.suppressed_set(conn)
    leads = []
    for r in rows:
        d = dict(r)
        lead = project_lead(d)
        fu = d.get("follow_up")
        lead["bucket"] = (
            "none" if fu is None else "past_due" if fu < today else "today" if fu == today else "future"
        )
        lead["compliance"] = compliance.evaluate(lead.get("phones") or [], lead.get("market_state"), supp)
        leads.append(lead)
    _LEADS_DB_CACHE["rows"] = leads
    _LEADS_DB_CACHE["at"] = _time.monotonic()
    return leads


@app.get("/api/leads/search")
async def leads_search(
    q: str = "",
    status: list[str] = Query(default=[]),
    temp: list[str] = Query(default=[]),
    state: list[str] = Query(default=[]),
    source: list[str] = Query(default=[]),
    bucket: list[str] = Query(default=[]),
    assigned: list[str] = Query(default=[]),
    attempts: str = Query("any", pattern="^(any|none|1-3|4\\+)$"),
    contacted: str = Query("any", pattern="^(any|7d|30d|never)$"),
    sort: str = "-last_contacted",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> dict:
    """Filter + facet + paginate the full seller-lead universe. Multi-value
    params repeat (?state=GA&state=OK); facet counts relax their own dimension
    (standard faceted search). Mirrors the frontend stub's semantics 1:1."""
    universe = await _leads_universe()
    today = datetime.now(timezone.utc).date()
    ql = q.strip().lower()
    qd = re.sub(r"\D", "", ql)

    def days_since(iso: str | None) -> float:
        if not iso:
            return 1e9
        try:
            return (today - date.fromisoformat(str(iso)[:10])).days
        except ValueError:
            return 1e9

    def hit(l: dict, relax: str | None = None) -> bool:
        if ql:
            blob = f"{l.get('full_name') or ''} {l.get('title') or ''} {((l.get('property_address') or {}).get('formatted')) or ''}".lower()
            phone_hit = len(qd) > 2 and any(qd in re.sub(r"\D", "", p or "") for p in l.get("phones") or [])
            if ql not in blob and not phone_hit:
                return False
        checks: list[tuple[str, list[str], Any]] = [
            ("status", status, l.get("lead_status")),
            ("temp", temp, l.get("lead_temperature")),
            ("state", state, l.get("market_state")),
            ("source", source, l.get("lead_source")),
            ("bucket", bucket, l.get("bucket")),
            ("assigned", assigned, (l.get("assigned_to") or {}).get("title")),
        ]
        for dim, sel, val in checks:
            if dim != relax and sel and (val or "") not in sel:
                return False
        att = l.get("attempt_count") or 0
        if attempts == "none" and att:
            return False
        if attempts == "1-3" and not 1 <= att <= 3:
            return False
        if attempts == "4+" and att < 4:
            return False
        ds = days_since(l.get("last_contacted"))
        if contacted == "7d" and ds > 7:
            return False
        if contacted == "30d" and ds > 30:
            return False
        if contacted == "never" and l.get("last_contacted"):
            return False
        return True

    rows = [l for l in universe if hit(l)]

    def facet(dim: str, key) -> list[dict]:
        counts: dict[str, int] = {}
        for l in universe:
            if not hit(l, relax=dim):
                continue
            k = key(l)
            if k:
                counts[k] = counts.get(k, 0) + 1
        return [
            {"value": v, "count": n}
            for v, n in sorted(counts.items(), key=lambda kv: -kv[1])
        ]

    desc = sort.startswith("-")
    col = sort.lstrip("-")
    TEMP_ORDER = {"ULTRA": 0, "HOT": 1, "WARM": 2, "COLD": 3}

    def sort_val(l: dict):
        if col == "name":
            return (l.get("full_name") or l.get("title") or "").lower()
        if col == "temp":
            return TEMP_ORDER.get((l.get("lead_temperature") or "").upper(), 4)
        if col == "follow_up":
            return str(l.get("follow_up_date") or "9999")
        if col in ("attempts", "asking", "mao"):
            key = {"attempts": "attempt_count", "asking": "seller_asking", "mao": "mao"}[col]
            return l.get(key) or 0
        if col == "status":
            return l.get("lead_status") or ""
        if col == "source":
            return l.get("lead_source") or ""
        return str(l.get("last_contacted") or "")

    rows.sort(key=sort_val, reverse=desc)
    start = (page - 1) * page_size
    return {
        "total": len(rows),
        "universe": len(universe),
        "leads": rows[start : start + page_size],
        "facets": {
            "statuses": facet("status", lambda l: l.get("lead_status")),
            "temps": facet("temp", lambda l: l.get("lead_temperature")),
            "states": facet("state", lambda l: l.get("market_state")),
            "sources": facet("source", lambda l: l.get("lead_source")),
            "buckets": facet("bucket", lambda l: l.get("bucket")),
            "assigned": facet("assigned", lambda l: (l.get("assigned_to") or {}).get("title")),
        },
    }


@app.get("/api/reports/kpis")
async def reports_kpis(
    period: str = Query("today", pattern="^(today|yesterday|week|month)$"),
    crm_session: str | None = Cookie(default=None),
) -> dict:
    """Team + per-rep KPIs vs goals (reuses the existing 360proactive KPI model) +
    agenda completion. Managers see the team; agents see only their own scorecard."""
    user = auth.verify_jwt(crm_session) or {}
    restrict = user.get("name") if (user and not user.get("is_manager")) else None
    async with pool().acquire() as conn:
        return await reports.get_kpi_report(conn, period, restrict_to=restrict)


@app.get("/api/leads/{podio_item_id}")
async def lead_detail(podio_item_id: int) -> dict:
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {DETAIL_COLS} FROM crm.items WHERE podio_item_id=$1 AND NOT deleted",
            podio_item_id,
        )
    if not row:
        raise HTTPException(404, "lead not found")
    return project_lead(dict(row))


@app.get("/api/leads/{podio_item_id}/communications")
async def lead_communications(podio_item_id: int) -> dict:
    """Call/SMS/voicemail history for a lead, matched by phone number."""
    async with pool().acquire() as conn:
        row = await conn.fetchrow("SELECT slim FROM crm.items WHERE podio_item_id=$1", podio_item_id)
        phones: set[str] = set()
        for v in ((row["slim"] if row and row["slim"] else {}).get("phone-numbers") or []):
            val = v.get("value") if isinstance(v, dict) else None
            if val:
                d = re.sub(r"\D", "", val)[-10:]
                if len(d) == 10:
                    phones.add(d)
        if not phones:
            return {"communications": []}
        cols = (
            "comm_type, inbound_status, outbound_status, duration, call_owner_name, "
            "contact_number, call_notes, transcription, text_message, voicemail, ai_notes, "
            "google_drive_recording_url, podio_created"
        )
        if mirror.MIRROR_READY:
            # fast path: pre-normalized phone10 column is indexed (index probe, no scan)
            rows = await conn.fetch(
                f"SELECT {cols} FROM crm.communications_mv "
                "WHERE phone10 = ANY($1::text[]) "
                "ORDER BY podio_created DESC NULLS LAST LIMIT 40",
                list(phones),
            )
        else:  # fallback: live regexp scan of public.communications (seq scan)
            rows = await conn.fetch(
                f"SELECT {cols} FROM communications "
                "WHERE right(regexp_replace(contact_number,'[^0-9]','','g'),10) = ANY($1::text[]) "
                "ORDER BY podio_created DESC NULLS LAST LIMIT 40",
                list(phones),
            )
        return {"communications": [_clean(dict(r)) for r in rows]}


class AiIn(BaseModel):
    kind: str = "Auto"


@app.post("/api/leads/{podio_item_id}/ai")
async def lead_ai(podio_item_id: int, body: AiIn) -> dict:
    """Generate a grounded, lead-type-specific call-prep (script/objections/next-best-
    action) via Claude, using the lead's real status, notes, AI summary and motivation."""
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {DETAIL_COLS} FROM crm.items WHERE podio_item_id=$1 AND NOT deleted",
            podio_item_id,
        )
    if not row:
        raise HTTPException(404, "lead not found")
    d = dict(row)
    lead = project_lead(d)
    idx = index_fields(d.get("fields_json"))

    def field_text(ext: str) -> str | None:  # best-effort extra context; skipped if absent
        f = idx.get(ext)
        return _extract(f.get("values"), "text") if f else None

    addr = lead.get("property_address")
    ctx = {
        "name": lead.get("full_name") or lead.get("title"),
        "lead_status": lead.get("lead_status"),
        "temperature": lead.get("lead_temperature"),
        "market": lead.get("market_state"),
        "source": lead.get("lead_source"),
        "address": addr.get("formatted") if isinstance(addr, dict) else None,
        "offer_status": lead.get("offer_status"),
        "latest_conv": lead.get("latest_conv_notes"),
        "ai_summary": lead.get("ai_summary"),
        "motivation": field_text("motivation-what-is-the-reason-the-seller-wants-to-sell"),
        "asking_price": field_text("asking-price-2"),
    }
    try:
        content = await ai.generate_lead_assist(ctx, body.kind)
    except ai.AiError as e:
        raise HTTPException(400, str(e))
    return {"kind": body.kind, "content": content, "model": get_settings().crm_ai_model}


@app.get("/api/inbound")
async def inbound_calls(limit: int = Query(60, le=200)) -> dict:
    """Recent inbound calls (with punch-out to the linked seller lead)."""
    src = "crm.inbound_mv" if mirror.MIRROR_READY else "inbound_calls"
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT podio_item_id, first_name, last_name, phone, action_status, lead_source, "
            "follow_up_notes, transcription, acquisitions_manager_title, seller_lead_podio_item_id, "
            "podio_created "
            f"FROM {src} ORDER BY podio_created DESC NULLS LAST LIMIT $1",
            limit,
        )
        return {"inbound": [_clean(dict(r)) for r in rows]}


class DispositionIn(BaseModel):
    disposition: str
    note: str | None = None
    follow_up: str | None = None  # YYYY-MM-DD
    agent: str | None = None


@app.post("/api/leads/{podio_item_id}/disposition")
async def post_disposition(
    podio_item_id: int, body: DispositionIn, crm_session: str | None = Cookie(default=None)
) -> dict:
    """Record an agent disposition. Always persists to crm.dispositions; also pushes
    a comment (+ follow-up date) to Podio when the integration user token is present."""
    user = auth.verify_jwt(crm_session) or {}
    agent = body.agent or user.get("name")
    fu: date | None = None
    if body.follow_up:
        try:
            fu = date.fromisoformat(body.follow_up)
        except ValueError:
            fu = None

    podio_synced, podio_error = False, None
    try:
        text = f"Disposition: {body.disposition}" + (f"\n{body.note}" if body.note else "")
        await podio_service.add_comment(podio_item_id, text)
        if body.follow_up:
            await podio_service.set_field(podio_item_id, "task", {"start_date": body.follow_up})
        podio_synced = True
    except Exception as e:  # noqa: BLE001 — degrade gracefully, record the reason
        podio_error = str(e)[:300]

    async with pool().acquire() as conn:
        row = await conn.fetchrow("SELECT app_id FROM crm.items WHERE podio_item_id=$1", podio_item_id)
        await conn.execute(
            "INSERT INTO crm.dispositions"
            "(podio_item_id, app_id, disposition, note, follow_up, agent, podio_synced, podio_error) "
            "VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
            podio_item_id, row["app_id"] if row else None, body.disposition,
            body.note, fu, agent, podio_synced, podio_error,
        )
        if fu:  # optimistic: reflect the new follow-up locally right away
            await conn.execute("UPDATE crm.items SET follow_up=$2 WHERE podio_item_id=$1", podio_item_id, fu)
        if body.disposition.strip().lower() == "dnc":  # add the lead's phones to suppression
            sl = await conn.fetchrow("SELECT slim FROM crm.items WHERE podio_item_id=$1", podio_item_id)
            for v in ((sl["slim"] if sl and sl["slim"] else {}).get("phone-numbers") or []):
                val = v.get("value") if isinstance(v, dict) else None
                if val:
                    await compliance.add_suppression(conn, val, "DNC disposition", agent)
        # Task progress: this disposition may finish an assigned call task → tell the
        # creator. Best-effort; a tracking failure never blocks the disposition.
        try:
            for done in await tasks.mark_lead_worked(conn, podio_item_id, agent):
                await tasks.notify(conn, done["created_by"], "task_completed", {
                    "task_id": done["id"], "task_name": done["name"],
                    "lead_count": done["lead_count"], "by": done["assignee"],
                })
        except Exception:  # noqa: BLE001
            pass

    # Auto-text cadence: after N "No Answer" dispositions, fire the fallback SMS once
    # (best-effort; a send failure never blocks the disposition).
    auto_text = None
    if body.disposition.strip().lower() == "no answer":
        try:
            auto_text = await _maybe_auto_text(podio_item_id)
        except Exception:  # noqa: BLE001
            auto_text = None

    # best-effort: mirror the follow-up to the agent's Google Calendar (gated off by
    # default via CRM_CALENDAR_ENABLED; a calendar failure never blocks the disposition)
    cal_synced = False
    if fu and get_settings().crm_calendar_enabled and user.get("email"):
        try:
            async with pool().acquire() as conn:
                sl = await conn.fetchrow("SELECT slim FROM crm.items WHERE podio_item_id=$1", podio_item_id)
            lead = project_lead({"slim": sl["slim"]}) if sl and sl["slim"] else {}
            lead["podio_item_id"] = podio_item_id
            await gcal.upsert_followup(user["email"], lead, body.follow_up, body.note)
            cal_synced = True
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "podio_synced": podio_synced, "podio_error": podio_error,
            "calendar_synced": cal_synced, "auto_text": auto_text}


class CallIn(BaseModel):
    phone: str


@app.post("/api/leads/{podio_item_id}/call")
async def post_call(
    podio_item_id: int, body: CallIn, crm_session: str | None = Cookie(default=None)
) -> dict:
    """Compliance-gate + log a manual call attempt. The dial itself happens in the
    browser via the Twilio Device (web/src/dialer.ts); this records the attempt and
    re-checks the gate server-side. Every attempt (blocked or not) is logged."""
    agent = (auth.verify_jwt(crm_session) or {}).get("name")
    if _test_blocked(body.phone):  # TEST-MODE allowlist hard stop
        return {"ok": False, "blocked": True, "reasons": [_TEST_REASON], "agent": agent}
    async with pool().acquire() as conn:
        row = await conn.fetchrow("SELECT slim FROM crm.items WHERE podio_item_id=$1", podio_item_id)
        state = project_lead({"slim": row["slim"]}).get("market_state") if row else None
        supp = {compliance.last10(body.phone)} if await compliance.is_suppressed(conn, [body.phone]) else set()
        verdict = compliance.evaluate([body.phone], state, supp)  # state fallback matches the agenda verdict
        try:  # best-effort attempt log; never block the dial on a logging error
            await conn.execute(
                "INSERT INTO crm.call_attempts(podio_item_id, phone, agent, callable, reasons) "
                "VALUES($1,$2,$3,$4,$5)",
                podio_item_id, body.phone, agent, verdict["callable"],
                "; ".join(verdict["reasons"]) or None,
            )
        except Exception:  # noqa: BLE001
            pass
    if not verdict["callable"]:
        return {"ok": False, "blocked": True, "reasons": verdict["reasons"], "compliance": verdict}
    return {"ok": True, "compliance": verdict}


class SmsIn(BaseModel):
    message: str
    to: str
    from_: str | None = Field(default=None, alias="from")
    model_config = {"populate_by_name": True}


@app.post("/api/leads/{podio_item_id}/sms")
async def post_sms(podio_item_id: int, body: SmsIn) -> dict:
    if _test_blocked(body.to):  # TEST-MODE allowlist hard stop
        raise HTTPException(409, _TEST_REASON)
    async with pool().acquire() as conn:
        supp = {compliance.last10(body.to)} if await compliance.is_suppressed(conn, [body.to]) else set()
    verdict = compliance.evaluate([body.to], None, supp)
    if not verdict["callable"]:
        raise HTTPException(409, f"Blocked by compliance gate: {', '.join(verdict['reasons'])}")
    try:
        # always append the opt-out footer so no outbound marketing SMS ships without it
        msg = body.message if STOP_FOOTER.strip().lower() in body.message.lower() else body.message + STOP_FOOTER
        res = await telephony.send_sms(body.to, msg, from_=body.from_, podio_item_id=podio_item_id)
        return {"ok": True, "result": res}
    except telephony.TelephonyError as e:
        raise HTTPException(400, str(e))


# --- Bulk SMS drop (the genuinely-buildable half of "dialer scale-up") --------------
# smrtPhone has no bulk endpoint, so this fans out single sends. EVERY recipient is
# compliance-checked at SEND time against the LIVE suppression table (so a STOP that
# arrives mid-drop is honored), BLOCKED numbers are SKIPPED (not warned), the window is
# evaluated per-recipient, volume is capped, sends are throttled, and a STOP footer is
# appended. No DB connection is held across the throttled send loop. See compliance.py.
def _render_template(tpl: str, lead: dict) -> str:
    addr = lead.get("property_address") if isinstance(lead.get("property_address"), dict) else {}
    full = (lead.get("full_name") or lead.get("title") or "").strip()
    first = (lead.get("first_name") or "").strip() or (full.split()[0] if full else "")
    repl = {
        "first_name": first or "there",
        "name": full or "there",
        "city": (addr or {}).get("city") or "",
        "state": lead.get("market_state") or "",
    }
    out = tpl
    for k, v in repl.items():
        out = out.replace("{" + k + "}", str(v))
    return out


async def _maybe_auto_text(podio_item_id: int) -> dict | None:
    """Auto-text cadence: after N 'No Answer' dispositions on a lead, send the
    fallback SMS exactly once. Best-effort — the caller swallows errors so it never
    blocks the disposition. Manages its own short-lived connections so the HTTP send
    doesn't hold a pooled connection (same discipline as the bulk drop)."""
    s = get_settings()
    n = s.auto_text_after_no_answers
    if not n or n <= 0:
        return None
    async with pool().acquire() as conn:
        cnt = await conn.fetchval(
            "SELECT count(*) FROM crm.dispositions "
            "WHERE podio_item_id=$1 AND lower(disposition)='no answer'",
            podio_item_id,
        )
        if (cnt or 0) < n:
            return {"sent": False, "reason": f"{cnt or 0}/{n} no-answers"}
        if await conn.fetchval("SELECT 1 FROM crm.auto_text_sent WHERE podio_item_id=$1", podio_item_id):
            return {"sent": False, "reason": "already auto-texted"}
        sl = await conn.fetchrow("SELECT slim FROM crm.items WHERE podio_item_id=$1", podio_item_id)
        lead = project_lead({"slim": sl["slim"]}) if sl and sl["slim"] else {}
        phones = lead.get("phones") or []
        phone = phones[0] if phones else None
        if not phone:
            return {"sent": False, "reason": "no phone on file"}
        supp = {compliance.last10(phone)} if await compliance.is_suppressed(conn, [phone]) else set()
        verdict = compliance.evaluate([phone], lead.get("market_state"), supp)
        if not verdict["callable"]:
            return {"sent": False, "reason": "; ".join(verdict["reasons"]) or "compliance-blocked"}
        msg = _render_template(s.auto_text_template, lead) + STOP_FOOTER
    # connection released before the network send
    try:
        await telephony.send_sms(phone, msg, podio_item_id=podio_item_id)
    except telephony.TelephonyError as e:
        return {"sent": False, "reason": str(e)[:160]}
    async with pool().acquire() as conn:
        await conn.execute(
            "INSERT INTO crm.auto_text_sent(podio_item_id, phone) VALUES($1,$2) "
            "ON CONFLICT (podio_item_id) DO NOTHING",
            podio_item_id, phone,
        )
    return {"sent": True, "phone": phone, "after": n}


class SmsDropIn(BaseModel):
    lead_ids: list[int]
    template: str
    from_: str | None = Field(default=None, alias="from")
    model_config = {"populate_by_name": True}


@app.post("/api/sms/drop")
async def sms_drop(body: SmsDropIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """Send one templated SMS to many leads. Returns sent / skipped (with reasons) /
    failed — blocked numbers are skipped, never sent."""
    agent = (auth.verify_jwt(crm_session) or {}).get("name")
    if not body.template.strip():
        raise HTTPException(400, "empty template")
    ids = list(dict.fromkeys(body.lead_ids))[:SMS_DROP_CAP]  # dedup + cap volume
    if not ids:
        raise HTTPException(400, "no leads")
    # Load the lead rows once, then RELEASE the connection — the throttled send loop
    # (up to ~200s) must not pin a pool connection.
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT podio_item_id, title, slim FROM crm.items "
            "WHERE podio_item_id = ANY($1::bigint[]) AND NOT deleted",
            ids,
        )
    leads_by_id = {r["podio_item_id"]: project_lead(dict(r)) for r in rows}
    sent: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    for lid in ids:
        lead = leads_by_id.get(lid)
        if lead is None:
            skipped.append({"id": lid, "reasons": ["lead not found"]})
            continue
        phones = lead.get("phones") or []
        to = phones[0] if phones else None
        if not to:
            skipped.append({"id": lid, "reasons": ["no phone number"]})
            continue
        if _test_blocked(to):  # TEST-MODE allowlist hard stop
            skipped.append({"id": lid, "reasons": [_TEST_REASON]})
            continue
        # Re-check suppression against the LIVE table per recipient (honors mid-drop STOPs),
        # holding the connection only for the brief read — not during the send/sleep.
        async with pool().acquire() as conn:
            supp = {compliance.last10(to)} if await compliance.is_suppressed(conn, [to]) else set()
        verdict = compliance.evaluate([to], lead.get("market_state"), supp)  # per-recipient, send-time
        if not verdict["callable"]:
            skipped.append({"id": lid, "reasons": verdict["reasons"]})
            continue
        msg = _render_template(body.template, lead) + STOP_FOOTER
        try:
            await telephony.send_sms(to, msg, from_=body.from_, podio_item_id=lid)
            sent.append({"id": lid, "to": to})
        except telephony.TelephonyError as e:
            failed.append({"id": lid, "error": str(e)[:160]})
        await asyncio.sleep(SMS_DROP_DELAY)
    return {"agent": agent, "requested": len(ids), "sent": sent, "skipped": skipped, "failed": failed}


# ── Auto-dial strategies + server-side dialing (the "Set Strategy" engine) ──────────
# A strategy is a named rule set (attempts / retry-delay window / fallback SMS template).
# The dial LOOP runs in the agent's browser, driving these stateless primitives:
#   POST /api/leads/{id}/dial          -> place_call (compliance-gated) -> CallSid
#   GET  /api/calls/{sid}/result       -> poll getRecentCalls, classify answered/no_answer
#   POST /api/leads/{id}/sms/template  -> render+send a smrtPhone template (STOP footer)
class StrategyIn(BaseModel):
    name: str
    max_attempts: int = 3
    delay_min_sec: float = 1
    delay_max_sec: float = 5
    sms_enabled: bool = True
    sms_template_id: int | None = None
    sms_template_title: str | None = None
    is_default: bool = False
    sms_before_call: bool = False
    sms_before_delay_sec: int = 10
    vm_recording_id: int | None = None


@app.get("/api/strategies")
async def get_strategies() -> dict:
    async with pool().acquire() as conn:
        return {"strategies": await strategy.list_strategies(conn)}


@app.post("/api/strategies")
async def create_strategy_ep(body: StrategyIn) -> dict:
    try:
        async with pool().acquire() as conn:
            return await strategy.create_strategy(conn, body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "a strategy with that name already exists")


@app.put("/api/strategies/{sid}")
async def update_strategy_ep(sid: int, body: StrategyIn) -> dict:
    try:
        async with pool().acquire() as conn:
            updated = await strategy.update_strategy(conn, sid, body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "a strategy with that name already exists")
    if not updated:
        raise HTTPException(404, "strategy not found")
    return updated


@app.delete("/api/strategies/{sid}")
async def delete_strategy_ep(sid: int) -> dict:
    async with pool().acquire() as conn:
        ok = await strategy.delete_strategy(conn, sid)
    if not ok:
        raise HTTPException(404, "strategy not found")
    return {"ok": True}


class TaskIn(BaseModel):
    name: str
    strategy_id: int | None = None
    assignee: str
    lead_ids: list[int]


@app.get("/api/team/members")
async def team_members() -> dict:
    """Assignee picker for task creation — the synced Podio roster."""
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT name, email FROM crm.team_members WHERE name IS NOT NULL AND name <> '' ORDER BY name"
        )
    return {"members": [dict(r) for r in rows]}


@app.post("/api/tasks")
async def create_task_ep(body: TaskIn, crm_session: str | None = Cookie(default=None)) -> dict:
    user = auth.verify_jwt(crm_session) or {}
    created_by = user.get("name") or "Unknown"
    if not body.lead_ids:
        raise HTTPException(400, "a task needs at least one lead")
    if not body.assignee.strip():
        raise HTTPException(400, "a task needs an assignee")
    async with pool().acquire() as conn:
        strat = None
        if body.strategy_id is not None:
            strat = await conn.fetchrow(
                "SELECT id, name FROM crm.dial_strategies WHERE id=$1", body.strategy_id
            )
            if not strat:
                raise HTTPException(404, "strategy not found")
        task = await tasks.create_task(
            conn, name=body.name.strip() or "Call task", strategy_id=body.strategy_id,
            assignee=body.assignee.strip(), created_by=created_by, lead_ids=body.lead_ids,
        )
        await tasks.notify(conn, task["assignee"], "task_assigned", {
            "task_id": task["id"], "task_name": task["name"],
            "lead_count": task["lead_count"], "from": created_by,
            "strategy_name": strat["name"] if strat else None,
        })
    return task


@app.get("/api/tasks")
async def list_tasks_ep(crm_session: str | None = Cookie(default=None)) -> dict:
    user = auth.verify_jwt(crm_session) or {}
    async with pool().acquire() as conn:
        return {"tasks": await tasks.list_for(conn, user.get("name") or "")}


@app.get("/api/tasks/{tid}")
async def get_task_ep(tid: int) -> dict:
    """Task detail incl. full lead objects (same shape as the Leads page list),
    ready to hand to the Power Dialer, and the strategy row if one is attached."""
    async with pool().acquire() as conn:
        task = await tasks.get_task(conn, tid)
        if not task:
            raise HTTPException(404, "task not found")
        strat = None
        if task["strategy_id"] is not None:
            r = await conn.fetchrow("SELECT * FROM crm.dial_strategies WHERE id=$1", task["strategy_id"])
            strat = strategy._row(r) if r else None
    wanted = set(task["lead_ids"])
    task["leads"] = [l for l in await _leads_universe() if l["podio_item_id"] in wanted]
    task["strategy"] = strat
    return task


@app.get("/api/notifications")
async def list_notifications_ep(crm_session: str | None = Cookie(default=None)) -> dict:
    user = auth.verify_jwt(crm_session) or {}
    async with pool().acquire() as conn:
        rows = await tasks.list_notifications(conn, user.get("name") or "")
    return {"notifications": rows, "unread": sum(1 for r in rows if not r["read_at"])}


class NotifReadIn(BaseModel):
    ids: list[int]


@app.post("/api/notifications/read")
async def mark_notifications_read_ep(body: NotifReadIn, crm_session: str | None = Cookie(default=None)) -> dict:
    user = auth.verify_jwt(crm_session) or {}
    async with pool().acquire() as conn:
        n = await tasks.mark_read(conn, user.get("name") or "", body.ids)
    return {"ok": True, "marked": n}


@app.get("/api/sms/templates")
async def sms_templates() -> dict:
    """First-party SMS templates (crm.sms_templates, managed in /admin) for the
    strategy SMS-fallback + thread-composer pickers."""
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, name, body FROM crm.sms_templates WHERE enabled ORDER BY name"
        )
    return {"templates": [
        {"id": r["id"], "title": r["name"], "preview": r["body"][:140]} for r in rows
    ]}


@app.get("/api/calls/{call_sid}/result")
async def call_result(call_sid: str) -> dict:
    """Poll this CallSid's outcome from crm.call_logs (populated live by Twilio status
    callbacks). The browser auto-dialer hits this until the status is terminal; the
    browser holds the parent (client-leg) sid, the PSTN child leg carries the outcome.
    `pending` = still ringing / mid-call / no callback yet."""
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT status, answered_by, duration_secs FROM crm.call_logs "
            "WHERE parent_sid = $1 ORDER BY updated_at DESC LIMIT 1",
            call_sid,
        ) or await conn.fetchrow(
            "SELECT status, answered_by, duration_secs FROM crm.call_logs WHERE call_sid = $1",
            call_sid,
        )
    if not row or row["status"] in (None, "queued", "initiated", "ringing", "in-progress"):
        return {"found": bool(row), "status": "pending"}
    outcome = {"completed": "answered", "busy": "no_answer", "no-answer": "no_answer",
               "failed": "failed", "canceled": "no_answer"}.get(row["status"], "pending")
    return {"found": True, "status": outcome, "disposition": row["status"],
            "answered_by": row["answered_by"], "duration_secs": row["duration_secs"]}


# --- In-browser Twilio dialer: serve the browser Device what it needs to actually
# place a connected call (a backend voiceout can't carry audio). The dial happens in
# the browser via @twilio/voice-sdk device.connect(); these endpoints only mint tokens.
# The two outcomes the post-call card offers — same ids the smrtPhone account used,
# so App.tsx's runner logic (status_id 2 = answered → advance) works on both providers.
_TWILIO_OUTBOUND_STATUSES = [
    {"id": 1, "text": "Busy / No Answer"},
    {"id": 2, "text": "Answered"},
]


@app.get("/api/dialer/config")
async def dialer_config(crm_session: str | None = Cookie(default=None)) -> dict:
    """Token to register the browser Device + the caller-ID picker, minted on the
    CRM's own Twilio account."""
    if not twilio_telephony.voice_ready():
        raise HTTPException(503, "Twilio is not configured — set the TWILIO_* keys (scripts/twilio_provision.py)")
    s = get_settings()
    user = auth.verify_jwt(crm_session) or {}
    if not (user.get("email") or user.get("employee_id")):
        # Refuse to register an anonymous Device: it would take the identity
        # "crm_agent", which inbound routing never dials — a silently unringable
        # registration. The app-mount auto-register catches this and stays lazy.
        raise HTTPException(401, "sign in to register the dialer")
    identity = twilio_telephony.identity_for(user)
    try:
        numbers = await twilio_telephony.incoming_numbers()
    except twilio_telephony.TwilioError:
        numbers = []
    # per-agent outbound caller ID (assigned on the /admin Users page) wins
    agent_caller = await phone_admin.caller_id_for_email(user.get("email"))
    return {
        "twilio_token": twilio_telephony.mint_voice_token(identity),
        "caller_id": agent_caller or s.twilio_from,
        "caller_ids": {n["phone_number"]: n.get("friendly_name") for n in numbers},
        "outbound_statuses": _TWILIO_OUTBOUND_STATUSES,
        "identity": identity,
        "provider": "twilio",
        "is_admin": phone_admin.is_admin(user),
    }


class CallLogIn(BaseModel):
    notes: str | None = None
    status_id: int | None = None
    status_text: str | None = None


@app.post("/api/calls/{call_sid}/log")
async def call_log(call_sid: str, body: CallLogIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """The post-call prompt: notes/disposition land on the CRM's own crm.call_logs
    record (the sid the browser knows is the parent/client leg)."""
    saved: dict = {}
    agent = (auth.verify_jwt(crm_session) or {}).get("name")
    async with pool().acquire() as conn:
        updated = await conn.execute(
            """
            UPDATE crm.call_logs
               SET notes = COALESCE($2, notes), disposition = COALESCE($3, disposition),
                   agent = COALESCE(agent, $4), updated_at = now()
             WHERE call_sid = $1 OR parent_sid = $1
            """,
            call_sid, (body.notes or "").strip() or None, body.status_text, agent,
        )
        if updated.endswith("0"):  # no webhook row yet (e.g. callbacks unreachable) — keep the note anyway
            await conn.execute(
                "INSERT INTO crm.call_logs(call_sid, notes, disposition, agent) VALUES($1,$2,$3,$4) "
                "ON CONFLICT (call_sid) DO UPDATE SET notes=EXCLUDED.notes, disposition=EXCLUDED.disposition, updated_at=now()",
                call_sid, (body.notes or "").strip() or None, body.status_text, agent,
            )
    if body.notes and body.notes.strip():
        saved["notes"] = True
    if body.status_text:
        saved["status"] = body.status_text
    # push the notes/disposition onto the Podio Communications item, if one was logged
    podio_comms.update_notes_bg(call_sid)
    return {"ok": True, "saved": saved}


class DialerTokenIn(BaseModel):
    to: str
    callerid: str | None = None
    podio_item_id: int | None = None
    contact_id: str | None = None
    contact_type: str | None = None


@app.post("/api/dialer/token")
async def dialer_token(body: DialerTokenIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """Per-call params the browser passes to device.connect(). The allowlist gates
    HERE — and on the Twilio path the voice webhook re-checks server-side too (the
    connect params are client-controlled, so the browser is never the trust boundary)."""
    if _test_blocked(body.to):
        return {"ok": False, "blocked": True, "reasons": [_TEST_REASON]}
    callerid = body.callerid
    if not callerid:  # default to the agent's assigned caller ID (admin Users page)
        user = auth.verify_jwt(crm_session) or {}
        callerid = await phone_admin.caller_id_for_email(user.get("email"))
    try:
        caller = await twilio_telephony.allowed_caller_id(callerid)
    except twilio_telephony.TwilioError as e:
        return {"ok": False, "error": str(e)[:200]}
    params: dict[str, str | None] = {"To": twilio_telephony.normalize_e164(body.to), "CallerId": caller}
    if body.podio_item_id is not None:
        params["PodioItemId"] = str(body.podio_item_id)
    return {"ok": True, "params": params}


class HangupIn(BaseModel):
    call_sid: str | None = None  # None => end EVERY live call on the account


@app.post("/api/dialer/hangup")
async def dialer_hangup(body: HangupIn) -> dict:
    """Kill switch. With a sid: end that call AND its child legs (conference lead
    legs ride as children of the browser leg). Without a sid: end every
    in-progress/ringing/queued call on the account — the orphan/runaway-dialer
    stop that guarantees no process can keep dialing once an agent hits End."""
    targets: list[str] = []
    try:
        if body.call_sid:
            targets.append(body.call_sid)
            for c in await twilio_telephony.list_calls({"ParentCallSid": body.call_sid}):
                targets.append(c["sid"])
        else:
            for status in ("in-progress", "ringing", "queued"):
                for c in await twilio_telephony.list_calls({"Status": status}):
                    targets.append(c["sid"])
    except twilio_telephony.TwilioError as e:
        raise HTTPException(502, f"could not list calls: {e}")
    killed: list[str] = []
    for sid in dict.fromkeys(targets):  # dedup, keep order
        try:
            await twilio_telephony.hangup_call(sid)
            killed.append(sid)
        except twilio_telephony.TwilioError:
            pass  # leg already ended — that's the goal
    return {"ok": True, "killed": killed}


@app.get("/api/dialer/transcribe-token")
async def transcribe_token() -> dict:
    """Mint a short-lived AssemblyAI streaming token so the browser can stream the call's
    incoming audio for live voicemail detection (the API key never reaches the browser)."""
    s = get_settings()
    if not s.assemblyai_api_key:
        raise HTTPException(503, "AssemblyAI key not configured")
    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.get(
            "https://streaming.assemblyai.com/v3/token?expires_in_seconds=300",
            headers={"Authorization": s.assemblyai_api_key},
        )
    if r.status_code != 200:
        raise HTTPException(502, f"AssemblyAI token error: {r.text[:160]}")
    return {"token": r.json().get("token")}


def _norm_turn(text: str) -> str:
    """Punctuation/case/whitespace-insensitive form of a seller turn — a final turn
    that differs from its speculative twin only cosmetically must not count as new."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


@app.websocket("/api/coach/ws")
async def coach_ws(ws: WebSocket) -> None:
    """Live NEPQ coach. The browser transcribes the seller's audio and sends each
    completed turn up; we gate it (key-moment), run the cached-handbook coach, and push
    a structured card back. Auth is by the session cookie — the http session-gate
    middleware doesn't cover WebSockets, so we verify here.

    Protocol — client→server: {"type":"hello","profile":{…}} once, then
    {"type":"turn","text":"<seller utterance>"} per completed seller turn.
    server→client: {"type":"thinking","id":n} when a card is being generated, then a
    STREAM of {"type":"card","id":n,"card":{…,"streaming":true}} partials as the model
    generates (so the rep reads the SAY line as it forms — no waiting for the full card),
    a final {"type":"card","id":n,"card":{…,"streaming":false}}, or {"type":"skip"|"error",…}.

    Card generation runs in a CANCELLABLE side task, decoupled from the receive loop: a
    fresh key-moment turn supersedes any in-flight card, so the rep is always coached on
    what JUST happened — the loop never blocks behind a stale turn's generation."""
    if not auth.verify_jwt(ws.cookies.get(COOKIE)):
        await ws.close(code=1008)  # policy violation — not authenticated
        return
    await ws.accept()

    async def _coach_model() -> str | None:
        """Admin-flippable coach model (Settings page → phone_settings 'coach_model',
        10s TTL cache — flips apply mid-call). None → CRM_COACH_MODEL via coach.py."""
        try:
            async with pool().acquire() as conn:
                cfg = await phone_settings.get_cached(conn)
            return str(cfg.get("coach_model") or "") or None
        except Exception:  # noqa: BLE001
            return None

    async def _cache_keepalive() -> None:
        """Keep the ~10k-token handbook prompt-cache HOT for the whole call. The cache
        TTL is 5 min and key moments are routinely further apart, so without this a
        mid-call card pays a cold cache WRITE before its first token (~+1-2s — the
        dominant latency spike). Warms on socket open, then inside every TTL window."""
        while True:
            await coach.prime_cache(model=await _coach_model())
            await asyncio.sleep(240)

    keepalive = asyncio.create_task(_cache_keepalive())
    profile: dict | None = None
    turns: list[str] = []        # COMMITTED seller turns (context); speculative turns excluded
    call_sid: str | None = None  # bound by the client once the call connects (live-transcript save)
    cid = 0
    last_coached = ""            # last turn text we STARTED coaching (speculative/final dedup)
    current: asyncio.Task | None = None

    async def _coach_latest(target_cid: int, snapshot: list[str]) -> None:
        """Stream ONE card for the given turn snapshot. Cancellable: if a newer key-moment
        turn lands, this is cancelled mid-stream and a new one starts on the latest text."""
        snapshot = [t for t in snapshot if t.strip()]
        if not snapshot:
            return
        text = snapshot[-1]
        await ws.send_json({"type": "thinking", "id": target_cid})
        acc: list[str] = []
        decided = nocoach = False  # decided: seen enough to rule out the NOCOACH sentinel?
        try:
            async for chunk in coach.stream_nepq_coach(snapshot, profile, model=await _coach_model()):
                acc.append(chunk)
                if not decided:
                    head = "".join(acc).lstrip()
                    if len(head) < len(coach.NOCOACH):
                        continue  # hold until we can tell card vs NOCOACH
                    decided = True
                    nocoach = head.startswith(coach.NOCOACH)
                    if nocoach:
                        break  # not a key moment after all — stop, show nothing
                # stream the card as it forms (SAY fills in live, then READ/WHY settle)
                partial = coach.parse_card("".join(acc), text)
                partial["streaming"] = True
                await ws.send_json({"type": "card", "id": target_cid, "card": partial})
        except coach.CoachError as e:
            await ws.send_json({"type": "error", "id": target_cid, "message": str(e)[:200]})
            return
        full = "".join(acc).strip()
        if nocoach or not full or full.startswith(coach.NOCOACH):
            await ws.send_json({"type": "skip", "id": target_cid})
        else:
            final = coach.parse_card(full, text)
            final["streaming"] = False
            await ws.send_json({"type": "card", "id": target_cid, "card": final})

    async def _supersede() -> None:
        """Stop the in-flight card (if any) so only one task ever writes to the socket.
        Awaits the task whether or not it's done, so its result/exception is retrieved
        (no 'task exception never retrieved' warnings) before a fresher card starts."""
        nonlocal current
        if current is not None:
            if not current.done():
                current.cancel()
            try:
                await current
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - superseded
                pass
            current = None

    try:
        while True:
            msg = await ws.receive_json()
            mtype = msg.get("type")
            if mtype == "hello":
                profile = msg.get("profile") or None
                continue
            if mtype == "bind":  # the browser tells us which Twilio call this is
                call_sid = (msg.get("call_sid") or "").strip() or call_sid
                continue
            if mtype != "turn":
                continue
            text = (msg.get("text") or "").strip()
            if not text:
                continue
            # Speculative turns are PROVISIONAL — coach on them for a head start (the seller
            # paused mid-utterance, before AssemblyAI declares end-of-turn) but DON'T commit
            # them to the context. The real end-of-turn turn commits it; if the seller kept
            # talking and the text changed, that longer turn preempts the speculative card.
            if msg.get("speculative"):
                snapshot = turns + [text]
            else:
                turns.append(text)
                snapshot = list(turns)
            # A non-key turn is context only — never preempt a good card mid-stream for it.
            if not coach.is_key_moment(text):
                continue
            # Dedup: a speculative card already covered this text — don't re-spend a
            # Claude call (or worse, CANCEL its healthy in-flight card and restart) when
            # the real turn lands right after it. Compared punctuation/case-insensitively:
            # AssemblyAI's end-of-turn/formatting pass re-emits the same words with
            # casing+punctuation, which used to read as "new text" and restart the card.
            if _norm_turn(text) == last_coached:
                continue
            last_coached = _norm_turn(text)
            await _supersede()  # drop any stale in-flight card; coach the freshest turn
            cid += 1
            current = asyncio.create_task(_coach_latest(cid, snapshot))
    except WebSocketDisconnect:
        return
    except Exception:  # noqa: BLE001 - never let one bad message kill the socket loop unexpectedly
        log.exception("coach_ws error")
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass
    finally:
        keepalive.cancel()  # stop re-warming the prompt cache once the call is over
        await _supersede()  # tear down the generation task on disconnect
        # The coach already heard (and we already paid to transcribe) the seller's whole
        # side — persist it as the call's live transcript. Seller-side only; the
        # recording-based pipeline overwrites it whenever recording is on.
        if call_sid and turns:
            transcribe.save_live_transcript_bg(call_sid, list(turns))


# --- Voicemail-drop clips (the call stays on smrtPhone; we inject this audio into it) ---
@app.get("/api/vm/recordings")
async def vm_recordings_list() -> dict:
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, name, mime, created_at FROM crm.vm_recordings ORDER BY created_at DESC"
        )
    return {"recordings": [
        {"id": r["id"], "name": r["name"], "mime": r["mime"], "created_at": r["created_at"].isoformat()}
        for r in rows
    ]}


@app.post("/api/vm/recordings")
async def vm_recordings_create(name: str = Form(...), file: UploadFile = File(...)) -> dict:
    data = await file.read()
    if not data:
        raise HTTPException(400, "empty audio")
    if len(data) > 5_000_000:
        raise HTTPException(413, "recording too large (max 5MB)")
    async with pool().acquire() as conn:
        rid = await conn.fetchval(
            "INSERT INTO crm.vm_recordings(name, mime, audio) VALUES($1,$2,$3) RETURNING id",
            (name or "").strip() or "Voicemail", file.content_type or "audio/webm", data,
        )
    return {"ok": True, "id": rid}


@app.get("/api/vm/recordings/{rid}/audio")
async def vm_recording_audio(rid: int) -> Response:
    async with pool().acquire() as conn:
        row = await conn.fetchrow("SELECT mime, audio FROM crm.vm_recordings WHERE id=$1", rid)
    if not row:
        raise HTTPException(404, "not found")
    return Response(content=bytes(row["audio"]), media_type=row["mime"])


@app.delete("/api/vm/recordings/{rid}")
async def vm_recording_delete(rid: int) -> dict:
    async with pool().acquire() as conn:
        await conn.execute("DELETE FROM crm.vm_recordings WHERE id=$1", rid)
    return {"ok": True}


@app.get("/api/dialer/agents")
async def dialer_agents() -> dict:
    """Blind-transfer targets: teammates with a direct number on file. The
    crm.team_members.smrtphone column is a historical name — it just holds the
    teammate's phone number."""
    try:
        async with pool().acquire() as conn:
            rows = await conn.fetch(
                "SELECT name, smrtphone AS number FROM crm.team_members "
                "WHERE smrtphone IS NOT NULL AND btrim(smrtphone) <> '' ORDER BY name"
            )
        agents = [{"name": r["name"], "number": r["number"]} for r in rows]
    except Exception:  # noqa: BLE001 — table may be empty/missing; manual entry still works
        agents = []
    return {"agents": agents}


class TransferIn(BaseModel):
    call_sid: str
    to_number: str
    in_call_number: str | None = None  # the lead's number (the other in-call party)
    warm: bool = False


@app.post("/api/calls/transfer")
async def transfer_call_ep(body: TransferIn) -> dict:
    """Pass a live call to another agent/number. warm=False → blind transfer (you drop,
    lead↔target bridged). warm=True → add the target as a conference participant first.
    Allowlist-gated like every other outbound action."""
    if _test_blocked(body.to_number):
        return {"ok": False, "blocked": True, "reasons": [_TEST_REASON]}
    # Blind transfer: live-redirect the PSTN child leg (the lead) to dial the target;
    # the agent's browser leg drops. Warm transfer needs a conference rebuild — TODO.
    if body.warm:
        return {"ok": False, "error": "warm transfer isn't supported yet — use blind"}
    try:
        kids = await twilio_telephony.child_calls(body.call_sid)
        live = next((c for c in kids if c.get("status") == "in-progress"), None)
        if not live:
            return {"ok": False, "error": "no live leg found to transfer"}
        caller = await twilio_telephony.allowed_caller_id(None)
        twiml_url = twilio_telephony.public_url(twilio_telephony.sign_query(
            "/api/twilio/hooks/transfer-twiml",
            {"to": twilio_telephony.normalize_e164(body.to_number), "callerid": caller},
        ))
        await twilio_telephony.redirect_call(live["sid"], twiml_url)
        return {"ok": True, "warm": False, "raw": {"redirected": live["sid"]}}
    except twilio_telephony.TwilioError as e:
        return {"ok": False, "error": str(e)[:200]}


@app.get("/api/calls/latest-outbound")
async def latest_outbound(phone: str) -> dict:
    """The most recent OUTBOUND call to `phone` + its classified outcome — the auto-dialer
    uses this (keyed on a fresh CallSid) to learn answered/no-answer when the Twilio Call
    object didn't surface a CallSid. Same ~1-min disposition lag as the per-sid endpoint."""
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT call_sid, status, created_at FROM crm.call_logs "
            "WHERE direction LIKE 'outbound%' AND right(regexp_replace(to_phone,'\\D','','g'),10) = $1 "
            "ORDER BY created_at DESC LIMIT 1",
            compliance.last10(phone),
        )
    if not row:
        return {"found": False, "status": "pending"}
    outcome = {"completed": "answered", "busy": "no_answer", "no-answer": "no_answer",
               "failed": "failed", "canceled": "no_answer"}.get(row["status"] or "", "pending")
    return {"found": True, "call_sid": row["call_sid"], "status": outcome,
            "disposition": row["status"], "created_at": str(row["created_at"])}


class TemplateSmsIn(BaseModel):
    template_id: int
    to: str | None = None  # defaults to the lead's primary phone


@app.post("/api/leads/{podio_item_id}/sms/template")
async def post_template_sms(podio_item_id: int, body: TemplateSmsIn) -> dict:
    """Render a first-party template (crm.sms_templates) and send it — compliance-
    gated, STOP footer appended (the no-answer fallback step of an auto-dial strategy)."""
    async with pool().acquire() as conn:
        sl = await conn.fetchrow("SELECT slim FROM crm.items WHERE podio_item_id=$1", podio_item_id)
    lead = project_lead({"slim": sl["slim"]}) if sl and sl["slim"] else {}
    to = body.to or ((lead.get("phones") or [None])[0])
    if not to:
        raise HTTPException(400, "no phone number on file")
    if _test_blocked(to):  # TEST-MODE allowlist hard stop
        return {"ok": False, "blocked": True, "reasons": [_TEST_REASON]}
    async with pool().acquire() as conn:
        supp = {compliance.last10(to)} if await compliance.is_suppressed(conn, [to]) else set()
        tpl = await conn.fetchval(
            "SELECT body FROM crm.sms_templates WHERE id=$1 AND enabled", body.template_id
        )
    verdict = compliance.evaluate([to], lead.get("market_state"), supp)
    if not verdict["callable"]:
        return {"ok": False, "blocked": True, "reasons": verdict["reasons"]}
    if not tpl:
        return {"ok": False, "blocked": False, "error": "no such template"}
    msg = _render_template(tpl, lead)
    if STOP_FOOTER.strip().lower() not in msg.lower():
        msg += STOP_FOOTER
    try:
        res = await telephony.send_sms(to, msg, podio_item_id=podio_item_id)
        return {"ok": True, "to": to, "result": res}
    except telephony.TelephonyError as e:
        return {"ok": False, "blocked": False, "error": str(e)[:200]}


# --- Slack tag punch-out (task #8): escalate a lead to Slack + mirror agent clock-out --
class LeadSlackIn(BaseModel):
    note: str | None = None
    tag_managers: bool = True


@app.post("/api/leads/{podio_item_id}/slack")
async def lead_slack(
    podio_item_id: int, body: LeadSlackIn, crm_session: str | None = Cookie(default=None)
) -> dict:
    """Punch a lead out to the team Slack tag channel (optionally @-tagging managers)."""
    agent = (auth.verify_jwt(crm_session) or {}).get("name")
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {DETAIL_COLS} FROM crm.items WHERE podio_item_id=$1 AND NOT deleted",
            podio_item_id,
        )
    if not row:
        raise HTTPException(404, "lead not found")
    lead = project_lead(dict(row))
    try:
        return await slack.post_lead(lead, agent, body.note, body.tag_managers)
    except slack.SlackError as e:
        raise HTTPException(400, str(e))


class DeskStatusIn(BaseModel):
    status: str
    prev: str | None = None
    silent: bool = False  # presence-only sync (auto On-Call flips) — never Slack


@app.post("/api/desk/status")
async def desk_status(body: DeskStatusIn, crm_session: str | None = Cookie(default=None)) -> dict:
    """Record the agent's punch state in the presence store (feeds the team
    dashboard wall live) and mirror it to Slack. Only manual punch states go to
    Slack — the automatic On-Call flip on every dial would spam the channel.
    Best-effort: a Slack failure never blocks the UI status change."""
    u = auth.verify_jwt(crm_session) or {}
    if body.status in ("Available", "Break", "Lunch", "On-Call"):
        presence.set_status(u.get("email"), u.get("name"), body.status)
    if body.silent or body.status not in ("Available", "Break", "Lunch"):
        return {"ok": True, "skipped": True}
    try:
        return await slack.post_status(u.get("name"), body.status, body.prev)
    except slack.SlackError as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/reminders")
async def reminders(crm_session: str | None = Cookie(default=None)) -> dict:
    """Overdue follow-ups that need clearing — the agent's 'to-clear' counter. A
    reminder stays until the lead is WORKED (a disposition is logged today).
    Agents see their own; managers see the team's."""
    user = auth.verify_jwt(crm_session) or {}
    is_manager = bool(user.get("is_manager"))
    me = user.get("name")
    s = get_settings()
    today = datetime.now(ZoneInfo("America/New_York")).date()
    closed = [x.lower() for x in CLOSED_STATUSES]
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT podio_item_id, app_item_id, title, link, slim, follow_up "
            "FROM crm.items i WHERE app_id=$1 AND NOT deleted AND follow_up < $2 "
            "  AND (lead_status IS NULL OR lower(lead_status) <> ALL($3::text[])) "
            "  AND NOT EXISTS (SELECT 1 FROM crm.dispositions d WHERE d.podio_item_id = i.podio_item_id "
            "    AND (d.created_at AT TIME ZONE 'America/New_York')::date = $2) "
            "ORDER BY follow_up ASC LIMIT 300",
            s.app_seller_leads, today, closed,
        )
    out = []
    for r in rows:
        lead = project_lead(dict(r))
        assigned = (lead.get("assigned_to") or {}).get("title")
        if not is_manager and not (me and assigned and reports._name_match(assigned, me)):
            continue
        out.append({
            "podio_item_id": lead["podio_item_id"],
            "name": lead.get("full_name") or lead.get("title"),
            "phone": (lead.get("phones") or [None])[0],
            "follow_up": str(r["follow_up"]),
            "days_overdue": (today - r["follow_up"]).days,
            "assigned_to": assigned,
            "lead_status": lead.get("lead_status"),
        })
        if len(out) >= 60:
            break
    return {"count": len(out), "has_more": len(rows) >= 300, "reminders": out}


@app.get("/api/stream")
async def stream(crm_session: str | None = Cookie(default=None)) -> StreamingResponse:
    """Server-Sent Events: live item changes pushed from the webhook pipeline.
    Doubles as the presence heartbeat — an open stream IS "online"; the finally
    clears it the moment the tab closes."""
    u = auth.verify_jwt(crm_session) or {}

    async def gen():
        presence.connect(u.get("email"), u.get("name"))
        try:
            yield "event: ping\ndata: connected\n\n"
            async for data in broadcaster.subscribe():
                yield f"data: {data}\n\n"
        finally:
            presence.disconnect(u.get("email"))

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
