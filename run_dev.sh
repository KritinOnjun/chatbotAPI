#!/usr/bin/env bash
# One-command local dev runner: stops any previous instance, starts the
# FastAPI backend (:8000).
set -e
cd "$(dirname "$0")"

echo "Stopping any previous instances..."
pkill -f "uvicorn api:app" 2>/dev/null || true
sleep 1

source .venv/bin/activate
set -a
source .env.local
set +a

echo "Starting API server on :8000..."
nohup uvicorn api:app --host 0.0.0.0 --port 8000 > /tmp/qvira_uvicorn.log 2>&1 &

echo ""
echo -n "Waiting for API to come up..."
for i in $(seq 1 30); do
  if curl -s -o /dev/null http://localhost:8000/health; then
    echo " ready."
    break
  fi
  echo -n "."
  sleep 1
done

echo ""
echo "Ready:"
echo "  Admin:  http://localhost:8000/admin"
echo "  API:    http://localhost:8000"
echo ""
echo "Logs: /tmp/qvira_uvicorn.log"
