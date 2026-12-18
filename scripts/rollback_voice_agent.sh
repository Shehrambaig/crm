#!/usr/bin/env bash
# Put the voice agent on the CRM server back to a tagged version (default: voice-good-2026-12-19).
# Ships that tag's app/voice_agent exactly as committed, whatever is in the working tree, then restarts
# the CRM (a restart drops live calls: check none is running first). Settings (.env) are not touched.
#   bash scripts/rollback_voice_agent.sh [tag]
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
TAG="${1:-voice-good-2026-12-19}"
KEY="$DIR/ssh/shehram.pem"
HOST="ubuntu@100.50.124.237"
SSH="ssh -i $KEY -o ConnectTimeout=${VOICE_DEPLOY_TIMEOUT:-15} -o StrictHostKeyChecking=accept-new ${VOICE_DEPLOY_SSH_OPTS:-}"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
git -C "$DIR" rev-parse --verify -q "$TAG^{commit}" >/dev/null || { echo "no such tag: $TAG"; exit 1; }
git -C "$DIR" archive "$TAG" app/voice_agent | tar -x -C "$TMP"
echo "==> restoring app/voice_agent from $TAG ($(git -C "$DIR" rev-parse --short "$TAG^{commit}"))"
rsync -az -e "$SSH" --delete --exclude='__pycache__/' --exclude='*.pyc' "$TMP/app/voice_agent/" "$HOST:/home/ubuntu/crm/app/voice_agent/"
$SSH "$HOST" '
  set -e
  cd /home/ubuntu/crm
  ./.venv/bin/python -c "import app.main" || { echo "IMPORT FAILED - not restarted"; exit 1; }
  sudo systemctl restart crm-api
  for i in 1 2 3 4 5 6 7 8; do
    sleep 3
    if [ "$(systemctl is-active crm-api)" = active ] && curl -sf -m 3 http://127.0.0.1:8099/health >/dev/null; then echo "service: active, health OK"; exit 0; fi
  done
  echo "UNHEALTHY after restart"; exit 1
'
echo "==> DONE: server is on $TAG"
