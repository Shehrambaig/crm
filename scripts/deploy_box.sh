#!/usr/bin/env bash
# One-shot deploy to the CRM's EC2 box (crm.360homeoffers.com).
# Ships today's feature stack, adds the PK test cell to the dial allowlist,
# enables the Podio-logging + transcription gates, restarts, and health-checks.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
KEY="$DIR/ssh/shehram.pem"
HOST="ubuntu@100.50.124.237"

echo "==> shipping changed app files"
scp -i "$KEY" -o ConnectTimeout=15 \
  "$DIR"/app/transcribe.py "$DIR"/app/podio_comms.py "$DIR"/app/twilio_routes.py \
  "$DIR"/app/twilio_telephony.py "$DIR"/app/telephony.py "$DIR"/app/main.py \
  "$DIR"/app/config.py "$DIR"/app/crm_store.py "$DIR"/app/compliance.py "$DIR"/app/coach.py \
  "$DIR"/app/tasks.py "$DIR"/app/phone_admin.py "$DIR"/app/phone_settings.py \
  "$DIR"/app/presence.py "$DIR"/app/team.py \
  "$HOST:/home/ubuntu/crm/app/"
ssh -i "$KEY" -o ConnectTimeout=15 "$HOST" 'mkdir -p /home/ubuntu/crm/scripts'
scp -i "$KEY" -o ConnectTimeout=15 \
  "$DIR"/scripts/add_ring_user.py "$DIR"/scripts/pull_avatars.py "$HOST:/home/ubuntu/crm/scripts/"

echo "==> building + shipping frontend"
(cd "$DIR/web" && npm run build >/dev/null 2>&1)
rsync -az -e "ssh -i $KEY -o ConnectTimeout=15" --delete "$DIR/web/dist/" "$HOST:/home/ubuntu/crm/web/dist/"

echo "==> box: syntax check, allowlist, gates, restart"
ssh -i "$KEY" -o ConnectTimeout=15 "$HOST" '
  set -e
  cd /home/ubuntu/crm
  ./.venv/bin/python -c "import ast; [ast.parse(open(\"app/\" + m + \".py\").read()) for m in [\"transcribe\",\"podio_comms\",\"twilio_routes\",\"twilio_telephony\",\"telephony\",\"main\",\"config\",\"crm_store\",\"compliance\",\"coach\",\"tasks\",\"phone_admin\",\"phone_settings\",\"presence\",\"team\"]]; print(\"box syntax OK\")"
  # add the test cells to the dial-test allowlist (idempotent)
  for NUM in +923136220977 +13615377558; do
    if grep -q "^CRM_DIAL_TEST_NUMBERS=" .env && ! grep -q "${NUM#+}" .env; then
      sed -i "s/^CRM_DIAL_TEST_NUMBERS=\(.*\)/CRM_DIAL_TEST_NUMBERS=\1,$NUM/" .env
    fi
  done
  # enable the user-approved features (idempotent)
  # coach default = Haiku (fastest first card); admins flip to Sonnet live on /admin Settings
  for KV in "CRM_PODIO_COMM_LOG=1" "CRM_TRANSCRIBE=1" "CRM_COACH_MODEL=claude-haiku-4-5"; do
    K="${KV%%=*}"
    if grep -q "^$K=" .env; then sed -i "s/^$K=.*/$KV/" .env; else printf "\n%s\n" "$KV" >> .env; fi
  done
  echo "--- effective settings ---"
  grep -E "^(CRM_PODIO_COMM_LOG|CRM_TRANSCRIBE|CRM_COACH_MODEL)=" .env
  grep -q "923136220977" .env && echo "PK cell in dial allowlist: yes"
  sudo cp -rT /home/ubuntu/crm/web/dist /var/www/crm && sudo chmod -R a+rX /var/www/crm
  sudo systemctl restart crm-api   # startup auto-applies the new DB columns
  sleep 5
  echo "service: $(systemctl is-active crm-api)"
  # inbound simul-ring roster: make sure info@ rings (idempotent; after restart
  # so ensure_schema has created crm.agent_phone_prefs on a fresh DB)
  ./.venv/bin/python scripts/add_ring_user.py info@360homeoffers.com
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
