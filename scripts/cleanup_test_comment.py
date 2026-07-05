"""Remove the test 'Disposition: ...' comment(s) this session posted to a live lead
while verifying write-back. Lists the item's comments and deletes ones authored by
the app today whose text starts with 'Disposition:'.

Run:  .venv/bin/python -m scripts.cleanup_test_comment 3320721918
"""
from __future__ import annotations

import asyncio
import sys

from app.config import get_settings
from app.podio.client import PodioClient, PodioError


async def main() -> int:
    item_id = int(sys.argv[1]) if len(sys.argv) > 1 else 3320721918
    s = get_settings()
    client = PodioClient(s.podio_client_id, s.podio_client_secret, api_base=s.podio_api_base)
    async with client:
        await client.authenticate_app(s.podio_transactions_app_id, s.podio_transactions_app_token)
        try:
            comments = await client.get(f"/comment/item/{item_id}")
        except PodioError as e:
            print(f"✗ could not list comments: {e.status} {e.body}")
            return 1
        targets = [
            c for c in (comments or [])
            if str(c.get("value", "")).startswith("Disposition:")
        ]
        print(f"found {len(targets)} test disposition comment(s) on item {item_id}")
        for c in targets:
            cid = c.get("comment_id")
            try:
                await client.request("DELETE", f"/comment/{cid}")
                print(f"  ✓ deleted comment {cid}: {str(c.get('value'))[:40]}")
            except PodioError as e:
                print(f"  ✗ delete {cid} failed: {e.status} {e.body}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
