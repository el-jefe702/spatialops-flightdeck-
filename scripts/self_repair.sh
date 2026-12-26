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
ASSET_MANIFEST="${FLIGHTDECK_ASSET_MANIFEST:-${PROJECT_DIR}/scripts/asset_checksums.sha256}"
UA="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

NEEDS_REBUILD=0

log() {
  printf '[self-repair] %s\n' "$*"
}

verify_asset_manifest_subset() {
  local pattern="$1"
  local label="$2"
  if [[ ! -f "${ASSET_MANIFEST}" ]]; then
    log "ERROR: Asset checksum manifest missing at ${ASSET_MANIFEST}." >&2
    exit 1
  fi
  local entries
  entries="$(grep -E "${pattern}" "${ASSET_MANIFEST}" || true)"
  if [[ -z "${entries}" ]]; then
    log "ERROR: No checksum entries matching '${pattern}' in ${ASSET_MANIFEST}." >&2
    exit 1
  fi
  if ! (cd "${PROJECT_DIR}" && printf '%s\n' "${entries}" | sha256sum -c - >/dev/null); then
    log "ERROR: SHA-256 verification failed for ${label} against ${ASSET_MANIFEST}." >&2
    exit 1
  fi
}

check_asset_manifest_subset() {
  local pattern="$1"
  if [[ ! -f "${ASSET_MANIFEST}" ]]; then
    return 1
  fi
  local entries
  entries="$(grep -E "${pattern}" "${ASSET_MANIFEST}" || true)"
  if [[ -z "${entries}" ]]; then
    return 1
  fi
  (cd "${PROJECT_DIR}" && printf '%s\n' "${entries}" | sha256sum -c - >/dev/null 2>&1)
}

