#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "Starting ContactsCraft Python bridge on http://127.0.0.1:8765 ..."
bridge/.venv/bin/uvicorn bridge.server:app --host 127.0.0.1 --port 8765 &
BRIDGE_PID=$!

cleanup() {
  echo "Shutting down ContactsCraft..."
  kill "$BRIDGE_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "Starting ContactsCraft UI on http://localhost:5173 ..."
cd "$ROOT_DIR/app"
npm run dev
