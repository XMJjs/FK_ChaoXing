#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SESSION="chaoxing-webui"
VENV="$ROOT/venv"
LOG_DIR="$ROOT/var"
LOG_FILE="$LOG_DIR/webui.log"

command -v tmux >/dev/null 2>&1 || {
  echo "tmux is not installed. On Debian/Ubuntu run: apt update && apt install -y tmux"
  exit 1
}

if [[ ! -x "$VENV/bin/python" ]]; then
  echo "Python environment not found. Run ./install.sh first."
  exit 1
fi

if [[ ! -f "$ROOT/.env" ]]; then
  echo "Configuration not found. Run ./venv/bin/python setup.py first."
  exit 1
fi

"$VENV/bin/python" "$ROOT/scripts/check_config.py"
mkdir -p "$LOG_DIR"

if tmux has-session -t "$SESSION" 2>/dev/null; then
  echo "Chaoxing WebUI is already running in tmux session: $SESSION"
  exit 0
fi

tmux new-session -d -s "$SESSION" -c "$ROOT" \
  "exec '$VENV/bin/python' '$ROOT/scripts/supervise_web.py' 2>&1 | tee -a '$LOG_FILE'"

PORT="$(sed -n 's/^CHAOXING_PORT=//p' "$ROOT/.env" | tail -n 1)"
PORT="${PORT:-8000}"
READY=0
for _ in {1..15}; do
  if "$VENV/bin/python" - "$PORT" <<'PY' >/dev/null 2>&1
import sys
import urllib.request
urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/login", timeout=1).read(1)
PY
  then
    READY=1
    break
  fi
  sleep 1
done

if [[ "$READY" -ne 1 ]]; then
  echo "Start failed: the HTTP service did not become ready."
  tmux kill-session -t "$SESSION" 2>/dev/null || true
  tail -n 30 "$LOG_FILE" 2>/dev/null || true
  exit 1
fi

"$VENV/bin/python" "$ROOT/scripts/clear_bootstrap_password.py"
echo "Chaoxing WebUI started: http://SERVER_IP:$PORT"
echo "Logs: ./logs.sh    Console: tmux attach -t $SESSION"
