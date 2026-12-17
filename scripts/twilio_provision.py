"""One-shot provisioning for the CRM's own Twilio account.

Given a fresh account's TWILIO_ACCOUNT_SID + TWILIO_AUTH_TOKEN (and the public
URL Twilio should call back), this creates everything the CRM's telephony layer
needs and prints the .env lines to paste:

  1. An API key pair          -> mints the browser Device's voice tokens
  2. A "CRM Dialer" TwiML app -> Voice URL = {base}/api/twilio/hooks/voice
  3. Number webhooks          -> Voice = {base}/api/twilio/hooks/inbound
                                 SMS   = {base}/api/twilio/hooks/sms

Idempotent-ish: reuses an existing "CRM Dialer" TwiML app instead of creating
duplicates; number wiring only touches the numbers you pass (or --all-numbers).

Usage (from the repo root, with TWILIO_ACCOUNT_SID/TWILIO_AUTH_TOKEN in .env or
the environment):

    .venv/bin/python scripts/twilio_provision.py --base https://crm.example.com \
        --numbers +16625551234,+16625555678        # or --all-numbers
    .venv/bin/python scripts/twilio_provision.py --base https://x.ngrok.app --skip-numbers

What it does NOT do (account-side, human-only):
  * create the Twilio account / add billing
  * buy or port numbers (Console -> Phone Numbers -> Buy)
  * A2P 10DLC brand + campaign registration (required for production SMS)
  * CNAM / Trust Hub / SHAKEN registration for caller-ID reputation
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings  # noqa: E402 — .env is the cred source

API = "https://api.twilio.com/2010-04-01"
APP_NAME = "CRM Dialer"


def die(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def rest(client: httpx.Client, sid: str, method: str, path: str, data: dict | None = None) -> dict:
    r = client.request(method, f"{API}/Accounts/{sid}{path}", data=data)
    if r.status_code >= 400:
        die(f"Twilio {method} {path} -> {r.status_code}: {r.text[:300]}")
    return r.json() if r.content else {}


def main() -> None:
    ap = argparse.ArgumentParser(description="Provision the CRM's Twilio account")
    ap.add_argument("--base", required=True, help="public HTTPS base Twilio calls back (prod domain or ngrok)")
    ap.add_argument("--numbers", default="", help="comma-separated E.164 numbers to wire webhooks on")
    ap.add_argument("--all-numbers", action="store_true", help="wire webhooks on EVERY account number")
    ap.add_argument("--skip-numbers", action="store_true", help="only create the API key + TwiML app")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    if not base.startswith("https://"):
        die("--base must be an https:// URL (Twilio requires TLS webhooks)")

    s = get_settings()
    if not (s.twilio_account_sid and s.twilio_auth_token):
        die("set TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN in .env first (Console -> Account Info)")
    acct = s.twilio_account_sid

    with httpx.Client(auth=(acct, s.twilio_auth_token), timeout=30.0) as client:
        # 1) API key pair (the secret is shown ONCE — it goes straight into .env)
        key = rest(client, acct, "POST", "/Keys.json", {"FriendlyName": "crm-dialer-key"})
        print(f"created API key {key['sid']}")

        # 2) TwiML app — reuse by friendly name so re-runs don't litter the account
        apps = rest(client, acct, "GET", f"/Applications.json?FriendlyName={APP_NAME.replace(' ', '%20')}")
        existing = (apps.get("applications") or [])
        voice_url = f"{base}/api/twilio/hooks/voice"
        if existing:
            app_sid = existing[0]["sid"]
            rest(client, acct, "POST", f"/Applications/{app_sid}.json",
                 {"VoiceUrl": voice_url, "VoiceMethod": "POST",
                  # agent-leg end -> CRM cancels a still-ringing manual seller leg
                  "StatusCallback": f"{base}/api/twilio/hooks/status", "StatusCallbackMethod": "POST"})
            print(f"updated TwiML app {app_sid} -> {voice_url}")
        else:
            app = rest(client, acct, "POST", "/Applications.json",
                       {"FriendlyName": APP_NAME, "VoiceUrl": voice_url, "VoiceMethod": "POST",
                        "StatusCallback": f"{base}/api/twilio/hooks/status", "StatusCallbackMethod": "POST"})
            app_sid = app["sid"]
            print(f"created TwiML app {app_sid} -> {voice_url}")

        # 3) Number webhooks
        first_number: str | None = None
        if not args.skip_numbers:
            inv = rest(client, acct, "GET", "/IncomingPhoneNumbers.json?PageSize=200")
            numbers = inv.get("incoming_phone_numbers", [])
            if not numbers:
                print("NOTE: the account owns no numbers yet — buy one in the Console, then re-run")
            wanted = {n.strip() for n in args.numbers.split(",") if n.strip()}
            for n in numbers:
                if not args.all_numbers and n["phone_number"] not in wanted:
                    continue
                rest(client, acct, "POST", f"/IncomingPhoneNumbers/{n['sid']}.json", {
                    "VoiceUrl": f"{base}/api/twilio/hooks/inbound",
                    "VoiceMethod": "POST",
                    "SmsUrl": f"{base}/api/twilio/hooks/sms",
                    "SmsMethod": "POST",
                    # static TwiML nginx serves even while the app is down
                    "VoiceFallbackUrl": f"{base}/twilio/fallback-voice.xml",
                    "VoiceFallbackMethod": "GET",
                    "SmsFallbackUrl": f"{base}/twilio/fallback-sms.xml",
                    "SmsFallbackMethod": "GET",
                })
                first_number = first_number or n["phone_number"]
                print(f"wired {n['phone_number']}: inbound voice + SMS -> CRM")
            if (wanted or args.all_numbers) and not first_number:
                print("NOTE: no numbers matched --numbers; webhooks unchanged")

    print("\n--- paste into .env ---------------------------------------------")
    print(f"TWILIO_ACCOUNT_SID={acct}")
    print(f"TWILIO_AUTH_TOKEN={s.twilio_auth_token}")
    print(f"TWILIO_API_KEY_SID={key['sid']}")
    print(f"TWILIO_API_KEY_SECRET={key['secret']}")
    print(f"TWILIO_TWIML_APP_SID={app_sid}")
    print(f"TWILIO_FROM={first_number or '+1XXXXXXXXXX  # a number the account owns'}")
    print(f"CRM_PUBLIC_BASE_URL={base}")
    print("# CRM_TELEPHONY_PROVIDER=auto   # 'auto' switches to Twilio once the above are set")
    print("------------------------------------------------------------------")
    print("restart uvicorn afterwards; /api/dialer/config should then return provider=twilio")


if __name__ == "__main__":
    main()
