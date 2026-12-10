#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$SCRIPT_DIR/.cache/server.pid"

if [ ! -f "$PID_FILE" ]; then
  echo "未找到运行中的 Research Board（无 PID 文件）。"
  exit 0
fi

PID="$(cat "$PID_FILE" 2>/dev/null || true)"
if [ -z "$PID" ]; then
  rm -f "$PID_FILE"
  echo "PID 文件为空，已清理。"
  exit 0
fi

if kill -0 "$PID" 2>/dev/null; then
  CMD="$(ps -p "$PID" -o command= 2>/dev/null || true)"
  case "$CMD" in
    *server.py*)
      kill "$PID" 2>/dev/null || true
      for _ in 1 2 3 4 5 6 7 8; do
        if ! kill -0 "$PID" 2>/dev/null; then
          break
        fi
        sleep 0.25
      done
      if kill -0 "$PID" 2>/dev/null; then
        echo "警告：Research Board (PID ${PID}) 在 2s 内未退出，保留 PID 文件以便重试或手动终止。" >&2
        exit 1
      fi
      echo "已停止 Research Board (PID ${PID})。"
      ;;
    *)
      echo "PID ${PID} 已不是 server.py（${CMD}），仅清理残留 PID 文件。"
      ;;
  esac
else
  echo "进程 ${PID} 已不在运行，清理残留 PID 文件。"
fi

rm -f "$PID_FILE"
