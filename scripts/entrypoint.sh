#!/bin/sh
set -eu

export FLIGHTDECK_ROOT="/app"
export FLIGHTDECK_DASHBOARD_DIR="/usr/share/nginx/html"
export FLIGHTDECK_NGINX_CONF="/etc/nginx/conf.d/default.conf"
export FLIGHTDECK_DATA_DIR="/app/data"

if [ -z "${QDRANT_API_KEY:-}" ]; then
  echo "[flightdeck-entrypoint] FATAL: QDRANT_API_KEY is blank -- refusing to start." >&2
  exit 1
fi

if [ -z "$(printf '%s' "${FLIGHTDECK_API_TOKEN:-}" | tr -d '[:space:]')" ]; then
  echo "[flightdeck-entrypoint] FATAL: FLIGHTDECK_API_TOKEN is blank -- refusing to start." >&2
  exit 1
fi

mkdir -p "${FLIGHTDECK_DATA_DIR}"

# Start live Telemetry & RSI HTTP API on 127.0.0.1:8081
python3 /app/backend/app.py &

# Start background Recursive Self-Improvement daemon (read-only audit mode by default every 7200s = 12x/day)
if [ "${RSI_DAEMON_ENABLED:-true}" = "true" ]; then
  RSI_FLAGS="--audit-only"
  if [ "${RSI_MODE:-audit}" = "mutate" ]; then
    RSI_FLAGS="--approve-mutations"
  fi
  (
    sleep 2
    python3 /app/scripts/recursive_self_improve.py --daemon "${RSI_INTERVAL_SECONDS:-7200}" ${RSI_FLAGS}
  ) &
fi

# Start Nginx in foreground on 0.0.0.0:8080
exec nginx -g "daemon off;"
