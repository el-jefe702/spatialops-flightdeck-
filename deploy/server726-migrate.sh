#!/usr/bin/env bash
# Deploy SpatialOps Flight Deck onto permanent server726 host
# Keeps host port 8726 (leaving 8080 free for SearXNG)
set -euo pipefail

APP_DIR="${1:-/opt/spatialops-flightdeck}"

if [[ ! -d "${APP_DIR}/.git" ]]; then
  git clone https://github.com/el-jefe702/spatialops-flightdeck.git "${APP_DIR}"
else
  git -C "${APP_DIR}" pull --ff-only
fi

cd "${APP_DIR}"
if [[ ! -f .env ]]; then
  printf 'FLIGHTDECK_PORT=8726\nRSI_DAEMON_ENABLED=true\nRSI_INTERVAL_SECONDS=120\n' > .env
fi

# Start only the spatialops-flightdeck service (uses server726's existing cloudflared tunnel)
docker compose up -d --build spatialops-flightdeck
./scripts/smoke_test.py
