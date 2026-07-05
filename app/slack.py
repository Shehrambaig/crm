"""Slack integration for task #8 ("Slack tag punch-out"), in two flavors:

  1. Lead punch-out — an agent escalates / hands off a lead to the team's Slack
     tag channel (SENTRY_TAG_CHANNEL_ID), optionally @-tagging the managers
     (SENTRY_MANAGER_USER_IDS).
  2. Agent clock-out — when an agent flips desk status (Available / Break / Lunch)
     it's mirrored to Slack so managers see who's on/off queue.

Reuses the existing Scout/Sentry bot token. slack_sdk's WebClient is synchronous, so
calls are wrapped in asyncio.to_thread to avoid blocking the FastAPI event loop
(matches how the existing bots call chat_postMessage).
"""
from __future__ import annotations

import asyncio
import re

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from app.config import get_settings

_client: WebClient | None = None

STATUS_EMOJI = {
    "Available": ":large_green_circle:",
    "Break": ":large_yellow_circle:",
    "Lunch": ":fork_and_knife:",
    "On-Call": ":telephone_receiver:",
}


class SlackError(RuntimeError):
    pass


def _get_client() -> WebClient:
    global _client
    if _client is None:
        s = get_settings()
        if not s.slack_bot_token:
            raise SlackError("Slack bot token not configured (SLACK_BOT_TOKEN / SCOUT_BOT_TOKEN)")
        _client = WebClient(token=s.slack_bot_token)
    return _client


def manager_mentions() -> str:
    s = get_settings()
    ids = [i for i in re.split(r"[,\s]+", (s.slack_manager_ids or "").strip()) if i]
    return " ".join(f"<@{i}>" for i in ids)


async def _post(channel: str, text: str) -> dict:
    client = _get_client()
    try:
        resp = await asyncio.to_thread(
            lambda: client.chat_postMessage(
                channel=channel, text=text, unfurl_links=False, unfurl_media=False
            )
        )
        return {"ok": True, "ts": resp.get("ts"), "channel": resp.get("channel")}
    except SlackApiError as e:
        err = e.response.get("error") if getattr(e, "response", None) else str(e)
        raise SlackError(str(err)[:200])


async def post_lead(lead: dict, agent: str | None, note: str | None, tag_managers: bool) -> dict:
    s = get_settings()
    channel = s.slack_tag_channel
    if not channel:
        raise SlackError("no Slack tag channel configured (SENTRY_TAG_CHANNEL_ID)")
    name = lead.get("full_name") or lead.get("title") or "Lead"
    phones = lead.get("phones") or []
    phone = phones[0] if phones else "—"
    addr = lead.get("property_address")
    place = addr.get("formatted") if isinstance(addr, dict) else None
    meta = " · ".join(
        x for x in [
            lead.get("lead_status"), lead.get("lead_temperature"),
            lead.get("market_state"), lead.get("lead_source"),
        ] if x
    )
    parts = [f":zap: *Lead punched out* by *{agent or 'an agent'}*", f"*{name}* · `{phone}`"]
    if meta:
        parts.append(meta)
    if place:
        parts.append(place)
    if note:
        parts.append(f"> {note}")
    if lead.get("link"):
        parts.append(f"<{lead['link']}|Open in Podio>")
    if tag_managers:
        m = manager_mentions()
        if m:
            parts.append(m)
    return await _post(channel, "\n".join(parts))


async def post_status(agent: str | None, status: str, prev: str | None) -> dict:
    s = get_settings()
    channel = s.slack_status_channel or s.slack_tag_channel
    if not channel:
        raise SlackError("no Slack channel configured (CRM_SLACK_STATUS_CHANNEL / SENTRY_TAG_CHANNEL_ID)")
    emoji = STATUS_EMOJI.get(status, ":bust_in_silhouette:")
    verb = "back on queue" if status == "Available" else "punched out"
    text = f"{emoji} *{agent or 'An agent'}* {verb} — *{status}*"
    if prev and prev != status:
        text += f"  _(was {prev})_"
    return await _post(channel, text)


async def auth_test() -> dict:
    """Confirm the token is valid + the bot identity — no channel post."""
    client = _get_client()
    try:
        r = await asyncio.to_thread(client.auth_test)
        return {"ok": True, "bot": r.get("user"), "team": r.get("team"), "bot_id": r.get("bot_id")}
    except SlackApiError as e:
        err = e.response.get("error") if getattr(e, "response", None) else str(e)
        raise SlackError(str(err)[:200])
