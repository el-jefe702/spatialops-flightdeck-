#!/bin/sh
set -eu

export FLIGHTDECK_ROOT="/app"
export FLIGHTDECK_DASHBOARD_DIR="/usr/share/nginx/html"
export FLIGHTDECK_NGINX_CONF="/etc/nginx/conf.d/default.conf"
export FLIGHTDECK_DATA_DIR="/app/data"

mkdir -p "${FLIGHTDECK_DATA_DIR}"

# Start live Telemetry & RSI HTTP API on 127.0.0.1:8081
python3 /app/backend/app.py &

# Start background Recursive Self-Improvement daemon (converges automatically & audits every 120s)
if [ "${RSI_DAEMON_ENABLED:-true}" = "true" ]; then
  (
    sleep 2
    python3 /app/scripts/recursive_self_improve.py --daemon "${RSI_INTERVAL_SECONDS:-120}"
  ) &
fi

# Start Nginx in foreground on 0.0.0.0:8080
exec nginx -g "daemon off;"
