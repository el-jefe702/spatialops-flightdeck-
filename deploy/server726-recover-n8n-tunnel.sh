#!/usr/bin/env bash
# Check and recover the local n8n origin process and cloudflared tunnel on server726.
# Follows deploy/server726-migrate.sh conventions for safe .env reading and health checks.
set -euo pipefail

CHECK_ONLY="false"
VERIFY_N8N_WEBHOOK_URL="${VERIFY_N8N_WEBHOOK_URL:-false}"
APP_DIR="/opt/spatialops-flightdeck"

while (( $# > 0 )); do
  case "$1" in
    --check-only)
      CHECK_ONLY="true"
      shift
      ;;
    --check-webhook-url)
      VERIFY_N8N_WEBHOOK_URL="true"
      shift
      ;;
    -h|--help)
      cat <<'EOF'
Usage: deploy/server726-recover-n8n-tunnel.sh [--check-only] [--check-webhook-url] [APP_DIR]

Checks local n8n health (/healthz) and cloudflared tunnel status on server726,
restarting unhealthy services unless --check-only is specified.

Environment overrides:
  N8N_LOCAL_URL                Local n8n base URL (default: http://127.0.0.1:5678)
  N8N_HEALTH_PATH              Local n8n health path (default: /healthz)
  N8N_CONTAINER_NAME           Docker container name for n8n (default: n8n)
  N8N_SYSTEMD_SERVICE          Systemd unit name for n8n (default: n8n)
  N8N_COMPOSE_DIR              Optional Compose directory managing n8n
  N8N_COMPOSE_SERVICE          Compose service name for n8n (default: n8n)
  CLOUDFLARED_CONTAINER_NAME   Docker container name for cloudflared (default: spatialops-flightdeck-tunnel)
  CLOUDFLARED_COMPOSE_SERVICE  Compose service name for cloudflared (default: flightdeck-tunnel)
  CLOUDFLARED_SYSTEMD_SERVICE  Systemd unit name for cloudflared (default: cloudflared)
  N8N_PUBLIC_URL               Public n8n URL for pre-flight probe (default: https://n8n.spatialops.llc)
  EXPECTED_N8N_WEBHOOK_URL     Expected n8n WEBHOOK_URL origin (default: N8N_PUBLIC_URL)
  VERIFY_N8N_WEBHOOK_URL       Set to "true" (or pass --check-webhook-url) to require container WEBHOOK_URL verification
  HEALTH_TIMEOUT_SECONDS       Readiness wait timeout in seconds (default: 60)
  HEALTH_INTERVAL_SECONDS      Polling interval in seconds (default: 2)
  SKIP_EXTERNAL_PREFLIGHT      Set to "true" to skip public --check-origin verification
EOF
      exit 0
      ;;
    -*)
      printf '[server726-recover-n8n] ERROR: Unknown option: %s\n' "$1" >&2
      exit 2
      ;;
    *)
      APP_DIR="$1"
      shift
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

N8N_LOCAL_URL="${N8N_LOCAL_URL:-http://127.0.0.1:5678}"
N8N_HEALTH_PATH="${N8N_HEALTH_PATH:-/healthz}"
N8N_CONTAINER_NAME="${N8N_CONTAINER_NAME:-n8n}"
N8N_SYSTEMD_SERVICE="${N8N_SYSTEMD_SERVICE:-n8n}"
N8N_COMPOSE_DIR="${N8N_COMPOSE_DIR:-}"
N8N_COMPOSE_SERVICE="${N8N_COMPOSE_SERVICE:-n8n}"
CLOUDFLARED_CONTAINER_NAME="${CLOUDFLARED_CONTAINER_NAME:-spatialops-flightdeck-tunnel}"
CLOUDFLARED_COMPOSE_SERVICE="${CLOUDFLARED_COMPOSE_SERVICE:-flightdeck-tunnel}"
CLOUDFLARED_SYSTEMD_SERVICE="${CLOUDFLARED_SYSTEMD_SERVICE:-cloudflared}"
N8N_PUBLIC_URL="${N8N_PUBLIC_URL:-https://n8n.spatialops.llc}"
EXPECTED_N8N_WEBHOOK_URL="${EXPECTED_N8N_WEBHOOK_URL:-${N8N_PUBLIC_URL}}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-60}"
HEALTH_INTERVAL_SECONDS="${HEALTH_INTERVAL_SECONDS:-2}"
SKIP_EXTERNAL_PREFLIGHT="${SKIP_EXTERNAL_PREFLIGHT:-false}"

