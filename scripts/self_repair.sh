#!/usr/bin/env bash
# SpatialOps Flight Deck — Self-Repair & Verification Script
# Automatically detects and repairs:
#   1. Missing or corrupted local assets (fonts.css, .woff2 files, precompiled tailwind.min.css, favicon.svg)
#      including detecting embedded HTML error pages inside fonts.css or missing @font-face rules
#   2. Broken or unpatched HTML wiring (external CDN/font links, broken ../stage-02c-qa or ../flight-deck-pipeline links,
#      missing favicon tag, or missing split /assets/flightdeck-*.js dashboard modules)
#   3. Stopped, unhealthy, or stale Docker container (rebuilds & restarts via docker compose)
# Finally runs scripts/smoke_test.py to confirm 100% pass.

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DASHBOARD_DIR="${PROJECT_DIR}/stitch_spatialops_flightdeck_dashboard"
FONT_DIR="${DASHBOARD_DIR}/assets/fonts"
VENDOR_DIR="${DASHBOARD_DIR}/assets/vendor"
ASSETS_MANIFEST="${PROJECT_DIR}/scripts/assets.sha256"
RELEASE_ASSETS_DIR="${FLIGHTDECK_RELEASE_ASSETS_DIR:-}"
HEALTH_TIMEOUT="${FLIGHTDECK_HEALTH_TIMEOUT:-15}"

NEEDS_REBUILD=0

log() {
  printf '[self-repair] %s\n' "$*"
}

die() {
  printf '[self-repair] ERROR: %s\n' "$*" >&2
  exit 1
}

verify_manifest_subset() {
  local pattern="$1"
  local subset_file
  if [[ ! -f "${ASSETS_MANIFEST}" ]]; then
    die "Asset checksum manifest missing: ${ASSETS_MANIFEST}"
  fi
  subset_file="$(mktemp)"
  grep -E "${pattern}" "${ASSETS_MANIFEST}" > "${subset_file}" || true
  if [[ ! -s "${subset_file}" ]]; then
    rm -f "${subset_file}"
    die "No manifest entries matched pattern: ${pattern}"
  fi
  local rc=0
  (cd "${PROJECT_DIR}" && sha256sum -c --status "${subset_file}") || rc=$?
  rm -f "${subset_file}"
  return "${rc}"
}

restore_from_release_dir() {
  local rel_path="$1"
  if [[ -z "${RELEASE_ASSETS_DIR}" ]]; then
    return 1
  fi
  local candidate="${RELEASE_ASSETS_DIR}/${rel_path}"
  if [[ ! -f "${candidate}" ]]; then
    candidate="${RELEASE_ASSETS_DIR}/$(basename "${rel_path}")"
  fi
  if [[ ! -f "${candidate}" ]]; then
    return 1
  fi
  mkdir -p "$(dirname "${PROJECT_DIR}/${rel_path}")"
  cp -f "${candidate}" "${PROJECT_DIR}/${rel_path}"
  return 0
}

