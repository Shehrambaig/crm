#!/usr/bin/env python3
"""Backfill team profile photos from Podio into crm.team_members.

Usage (repo root; needs Podio creds + `neon` DSN in ./.env):
    python scripts/pull_avatars.py

For every roster row with a profile_id, fetches the Podio contact, downloads
its profile image (medium size when available, original otherwise) through the
authenticated API, and stores the bytes in crm.team_members.avatar. Idempotent
— re-run any time someone changes their photo. The CRM then serves photos from
its own DB (GET /api/team/avatar/{email}); browsers never touch Podio auth.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from app import db  # noqa: E402
from app.podio.service import get_podio  # noqa: E402


async def main() -> None:
    conn = await db.connect_one()
    # self-sufficient: the columns exist even if the app hasn't restarted yet
    await conn.execute("ALTER TABLE crm.team_members ADD COLUMN IF NOT EXISTS avatar bytea")
    await conn.execute("ALTER TABLE crm.team_members ADD COLUMN IF NOT EXISTS avatar_mime text")

    client = await get_podio()
    token = await client._ensure_token()  # noqa: SLF001 - raw file download needs the bearer
    rows = await conn.fetch(
        """
        SELECT tm.item_id, tm.email, tm.name, tm.podio_user_id, e.avatar_url
          FROM crm.team_members tm
          LEFT JOIN public.employees e
                 ON lower(e.email) = lower(tm.email) AND coalesce(e.avatar_url, '') <> ''
         WHERE tm.email IS NOT NULL AND tm.email <> ''
        """
    )
    ok = 0

    async def fetch_image(http: httpx.AsyncClient, url: str, auth: bool) -> httpx.Response | None:
        headers = {"Authorization": f"OAuth2 {token}"} if auth else {}
        resp = await http.get(url, headers=headers)
        good = resp.status_code == 200 and resp.content and resp.headers.get(
            "content-type", ""
        ).startswith("image/")
        return resp if good else None

    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as http:
        for r in rows:
            try:
                resp, src = None, ""
                # 1) Slack/Gravatar avatar mirrored by the 360proactive sync (public URL)
                if r["avatar_url"]:
                    resp = await fetch_image(http, r["avatar_url"], auth=False)
                    src = "slack"
                # 2) Podio contact photo (authenticated; /contact/user is the endpoint
                #    that actually resolves — /contact/{profile_id} 404s on this org)
                if resp is None and r["podio_user_id"]:
                    prof = await client.get(f"/contact/user/{r['podio_user_id']}")
                    img = (prof or {}).get("image") or {}
                    file_id, link = img.get("file_id"), img.get("link")
                    for url in ([f"{link}/medium"] if link else []) + (
                        [f"https://api.podio.com/file/{file_id}/raw"] if file_id else []
                    ):
                        resp = await fetch_image(http, url, auth=True)
                        if resp is not None:
                            break
                    src = "podio"
                if resp is None:
                    print(f"- {r['email']}: no photo (Slack or Podio)")
                    continue
                mime = resp.headers["content-type"].split(";")[0]
                await conn.execute(
                    "UPDATE crm.team_members SET avatar=$1, avatar_mime=$2 WHERE item_id=$3",
                    resp.content, mime, r["item_id"],
                )
                ok += 1
                print(f"+ {r['email']}: {len(resp.content) // 1024}KB {mime} ({src})")
            except Exception as e:  # noqa: BLE001 - one bad profile shouldn't stop the rest
                print(f"- {r['email']}: {e}")
    print(f"done — {ok}/{len(rows)} avatars stored")
    await conn.close()


asyncio.run(main())
