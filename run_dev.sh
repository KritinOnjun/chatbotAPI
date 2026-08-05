#!/usr/bin/env bash
# One-command local dev runner: stops any previous instances, starts the
# FastAPI backend (:8000) and a static file server for the widget (:5501).
set -e
cd "$(dirname "$0")"

echo "Stopping any previous instances..."
pkill -f "uvicorn api:app" 2>/dev/null || true
pkill -f "http.server 5501" 2>/dev/null || true
sleep 1

source .venv/bin/activate
set -a
source .env.local
set +a

echo "Starting API server on :8000..."
nohup uvicorn api:app --host 0.0.0.0 --port 8000 > /tmp/qvira_uvicorn.log 2>&1 &

echo "Starting widget file server on :5501..."
nohup python3 -m http.server 5501 > /tmp/qvira_http.log 2>&1 &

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
echo "  Widget: http://localhost:5501/main.html"
echo "  Admin:  http://localhost:8000/admin"
echo "  API:    http://localhost:8000"
echo ""
echo "Logs: /tmp/qvira_uvicorn.log  and  /tmp/qvira_http.log"