parse_env_port() {
  local env_file="$1"
  local parsed=""
  local line key val
  [[ -f "${env_file}" ]] || return 0
  while IFS= read -r line || [[ -n "${line}" ]]; do
    line="${line%$'\r'}"
    # Strip leading whitespace
    line="${line#"${line%%[![:space:]]*}"}"
    [[ -z "${line}" || "${line}" == \#* ]] && continue
    if [[ "${line}" == export[[:space:]]* ]]; then
      line="${line#export}"
      line="${line#"${line%%[![:space:]]*}"}"
    fi
    [[ "${line}" == *=* ]] || continue
    key="${line%%=*}"
    key="${key%"${key##*[![:space:]]}"}"
    [[ "${key}" == "FLIGHTDECK_PORT" ]] || continue
    val="${line#*=}"
    val="${val#"${val%%[![:space:]]*}"}"
    val="${val%"${val##*[![:space:]]}"}"
    if [[ ( "${val}" == \"*\" && "${val}" == *\" ) || ( "${val}" == \'*\' && "${val}" == *\' ) ]]; then
      val="${val:1:${#val}-2}"
    fi
    if [[ "${val}" =~ ^[0-9]+$ ]] && (( 10#${val} >= 1 && 10#${val} <= 65535 )); then
      parsed="${val}"
    else
      log "Ignoring invalid FLIGHTDECK_PORT value in ${env_file} (expected integer 1-65535)."
    fi
  done < "${env_file}"
  printf '%s' "${parsed}"
}

# 1. Verify / repair favicon.svg
if [[ ! -s "${DASHBOARD_DIR}/favicon.svg" ]]; then
  log "Restoring missing favicon.svg..."
  cat > "${DASHBOARD_DIR}/favicon.svg" <<'SVG'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
  <rect width="32" height="32" rx="6" fill="#0B0A10" stroke="#00F2FF" stroke-width="2"/>
  <path d="M7 21h18v2H7v-2zm2.5-4.5L7 12l2-.6 2.3 2.5 5.2-1.4-3.3-5.7 2.2-.6 5.6 5.1 4.7-1.3c.8-.2 1.6.3 1.8 1.1.2.8-.3 1.6-1.1 1.8L9.5 16.5z" fill="#00F2FF"/>
</svg>
SVG
  NEEDS_REBUILD=1
fi

# 2. Verify / restore precompiled Tailwind CSS stylesheet against scripts/assets.sha256
mkdir -p "${VENDOR_DIR}"
if [[ -f "${VENDOR_DIR}/tailwindcss.js" ]]; then
  die "Unexpected unverified legacy ${VENDOR_DIR}/tailwindcss.js detected; remove it and use verified tailwind.min.css."
fi
if ! verify_manifest_subset 'assets/vendor/tailwind\.min\.css$'; then
  if [[ -n "${RELEASE_ASSETS_DIR}" ]]; then
    log "Restoring tailwind.min.css from verified release artifacts..."
    restore_from_release_dir "stitch_spatialops_flightdeck_dashboard/assets/vendor/tailwind.min.css" \
      || die "tailwind.min.css failed SHA-256 verification and was not found in ${RELEASE_ASSETS_DIR}."
    verify_manifest_subset 'assets/vendor/tailwind\.min\.css$' \
      || die "Restored tailwind.min.css failed SHA-256 verification against ${ASSETS_MANIFEST}."
    NEEDS_REBUILD=1
  elif [[ ! -s "${VENDOR_DIR}/tailwind.min.css" ]]; then
    log "Rebuilding missing precompiled Tailwind CSS stylesheet..."
    bash "${PROJECT_DIR}/scripts/build_tailwind.sh"
    verify_manifest_subset 'assets/vendor/tailwind\.min\.css$' \
      || die "Rebuilt tailwind.min.css failed SHA-256 verification against ${ASSETS_MANIFEST}."
    NEEDS_REBUILD=1
  else
    die "SHA-256 verification failed for ${VENDOR_DIR}/tailwind.min.css against ${ASSETS_MANIFEST}."
  fi
fi

# 3. Verify / restore local Google Fonts & Material Symbols bundle against scripts/assets.sha256
mkdir -p "${FONT_DIR}"
if ! verify_manifest_subset 'assets/fonts/'; then
  if [[ -n "${RELEASE_ASSETS_DIR}" ]]; then
    log "Restoring bundled font assets from verified release artifacts..."
    while read -r _hash rel_path; do
      [[ -n "${rel_path}" ]] || continue
      restore_from_release_dir "${rel_path}" \
        || die "Font asset ${rel_path} failed SHA-256 verification and was not found in ${RELEASE_ASSETS_DIR}."
    done < <(grep -E 'assets/fonts/' "${ASSETS_MANIFEST}")
    verify_manifest_subset 'assets/fonts/' \
      || die "Restored font assets failed SHA-256 verification against ${ASSETS_MANIFEST}."
    NEEDS_REBUILD=1
  else
    die "SHA-256 verification failed for bundled font assets in ${FONT_DIR} against ${ASSETS_MANIFEST}."
  fi
fi
if grep -qi '<!DOCTYPE' "${FONT_DIR}/fonts.css"; then
  die "Detected corrupted HTML payload inside ${FONT_DIR}/fonts.css."
fi
for fam in "Space Grotesk" "Inter" "JetBrains Mono" "Material Symbols Outlined"; do
  if ! grep -q "font-family: '${fam}'" "${FONT_DIR}/fonts.css"; then
    die "Missing @font-face '${fam}' in ${FONT_DIR}/fonts.css."
  fi
done

# 4. Idempotently repair HTML links, local asset tags (with cache-busting query), anchors, and split dashboard JS modules
REPAIRED_HTML=$(DASHBOARD_DIR="${DASHBOARD_DIR}" python3 - <<'PY'
import glob, os, re

root = os.environ["DASHBOARD_DIR"]
changed = 0
for path in sorted(glob.glob(f"{root}/*/code.html")):
    with open(path, "r") as f:
        orig = f.read()
    html = orig

    # Replace external Tailwind CDN with local precompiled stylesheet
    html = re.sub(
        r'<script\s+src="https://cdn\.tailwindcss\.com[^"]*"[^>]*></script>',
        '<link rel="stylesheet" href="/assets/vendor/tailwind.min.css">',
        html,
    )
    # Replace external Google Fonts links with local fonts.css
    html = re.sub(
        r'(<link[^>]+fonts\.googleapis\.com[^>]+>\s*)+',
        '<link href="/assets/fonts/fonts.css?v=2" rel="stylesheet">\n  ',
        html,
    )
    # Upgrade unversioned local fonts.css link to ?v=2 for clean browser cache invalidation
    html = html.replace('<link href="/assets/fonts/fonts.css" rel="stylesheet">', '<link href="/assets/fonts/fonts.css?v=2" rel="stylesheet">')

    # Ensure favicon link
    if "favicon.svg" not in html:
        html = html.replace(
            '<link href="/assets/fonts/fonts.css?v=2" rel="stylesheet">',
            '<link rel="icon" type="image/svg+xml" href="/favicon.svg">\n  <link href="/assets/fonts/fonts.css?v=2" rel="stylesheet">',
        )
    # Fix legacy Stitch relative paths
    html = html.replace("../flight-deck-pipeline/SpatialOpsFlightDeck.html", "/spatialops_flight_deck/code.html")
    html = html.replace("../stage-02c-qa/Stage02cPreCompileQA.html", "/stage_02c_pre_compile_qa_colab_status/code.html")

    # Ensure section anchors
    if "stage_01_build_solution_planner_01b" in path and 'id="01b"' not in html:
        html = html.replace(
            'aria-label="01b Million-O-Meter Viability Gate"',
            'id="01b" aria-label="01b Million-O-Meter Viability Gate"',
        )
    if "stage_03_rev_invoicer_mode_1_mode_2" in path:
        if 'id="mode-1"' not in html:
            html = html.replace('aria-label="Mode 1 Pre-Work Quote Gate"', 'id="mode-1" aria-label="Mode 1 Pre-Work Quote Gate"')
        if 'id="mode-2"' not in html:
            html = html.replace('aria-label="Mode 2 Post-Completion Audit and Invoice"', 'id="mode-2" aria-label="Mode 2 Post-Completion Audit and Invoice"')

    # Strip any stale monolithic flightdeck-nav.js script tag and ensure all 5 split modules load in order with ?v=2
    html = re.sub(
        r'[ \t]*<script\s+src="/assets/flightdeck-nav\.js(?:\?[^"]*)?"[^>]*></script>\n?',
        "",
        html,
    )
    split_modules = (
        "flightdeck-core.js",
        "flightdeck-shell.js",
        "flightdeck-stages.js",
        "flightdeck-stage02.js",
        "flightdeck-actions.js",
    )
    for mod in split_modules:
        if f"/assets/{mod}" not in html:
            html = html.replace("</body>", f'  <script src="/assets/{mod}?v=2"></script>\n</body>', 1)
        else:
            html = html.replace(f'<script src="/assets/{mod}"></script>', f'<script src="/assets/{mod}?v=2"></script>')

    if html != orig:
        with open(path, "w") as f:
            f.write(html)
        changed += 1

print(changed)
PY
)

if [[ "${REPAIRED_HTML}" -gt 0 ]]; then
  log "Repaired HTML wiring in ${REPAIRED_HTML} file(s)."
  NEEDS_REBUILD=1
fi

# 5. Resolve host port (defaults to 8726 to avoid port 8080 conflict with SearXNG) & self-heal port collisions
ENV_FILE="${PROJECT_DIR}/.env"
if [[ -z "${FLIGHTDECK_PORT:-}" ]]; then
  FLIGHTDECK_PORT="$(parse_env_port "${ENV_FILE}")"
fi
FLIGHTDECK_PORT="${FLIGHTDECK_PORT:-8726}"

port_used_by_other() {
  local p="$1"
  local our_ports
  our_ports=$(docker port spatialops-flightdeck 8080/tcp 2>/dev/null || true)
  if grep -q ":${p}\$" <<<"${our_ports}"; then
    return 1
  fi
  ss -tuln 2>/dev/null | awk '{print $5}' | grep -Eq "(^|:)${p}\$"
}

if [[ "${FLIGHTDECK_PORT}" == "8080" ]] || port_used_by_other "${FLIGHTDECK_PORT}"; then
  OLD_PORT="${FLIGHTDECK_PORT}"
  for candidate in 8726 8727 8728 8729 8888; do
    if ! port_used_by_other "${candidate}"; then
      FLIGHTDECK_PORT="${candidate}"
      break
    fi
  done
  log "Port ${OLD_PORT} reserved/in-use (e.g. SearXNG on 8080); assigning FLIGHTDECK_PORT=${FLIGHTDECK_PORT} in .env"
  if [[ -f "${ENV_FILE}" ]] && grep -q '^FLIGHTDECK_PORT=' "${ENV_FILE}"; then
    sed -i "s/^FLIGHTDECK_PORT=.*/FLIGHTDECK_PORT=${FLIGHTDECK_PORT}/" "${ENV_FILE}"
  else
    printf 'FLIGHTDECK_PORT=%s\n' "${FLIGHTDECK_PORT}" >> "${ENV_FILE}"
  fi
  NEEDS_REBUILD=1
fi
export FLIGHTDECK_PORT

CONTAINER_RUNNING=$(docker inspect -f '{{.State.Running}}' spatialops-flightdeck 2>/dev/null || echo "false")
TUNNEL_RUNNING=$(docker inspect -f '{{.State.Running}}' spatialops-flightdeck-tunnel 2>/dev/null || echo "false")
CURRENT_MAPPED=$(docker port spatialops-flightdeck 8080/tcp 2>/dev/null | head -n1 | awk -F: '{print $NF}' || echo "")
HEALTH_JSON=$(curl -fsS "http://127.0.0.1:${FLIGHTDECK_PORT}/api/health" 2>/dev/null || echo "")

if [[ "${NEEDS_REBUILD}" -eq 1 ]] || [[ "${CONTAINER_RUNNING}" != "true" ]] || [[ "${TUNNEL_RUNNING}" != "true" ]] || [[ "${CURRENT_MAPPED}" != "${FLIGHTDECK_PORT}" ]] || [[ "${HEALTH_JSON}" != *'"spatialops-flightdeck-api"'* ]]; then
  log "Rebuilding and starting spatialops-flightdeck + Cloudflare Tunnel on host port ${FLIGHTDECK_PORT} -> 8080..."
  docker compose --env-file "${ENV_FILE}" -f "${PROJECT_DIR}/docker-compose.yml" up -d --build --force-recreate
else
  log "Container & Cloudflare Tunnel running and healthy on port ${FLIGHTDECK_PORT} (/api/health=ok)."
fi

# Wait up to HEALTH_TIMEOUT seconds for /api/health readiness on FLIGHTDECK_PORT
API_READY=0
for _ in $(seq 1 "${HEALTH_TIMEOUT}"); do
  if curl -fsS "http://127.0.0.1:${FLIGHTDECK_PORT}/api/health" 2>/dev/null | grep -q '"spatialops-flightdeck-api"'; then
    API_READY=1
    break
  fi
  sleep 1
done
if [[ "${API_READY}" -ne 1 ]]; then
  die "Timed out after ${HEALTH_TIMEOUT}s waiting for http://127.0.0.1:${FLIGHTDECK_PORT}/api/health (expected \"spatialops-flightdeck-api\")."
fi

# 6. Run Smoke Test Suite
log "Running smoke test suite against http://127.0.0.1:${FLIGHTDECK_PORT}..."
if ! FLIGHTDECK_PORT="${FLIGHTDECK_PORT}" python3 "${PROJECT_DIR}/scripts/smoke_test.py"; then
  log "Smoke test reported a failure; forcing clean Docker rebuild..."
  docker compose --env-file "${ENV_FILE}" -f "${PROJECT_DIR}/docker-compose.yml" up -d --build --force-recreate
  sleep 2
  FLIGHTDECK_PORT="${FLIGHTDECK_PORT}" python3 "${PROJECT_DIR}/scripts/smoke_test.py"
fi

log "All checks green on port ${FLIGHTDECK_PORT} (port 8080 is free for SearXNG)."
