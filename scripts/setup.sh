#!/bin/bash
set -Eeuo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

echo "[setup] Installing Python dependencies..."
pip install --no-cache-dir -r backend/requirements.txt
pip install --no-cache-dir "psycopg[binary]>=3.2"

echo "[setup] Building frontend..."
cd "$PROJECT_DIR/frontend"
if [ ! -f dist/index.html ]; then
  if command -v npm >/dev/null 2>&1; then
    npm install --include=dev --no-audit --no-fund
    npm run build
  else
    echo "[setup] ERROR: npm not found but frontend/dist is missing"
    exit 1
  fi
else
  echo "[setup] frontend/dist already exists, skip build"
fi

echo "[setup] Done."
