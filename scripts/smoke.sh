#!/usr/bin/env bash
set -euo pipefail

api_base="${NORTHSTAR_API_BASE:-http://127.0.0.1:8000/api/v1}"
web_base="${NORTHSTAR_WEB_BASE:-http://127.0.0.1:5173}"

curl -fsS -o /dev/null "${api_base}/health"
curl -fsS -o /dev/null "${api_base}/data/status?mode=demo"
curl -fsS -o /dev/null "${api_base}/market/overview?mode=demo"
curl -fsS -o /dev/null "${api_base}/screenings/latest?mode=demo"
curl -fsS -o /dev/null "${api_base}/providers/status"
curl -fsS -o /dev/null "${api_base}/quotes?symbols=AAPL,MSFT"
curl -fsS -o /dev/null "${api_base}/alerts?active_only=true"
curl -fsS -o /dev/null "${web_base}/today"
node scripts/verify-no-secret.mjs

echo
echo "Northstar smoke check passed: API, providers, quotes, alerts, demo, and web are reachable."
