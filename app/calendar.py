"""Google Calendar follow-up sync (task #10, part A).

When an agent sets a follow-up via a disposition, push a calendar event — with popup
reminders — to THAT agent's calendar, impersonated through the service account's
domain-wide delegation (reuses the Scout/Sentry `GOOGLE_SERVICE_ACCOUNT_FILE`).

Gated by `CRM_CALENDAR_ENABLED` (default off) and called best-effort, so a calendar
failure never blocks the disposition. Requires the service account to have the
`calendar.events` scope authorized in Google Workspace admin → Security → API controls
→ Domain-wide delegation. The event id is deterministic per lead, so re-setting a
follow-up UPDATES the same event instead of creating duplicates.
"""
from __future__ import annotations

import asyncio
import re

from app.config import get_settings

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


class CalendarError(RuntimeError):
    pass


def _service(impersonate_email: str):
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    s = get_settings()
    if not s.google_service_account_file:
        raise CalendarError("GOOGLE_SERVICE_ACCOUNT_FILE not set")
    creds = service_account.Credentials.from_service_account_file(
        s.google_service_account_file, scopes=SCOPES
    ).with_subject(impersonate_email)
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def _event_id(lead_item_id) -> str:
    # Google event ids are base32hex (chars 0-9 a-v), 5–1024 long. Deterministic per
    # lead so a re-set follow-up updates the same event.
    return "crmfu" + re.sub(r"[^0-9a-v]", "", str(lead_item_id).lower()) or "crmfu0"


async def upsert_followup(agent_email: str, lead: dict, follow_up: str, note: str | None) -> dict:
    """Create/update the follow-up event on `agent_email`'s calendar (off-thread —
    the Google client is synchronous)."""
    return await asyncio.to_thread(_upsert_sync, agent_email, lead, follow_up, note)


def _upsert_sync(agent_email: str, lead: dict, follow_up: str, note: str | None) -> dict:
    from googleapiclient.errors import HttpError

    s = get_settings()
    svc = _service(agent_email)
    name = lead.get("full_name") or lead.get("title") or "Lead"
    phone = (lead.get("phones") or [None])[0]
    desc = "\n".join(
        x for x in [
            f"Lead: {name}",
            f"Phone: {phone}" if phone else None,
            f"Status: {lead.get('lead_status')}" if lead.get("lead_status") else None,
            f"Note: {note}" if note else None,
            lead.get("link"),
            "— auto-created by the CRM when you set a follow-up.",
        ] if x
    )
    eid = _event_id(lead.get("podio_item_id") or 0)
    body = {
        "id": eid,
        "summary": f"\U0001F4DE Follow up: {name}",
        "description": desc,
        "start": {"dateTime": f"{follow_up}T09:00:00", "timeZone": s.crm_calendar_tz},
        "end": {"dateTime": f"{follow_up}T09:15:00", "timeZone": s.crm_calendar_tz},
        "reminders": {
            "useDefault": False,
            "overrides": [
                {"method": "popup", "minutes": 0},
                {"method": "popup", "minutes": 60},
            ],
        },
    }
    try:
        return svc.events().insert(calendarId="primary", body=body).execute()
    except HttpError as e:
        status = getattr(getattr(e, "resp", None), "status", None)
        if status == 409:  # already exists → update in place
            body.pop("id", None)
            return svc.events().update(calendarId="primary", eventId=eid, body=body).execute()
        raise CalendarError(f"{status}: {str(e)[:160]}")


def delete_followup(agent_email: str, lead_item_id: int) -> None:
    """Remove a follow-up event (used by tests + when a follow-up is cleared)."""
    from googleapiclient.errors import HttpError

    try:
        _service(agent_email).events().delete(
            calendarId="primary", eventId=_event_id(lead_item_id)
        ).execute()
    except HttpError as e:
        if getattr(getattr(e, "resp", None), "status", None) not in (404, 410):
            raise CalendarError(str(e)[:160])
