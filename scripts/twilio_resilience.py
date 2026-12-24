"""Apply the telephony resilience settings to the LIVE Twilio account (idempotent).

  1. TwiML app StatusCallback -> /api/twilio/hooks/status
     The agent's browser leg then reports its end to the CRM, which cancels a
     manual call's still-ringing seller leg (that leg is REST-originated, so it is
     not a Twilio child of the agent leg and nothing else would stop it).
  2. Every number routed to this CRM: VoiceFallbackUrl -> the STATIC
     fallback-voice.xml (nginx), so a caller gets a voicemail prompt instead of
     Twilio's "application error" while the app restarts; SmsFallbackUrl likewise;
     StatusCallback -> /api/twilio/hooks/status (missed-call detection when the
     caller hangs up mid-ring). Numbers routed elsewhere are skipped.
  3. Every Messaging Service: FallbackUrl -> the static fallback-sms.xml (a
     Messaging Service overrides each number's own SMS URLs).

DRY RUN by default — prints what it would change. Pass --apply to write.

    python scripts/twilio_resilience.py --base https://crm.360homeoffers.com
    python scripts/twilio_resilience.py --base https://crm.360homeoffers.com --apply
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings  # noqa: E402

API = "https://api.twilio.com/2010-04-01"
MSG_API = "https://messaging.twilio.com/v1"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="public https base, e.g. https://crm.360homeoffers.com")
    ap.add_argument("--apply", action="store_true", help="actually write (default: dry run)")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    if not base.startswith("https://"):
        sys.exit("--base must be https://")

    s = get_settings()
    acct = s.twilio_account_sid
    auth = (s.twilio_api_key_sid, s.twilio_api_key_secret) if s.twilio_api_key_sid else (acct, s.twilio_auth_token)
    if not (acct and all(auth)):
        sys.exit("Twilio credentials missing in .env")

    want_status = f"{base}/api/twilio/hooks/status"
    voice_fb = f"{base}/twilio/fallback-voice.xml"
    sms_fb = f"{base}/twilio/fallback-sms.xml"
    mode = "APPLY" if args.apply else "DRY RUN"
    print(f"== {mode} against account {acct[:6]}… ==")

    with httpx.Client(auth=auth, timeout=30.0) as c:
        # sanity: the static fallback must actually be served before we point Twilio at it
        for url in (voice_fb, sms_fb):
            r = httpx.get(url, timeout=15.0)
            if r.status_code != 200 or "<Response" not in r.text:
                sys.exit(f"{url} is not serving TwiML (HTTP {r.status_code}) — deploy the frontend first")

        def post(url: str, data: dict, what: str) -> None:
            print(("  set " if args.apply else "  would set ") + what)
            if args.apply:
                r = c.post(url, data=data)
                r.raise_for_status()

        # 1) TwiML app status callback
        if s.twilio_twiml_app_sid:
            app = c.get(f"{API}/Accounts/{acct}/Applications/{s.twilio_twiml_app_sid}.json").json()
            if app.get("status_callback") != want_status:
                post(f"{API}/Accounts/{acct}/Applications/{s.twilio_twiml_app_sid}.json",
                     {"StatusCallback": want_status, "StatusCallbackMethod": "POST"},
                     f"TwiML app {s.twilio_twiml_app_sid} StatusCallback -> {want_status}")
            else:
                print(f"  ok   TwiML app StatusCallback already {want_status}")

        # 2) numbers — only the ones whose voice webhook is THIS CRM. A number routed
        #    elsewhere (e.g. a hosted voice agent) is left alone: our fallback would be
        #    wrong for it and our status hook would log its calls as missed.
        nums = c.get(f"{API}/Accounts/{acct}/IncomingPhoneNumbers.json", params={"PageSize": 200}).json()
        for n in nums.get("incoming_phone_numbers", []):
            if not (n.get("voice_url") or "").startswith(base + "/"):
                print(f"  skip {n['phone_number']} — voice webhook is not this CRM ({(n.get('voice_url') or 'none')[:60]})")
                continue
            want = {}
            if n.get("voice_fallback_url") != voice_fb:
                want.update({"VoiceFallbackUrl": voice_fb, "VoiceFallbackMethod": "GET"})
            if (n.get("sms_url") or "").startswith(base + "/") and n.get("sms_fallback_url") != sms_fb:
                want.update({"SmsFallbackUrl": sms_fb, "SmsFallbackMethod": "GET"})
            # The number's own StatusCallback is the only webhook Twilio documents as
            # firing when a caller hangs up while agents are still ringing — the
            # missed-call record depends on it.
            if n.get("status_callback") != want_status:
                want.update({"StatusCallback": want_status, "StatusCallbackMethod": "POST"})
            if not want:
                print(f"  ok   {n['phone_number']} fallbacks + status callback already set")
                continue
            post(f"{API}/Accounts/{acct}/IncomingPhoneNumbers/{n['sid']}.json", want,
                 f"{n['phone_number']}: " + ", ".join(k for k in want if not k.endswith("Method")))

        # 3) messaging services
        svcs = c.get(f"{MSG_API}/Services", params={"PageSize": 50}).json()
        for svc in svcs.get("services", []):
            if svc.get("fallback_url") == sms_fb:
                print(f"  ok   messaging service {svc['sid']} fallback already set")
                continue
            post(f"{MSG_API}/Services/{svc['sid']}",
                 {"FallbackUrl": sms_fb, "FallbackMethod": "GET"},
                 f"messaging service {svc['sid']} ({svc.get('friendly_name')}) FallbackUrl -> static TwiML")

    if not args.apply:
        print("\nnothing written — re-run with --apply")


if __name__ == "__main__":
    main()
