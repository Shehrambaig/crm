"""Podio mirror freshness backstop: reconciliation poll + webhook health monitor.

Webhooks alone CANNOT keep crm.items fresh — Podio documents three hook death
modes (15 failed calls in 15 min → suspended with events DROPPED; 50 consecutive
failures → silently reverts to unverified, no notification; 200 failures in 7
days → permanently disabled) and even healthy hooks deliver via a low-priority
queue that can lag up to ~30 minutes. Verified 2026-07-02 (see docs/ research +
the June freshness incident: the mirror sat 8 days stale after the prod hooks
were torn down and nothing noticed).

Two periodic jobs, both started from main.py's lifespan when Podio creds exist:

  * sweep_all() — per tracked app, filter items with last_edit_on >= watermark
    (max podio_updated already in crm.items, minus an overlap window) and upsert
    the changed pages. Only CHANGED items are fetched, so a quiet app costs one
    slow-bucket call per sweep. Filter calls are Podio's 250/hr "slow" bucket —
    a 420 aborts the sweep and the next tick resumes where the watermark left it.
  * check_hooks() — list each app's hooks; any of OURS (URL under
    CRM_PUBLIC_BASE_URL) not "active" gets a verify/request, which makes Podio
    POST hook.verify to the receiver (app/webhooks.py auto-validates). Hooks
    pointing at other/old deployments are reported but never touched.

Not covered here by design: deletions (the filter API can't see deleted items —
item.delete webhooks handle those; a periodic full backfill is the nuclear
backstop) and pass-off popups (live webhook path only — reconciled rows upsert
silently, no SSE fanout, to avoid replaying stale assignment changes as popups).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.crm_store import upsert_items
from app.db import pool
from app.podio.client import PodioError
from app.podio.service import get_podio

log = logging.getLogger("crm.reconcile")

# Seller Leads carries ~507 fields/item — 500/page blows Podio's 30s response cap
# (learned in the original backfill), so page conservatively everywhere.
PAGE = 200
# Re-read this far behind the watermark each sweep: covers Podio's documented
# ~30-minute webhook delivery tail plus clock skew. Upserts are idempotent.
OVERLAP = timedelta(minutes=45)


def tracked_apps() -> dict[str, int]:
    s = get_settings()
    return {
        "seller_leads": s.app_seller_leads,
        "communications": s.app_communications,
        "inbound_calls": s.app_inbound_calls,
        "buyers": s.app_buyers,
        "dispositions": s.app_dispositions,
    }


def normalize_filter_item(item: dict, app_id: int) -> dict:
    """Filter-endpoint item → crm.items row (same mapping the backfill uses;
    note current_revision arrives as an OBJECT here, unlike the single-item GET)."""
    rev = item.get("current_revision")
    if isinstance(rev, dict):
        rev = rev.get("revision")
    return {
        "podio_item_id": item["item_id"],
        "app_id": app_id,
        "app_item_id": item.get("app_item_id"),
        "title": item.get("title"),
        "status": item.get("status"),
        "fields_json": item.get("fields") or [],
        "link": item.get("link"),
        "podio_created": _dt(item.get("created_on")),
        "podio_updated": _dt(item.get("last_event_on")),
        "revision": rev,
    }


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _podio_ts(dt: datetime) -> str:
    """Podio filter datetimes are 'YYYY-MM-DD HH:MM:SS' in UTC (matches the UTC
    last_event_on timestamps we store as podio_updated)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def reconcile_app(name: str, app_id: int) -> dict:
    """One app's sweep: pull every item edited since the watermark, upsert."""
    async with pool().acquire() as conn:
        watermark = await conn.fetchval(
            "SELECT max(podio_updated) FROM crm.items WHERE app_id=$1", app_id
        )
    if watermark is None:
        # Never backfilled — reconciliation only tops up an existing mirror.
        return {"app": name, "skipped": "no watermark (run scripts.backfill_leads first)"}

    frm = _podio_ts(watermark - OVERLAP)
    to = _podio_ts(datetime.now(timezone.utc) + timedelta(minutes=5))
    client = await get_podio()
    offset, upserted = 0, 0
    while True:
        res = await client.post(
            f"/item/app/{app_id}/filter/",
            json={
                "filters": {"last_edit_on": {"from": frm, "to": to}},
                "limit": PAGE,
                "offset": offset,
                "sort_by": "last_edit_on",
                "sort_desc": False,  # oldest first → progress survives a mid-sweep abort
            },
        )
        items = res.get("items") or []
        if not items:
            break
        rows = [normalize_filter_item(it, app_id) for it in items]
        async with pool().acquire() as conn:
            await upsert_items(conn, rows)
        upserted += len(rows)
        offset += len(items)
        matching = res.get("filtered") or 0
        if len(items) < PAGE or (matching and offset >= matching):
            break
    return {"app": name, "since": frm, "upserted": upserted}


async def sweep_all() -> list[dict]:
    """Reconcile every tracked app. A 420 (rate-limited) aborts the remainder of
    the sweep — watermarks make the next tick pick up exactly where this stopped."""
    results: list[dict] = []
    for name, app_id in tracked_apps().items():
        try:
            r = await reconcile_app(name, app_id)
            results.append(r)
            if r.get("upserted"):
                log.info("reconciled %s: %s items since %s", name, r["upserted"], r.get("since"))
        except PodioError as e:
            results.append({"app": name, "error": f"{e.status}"})
            if e.status == 420:
                log.warning("reconcile sweep rate-limited at %s — resuming next tick", name)
                break
            log.exception("reconcile failed for %s", name)
        except Exception:  # noqa: BLE001 — one bad app must not kill the loop
            results.append({"app": name, "error": "exception"})
            log.exception("reconcile failed for %s", name)
    # Always log the sweep — silence is how the last staleness incident went unnoticed.
    log.info("reconcile sweep: %s", "; ".join(
        f"{r['app']}={r.get('upserted', r.get('error', r.get('skipped', '?')))}" for r in results
    ))
    return results


async def check_hooks() -> list[dict]:
    """Detect + heal the documented webhook death modes: any of OUR hooks that is
    no longer 'active' gets a verify/request (the receiver completes the handshake).
    Reports apps with no hook at our base at all — that's a registration gap."""
    s = get_settings()
    base = (s.crm_public_base_url or "").rstrip("/")
    client = await get_podio()
    results: list[dict] = []
    for name, app_id in tracked_apps().items():
        try:
            hooks = await client.get(f"/hook/app/{app_id}/")
        except PodioError as e:
            results.append({"app": name, "error": f"{e.status}"})
            continue
        ours = [
            h for h in hooks
            if "/podio/hook/" in (h.get("url") or "")
            and (not base or (h.get("url") or "").startswith(base))
        ]
        if not ours:
            results.append({"app": name, "hooks": 0})
            log.warning("no webhook registered for %s at %s — run scripts.register_hooks", name, base or "(any)")
            continue
        revived = 0
        for h in ours:
            if h.get("status") != "active" and base:  # only re-verify hooks we can actually answer for
                try:
                    await client.post(f"/hook/{h['hook_id']}/verify/request")
                    revived += 1
                    log.warning("hook %s on %s was %s — verification re-requested",
                                h["hook_id"], name, h.get("status"))
                except PodioError:
                    log.exception("could not re-request verification for hook %s", h.get("hook_id"))
        results.append({"app": name, "hooks": len(ours), "revived": revived})
    return results
