#!/usr/bin/env bash
# Build the Chrome Web Store package of the CRM Phone extension.
# The store copy drops the localhost permission, which exists only for local tests.
#   bash scripts/build_extension.sh   ->  dist-ext/crm-phone-<version>.zip
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$DIR/dist-ext"; TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cp -R "$DIR/extension/." "$TMP/"
find "$TMP" -name '.DS_Store' -delete
python3 - "$TMP/manifest.json" <<'PY'
import json, sys
p = sys.argv[1]; m = json.load(open(p))
m["host_permissions"] = [h for h in m["host_permissions"] if "localhost" not in h]
assert m["host_permissions"] == ["https://crm.360homeoffers.com/*"], m["host_permissions"]
json.dump(m, open(p, "w"), indent=2)
print(m["version"])
PY
VER="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['version'])" "$TMP/manifest.json")"
mkdir -p "$OUT"; ZIP="$OUT/crm-phone-$VER.zip"; rm -f "$ZIP"
(cd "$TMP" && zip -qr -X "$ZIP" .)
echo "built $ZIP"; unzip -l "$ZIP" | tail -n +4 | awk '{print $1, $4}' | grep -v "^-" 