missing_manifest_files() {
  local pattern="$1"
  local rel
  while IFS= read -r rel; do
    [[ -z "${rel}" ]] && continue
    if [[ ! -s "${PROJECT_DIR}/${rel}" ]]; then
      return 0
    fi
  done < <(grep -E "${pattern}" "${ASSET_MANIFEST}" | awk '{print $2}')
  return 1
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

# 2. Verify / rebuild precompiled Tailwind CSS stylesheet
mkdir -p "${VENDOR_DIR}"
if [[ ! -s "${VENDOR_DIR}/tailwind.min.css" ]] || ! check_asset_manifest_subset 'assets/vendor/tailwind\.min\.css$'; then
  log "Rebuilding missing or corrupted precompiled Tailwind CSS stylesheet..."
  if bash "${PROJECT_DIR}/scripts/build_tailwind.sh"; then
    NEEDS_REBUILD=1
  else
    log "WARNING: Tailwind CSS rebuild failed; continuing to checksum verification." >&2
  fi
fi
verify_asset_manifest_subset 'assets/vendor/tailwind\.min\.css$' "Tailwind CSS stylesheet"

# 3. Verify / repair local Google Fonts & Material Symbols bundle
mkdir -p "${FONT_DIR}"
if [[ ! -f "${ASSET_MANIFEST}" ]]; then
  log "ERROR: Asset checksum manifest missing at ${ASSET_MANIFEST}." >&2
  exit 1
fi

FONTS_MISSING=0
if missing_manifest_files 'assets/fonts/' || ! check_asset_manifest_subset 'assets/fonts/'; then
  FONTS_MISSING=1
fi

if [[ "${FONTS_MISSING}" -eq 1 ]]; then
  log "Re-bundling missing or corrupted Google Fonts & Material Symbols locally..."
  if FONT_DIR="${FONT_DIR}" UA="${UA}" python3 - <<'PY'
import glob, hashlib, os, re, shutil, subprocess, tempfile

font_dir = os.environ["FONT_DIR"]
ua = os.environ["UA"]
# Note: '%3B' URL-encodes ';' so intermediate HTTP proxies do not truncate multi-weight queries
urls = [
    "https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@700&display=swap",
    "https://fonts.googleapis.com/css2?family=Inter:wght@400%3B500%3B600&display=swap",
    "https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400%3B500&display=swap",
    "https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined:wght,FILL@100..700,0..1&display=swap",
]
with tempfile.TemporaryDirectory(dir=font_dir, prefix=".font_repair_") as stage_dir:
    combined, downloaded = [], {}
    for u in urls:
        css = subprocess.check_output(["curl", "-fsSL", "-A", ua, u]).decode("utf-8")
        if "<!DOCTYPE" in css or "@font-face" not in css:
            raise RuntimeError(f"Invalid CSS returned for {u}")
        def repl(m):
            furl = m.group(1)
            if furl not in downloaded:
                h = hashlib.md5(furl.encode()).hexdigest()[:10]
                ext = ".woff2" if ".woff2" in furl else ".ttf"
                fname = f"font_{h}{ext}"
                fpath = os.path.join(stage_dir, fname)
                subprocess.check_call(["curl", "-fsSL", "-A", ua, "-o", fpath, furl])
                with open(fpath, "rb") as bf:
                    if bf.read(4) != b"wOF2":
                        raise RuntimeError(f"Downloaded {fname} is not a valid WOFF2 binary")
                downloaded[furl] = f"/assets/fonts/{fname}"
            return f"url({downloaded[furl]})"
        combined.append(re.sub(r"url\((https://[^)]+)\)", repl, css))

    with open(os.path.join(stage_dir, "fonts.css"), "w") as f:
        f.write("\n".join(combined))

    for old_path in glob.glob(os.path.join(font_dir, "*.woff2")):
        os.remove(old_path)
    old_css = os.path.join(font_dir, "fonts.css")
    if os.path.exists(old_css):
        os.remove(old_css)
    for fname in os.listdir(stage_dir):
        shutil.move(os.path.join(stage_dir, fname), os.path.join(font_dir, fname))
print(f"[self-repair] Bundled {len(downloaded)} verified WOFF2 binaries.")
PY
  then
    if python3 -c "import fontTools, brotli" >/dev/null 2>&1; then
      log "Subsetting Material Symbols WOFF2 to used icons..."
      python3 "${PROJECT_DIR}/scripts/subset_material_symbols.py" || log "WARNING: Material Symbols WOFF2 subsetting failed." >&2
    else
      log "Note: fontTools/brotli not installed; skipping Material Symbols WOFF2 subsetting."
    fi
    NEEDS_REBUILD=1
  else
    log "WARNING: Google Fonts re-bundling failed; continuing to checksum verification." >&2
  fi
fi

verify_asset_manifest_subset 'assets/fonts/' "local Google Fonts & Material Symbols bundle"

if grep -qi '<!DOCTYPE' "${FONT_DIR}/fonts.css"; then
  log "ERROR: Detected corrupted HTML payload inside fonts.css!" >&2
  exit 1
fi
for fam in "Space Grotesk" "Inter" "JetBrains Mono" "Material Symbols Outlined"; do
  if ! grep -q "font-family: '${fam}'" "${FONT_DIR}/fonts.css"; then
    log "ERROR: Missing @font-face '${fam}' in fonts.css!" >&2
    exit 1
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
    html = html.replace("../flight-deck-pipeline/SpatialOpsFlightDeck.html", "/#pipeline-rail")
    html = html.replace("/spatialops_flight_deck/code.html", "/#pipeline-rail")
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

read_flightdeck_port_from_env() {
  local env_path="$1"
  local raw="" line key val
  if [[ ! -f "${env_path}" ]]; then
    return 0
  fi
  while IFS= read -r line || [[ -n "${line}" ]]; do
    line="${line%$'\r'}"
    line="${line#"${line%%[![:space:]]*}"}"
    [[ -z "${line}" || "${line}" == \#* ]] && continue
    if [[ "${line}" == export[[:space:]]* ]]; then
      line="${line#export}"
      line="${line#"${line%%[![:space:]]*}"}"
    fi
    [[ "${line}" != *=* ]] && continue
    key="${line%%=*}"
    key="${key%"${key##*[![:space:]]}"}"
    if [[ "${key}" == "FLIGHTDECK_PORT" ]]; then
      val="${line#*=}"
      val="${val#"${val%%[![:space:]]*}"}"
      if [[ "${val}" =~ ^\"([^\"]*)\"([[:space:]]*(#.*)?)?$ ]]; then
        val="${BASH_REMATCH[1]}"
      elif [[ "${val}" =~ ^\'([^\']*)\'([[:space:]]*(#.*)?)?$ ]]; then
        val="${BASH_REMATCH[1]}"
      else
        val="${val%%#*}"
        val="${val%"${val##*[![:space:]]}"}"
      fi
      raw="${val}"
    fi
  done < "${env_path}"
  if [[ -n "${raw}" ]]; then
    if [[ ! "${raw}" =~ ^[0-9]+$ ]] || (( 10#${raw} < 1 || 10#${raw} > 65535 )); then
      log "ERROR: Invalid FLIGHTDECK_PORT value in ${env_path} (expected integer 1..65535)." >&2
      return 1
    fi
    printf '%d\n' "$((10#${raw}))"
  fi
}

PARSED_PORT="$(read_flightdeck_port_from_env "${ENV_FILE}")"
if [[ -n "${PARSED_PORT}" ]]; then
  FLIGHTDECK_PORT="${PARSED_PORT}"
fi
FLIGHTDECK_PORT="${FLIGHTDECK_PORT:-8726}"
if [[ ! "${FLIGHTDECK_PORT}" =~ ^[0-9]+$ ]] || (( 10#${FLIGHTDECK_PORT} < 1 || 10#${FLIGHTDECK_PORT} > 65535 )); then
  log "ERROR: Invalid FLIGHTDECK_PORT '${FLIGHTDECK_PORT}' (expected integer 1..65535)." >&2
  exit 1
fi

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

run_docker_compose() {
  local compose_args=(-f "${PROJECT_DIR}/docker-compose.yml")
  if [[ -f "${ENV_FILE}" ]]; then
    compose_args=(--env-file "${ENV_FILE}" "${compose_args[@]}")
  fi
  docker compose "${compose_args[@]}" "$@"
}

if [[ "${NEEDS_REBUILD}" -eq 1 ]] || [[ "${CONTAINER_RUNNING}" != "true" ]] || [[ "${TUNNEL_RUNNING}" != "true" ]] || [[ "${CURRENT_MAPPED}" != "${FLIGHTDECK_PORT}" ]] || [[ "${HEALTH_JSON}" != *'"spatialops-flightdeck-api"'* ]]; then
  log "Rebuilding and starting spatialops-flightdeck + Cloudflare Tunnel on host port ${FLIGHTDECK_PORT} -> 8080..."
  run_docker_compose up -d --build --force-recreate
else
  log "Container & Cloudflare Tunnel running and healthy on port ${FLIGHTDECK_PORT} (/api/health=ok)."
fi

# Wait up to 15s (or FLIGHTDECK_HEALTH_TIMEOUT) for /api/health on FLIGHTDECK_PORT
API_HEALTH_TIMEOUT="${FLIGHTDECK_HEALTH_TIMEOUT:-15}"
API_READY=0
for _ in $(seq 1 "${API_HEALTH_TIMEOUT}"); do
  if curl -fsS "http://127.0.0.1:${FLIGHTDECK_PORT}/api/health" 2>/dev/null | grep -q '"spatialops-flightdeck-api"'; then
    API_READY=1
    break
  fi
  sleep 1
done
if [[ "${API_READY}" -ne 1 ]]; then
  log "ERROR: Backend /api/health did not respond with spatialops-flightdeck-api within ${API_HEALTH_TIMEOUT}s on port ${FLIGHTDECK_PORT}." >&2
  exit 1
fi

# 6. Run Smoke Test Suite
log "Running smoke test suite against http://127.0.0.1:${FLIGHTDECK_PORT}..."
if ! FLIGHTDECK_PORT="${FLIGHTDECK_PORT}" python3 "${PROJECT_DIR}/scripts/smoke_test.py"; then
  log "Smoke test reported a failure; forcing clean Docker rebuild..."
  run_docker_compose up -d --build --force-recreate
  sleep 2
  FLIGHTDECK_PORT="${FLIGHTDECK_PORT}" python3 "${PROJECT_DIR}/scripts/smoke_test.py"
fi

log "All checks green on port ${FLIGHTDECK_PORT} (port 8080 is free for SearXNG)."
