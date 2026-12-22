#!/usr/bin/env bash
# NARROW deploy of our own voice agent (app/voice_agent) to the CRM box.
# Unlike deploy_box.sh this does NOT ship the rest of app/ or the frontend, so
# other undeployed working-tree changes (telephony hardening etc.) stay off prod.
# Steps: ship app/voice_agent -> sync ElevenLabs/VOICE_AGENT_* env -> install libs
# -> patch box main.py (idempotent, backed up) -> import + helper check
# (restores main.py and aborts on failure) -> nginx WS check -> restart -> health.
# If the service is unhealthy AFTER the restart, main.py is restored and the service
# restarted again, so a bad deploy can't leave the CRM down.
# Run it when no agent is on a call: the restart drops live calls and coach sessions.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
KEY="$DIR/ssh/shehram.pem"
HOST="ubuntu@100.50.124.237"
# VOICE_DEPLOY_SSH_OPTS: extra ssh options (no spaces inside a value), e.g. a ProxyCommand
# script when the box is not reachable directly from this network.
SSH="ssh -i $KEY -o ConnectTimeout=${VOICE_DEPLOY_TIMEOUT:-15} -o StrictHostKeyChecking=accept-new ${VOICE_DEPLOY_SSH_OPTS:-}"
chmod 600 "$KEY" 2>/dev/null || true

echo "==> shipping app/voice_agent only"
rsync -az -e "$SSH" --delete --exclude='__pycache__/' --exclude='*.pyc' \
  "$DIR/app/voice_agent/" "$HOST:/home/ubuntu/crm/app/voice_agent/"
echo "==> shipping app/auth_sso.py (sign in with Google / Slack)"
rsync -az -e "$SSH" "$DIR/app/auth_sso.py" "$HOST:/home/ubuntu/crm/app/auth_sso.py"

echo "==> syncing voice-agent env (values never printed)"
grep -E '^(ELEVENLABS_API_KEY|anthropic_voice|VOICE_AGENT_[A-Z_]+|GOOGLE_OAUTH_CLIENT_ID|GOOGLE_OAUTH_CLIENT_SECRET|google_client_id|google_client_secret|SLACK_TEAM_ID|SLACK_SIGNIN)=' "$DIR/.env" | $SSH "$HOST" '
  umask 077
  cd /home/ubuntu/crm
  cp .env ".env.bak.voice.$(date +%s)"
  ls -1t .env.bak.voice.* 2>/dev/null | tail -n +4 | xargs -r rm -f   # keep the 3 newest backups
  while IFS= read -r line; do
    key="${line%%=*}"
    grep -v "^${key}=" .env > .env.tmp && mv .env.tmp .env
    printf "%s\n" "$line" >> .env
  done
  chmod 600 .env .env.bak.voice.* 2>/dev/null || true
  echo "  voice-agent keys on box: $(grep -cE "^(ELEVENLABS_API_KEY|VOICE_AGENT_)" .env)"
'

echo "==> box: libs, main.py patch, checks, restart"
$SSH "$HOST" '
  set -e
  cd /home/ubuntu/crm
  ./.venv/bin/python -c "import websockets, dotenv; assert int(websockets.__version__.split(\".\")[0]) >= 13" 2>/dev/null \
    || ./.venv/bin/pip install -q "websockets>=13" "python-dotenv>=1.0"
  ./.venv/bin/python -c "import websockets; print(\"  websockets\", websockets.__version__)"
  # HTTP/2 for the Claude connection (a cancelled draft then keeps the connection open); optional
  ./.venv/bin/python -c "import h2" 2>/dev/null || ./.venv/bin/pip install -q "h2>=4,<5" || echo "  WARNING: h2 not installed - Claude stays on HTTP/1.1"
  # local listening models (voice detector + end-of-turn judge): optional, the agent runs without them
  ./.venv/bin/python -c "import onnxruntime, numpy" 2>/dev/null || ./.venv/bin/pip install -q onnxruntime numpy || echo "  WARNING: onnxruntime/numpy not installed - listening models off"
  ./.venv/bin/python - <<"PY" || echo "  WARNING: listening models failed to load - the agent falls back to its old rules"
import time
from app.voice_agent import ears
vad_cls, st = ears.load()
assert vad_cls and st, "models missing"
v = vad_cls(); t = time.perf_counter()
for _ in range(250): v.feed(bytes([255]) * 160)
vad_ms = (time.perf_counter() - t) / 250 * 1000
st.complete_prob(bytes([255]) * 64000); t = time.perf_counter()
for _ in range(3): st.complete_prob(bytes([255]) * 64000)
print("  listening models OK: voice detector %.2f ms per 20 ms frame, end-of-turn %.0f ms" % (vad_ms, (time.perf_counter() - t) / 3 * 1000))
PY
  BK="app/main.py.bak.voice.$(date +%s)"
  cp app/main.py "$BK"
  ./.venv/bin/python - <<"PY"
