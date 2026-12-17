#!/usr/bin/env python
"""Backfill inbound texts that Twilio received but never delivered to the CRM.

Between 2026-07-02 (Messaging Service created, inbound_request_url unset) and
2026-07-10 (fixed) every inbound SMS was accepted by Twilio and dropped: the
service owned inbound routing and had no webhook, so /api/twilio/hooks/sms was
never called. The messages survive in Twilio's Messages resource; this pulls
them back and replays them through the same persistence the webhook does.

Idempotent: a message already present (matched on MessageSid in `raw`, falling
back to from/body/received_at for rows written before the jsonb fix) is skipped.
A STOP body still opts the sender out, exactly as the live hook would have.

Usage:  ./.venv/bin/python scripts/backfill_inbound_sms.py [--apply]
Without --apply it is a dry run and writes nothing.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import compliance  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import connect_one  # noqa: E402

APPLY = "--apply" in sys.argv


def _twilio_get(path: str) -> dict:
    s = get_settings()
    sid, tok = s.twilio_account_sid, s.twilio_auth_token
    req = urllib.request.Request(f"https://api.twilio.com/2010-04-01/Accounts/{sid}{path}")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{sid}:{tok}".encode()).decode())
    return json.load(urllib.request.urlopen(req))


def _fetch_inbound() -> list[dict]:
    msgs, page = [], "/Messages.json?PageSize=100"
    while page:
        d = _twilio_get(page)
        msgs += [m for m in d.get("messages", []) if m["direction"] == "inbound"]
        nxt = d.get("next_page_uri")
        page = nxt.split("/Accounts/")[1].split("/", 1)[1] if nxt else None
        page = f"/{page}" if page else None
    return msgs


def _received_at(m: dict) -> datetime:
    # Twilio returns RFC-2822: "Thu, 09 Jul 2026 14:18:50 +0000"
    from email.utils import parsedate_to_datetime
    return parsedate_to_datetime(m["date_created"]).astimezone(timezone.utc)


async def main() -> None:
    msgs = _fetch_inbound()
    print(f"inbound messages in Twilio: {len(msgs)}")
    conn = await connect_one()
    inserted = skipped = stopped = 0
    try:
        for m in msgs:
            sid = m["sid"]
            frm, to, body = m["from"] or "", m["to"] or "", m["body"] or ""
            at = _received_at(m)
            p10 = compliance.last10(frm) or None

            existing = await conn.fetchrow(
                "SELECT id, (raw ? '_backfilled_at') AS backfilled FROM crm.inbound_sms "
                " WHERE raw->>'MessageSid' = $1 "
                "    OR (from_phone IS NOT DISTINCT FROM $2 AND body = $3 AND received_at = $4) "
                " LIMIT 1",
                sid, p10, body, at,
            )

            tokens = {t.strip(".,!?:;()'\"").lower() for t in re.split(r"\s+", body) if t}
            matched_stop = bool(frm) and bool(compliance.STOP_WORDS & tokens)

            # Readers (podio_comms, the to_phone backfill) key off the webhook's
            # TitleCase form fields, so shape `raw` like a webhook post rather than
            # like the REST Message resource; the resource is nested for provenance.
            raw = {
                "From": frm, "To": to, "Body": body, "MessageSid": sid,
                "AccountSid": m.get("account_sid"),
                "NumSegments": m.get("num_segments"),
                "MessagingServiceSid": m.get("messaging_service_sid"),
                "_source": "twilio_messages_api",
                "_backfilled_at": datetime.now(timezone.utc).isoformat(),
                "_message": m,
            }

            if existing and not existing["backfilled"]:
                skipped += 1
                print(f"  skip   {sid} (already present, not a backfill)")
                continue

            if not APPLY:
                inserted += 1
                verb = "REFRESH" if existing else "WOULD  "
                print(f"  {verb} {sid}  stop={matched_stop}  at={at:%Y-%m-%d %H:%M}Z")
                continue

            async with conn.transaction():
                if existing:  # re-shape a row this script wrote earlier
                    await conn.execute(
                        "UPDATE crm.inbound_sms SET raw=$2, to_phone=COALESCE(to_phone,$3) WHERE id=$1",
                        existing["id"], raw, to or None,
                    )
                    print(f"  update {sid}  (raw re-shaped)")
                else:
                    # `raw` bound as a dict — the pool's jsonb codec serializes it
                    # (never json.dumps here).
                    await conn.execute(
                        "INSERT INTO crm.inbound_sms"
                        "(from_phone, to_phone, body, matched_stop, raw, received_at) "
                        "VALUES($1,$2,$3,$4,$5,$6)",
                        p10, to or None, body, matched_stop, raw, at,
                    )
                    print(f"  insert {sid}  stop={matched_stop}  at={at:%Y-%m-%d %H:%M}Z")
                if matched_stop:
                    await compliance.add_suppression(conn, frm, "Inbound STOP (Twilio backfill)", None)
                    stopped += 1
            inserted += 1
    finally:
        await conn.close()

    verb = "inserted" if APPLY else "would insert"
    print(f"\n{verb}={inserted}  skipped={skipped}  suppressions_added={stopped}")
    if not APPLY:
        print("dry run — re-run with --apply to write")


if __name__ == "__main__":
    asyncio.run(main())
