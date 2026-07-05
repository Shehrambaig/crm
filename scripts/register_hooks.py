"""Register Podio webhooks so every item.create/update/delete on the CRM's apps is
delivered live to the CRM's public endpoint. Run this ONCE the CRM webhook receiver
is reachable at a PUBLIC https URL (cloudflared/ngrok for dev, or deployed).

Requires manage-hook rights on the apps → use the dedicated integration user
(PODIO_USERNAME / PODIO_PASSWORD in .env); the single-app Transactions token cannot
create hooks on other apps.

Creating a hook makes Podio immediately POST a `hook.verify` to the URL, which the
running receiver (app/webhooks.py) auto-validates.

Run:   CRM_PUBLIC_URL=https://xxxx.trycloudflare.com .venv/bin/python -m scripts.register_hooks
List:  .venv/bin/python -m scripts.register_hooks --list
"""
from __future__ import annotations

import asyncio
import os
import sys

from app.config import get_settings
from app.podio.client import PodioError
from app.podio.service import get_podio

EVENTS = ("item.create", "item.update", "item.delete")


def _apps(s) -> dict[str, int]:
    return {
        "seller_leads": s.app_seller_leads,
        "communications": s.app_communications,
        "inbound_calls": s.app_inbound_calls,
        "buyers": s.app_buyers,
        "dispositions": s.app_dispositions,
    }


async def main() -> int:
    s = get_settings()
    client = await get_podio()
    apps = _apps(s)

    # optional canary: pass app name(s) to scope --list/registration to just those
    only = [a for a in sys.argv[1:] if a in apps]
    if only:
        apps = {k: v for k, v in apps.items() if k in only}

    if "--list" in sys.argv:
        for name, app_id in apps.items():
            try:
                hooks = await client.get(f"/hook/app/{app_id}/")
                print(f"{name} (app {app_id}): {len(hooks)} hooks")
                for h in hooks:
                    print(f"    id={h.get('hook_id')} type={h.get('type')} "
                          f"status={h.get('status')} url={h.get('url')}")
            except PodioError as e:
                print(f"{name} (app {app_id}): ✗ {e.status} {str(e.body)[:80]}")
        return 0

    base = (os.environ.get("CRM_PUBLIC_URL") or (sys.argv[1] if len(sys.argv) > 1 else "")).rstrip("/")
    if not base.startswith("https://"):
        print("✗ set CRM_PUBLIC_URL to your public https endpoint (Podio requires https:443)")
        return 2
    if not (s.podio_username and s.podio_password):
        print("⚠ PODIO_USERNAME/PASSWORD not set — hook creation needs the integration "
              "user (the Transactions app token can't manage hooks on other apps).")

    for name, app_id in apps.items():
        url = f"{base}/podio/hook/{app_id}"
        for ev in EVENTS:
            try:
                res = await client.post(
                    f"/hook/app/{app_id}/", json={"url": url, "type": ev}
                )
                print(f"✓ {name}/{ev} -> hook_id={res.get('hook_id')} (verifying → {url})")
            except PodioError as e:
                print(f"✗ {name}/{ev}: {e.status} {str(e.body)[:100]}")
    print("\nHooks created. Podio will POST hook.verify to each URL; the running "
          "receiver auto-validates. Check status with --list.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