p = "app/main.py"; s = open(p).read(); changed = False
if "/api/voice-agent/status" not in s:
    s = s.replace("_OPEN_EXACT = {", "_OPEN_EXACT = {\n    \"/api/voice-agent/status\",  # Twilio status callback, signature-verified", 1); changed = True
if "voice_agent_routes" not in s:
    s += "\n\n# --- own voice agent (test-only) ---\nfrom app.voice_agent import routes as voice_agent_routes  # noqa: E402\napp.include_router(voice_agent_routes.router)\n"; changed = True
if "auth_sso" not in s:
    s += "\n\n# --- sign in with Google / Slack (/auth/*) ---\nfrom app import auth_sso  # noqa: E402\napp.include_router(auth_sso.router)\n"; changed = True
open(p, "w").write(s)
print("  main.py patched" if changed else "  main.py already had the voice agent and the sign-in routes")
PY
  if ! ./.venv/bin/python -c "
import app.main
from app import twilio_telephony as tw
missing=[n for n in (\"_rest\",\"hangup_call\",\"normalize_e164\",\"public_url\",\"sign_path\",\"validate_signature\",\"verify_signed_path\") if not hasattr(tw,n)]
assert \"/api/voice-agent/status\" in app.main._OPEN_EXACT
assert not missing, missing
import os
from dotenv import dotenv_values
env = {**dotenv_values(\".env\"), **os.environ}
from app.config import get_settings
st = get_settings()
assert (getattr(st, \"crm_jwt_secret\", \"\") or getattr(st, \"twilio_auth_token\", \"\")), \"no signing secret set: media-stream tokens would be forgeable\"
assert (env.get(\"VOICE_AGENT_TEST_NUMBERS\") or \"\").strip(), \"VOICE_AGENT_TEST_NUMBERS is empty\"
assert (env.get(\"ELEVENLABS_API_KEY\") or \"\").strip(), \"ELEVENLABS_API_KEY is empty\"
print(\"  box import + helper check OK\")"; then
    cp "$BK" app/main.py; echo "CHECK FAILED - main.py restored, NOT restarted"; exit 1
  fi
  WEB=/var/www/crm/index.html
  if [ -f "$WEB" ] && ! sudo grep -q "/auth/login-buttons.js" "$WEB"; then
    sudo cp "$WEB" "$WEB.bak.sso.$(date +%s)"
    sudo sed -i "s#</head>#  <script defer src=\"/auth/login-buttons.js\"></script>\n  </head>#" "$WEB"
    echo "  login screen: Google / Slack buttons added to index.html (backup kept)"
  fi
  echo "--- nginx /api/ websocket settings ---"
  sudo grep -n -E "location|Upgrade|proxy_read_timeout|proxy_buffering" /etc/nginx/sites-available/crm | head -30
  sudo systemctl restart crm-api
  OK=0
  for i in 1 2 3 4 5 6 7 8; do
    sleep 3
    if [ "$(systemctl is-active crm-api)" = active ] && curl -sf -m 3 http://127.0.0.1:8099/health >/dev/null; then OK=1; break; fi
  done
  if [ "$OK" != 1 ]; then
    echo "UNHEALTHY after restart - rolling back main.py and restarting"
    cp "$BK" app/main.py
    sudo systemctl restart crm-api
    sleep 8
    echo "service after rollback: $(systemctl is-active crm-api)"
    journalctl -u crm-api --since "-60s" --no-pager | grep -iE "error|traceback" | tail -5 || true
    exit 1
  fi
  echo "service: active, local health OK"
  echo "error lines since restart: $(journalctl -u crm-api --since "-40s" --no-pager | grep -icE "error|traceback" || true)"
  ls -1t app/main.py.bak.voice.* 2>/dev/null | tail -n +4 | xargs -r rm -f
'

echo "==> external checks"
for i in 1 2 3 4 5 6; do
  if curl -sf -m 6 https://crm.360homeoffers.com/health >/dev/null; then echo "  health OK"; break; fi
  [ "$i" = 6 ] && { echo "STILL UNHEALTHY after 30s"; exit 1; }
  sleep 5
done
echo "  /api/voice-agent/test-call without login -> $(curl -s -m 6 -o /dev/null -w '%{http_code}' -X POST https://crm.360homeoffers.com/api/voice-agent/test-call) (expect 401)"
echo "==> DONE"
