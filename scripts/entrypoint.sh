#!/bin/sh
set -eu

export FLIGHTDECK_ROOT="${FLIGHTDECK_ROOT:-/app}"
export FLIGHTDECK_DASHBOARD_DIR="${FLIGHTDECK_DASHBOARD_DIR:-/usr/share/nginx/html}"
export FLIGHTDECK_NGINX_CONF="${FLIGHTDECK_NGINX_CONF:-/etc/nginx/conf.d/default.conf}"
export FLIGHTDECK_DATA_DIR="${FLIGHTDECK_DATA_DIR:-/app/data}"

if [ -z "${QDRANT_API_KEY:-}" ]; then
  echo "[flightdeck-entrypoint] FATAL: QDRANT_API_KEY is blank -- refusing to start." >&2
  exit 1
fi

mkdir -p "${FLIGHTDECK_DATA_DIR}"

BACKEND_PID=""
NGINX_PID=""
RSI_PID=""
WAIT_PID=""
SHUTTING_DOWN=0

is_alive() {
  pid="$1"
  if [ -z "$pid" ]; then
    return 1
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    return 1
  fi
  if [ -r "/proc/${pid}/status" ]; then
    if grep -Eq '^State:[[:space:]]*[ZX]' "/proc/${pid}/status" 2>/dev/null; then
      return 1
    fi
  fi
  return 0
}

shutdown_children() {
  sig="$1"
  exit_code="$2"

  if [ "$SHUTTING_DOWN" -eq 1 ]; then
    return 0
  fi
  SHUTTING_DOWN=1

  set +e
  if [ -n "$WAIT_PID" ]; then
    kill -TERM "$WAIT_PID" 2>/dev/null || true
  fi

  for pid in "$NGINX_PID" "$BACKEND_PID" "$RSI_PID"; do
    if [ -n "$pid" ] && is_alive "$pid"; then
      kill "-${sig}" "$pid" 2>/dev/null || true
    fi
  done

  # Bounded wait (up to 5 seconds) for graceful shutdown before SIGKILL
  elapsed=0
  while [ "$elapsed" -lt 5 ]; do
    still_running=0
    for pid in "$NGINX_PID" "$BACKEND_PID" "$RSI_PID"; do
      if [ -n "$pid" ] && is_alive "$pid"; then
        still_running=1
        break
      fi
    done
    if [ "$still_running" -eq 0 ]; then
      break
    fi
    sleep 1
    elapsed=$((elapsed + 1))
  done

  for pid in "$NGINX_PID" "$BACKEND_PID" "$RSI_PID"; do
    if [ -n "$pid" ] && is_alive "$pid"; then
      kill -KILL "$pid" 2>/dev/null || true
    fi
  done

  for pid in "$NGINX_PID" "$BACKEND_PID" "$RSI_PID"; do
    if [ -n "$pid" ]; then
      wait "$pid" 2>/dev/null || true
    fi
  done

  exit "$exit_code"
}

trap 'shutdown_children TERM 0' TERM QUIT
trap 'shutdown_children INT 0' INT

# Start live Telemetry & RSI HTTP API on 127.0.0.1:8081
python3 "${FLIGHTDECK_ROOT}/backend/app.py" &
BACKEND_PID=$!

# Start background Recursive Self-Improvement daemon (read-only audit mode by default every 7200s = 12x/day)
if [ "${RSI_DAEMON_ENABLED:-true}" = "true" ]; then
  RSI_FLAGS="--audit-only"
  if [ "${RSI_MODE:-audit}" = "mutate" ]; then
    RSI_FLAGS="--approve-mutations"
  fi
  (
    trap 'exit 0' TERM INT
    sleep 2 &
    SLEEP_PID=$!
    wait "$SLEEP_PID" 2>/dev/null || exit 0
    exec python3 "${FLIGHTDECK_ROOT}/scripts/recursive_self_improve.py" --daemon "${RSI_INTERVAL_SECONDS:-7200}" ${RSI_FLAGS}
  ) &
  RSI_PID=$!
fi

# Start Nginx in foreground mode (supervised) on 0.0.0.0:8080
nginx -g "daemon off;" &
NGINX_PID=$!

# POSIX sh supervision loop (BusyBox ash compatible)
while [ "$SHUTTING_DOWN" -eq 0 ]; do
  if ! is_alive "$BACKEND_PID"; then
    echo "[flightdeck-entrypoint] ERROR: backend/app.py (PID ${BACKEND_PID}) exited unexpectedly -- stopping container." >&2
    shutdown_children TERM 1
  fi

  if ! is_alive "$NGINX_PID"; then
    echo "[flightdeck-entrypoint] ERROR: nginx (PID ${NGINX_PID}) exited unexpectedly -- stopping container." >&2
    shutdown_children TERM 1
  fi

  sleep 1 &
  WAIT_PID=$!
  wait "$WAIT_PID" 2>/dev/null || true
  WAIT_PID=""
done

