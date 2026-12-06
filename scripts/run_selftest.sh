#!/usr/bin/env bash
# Full local self-test: unit/integration tests + live uvicorn + end-to-end demo.
# Usage: scripts/run_selftest.sh
set -euo pipefail

cd "$(dirname "$0")/.."

PY="${PYTHON:-./.venv/bin/python}"
if [ ! -x "$PY" ]; then
  PY="$(command -v python3)"
fi
echo "Using Python: $PY"

echo "==================== 1) pytest ===================="
"$PY" -m pytest -q

echo "==================== 2) start uvicorn ===================="
export DB_PATH="${DB_PATH:-data/selftest.db}"
mkdir -p data
rm -f "$DB_PATH" "$DB_PATH-wal" "$DB_PATH-shm"

PORT="${PORT:-8000}"
API_BASE="http://127.0.0.1:${PORT}"

"$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" \
  > /tmp/threshold-uvicorn-selftest.log 2>&1 &
SRV_PID=$!
cleanup() {
  kill "$SRV_PID" 2>/dev/null || true
  wait "$SRV_PID" 2>/dev/null || true
}
trap cleanup EXIT

for _ in $(seq 1 80); do
  if curl -sf "$API_BASE/health" >/dev/null 2>&1; then
    break
  fi
  if ! kill -0 "$SRV_PID" 2>/dev/null; then
    echo "uvicorn exited early; log tail:"
    tail -50 /tmp/threshold-uvicorn-selftest.log
    exit 1
  fi
  sleep 0.5
done

echo "---- /health ----"
curl -s "$API_BASE/health"; echo
echo "---- /docs status ----"
curl -s -o /dev/null -w "GET /docs -> HTTP %{http_code}\n" "$API_BASE/docs"
curl -s -o /dev/null -w "GET / -> HTTP %{http_code}\n" "$API_BASE/"

echo "==================== 3) end-to-end demo ===================="
API_BASE="$API_BASE" "$PY" scripts/demo_flow.py

echo "==================== 4) installation verification demo ===================="
API_BASE="$API_BASE" "$PY" scripts/installation_demo.py

echo "==================== SELFTEST OK ===================="
