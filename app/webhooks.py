"""Podio webhook receiver — the CRM's own live ingestion path.

Podio POSTs form-encoded events (type, item_id, item_revision_id, hook_id, code).
We: (1) answer the hook.verify handshake, (2) fast-ack every event within Podio's
15s window, then (3) process asynchronously — re-fetch the item (the payload only
carries an id), upsert into crm.items (revision-guarded), and broadcast to SSE.

Podio only delivers to a PUBLIC https URL on port 443, so going live needs this
endpoint reachable publicly (tunnel for dev, deploy for prod) + hooks registered.
The processing path below is fully testable locally by simulating Podio's POST.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Request

from app.config import get_settings
from app.crm_store import mark_deleted, upsert_items
from app.db import pool
from app.podio.client import PodioError
from app.podio.service import fetch_item, get_podio, normalize_full
from app.podio_fields import project_lead
from app.realtime import broadcaster

log = logging.getLogger("crm.webhooks")
router = APIRouter()


@router.post("/podio/hook/{app_id}")
async def podio_hook(app_id: int, request: Request, bg: BackgroundTasks) -> dict:
    form = await request.form()
    event_type = form.get("type")
    item_id = form.get("item_id")
    hook_id = form.get("hook_id")
    code = form.get("code")
    revision = form.get("item_revision_id")

    # 1. Verification handshake — echo the code back to activate the hook.
    if event_type == "hook.verify" and hook_id and code:
        try:
            client = await get_podio()
            await client.post(f"/hook/{hook_id}/verify/validate", json={"code": code})
            return {"ok": True, "verified": True}
        except PodioError as e:
            log.error("hook.verify failed: %s", e)
            return {"ok": False, "error": str(e)}

    # 2. Log for audit/idempotency, then fast-ack.
    iid = int(item_id) if item_id and str(item_id).isdigit() else None
    rev = int(revision) if revision and str(revision).isdigit() else None
    event_id: int | None = None
    try:
        async with pool().acquire() as conn:
            event_id = await conn.fetchval(
                "INSERT INTO crm.webhook_events(app_id,item_id,type,revision,raw) "
                "VALUES($1,$2,$3,$4,$5) RETURNING id",
                app_id, iid, event_type, rev, {k: form.get(k) for k in form},
            )
    except Exception:  # noqa: BLE001 - never let logging failure block the ack
        log.exception("failed logging webhook event")

    if iid is not None and event_type:
        bg.add_task(process_event, app_id, event_type, iid, event_id)
    return {"ok": True}


def _assignee(slim) -> str | None:
    if not slim:
        return None
    return (project_lead({"slim": slim}).get("assigned_to") or {}).get("title")


async def process_event(app_id: int, event_type: str, item_id: int, event_id: int | None = None) -> None:
    """Re-fetch + upsert + broadcast. Runs after the 2xx ack is sent. On success the
    audit row's processed_at is stamped — a NULL there past a few minutes means the
    event was received but its processing failed (the monitoring signal)."""
    try:
        if event_type == "item.delete":
            async with pool().acquire() as conn:
                await mark_deleted(conn, item_id)
            broadcaster.publish({"event": "delete", "app_id": app_id, "item_id": item_id})
            await _mark_processed(event_id)
            return

        # capture the prior assignee BEFORE we overwrite the row (pass-off detection)
        async with pool().acquire() as conn:
            old = await conn.fetchrow("SELECT slim FROM crm.items WHERE podio_item_id=$1", item_id)
        old_assignee = _assignee(old["slim"]) if old else None

        item = await fetch_item(item_id)
        row = normalize_full(item)
        async with pool().acquire() as conn:
            await upsert_items(conn, [row])
            new = await conn.fetchrow("SELECT slim, title FROM crm.items WHERE podio_item_id=$1", item_id)
        new_lead = project_lead({"slim": new["slim"]}) if new and new["slim"] else {}
        new_assignee = (new_lead.get("assigned_to") or {}).get("title")

        broadcaster.publish({
            "event": event_type, "app_id": app_id, "item_id": item_id,
            "title": row.get("title"), "revision": row.get("revision"),
        })
        # Pass-off popup: a seller lead got (re)assigned to a different agent → push a
        # targeted event so that agent's open dashboard pops an undismissable alert.
        if app_id == get_settings().app_seller_leads and new_assignee and new_assignee != old_assignee:
            broadcaster.publish({
                "event": "passoff", "app_id": app_id, "item_id": item_id,
                "lead_name": new_lead.get("full_name") or (new["title"] if new else None),
                "assignee": new_assignee, "prev_assignee": old_assignee,
                "phone": (new_lead.get("phones") or [None])[0],
                "status": new_lead.get("lead_status"),
            })
            log.info("passoff: item %s -> %s (was %s)", item_id, new_assignee, old_assignee)
        await _mark_processed(event_id)
        log.info("processed %s for item %s (app %s)", event_type, item_id, app_id)
    except Exception:  # noqa: BLE001
        log.exception("failed processing %s for item %s", event_type, item_id)


async def _mark_processed(event_id: int | None) -> None:
    if event_id is None:
        return
    try:
        async with pool().acquire() as conn:
            await conn.execute(
                "UPDATE crm.webhook_events SET processed_at=now() WHERE id=$1", event_id
            )
    except Exception:  # noqa: BLE001 - the stamp is telemetry, never fail processing over it
        log.exception("could not stamp processed_at for event %s", event_id)
