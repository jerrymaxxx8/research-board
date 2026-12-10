#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CACHE_DIR="$SCRIPT_DIR/.cache"
PID_FILE="$CACHE_DIR/server.pid"
LOG_FILE="$CACHE_DIR/server.log"

PORT="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("port",9999))' "$SCRIPT_DIR/config/settings.json" 2>/dev/null || echo 9999)"
URL="http://127.0.0.1:${PORT}"
NO_OPEN=0

for arg in "$@"; do
  if [ "$arg" = "--no-open" ]; then
    NO_OPEN=1
  fi
done

mkdir -p "$CACHE_DIR"

if curl -fsS --max-time 1 "${URL}/api/health" >/dev/null 2>&1; then
  echo "Research Board 已在运行: ${URL}"
else
  nohup python3 "$SCRIPT_DIR/server.py" > "$LOG_FILE" 2>&1 &
  NEW_PID=$!
  echo "$NEW_PID" > "$PID_FILE"

  READY=0
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
    if curl -fsS --max-time 1 "${URL}/api/health" >/dev/null 2>&1; then
      READY=1
      break
    fi
    sleep 0.25
  done

  if [ "$READY" -ne 1 ]; then
    rm -f "$PID_FILE"
    echo "启动失败，请查看日志: $LOG_FILE" >&2
    exit 1
  fi
  echo "Research Board 已后台启动 (PID ${NEW_PID}): ${URL}"
fi

if [ "$NO_OPEN" -eq 0 ]; then
  if [ -d "/Applications/Microsoft Edge.app" ]; then
    open -a "Microsoft Edge" "$URL"
  else
    open "$URL"
  fi
fi
