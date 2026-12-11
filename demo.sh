#!/bin/sh
# Try Research Board with the sample projects and simulated GPU servers in demo/.
# Runs a throwaway copy on http://127.0.0.1:9998 and never touches your own
# config/ or data/. Press Ctrl-C to stop; the copy is deleted on exit.
set -eu

ROOT="$(cd "$(dirname "$0")" && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/research-board-demo.XXXXXX")"
trap 'rm -rf "${TMP:?}"' EXIT
trap 'exit 130' INT TERM

cp "$ROOT"/*.py "$ROOT"/index.html "$ROOT"/manifest.json "$ROOT"/AGENT_GUIDE.md "$ROOT"/AI_SNIPPET.md "$TMP"/
cp -R "$ROOT/assets" "$TMP/assets"
cp -R "$ROOT/demo/config" "$TMP/config"
cp -R "$ROOT/demo/data" "$TMP/data"

PORT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["port"])' "$TMP/config/settings.json")"
URL="http://127.0.0.1:$PORT"
echo "Research Board demo: $URL (Ctrl-C to stop)"
if [ "${1:-}" != "--no-open" ]; then
  (sleep 1; open "$URL" 2>/dev/null || true) &
fi
python3 "$TMP/server.py"
