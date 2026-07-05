# Legacy smrtPhone integration (removed 2026-07-02)

The CRM went full-Twilio on 2026-07-02. These modules drove the previous smrtPhone
integration and are kept only as reference for the reverse-engineered protocols
(chromeapi tokens, the smrtDialer campaign "run3" web-app API, Pusher call events).

They are OUTSIDE the import path — nothing in `app/` imports them. Do not re-add
without a deliberate decision; the live system has no smrtPhone dependency.

- `smrtphone.py` — chromeapi client (voiceout, SMS, templates, call status via Pusher)
- `smrtdialer_campaign.py` — the web-app campaign puppet (session/campaign control)
- `powerdialer_runner.py` — in-process orchestrator over the puppet
