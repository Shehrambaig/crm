#!/usr/bin/env bash
# One-shot deploy to the CRM's EC2 box (crm.360homeoffers.com).
# Ships the WHOLE app/ package (so new modules like handoff.py / lead_full.py can't
# be missed) + the freshly built SPA, keeps the user-approved .env gates + dial
# allowlist idempotent, import-checks BEFORE restart (a bad import aborts without an
# outage), then restarts and health-checks.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
KEY="$DIR/ssh/shehram.pem"
HOST="ubuntu@100.50.124.237"
SSH="ssh -i $KEY -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new"

chmod 600 "$KEY" 2>/dev/null || true

echo "==> shipping app/ (whole package — excludes caches, images, binaries)"
rsync -az -e "$SSH" \
  --exclude='__pycache__/' --exclude='*.pyc' \
  --exclude='*.png' --exclude='*.jpg' --exclude='*.jpeg' --exclude='*.webp' --exclude='*.pdf' \
  "$DIR/app/" "$HOST:/home/ubuntu/crm/app/"

$SSH "$HOST" 'mkdir -p /home/ubuntu/crm/scripts'
scp -i "$KEY" -o ConnectTimeout=15 \
  "$DIR"/scripts/add_ring_user.py "$DIR"/scripts/pull_avatars.py "$HOST:/home/ubuntu/crm/scripts/"

echo "==> building + shipping frontend"
(cd "$DIR/web" && npm run build)
rsync -az -e "$SSH" --delete "$DIR/web/dist/" "$HOST:/home/ubuntu/crm/web/dist/"

# Sync the Slack app credentials from the LOCAL .env to the box (idempotent). The
# per-agent Slack bridge needs the OAuth keys (CLIENT_ID/SECRET/SIGNING_SECRET/
# REDIRECT_URI) which aren't in the fixed gate list below. Values are read from
# local .env at deploy time (never hard-coded here) and never printed.
echo "==> syncing Slack env (local .env -> box, idempotent)"
if grep -qE '^SLACK_[A-Z_]+=' "$DIR/.env"; then
  grep -E '^SLACK_[A-Z_]+=' "$DIR/.env" | $SSH "$HOST" '
    cd /home/ubuntu/crm
    cp .env ".env.bak.slack.$(date +%s)"
    while IFS= read -r line; do
      key="${line%%=*}"
      grep -v "^${key}=" .env > .env.tmp && mv .env.tmp .env
      printf "%s\n" "$line" >> .env
    done
    echo "  SLACK keys on box: $(grep -cE "^SLACK_" .env)"
  '
else
  echo "  (no SLACK_ keys in local .env — skipping)"
fi

# Same idempotent sync for our own voice agent (app/voice_agent): the ElevenLabs key
# and the VOICE_AGENT_* settings (test-number allowlist, from-number, rant timing).
# Values never printed.
echo "==> syncing voice-agent env (local .env -> box, idempotent)"
if grep -qE '^(ELEVENLABS_API_KEY|VOICE_AGENT_[A-Z_]+)=' "$DIR/.env"; then
  grep -E '^(ELEVENLABS_API_KEY|VOICE_AGENT_[A-Z_]+)=' "$DIR/.env" | $SSH "$HOST" '
    cd /home/ubuntu/crm
    cp .env ".env.bak.voice.$(date +%s)"
    while IFS= read -r line; do
      key="${line%%=*}"
      grep -v "^${key}=" .env > .env.tmp && mv .env.tmp .env
      printf "%s\n" "$line" >> .env
    done
    echo "  voice-agent keys on box: $(grep -cE "^(ELEVENLABS_API_KEY|VOICE_AGENT_)" .env)"
    ./.venv/bin/python -c "import websockets, dotenv; print(\"  websockets\", websockets.__version__)" || ./.venv/bin/pip install -q "websockets>=13" "python-dotenv>=1.0"
  '
else
  echo "  (no voice-agent keys in local .env — skipping)"
fi

echo "==> box: import-check, allowlist, gates, restart"
$SSH "$HOST" '
  set -e
  cd /home/ubuntu/crm
  # real import (same thing uvicorn does at boot) — catches missing modules AND
  # syntax errors while the OLD process is still serving; a failure aborts here so
  # we never restart into a crash loop.
  ./.venv/bin/python -c "import app.main; print(\"box import OK\")"
  # add the test cells to the dial-test allowlist (idempotent)
  for NUM in +923136220977 +13615377558; do
    if grep -q "^CRM_DIAL_TEST_NUMBERS=" .env && ! grep -q "${NUM#+}" .env; then
      sed -i "s/^CRM_DIAL_TEST_NUMBERS=\(.*\)/CRM_DIAL_TEST_NUMBERS=\1,$NUM/" .env
    fi
  done
  # keep the user-approved feature gates set (idempotent)
  # Admins (user-approved 2026-07-14): info@ = the main account, dev@ = fallback,
  # plus Faizul (CEO), Gabriel (COO), Jessie, Oscar; shehram@ added 2026-07-21 (testing).
  for KV in "CRM_PODIO_COMM_LOG=1" "CRM_TRANSCRIBE=1" "CRM_COACH_MODEL=claude-haiku-4-5" "CRM_ADMIN_EMAILS=info@360homeoffers.com,dev@360homeoffers.com,faizul@360homeoffers.com,gabriel@360homeoffers.com,jessie@360homeoffers.com,oscar.martinez@360homeoffers.com,shehram@360homeoffers.com"; do
    K="${KV%%=*}"
    if grep -q "^$K=" .env; then sed -i "s/^$K=.*/$KV/" .env; else printf "\n%s\n" "$KV" >> .env; fi
  done
  echo "--- effective settings ---"
  grep -E "^(CRM_PODIO_COMM_LOG|CRM_TRANSCRIBE|CRM_COACH_MODEL|CRM_ADMIN_EMAILS)=" .env
  grep -q "923136220977" .env && echo "PK cell in dial allowlist: yes"
  sudo cp -rT /home/ubuntu/crm/web/dist /var/www/crm && sudo chmod -R a+rX /var/www/crm
  sudo systemctl restart crm-api   # startup auto-applies any new DB columns
  sleep 5
  echo "service: $(systemctl is-active crm-api)"
  # inbound simul-ring roster: ensure info@ rings (idempotent)
  ./.venv/bin/python scripts/add_ring_user.py info@360homeoffers.com || true
  ERRS=$(journalctl -u crm-api --since "-45s" --no-pager | grep -icE "error|traceback" || true)
  echo "error lines since restart: $ERRS"
'

echo "==> external health check (retries while startup finishes)"
for i in 1 2 3 4 5 6; do
  if curl -sf https://crm.360homeoffers.com/health; then echo; break; fi
  [ "$i" = 6 ] && { echo "STILL UNHEALTHY after 30s"; exit 1; }
  sleep 5
done
echo "==> DONE"
