#!/usr/bin/env bash
set -euo pipefail

api_base="${NORTHSTAR_API_BASE:-http://127.0.0.1:8000/api/v1}"
web_base="${NORTHSTAR_WEB_BASE:-http://127.0.0.1:5173}"

curl -fsS -o /dev/null "${api_base}/health"
curl -fsS -o /dev/null "${api_base}/data/status?mode=demo"
curl -fsS -o /dev/null "${api_base}/market/overview?mode=demo"
curl -fsS -o /dev/null "${api_base}/screenings/latest?mode=demo"
curl -fsS -o /dev/null "${web_base}/today"

echo
echo "Northstar smoke check passed: API, demo snapshot, screening, and web are reachable."
