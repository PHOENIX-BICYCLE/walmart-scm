#!/bin/bash
set -Eeuo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

DATA_DIR="${WALMART_SCM_DATA_DIR:-/tmp/walmart-scm-data}"
mkdir -p "$DATA_DIR"
export HOME="${HOME:-/tmp}"

if [ -z "${PHOENIX_V3_URL:-}" ] && [ -f "$PROJECT_DIR/scripts/db_url.txt" ]; then
  PHOENIX_V3_URL="$(tr -d '\r\n' < "$PROJECT_DIR/scripts/db_url.txt")"
  export PHOENIX_V3_URL
fi
if [ -z "${PHOENIX_V3_URL:-}" ] && [ -n "${PGDATABASE_URL:-}" ]; then
  export PHOENIX_V3_URL="$PGDATABASE_URL"
fi
if [ -z "${PHOENIX_V3_URL:-}" ]; then
  export PHOENIX_V3_URL="sqlite:///$DATA_DIR/phoenix_v3.db"
fi

echo "[run] DB dialect: $(echo "$PHOENIX_V3_URL" | cut -d: -f1)"

PORT="${DEPLOY_RUN_PORT:-5000}"
echo "[run] Starting uvicorn on port ${PORT} ..."
exec python -m uvicorn backend.main:app --host 0.0.0.0 --port "$PORT"
