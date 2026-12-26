#!/usr/bin/env bash
# Build purged, minified Tailwind CSS for SpatialOps FlightDeck.
# Uses a local `tailwindcss` binary if installed, otherwise downloads the pinned
# Tailwind CSS v3.4.17 standalone Linux x64 binary and verifies its SHA-256 digest.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_CSS="${PROJECT_DIR}/stitch_spatialops_flightdeck_dashboard/assets/vendor/tailwind.min.css"
IN_CSS="${PROJECT_DIR}/styles/tailwind-input.css"
CONFIG_JS="${PROJECT_DIR}/tailwind.config.js"

TAILWIND_VERSION="${TAILWIND_VERSION:-3.4.17}"
TAILWIND_SHA256="${TAILWIND_SHA256:-7d24f7fa191d2193b78cd5f5a42a6093e14409521908529f42d80b11fde1f1d4}"
CACHE_BIN="${TAILWIND_BIN:-/tmp/tailwindcss-v${TAILWIND_VERSION}-linux-x64}"

mkdir -p "$(dirname "${OUT_CSS}")"

if [[ -x "${CACHE_BIN}" ]] && echo "${TAILWIND_SHA256}  ${CACHE_BIN}" | sha256sum -c - >/dev/null 2>&1; then
  TW_CMD="${CACHE_BIN}"
elif command -v tailwindcss >/dev/null 2>&1; then
  TW_CMD="$(command -v tailwindcss)"
else
  echo "[build-tailwind] Downloading Tailwind CSS v${TAILWIND_VERSION} standalone CLI..."
  curl -fsSL "https://github.com/tailwindlabs/tailwindcss/releases/download/v${TAILWIND_VERSION}/tailwindcss-linux-x64" -o "${CACHE_BIN}"
  echo "${TAILWIND_SHA256}  ${CACHE_BIN}" | sha256sum -c -
  chmod +x "${CACHE_BIN}"
  TW_CMD="${CACHE_BIN}"
fi

cd "${PROJECT_DIR}"
"${TW_CMD}" -c "${CONFIG_JS}" -i "${IN_CSS}" -o "${OUT_CSS}" --minify
BYTES=$(wc -c < "${OUT_CSS}")
echo "[build-tailwind] Built ${OUT_CSS} (${BYTES} bytes)"