log() {
  printf '[server726-recover-n8n] %s\n' "$*"
}

err() {
  printf '[server726-recover-n8n] ERROR: %s\n' "$*" >&2
}

trim_ws() {
  local val="$1"
  val="${val#"${val%%[![:space:]]*}"}"
  val="${val%"${val##*[![:space:]]}"}"
  printf '%s' "$val"
}

# Safely read the last assignment for KEY from a .env file without sourcing it.
read_env_value() {
  local env_file="$1"
  local key="$2"
  local line=""
  local raw=""
  local found=""

  if [[ ! -f "${env_file}" ]]; then
    return 0
  fi

  while IFS= read -r line || [[ -n "${line}" ]]; do
    line="${line%$'\r'}"
    line="$(trim_ws "${line}")"
    [[ -z "${line}" || "${line}" == \#* ]] && continue
    if [[ "${line}" == export[[:space:]]* ]]; then
      line="$(trim_ws "${line#export}")"
    fi
    if [[ "${line}" == "${key}="* ]]; then
      raw="${line#*=}"
      raw="$(trim_ws "${raw}")"
      if [[ "${raw}" == \"*\" && "${raw}" == *\" && ${#raw} -ge 2 ]]; then
        raw="${raw:1:${#raw}-2}"
      elif [[ "${raw}" == \'*\' && "${raw}" == *\' && ${#raw} -ge 2 ]]; then
        raw="${raw:1:${#raw}-2}"
      fi
      found="$(trim_ws "${raw}")"
    fi
  done < "${env_file}"

  printf '%s' "${found}"
}

has_docker() {
  command -v docker >/dev/null 2>&1
}

has_systemctl() {
  command -v systemctl >/dev/null 2>&1
}

docker_container_exists() {
  local name="$1"
  has_docker && docker inspect "${name}" >/dev/null 2>&1
}

docker_container_running() {
  local name="$1"
  local running=""
  if ! has_docker; then
    return 1
  fi
  running="$(docker inspect -f '{{.State.Running}}' "${name}" 2>/dev/null || true)"
  [[ "${running}" == "true" ]]
}

docker_container_health() {
  local name="$1"
  if ! has_docker; then
    return 0
  fi
  docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{end}}' "${name}" 2>/dev/null || true
}

systemd_unit_exists() {
  local unit="$1"
  has_systemctl && systemctl cat "${unit}" >/dev/null 2>&1
}

systemd_unit_active() {
  local unit="$1"
  has_systemctl && systemctl is-active --quiet "${unit}" 2>/dev/null
}

check_n8n_http_health_once() {
  local url="${N8N_LOCAL_URL%/}${N8N_HEALTH_PATH}"
  local body=""
  if command -v curl >/dev/null 2>&1; then
    body="$(curl -fsS --max-time 5 "${url}" 2>/dev/null)" || return 1
  elif command -v python3 >/dev/null 2>&1; then
    body="$(python3 -c 'import sys, urllib.request; r = urllib.request.urlopen(sys.argv[1], timeout=5); print(r.read().decode("utf-8", "replace"))' "${url}" 2>/dev/null)" || return 1
  else
    err "Neither curl nor python3 is available to probe ${url}."
    return 1
  fi
  if [[ -z "${body}" ]]; then
    return 0
  fi
  if [[ "${body}" =~ \"status\"[[:space:]]*:[[:space:]]*\"ok\" ]]; then
    return 0
  fi
  # Accept HTTP 200 plain-text OK responses from n8n /healthz.
  [[ "$(trim_ws "${body}")" == "OK" || "$(trim_ws "${body}")" == "ok" ]]
}

wait_for_n8n_health() {
  local timeout_secs="$1"
  local interval_secs="$2"
  local url="${N8N_LOCAL_URL%/}${N8N_HEALTH_PATH}"
  local deadline=$(( SECONDS + timeout_secs ))

  log "Waiting for local n8n health at ${url} (timeout=${timeout_secs}s, interval=${interval_secs}s)..."
  while true; do
    if check_n8n_http_health_once; then
      log "Local n8n health check passed: ${url} is healthy."
      return 0
    fi
    if (( SECONDS >= deadline )); then
      err "Timed out after ${timeout_secs}s waiting for local n8n health at ${url}."
      return 1
    fi
    sleep "${interval_secs}"
  done
}

restart_n8n_service() {
  if [[ -n "${N8N_COMPOSE_DIR}" && -f "${N8N_COMPOSE_DIR}/docker-compose.yml" ]] && has_docker; then
    log "Restarting n8n via Docker Compose in ${N8N_COMPOSE_DIR} (service=${N8N_COMPOSE_SERVICE})..."
    docker compose --project-directory "${N8N_COMPOSE_DIR}" -f "${N8N_COMPOSE_DIR}/docker-compose.yml" up -d "${N8N_COMPOSE_SERVICE}"
    docker compose --project-directory "${N8N_COMPOSE_DIR}" -f "${N8N_COMPOSE_DIR}/docker-compose.yml" restart "${N8N_COMPOSE_SERVICE}"
    return 0
  fi

  if docker_container_exists "${N8N_CONTAINER_NAME}"; then
    log "Restarting n8n Docker container '${N8N_CONTAINER_NAME}'..."
    docker restart "${N8N_CONTAINER_NAME}" >/dev/null
    return 0
  fi

  if systemd_unit_exists "${N8N_SYSTEMD_SERVICE}"; then
    log "Restarting n8n systemd service '${N8N_SYSTEMD_SERVICE}'..."
    systemctl restart "${N8N_SYSTEMD_SERVICE}"
    return 0
  fi

  err "Unable to locate n8n service to restart (checked N8N_COMPOSE_DIR='${N8N_COMPOSE_DIR}', container='${N8N_CONTAINER_NAME}', systemd='${N8N_SYSTEMD_SERVICE}')."
  return 1
}

check_cloudflared_healthy() {
  local health=""
  if docker_container_exists "${CLOUDFLARED_CONTAINER_NAME}"; then
    if ! docker_container_running "${CLOUDFLARED_CONTAINER_NAME}"; then
      return 1
    fi
    health="$(docker_container_health "${CLOUDFLARED_CONTAINER_NAME}")"
    if [[ "${health}" == "unhealthy" || "${health}" == "starting" ]]; then
      return 1
    fi
    return 0
  fi

  if systemd_unit_exists "${CLOUDFLARED_SYSTEMD_SERVICE}"; then
    systemd_unit_active "${CLOUDFLARED_SYSTEMD_SERVICE}"
    return $?
  fi

  if command -v pgrep >/dev/null 2>&1 && pgrep -x cloudflared >/dev/null 2>&1; then
    return 0
  fi

  return 1
}

log_cloudflared_connection_hint() {
  local logs=""
  if docker_container_running "${CLOUDFLARED_CONTAINER_NAME}"; then
    logs="$(docker logs --tail 40 "${CLOUDFLARED_CONTAINER_NAME}" 2>&1 || true)"
    if printf '%s\n' "${logs}" | grep -qi "Registered tunnel connection"; then
      log "cloudflared container '${CLOUDFLARED_CONTAINER_NAME}' reports registered tunnel connection(s)."
    else
      log "cloudflared container '${CLOUDFLARED_CONTAINER_NAME}' is running (no recent 'Registered tunnel connection' line in last 40 log lines)."
    fi
  elif systemd_unit_active "${CLOUDFLARED_SYSTEMD_SERVICE}"; then
    log "cloudflared systemd service '${CLOUDFLARED_SYSTEMD_SERVICE}' is active."
  fi
}

restart_cloudflared_service() {
  local env_file="${APP_DIR}/.env"
  local tunnel_token=""

  if [[ -f "${APP_DIR}/docker-compose.yml" ]] && has_docker && [[ "${CLOUDFLARED_CONTAINER_NAME}" == "spatialops-flightdeck-tunnel" ]]; then
    tunnel_token="$(trim_ws "${CLOUDFLARE_TUNNEL_TOKEN:-}")"
    if [[ -z "${tunnel_token}" ]]; then
      tunnel_token="$(read_env_value "${env_file}" "CLOUDFLARE_TUNNEL_TOKEN")"
    fi
    if [[ -n "${tunnel_token}" ]]; then
      log "Restarting cloudflared via Docker Compose (${CLOUDFLARED_COMPOSE_SERVICE}) in ${APP_DIR}..."
      docker compose --project-directory "${APP_DIR}" -f "${APP_DIR}/docker-compose.yml" up -d "${CLOUDFLARED_COMPOSE_SERVICE}"
      docker compose --project-directory "${APP_DIR}" -f "${APP_DIR}/docker-compose.yml" restart "${CLOUDFLARED_COMPOSE_SERVICE}"
      return 0
    fi
  fi

  if docker_container_exists "${CLOUDFLARED_CONTAINER_NAME}"; then
    log "Restarting cloudflared Docker container '${CLOUDFLARED_CONTAINER_NAME}'..."
    docker restart "${CLOUDFLARED_CONTAINER_NAME}" >/dev/null
    return 0
  fi

  if systemd_unit_exists "${CLOUDFLARED_SYSTEMD_SERVICE}"; then
    log "Restarting cloudflared systemd service '${CLOUDFLARED_SYSTEMD_SERVICE}'..."
    systemctl restart "${CLOUDFLARED_SYSTEMD_SERVICE}"
    return 0
  fi

  err "Unable to locate cloudflared service to restart (checked container='${CLOUDFLARED_CONTAINER_NAME}', systemd='${CLOUDFLARED_SYSTEMD_SERVICE}')."
  return 1
}

wait_for_cloudflared() {
  local timeout_secs="$1"
  local interval_secs="$2"
  local deadline=$(( SECONDS + timeout_secs ))

  log "Waiting for cloudflared tunnel service to become active (timeout=${timeout_secs}s, interval=${interval_secs}s)..."
  while true; do
    if check_cloudflared_healthy; then
      log_cloudflared_connection_hint
      return 0
    fi
    if (( SECONDS >= deadline )); then
      err "Timed out after ${timeout_secs}s waiting for cloudflared tunnel service to become active."
      return 1
    fi
    sleep "${interval_secs}"
  done
}

docker_container_env_var() {
  local name="$1"
  local key="$2"
  local line=""
  local val=""

  if ! docker_container_exists "${name}"; then
    return 0
  fi

  while IFS= read -r line || [[ -n "${line}" ]]; do
    if [[ "${line}" == "${key}="* ]]; then
      val="${line#*=}"
      printf '%s' "$(trim_ws "${val}")"
      return 0
    fi
  done < <(docker inspect --format='{{range .Config.Env}}{{println .}}{{end}}' "${name}" 2>/dev/null || true)
}

check_n8n_webhook_url() {
  local expected="${EXPECTED_N8N_WEBHOOK_URL%/}"
  local actual=""
  local actual_lower=""

  actual="$(docker_container_env_var "${N8N_CONTAINER_NAME}" "WEBHOOK_URL")"
  actual="${actual%/}"

  if [[ -z "${actual}" ]]; then
    if [[ "${VERIFY_N8N_WEBHOOK_URL}" == "true" ]]; then
      err "Unable to verify WEBHOOK_URL on n8n container '${N8N_CONTAINER_NAME}' (expected '${expected}'). See docs/N8N_TUNNEL_ACCESS_RUNBOOK.md for WEBHOOK_URL cutover steps."
      return 1
    fi
    return 0
  fi

  actual_lower="$(printf '%s' "${actual}" | tr '[:upper:]' '[:lower:]')"
  if [[ "${actual_lower}" == *"n8n.defiantfungi.com"* ]]; then
    err "Running n8n container '${N8N_CONTAINER_NAME}' advertises legacy WEBHOOK_URL domain 'n8n.defiantfungi.com' (expected '${expected}'). Follow the WEBHOOK_URL cutover steps in docs/N8N_TUNNEL_ACCESS_RUNBOOK.md."
    return 1
  fi

  if [[ "${actual_lower}" != "$(printf '%s' "${expected}" | tr '[:upper:]' '[:lower:]')" ]]; then
    err "Running n8n container '${N8N_CONTAINER_NAME}' WEBHOOK_URL does not match expected '${expected}'. Follow the WEBHOOK_URL cutover steps in docs/N8N_TUNNEL_ACCESS_RUNBOOK.md."
    return 1
  fi

  log "Running n8n container '${N8N_CONTAINER_NAME}' WEBHOOK_URL matches ${expected}."
  return 0
}

run_external_preflight() {
  local smoke_script=""
  local env_file="${APP_DIR}/.env"
  local cf_id=""
  local cf_secret=""
  local cf_jwt=""

  if [[ "${SKIP_EXTERNAL_PREFLIGHT}" == "true" ]]; then
    log "Skipping external pre-flight check (SKIP_EXTERNAL_PREFLIGHT=true)."
    return 0
  fi

  if [[ -f "${APP_DIR}/scripts/n8n_webhook_smoke_test.py" ]]; then
    smoke_script="${APP_DIR}/scripts/n8n_webhook_smoke_test.py"
  elif [[ -f "${REPO_ROOT}/scripts/n8n_webhook_smoke_test.py" ]]; then
    smoke_script="${REPO_ROOT}/scripts/n8n_webhook_smoke_test.py"
  else
    log "scripts/n8n_webhook_smoke_test.py not found; skipping external pre-flight verification."
    return 0
  fi

  if ! command -v python3 >/dev/null 2>&1; then
    log "python3 not available; skipping external pre-flight verification."
    return 0
  fi

  cf_id="$(trim_ws "${CF_ACCESS_CLIENT_ID:-}")"
  if [[ -z "${cf_id}" ]]; then
    cf_id="$(read_env_value "${env_file}" "CF_ACCESS_CLIENT_ID")"
  fi
  cf_secret="$(trim_ws "${CF_ACCESS_CLIENT_SECRET:-}")"
  if [[ -z "${cf_secret}" ]]; then
    cf_secret="$(read_env_value "${env_file}" "CF_ACCESS_CLIENT_SECRET")"
  fi
  cf_jwt="$(trim_ws "${CF_ACCESS_JWT:-}")"
  if [[ -z "${cf_jwt}" ]]; then
    cf_jwt="$(read_env_value "${env_file}" "CF_ACCESS_JWT")"
  fi

  log "Running external Cloudflare Access & origin pre-flight against ${N8N_PUBLIC_URL}..."
  CF_ACCESS_CLIENT_ID="${cf_id}" \
  CF_ACCESS_CLIENT_SECRET="${cf_secret}" \
  CF_ACCESS_JWT="${cf_jwt}" \
    python3 "${smoke_script}" --check-origin --base-url "${N8N_PUBLIC_URL}"
}

main() {
  local n8n_healthy="false"
  local tunnel_healthy="false"

  log "Checking local n8n health at ${N8N_LOCAL_URL%/}${N8N_HEALTH_PATH}..."
  if check_n8n_http_health_once; then
    n8n_healthy="true"
    log "Local n8n process is healthy."
  else
    log "Local n8n process is unhealthy or unreachable."
  fi

  log "Checking cloudflared tunnel status..."
  if check_cloudflared_healthy; then
    tunnel_healthy="true"
    log_cloudflared_connection_hint
  else
    log "cloudflared tunnel service is not running or unhealthy."
  fi

  if [[ "${CHECK_ONLY}" == "true" ]]; then
    if [[ "${n8n_healthy}" != "true" || "${tunnel_healthy}" != "true" ]]; then
      err "Check-only mode detected unhealthy service(s): n8n_healthy=${n8n_healthy}, tunnel_healthy=${tunnel_healthy}."
      exit 1
    fi
    check_n8n_webhook_url
    run_external_preflight
    log "Check-only verification passed."
    return 0
  fi

  if [[ "${n8n_healthy}" != "true" ]]; then
    restart_n8n_service
    wait_for_n8n_health "${HEALTH_TIMEOUT_SECONDS}" "${HEALTH_INTERVAL_SECONDS}"
  fi

  if [[ "${tunnel_healthy}" != "true" ]]; then
    restart_cloudflared_service
    wait_for_cloudflared "${HEALTH_TIMEOUT_SECONDS}" "${HEALTH_INTERVAL_SECONDS}"
  fi

  check_n8n_webhook_url
  run_external_preflight
  log "Recovery and verification completed cleanly."
}

main
