#!/bin/bash
# Who's this? launcher for a terminal (macOS / Linux).
# On macOS this simply runs START.command, which does the full setup.
set -e
cd "$(dirname "$0")"

if [ "$(uname)" = "Darwin" ]; then
  exec bash ./START.command "$@"
fi

PORT="${FF_PORT:-8000}"

pick_python() {
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c "import venv" >/dev/null 2>&1; then
      echo "$c"; return
    fi
  done
}

# Rebuild the environment if it is missing or broken (for example the Python
# it was built with has been removed or upgraded) instead of failing later.
if ! .venv/bin/python -c "import sys" >/dev/null 2>&1; then
  PY=$(pick_python)
  [ -z "$PY" ] && { echo "Python 3.10+ is required: install python3 and python3-venv."; exit 1; }
  echo "Building the Python environment with $PY (a few minutes, once)…"
  rm -rf .venv
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip -q
fi
if ! .venv/bin/python -c "import numpy, cv2, onnxruntime, insightface, fastapi" >/dev/null 2>&1; then
  echo "Installing dependencies…"
  .venv/bin/python -m pip install -q -r requirements.txt
fi

echo ""
echo "  Who's this?  ->  http://127.0.0.1:$PORT"
echo "  (first launch downloads the face models, ~280 MB, once)"
echo "  Press Ctrl+C to stop."
echo ""

( for _ in $(seq 1 90); do
    if curl -s "http://127.0.0.1:$PORT/api/stats" >/dev/null 2>&1; then
      (xdg-open "http://127.0.0.1:$PORT" >/dev/null 2>&1 || true); break
    fi
    sleep 1
  done ) &

exec .venv/bin/python -m uvicorn facefinder.server:app --host 127.0.0.1 --port "$PORT"
