#!/usr/bin/env bash
# Deploy SpatialOps Flight Deck onto permanent server726 host
# Keeps host port 8726 (leaving 8080 free for SearXNG)
set -euo pipefail

APP_DIR="${1:-/opt/spatialops-flightdeck}"
REPO_URL="${FLIGHTDECK_REPO_URL:-https://github.com/el-jefe702/spatialops-flightdeck-.git}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-90}"
HEALTH_INTERVAL_SECONDS="${HEALTH_INTERVAL_SECONDS:-2}"
POSTGRES_HEALTH_TIMEOUT_SECONDS="${POSTGRES_HEALTH_TIMEOUT_SECONDS:-60}"
SERVICE_NAME="spatialops-flightdeck"
CONTAINER_NAME="spatialops-flightdeck"
POSTGRES_SERVICE="postgres"
POSTGRES_CONTAINER_NAME="spatialops-flightdeck-postgres"

log() {
  printf '[server726-migrate] %s\n' "$*"
}

err() {
  printf '[server726-migrate] ERROR: %s\n' "$*" >&2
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

REQUIRED_ENV_KEYS=(
  QDRANT_API_KEY
  POSTGRES_PASSWORD
  FLIGHTDECK_APP_DB_PASSWORD
  S3_ACCESS_KEY_ID
  S3_SECRET_ACCESS_KEY
  FLIGHTDECK_API_TOKEN
)

ensure_env() {
  local env_file="${APP_DIR}/.env"
  local key=""
  local env_val=""
  local file_val=""
  local missing_list=""
  local configured_list=""
  local -a missing_keys=()

  if [[ ! -f "${env_file}" ]]; then
    for key in "${REQUIRED_ENV_KEYS[@]}"; do
      env_val="$(trim_ws "${!key:-}")"
      if [[ -z "${env_val}" ]]; then
        missing_keys+=("${key}")
      fi
    done

    if (( ${#missing_keys[@]} > 0 )); then
      missing_list="$(printf '%s, ' "${missing_keys[@]}")"
      missing_list="${missing_list%, }"
      err "Missing required secrets for initial .env bootstrap: ${missing_list}. Export all required variables before running this script."
      exit 1
    fi

    (
      umask 077
      {
        printf 'FLIGHTDECK_PORT=%s\n' "${FLIGHTDECK_PORT:-8726}"
        printf 'RSI_DAEMON_ENABLED=%s\n' "${RSI_DAEMON_ENABLED:-true}"
        printf 'RSI_INTERVAL_SECONDS=%s\n' "${RSI_INTERVAL_SECONDS:-7200}"
        for key in "${REQUIRED_ENV_KEYS[@]}"; do
          env_val="$(trim_ws "${!key:-}")"
          printf '%s=%s\n' "${key}" "${env_val}"
        done
      } > "${env_file}"
    )
    chmod 600 "${env_file}"
    configured_list="$(printf '%s, ' "${REQUIRED_ENV_KEYS[@]}")"
    configured_list="${configured_list%, }"
    log "Created ${env_file} with RSI_INTERVAL_SECONDS=${RSI_INTERVAL_SECONDS:-7200} and configured required secrets (${configured_list})."
  else
    for key in "${REQUIRED_ENV_KEYS[@]}"; do
      env_val="$(trim_ws "${!key:-}")"
      file_val="$(read_env_value "${env_file}" "${key}")"
      if [[ -z "${env_val}" && -z "${file_val}" ]]; then
        missing_keys+=("${key}")
      fi
    done

    if (( ${#missing_keys[@]} > 0 )); then
      missing_list="$(printf '%s, ' "${missing_keys[@]}")"
      missing_list="${missing_list%, }"
      err "Required secrets are missing or empty in both the environment and ${env_file}: ${missing_list}. Refusing to deploy."
      exit 1
    fi

    configured_list="$(printf '%s, ' "${REQUIRED_ENV_KEYS[@]}")"
    configured_list="${configured_list%, }"
    log "Preserving existing ${env_file} (verified required secrets: ${configured_list})."
  fi

  if [[ -z "${FLIGHTDECK_PORT:-}" ]]; then
    local file_port=""
    file_port="$(read_env_value "${env_file}" "FLIGHTDECK_PORT")"
    FLIGHTDECK_PORT="${file_port:-8726}"
  fi

  if [[ -z "${POSTGRES_USER:-}" ]]; then
    local file_pg_user=""
    file_pg_user="$(read_env_value "${env_file}" "POSTGRES_USER")"
    POSTGRES_USER="${file_pg_user:-postgres}"
  fi

  if [[ -z "${POSTGRES_DB:-}" ]]; then
    local file_pg_db=""
    file_pg_db="$(read_env_value "${env_file}" "POSTGRES_DB")"
    POSTGRES_DB="${file_pg_db:-flightdeck}"
  fi
}

check_health_once() {
  local url="$1"
  local body=""
  if command -v curl >/dev/null 2>&1; then
    body="$(curl -fsS --max-time 5 "${url}" 2>/dev/null)" || return 1
  else
    body="$(python3 -c 'import sys, urllib.request; r = urllib.request.urlopen(sys.argv[1], timeout=5); sys.exit(0 if r.status == 200 else 1) if False else print(r.read().decode("utf-8", "replace"))' "${url}" 2>/dev/null)" || return 1
  fi
  [[ "${body}" =~ \"status\"[[:space:]]*:[[:space:]]*\"ok\" ]]
}

wait_for_health() {
  local port="$1"
  local timeout_secs="$2"
  local interval_secs="$3"
  local url="http://127.0.0.1:${port}/api/health"
  local deadline=$(( SECONDS + timeout_secs ))

  log "Waiting for ${url} (timeout=${timeout_secs}s, interval=${interval_secs}s)..."
  while true; do
    if check_health_once "${url}"; then
      log "Readiness check passed: ${url} returned HTTP 200 with status=ok."
      return 0
    fi
    if (( SECONDS >= deadline )); then
      err "Readiness check timed out after ${timeout_secs}s waiting for ${url}."
      return 1
    fi
    sleep "${interval_secs}"
  done
}

is_postgres_running() {
  local running=""
  running="$(docker inspect -f '{{.State.Running}}' "${POSTGRES_CONTAINER_NAME}" 2>/dev/null || true)"
  [[ "${running}" == "true" ]]
}

check_postgres_ready_once() {
  local health=""
  health="$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{end}}' "${POSTGRES_CONTAINER_NAME}" 2>/dev/null || true)"
  if [[ "${health}" == "starting" || "${health}" == "unhealthy" ]]; then
    return 1
  fi
  docker compose exec -T "${POSTGRES_SERVICE}" \
    pg_isready -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" >/dev/null 2>&1
}

wait_for_postgres_healthy() {
  local timeout_secs="$1"
  local interval_secs="$2"
  local deadline=$(( SECONDS + timeout_secs ))

  log "Waiting for PostgreSQL service '${POSTGRES_SERVICE}' to become healthy (timeout=${timeout_secs}s, interval=${interval_secs}s)..."
  while true; do
    if check_postgres_ready_once; then
      log "PostgreSQL service '${POSTGRES_SERVICE}' is healthy."
      return 0
    fi
    if (( SECONDS >= deadline )); then
      err "Timed out after ${timeout_secs}s waiting for PostgreSQL service '${POSTGRES_SERVICE}' to become healthy."
      return 1
    fi
    sleep "${interval_secs}"
  done
}

backup_postgres() {
  local timestamp="$1"
  local backup_root="${BACKUP_ROOT:-${APP_DIR}/data/backups}"
  local backup_dir="${backup_root}/pre-deploy-${timestamp}"
  local dump_file="${backup_dir}/postgres-${POSTGRES_DB}.sql"

  if ! is_postgres_running; then
    log "PostgreSQL container ${POSTGRES_CONTAINER_NAME} is not running; skipping pre-deploy PostgreSQL backup."
    return 0
  fi

  if ! (
    umask 077
    mkdir -p "${backup_dir}"
    docker compose exec -T "${POSTGRES_SERVICE}" \
      pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" --clean --if-exists \
      > "${dump_file}"
  ); then
    rm -f "${dump_file}"
    err "Pre-deploy PostgreSQL backup failed; refusing to continue."
    exit 1
  fi

  chmod 600 "${dump_file}"
  if [[ ! -s "${dump_file}" ]]; then
    rm -f "${dump_file}"
    err "Pre-deploy PostgreSQL backup produced an empty dump file; refusing to continue."
    exit 1
  fi

  PG_BACKUP_FILE="${dump_file}"
  log "Backed up PostgreSQL database '${POSTGRES_DB}' to ${PG_BACKUP_FILE}."
}

restore_postgres_backup() {
  if [[ -z "${PG_BACKUP_FILE:-}" || ! -s "${PG_BACKUP_FILE}" ]]; then
    return 0
  fi

  log "Restoring PostgreSQL database '${POSTGRES_DB}' from ${PG_BACKUP_FILE}..."
  if ! is_postgres_running; then
    docker compose up -d "${POSTGRES_SERVICE}" >/dev/null 2>&1 || true
    wait_for_postgres_healthy "${POSTGRES_HEALTH_TIMEOUT_SECONDS}" "${HEALTH_INTERVAL_SECONDS}" || true
  fi

  if docker compose exec -T "${POSTGRES_SERVICE}" \
    psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" \
    < "${PG_BACKUP_FILE}" >/dev/null; then
    log "Restored PostgreSQL database '${POSTGRES_DB}' from ${PG_BACKUP_FILE}."
  else
    err "Failed to restore PostgreSQL database '${POSTGRES_DB}' from ${PG_BACKUP_FILE}."
  fi
}

apply_postgres_schema() {
  log "Applying idempotent PostgreSQL schema, RLS policies, and grants via /docker-entrypoint-initdb.d/01-init-rls.sh..."
  if ! docker compose exec -T \
    -e POSTGRES_USER="${POSTGRES_USER}" \
    -e POSTGRES_DB="${POSTGRES_DB}" \
    "${POSTGRES_SERVICE}" \
    sh /docker-entrypoint-initdb.d/01-init-rls.sh >/dev/null; then
    err "Failed to apply PostgreSQL schema/RLS updates via /docker-entrypoint-initdb.d/01-init-rls.sh."
    return 1
  fi
  log "PostgreSQL schema, RLS policies, and grants applied cleanly."
}

backup_sqlite() {
  local timestamp="$1"
  local db_path="${APP_DIR}/data/flightdeck.db"
  local backup_root="${BACKUP_ROOT:-${APP_DIR}/data/backups}"

  if [[ ! -f "${db_path}" ]]; then
    log "No existing ${db_path} found; skipping pre-deploy SQLite backup."
    return 0
  fi

  DB_BACKUP_DIR="${backup_root}/pre-deploy-${timestamp}"
  (
    umask 077
    mkdir -p "${DB_BACKUP_DIR}"
  )
  cp -p "${db_path}" "${DB_BACKUP_DIR}/flightdeck.db"
  if [[ -f "${db_path}-wal" ]]; then
    cp -p "${db_path}-wal" "${DB_BACKUP_DIR}/flightdeck.db-wal"
  fi
  if [[ -f "${db_path}-shm" ]]; then
    cp -p "${db_path}-shm" "${DB_BACKUP_DIR}/flightdeck.db-shm"
  fi
  log "Backed up SQLite database to ${DB_BACKUP_DIR}."
}

restore_sqlite_backup() {
  local db_path="${APP_DIR}/data/flightdeck.db"
  if [[ -z "${DB_BACKUP_DIR:-}" || ! -f "${DB_BACKUP_DIR}/flightdeck.db" ]]; then
    return 0
  fi

  log "Restoring SQLite database from ${DB_BACKUP_DIR}..."
  mkdir -p "${APP_DIR}/data"
  cp -p "${DB_BACKUP_DIR}/flightdeck.db" "${db_path}"
  if [[ -f "${DB_BACKUP_DIR}/flightdeck.db-wal" ]]; then
    cp -p "${DB_BACKUP_DIR}/flightdeck.db-wal" "${db_path}-wal"
  else
    rm -f "${db_path}-wal"
  fi
  if [[ -f "${DB_BACKUP_DIR}/flightdeck.db-shm" ]]; then
    cp -p "${DB_BACKUP_DIR}/flightdeck.db-shm" "${db_path}-shm"
  else
    rm -f "${db_path}-shm"
  fi
}

record_previous_image() {
  local timestamp="$1"
  PREV_IMAGE_ID="$(docker inspect --format='{{.Image}}' "${CONTAINER_NAME}" 2>/dev/null || true)"
  SERVICE_IMAGE="$(docker inspect --format='{{.Config.Image}}' "${CONTAINER_NAME}" 2>/dev/null || true)"

  if [[ -z "${PREV_IMAGE_ID}" ]]; then
    PREV_IMAGE_ID="$(docker compose images -q "${SERVICE_NAME}" 2>/dev/null | head -n 1 || true)"
  fi
  if [[ -n "${PREV_IMAGE_ID}" && -z "${SERVICE_IMAGE}" ]]; then
    SERVICE_IMAGE="$(docker inspect --format='{{index .RepoTags 0}}' "${PREV_IMAGE_ID}" 2>/dev/null || true)"
  fi

  if [[ -n "${PREV_IMAGE_ID}" ]]; then
    ROLLBACK_IMAGE_TAG="${SERVICE_NAME}:rollback-${timestamp}"
    if docker tag "${PREV_IMAGE_ID}" "${ROLLBACK_IMAGE_TAG}" 2>/dev/null; then
      log "Tagged previous container image ${PREV_IMAGE_ID} as ${ROLLBACK_IMAGE_TAG}."
    else
      ROLLBACK_IMAGE_TAG=""
    fi
  fi
}

rollback() {
  local reason="$1"
  err "Deployment failed (${reason}); initiating automatic rollback..."

  docker compose stop "${SERVICE_NAME}" >/dev/null 2>&1 || true

  restore_postgres_backup
  restore_sqlite_backup

  if [[ -n "${PREV_COMMIT:-}" ]]; then
    local current_commit=""
    current_commit="$(git -C "${APP_DIR}" rev-parse HEAD 2>/dev/null || true)"
    if [[ "${current_commit}" != "${PREV_COMMIT}" ]]; then
      log "Restoring Git revision ${PREV_COMMIT}..."
      git -C "${APP_DIR}" reset --hard "${PREV_COMMIT}" || true
    fi
  fi

  if [[ -n "${ROLLBACK_IMAGE_TAG:-}" && -n "${SERVICE_IMAGE:-}" ]]; then
    log "Restoring previous container image ${ROLLBACK_IMAGE_TAG} -> ${SERVICE_IMAGE}..."
    docker tag "${ROLLBACK_IMAGE_TAG}" "${SERVICE_IMAGE}" || true
    docker compose up -d --no-build "${SERVICE_NAME}" || true
  elif [[ -n "${PREV_COMMIT:-}" ]]; then
    log "Rebuilding previous revision ${PREV_COMMIT}..."
    docker compose up -d --build "${SERVICE_NAME}" || true
  else
    log "No previous Git commit or container image recorded; leaving failed container stopped."
  fi

  if [[ -n "${ROLLBACK_IMAGE_TAG:-}" || -n "${PREV_COMMIT:-}" ]]; then
    wait_for_health "${FLIGHTDECK_PORT}" "${HEALTH_TIMEOUT_SECONDS}" "${HEALTH_INTERVAL_SECONDS}" || true
  fi

  err "Rollback finished. Exiting non-zero."
  exit 1
}

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
PREV_COMMIT=""
PREV_IMAGE_ID=""
SERVICE_IMAGE=""
ROLLBACK_IMAGE_TAG=""
DB_BACKUP_DIR=""
PG_BACKUP_FILE=""

if [[ ! -d "${APP_DIR}/.git" ]]; then
  log "Cloning ${REPO_URL} into ${APP_DIR}..."
  git clone "${REPO_URL}" "${APP_DIR}"
  cd "${APP_DIR}"
  ensure_env
  backup_postgres "${TIMESTAMP}"
else
  cd "${APP_DIR}"
  ensure_env
  PREV_COMMIT="$(git -C "${APP_DIR}" rev-parse HEAD)"
  log "Recorded previous Git commit: ${PREV_COMMIT}"
  record_previous_image "${TIMESTAMP}"
  backup_postgres "${TIMESTAMP}"
  backup_sqlite "${TIMESTAMP}"
  log "Pulling latest changes..."
  git -C "${APP_DIR}" pull --ff-only
fi

# On fresh clone, still back up any pre-existing data/flightdeck.db if present
if [[ -z "${DB_BACKUP_DIR}" ]]; then
  backup_sqlite "${TIMESTAMP}"
fi

# Re-verify .env secrets right before starting Compose (e.g., after git pull)
ensure_env

# Start PostgreSQL first, wait until healthy, and apply idempotent schema/RLS/grant updates
if ! docker compose up -d "${POSTGRES_SERVICE}"; then
  rollback "docker compose up ${POSTGRES_SERVICE} failed"
fi

if ! wait_for_postgres_healthy "${POSTGRES_HEALTH_TIMEOUT_SECONDS}" "${HEALTH_INTERVAL_SECONDS}"; then
  rollback "postgres health check failed"
fi

if ! apply_postgres_schema; then
  rollback "postgres schema/RLS update failed"
fi

# Start only the spatialops-flightdeck service (uses server726's existing cloudflared tunnel)
if ! docker compose up -d --build "${SERVICE_NAME}"; then
  rollback "docker compose up failed"
fi

if ! wait_for_health "${FLIGHTDECK_PORT}" "${HEALTH_TIMEOUT_SECONDS}" "${HEALTH_INTERVAL_SECONDS}"; then
  rollback "readiness check failed"
fi

if ! ./scripts/smoke_test.py; then
  rollback "smoke_test.py failed"
fi

log "Deployment succeeded and passed smoke_test.py."
