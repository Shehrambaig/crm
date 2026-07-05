# CRM-owned Twilio account — setup runbook

The CRM's telephony layer (calls, SMS, inbound routing, multi-line power dialer)
runs first-party on Twilio once the `TWILIO_*` keys land in `.env`. Until then it
falls back to smrtPhone automatically (`CRM_TELEPHONY_PROVIDER=auto`). smrtPhone
is a Twilio reseller, so this cutover changes who mints tokens and owns numbers —
the browser softphone (`web/src/dialer.ts`) is the same Twilio Voice SDK either way.

## 1. Account-side steps (human, one-time)

1. Create the Twilio account (or use the existing org account) → note the
   **Account SID** + **Auth Token** (Console → Account Info).
2. **Buy or port numbers** (Console → Phone Numbers). At minimum one voice+SMS
   local number to be `TWILIO_FROM`. Porting the existing smrtPhone numbers is a
   Twilio port-in request (2–4 weeks; smrtPhone must release them).
3. **A2P 10DLC registration** (required for production SMS — carriers filter
   unregistered traffic): Console → Messaging → Regulatory Compliance → register
   the brand, then a campaign, then attach the numbers. ~10–15 days approval.
4. Recommended for caller-ID reputation: **Trust Hub / SHAKEN** registration and
   CNAM. Rotate/monitor numbers flagged "Spam Likely".

## 2. Wire the account to the CRM (scripted)

```bash
# put these two in .env first:
#   TWILIO_ACCOUNT_SID=ACxxxxxxxx
#   TWILIO_AUTH_TOKEN=xxxxxxxx
.venv/bin/python scripts/twilio_provision.py \
    --base https://<public-base-url> --all-numbers
```

The script creates an API key, a "CRM Dialer" TwiML app pointing at
`{base}/api/twilio/hooks/voice`, wires every number's inbound voice/SMS webhooks
to the CRM, and prints the full `.env` block (`TWILIO_API_KEY_SID/SECRET`,
`TWILIO_TWIML_APP_SID`, `TWILIO_FROM`, `CRM_PUBLIC_BASE_URL`). Paste it, restart
uvicorn, and `/api/dialer/config` starts returning `provider: "twilio"`.

**Dev note:** Twilio must be able to reach the backend. Locally run
`ngrok http 8099` and use the ngrok URL as `--base` / `CRM_PUBLIC_BASE_URL`
(re-run the provision script when the tunnel URL changes). Webhooks are
authenticated with `X-Twilio-Signature` against this public base.

Keep `CRM_DIAL_TEST_NUMBERS` set to the test numbers until the live smoke test
passes — it hard-blocks dials/SMS to anything else on both providers.

## 3. What switches over (no frontend changes needed)

| Surface | smrtPhone (fallback) | Twilio (CRM-owned) |
|---|---|---|
| Browser softphone token | chromeapi `getChromeDialerConfigs` | CRM-minted Voice access token |
| Manual call | chromeapi `getToken` params | TwiML app → `/api/twilio/hooks/voice` re-gates + `<Dial>` |
| Call outcome | `getRecentCalls` polling | status callbacks → `crm.call_logs` |
| Post-call notes/disposition | chromeapi `saveCallNotes` | `crm.call_logs` (first-party) |
| SMS send | `sendSmsFromDialer` | Messages API (needs A2P) |
| Inbound SMS / STOP | unauthenticated best-effort webhook | signed `/api/twilio/hooks/sms` → suppression |
| Inbound calls | smrtPhone dashboard call flows | `/api/twilio/hooks/inbound`: simul-ring agents' browser Devices (+ `TWILIO_INBOUND_RING` numbers) → recorded voicemail + transcription (`crm.inbound_voicemails`, `GET /api/twilio/voicemails`) |
| Power dialer | smrtDialer campaign puppet (audio bridge never proven) | `app/twilio_dialer.py`: agent parks in a conference, backend originates N lines with AMD, first human bridges with real audio, machines get server-side VM drop, <3% abandonment governor |
| Transfer | chromeapi (reverse-engineered) | blind transfer via leg redirect (warm: TODO) |

## 4. Live smoke test (once keys are in)

1. `.env`: keys + `CRM_DIAL_TEST_NUMBERS=+1662399XXXX` (the test cell).
2. Manual call from the lead's Call button → rings, 2-way audio, and a
   `crm.call_logs` row appears with status transitions.
3. Text the CRM number "STOP" → row in `crm.inbound_sms` + `crm.suppression`.
4. Call the CRM number from the test cell → browser Device rings (agent logged
   in) → no answer → voicemail recorded + transcribed.
5. `?powerdialer` board (provider auto-detects): 2 test leads, 2 lines, Start →
   agent leg parks, both dial; answer one live and let the other hit voicemail →
   VM clip drops (clip must be MP3/WAV — browser-recorded webm clips are only
   for the in-browser drop; upload an MP3 in Set Strategy).

## 5. Known seams / follow-ups

* **VM clips**: Twilio `<Play>` needs MP3/WAV — add an ffmpeg transcode for the
  existing webm clips, or record fresh MP3s.
* **Warm transfer** on Twilio path (conference rebuild) — blind works.
* **SMS templates** still render from smrtPhone's inbox — migrate the 10
  templates into a CRM table before smrtPhone is cancelled.
* **Call recordings**: `TWILIO_RECORD_CALLS=1` turns on dual-channel recording
  (metadata → `crm.call_logs`), but leave off until the all-party-consent
  disclosure flow exists (12 states).
* **Podio Communications sync**: smrtPhone-era calls reached Podio via its own
  sync; Twilio-era calls live in `crm.call_logs`. If Podio needs them, add a
  push in the disposition/notes flow.
* Inbound ring group currently = every `crm.team_members` row with an email
  (unregistered Devices simply don't ring) — tighten to persisted desk status
  when status persistence lands.
