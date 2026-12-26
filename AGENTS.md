# SpatialOps Flight Deck — Agent & Local CI Parity Guide

This repository runs automated checks in `.github/workflows/ci.yml` and `.github/workflows/encoding-check.yml` on every pull request targeting `main` and every push to `main`. Use the conventions and commands below to reproduce every CI job locally before opening or updating a pull request.

## File Encoding & Line Ending Conventions

- **Encoding:** All tracked text files must use **UTF-8 without BOM** (no leading `0xEF 0xBB 0xBF` bytes).
- **Line endings:** Use **LF** (`\n`) line endings, matching `.gitattributes` and `.editorconfig`.
- **PowerShell 5.1 scripts:** `build-flightdeck-advert.ps1` and `generate-advert-audio.ps1` declare `#Requires -Version 5.1` and are kept ASCII-only so Windows PowerShell 5.1 reads them safely without a BOM. Keep future PowerShell 5.1 scripts ASCII-only (using ASCII escapes if needed) or add an explicit hook exclusion if non-ASCII characters are required.
- **Local `.env` loading:** Keep `encoding="utf-8-sig"` in `mcp/mcp_cad_server.py` when reading user-created local `.env` files on Windows, as untracked `.env` files may still include a BOM.

## Local CI Parity & Verification Commands

### 1. Unit Tests (`test` job)

Install `pytest` if needed (`pip install pytest`) and run the full test suite in strict mode:

```bash
pytest -v
```

Do not skip test modules or weaken assertions.

### 2. Syntax & Lint Checks (`lint` job)

Install `ruff` if needed (`pip install ruff`) and run both checks in strict mode:

```bash
find backend colab mcp scripts tests -name '*.py' -print0 | xargs -0 python3 -m py_compile
ruff check --select E9,F63,F7,F82 .
```

### 3. Encoding & Pre-commit Checks (`encoding-check.yml`)

Install and run the configured pre-commit hooks (`fix-byte-order-marker`, `check-json`):

```bash
pre-commit run --all-files
```

Run the same standalone BOM, `ast.parse()`, and `json.loads()` check script enforced by `.github/workflows/encoding-check.yml`:

```bash
python3 scripts/check_encoding.py
```

Or run each verification directly with Python:

```bash
# Verify zero tracked files start with a UTF-8 BOM (\xef\xbb\xbf)
python3 -c "
import pathlib, subprocess, sys
bom = [
    f.decode('utf-8')
    for f in subprocess.check_output(['git', 'ls-files', '-z']).split(b'\0')
    if f and pathlib.Path(f.decode('utf-8')).is_file()
    and pathlib.Path(f.decode('utf-8')).read_bytes().startswith(b'\xef\xbb\xbf')
]
assert not bom, f'Files with UTF-8 BOM: {bom}'
print('OK: 0 tracked files have a UTF-8 BOM')
"

# Verify Python files parse cleanly with ast.parse() using UTF-8
python3 -c "
import ast, pathlib, subprocess
for f in subprocess.check_output(['git', 'ls-files', '-z', '*.py']).split(b'\0'):
    if not f:
        continue
    rel = f.decode('utf-8')
    ast.parse(pathlib.Path(rel).read_text(encoding='utf-8'), filename=rel)
print('OK: all tracked Python files pass ast.parse()')
"

# Verify JSON files parse cleanly with json.loads() using UTF-8
python3 -c "
import json, pathlib, subprocess
for f in subprocess.check_output(['git', 'ls-files', '-z', '*.json']).split(b'\0'):
    if not f:
        continue
    rel = f.decode('utf-8')
    json.loads(pathlib.Path(rel).read_text(encoding='utf-8'))
print('OK: all tracked JSON files pass json.loads()')
"
```

### 4. Docker Image Build (`docker-smoke` job)

Build the production image locally from `Dockerfile`:

```bash
docker build -t spatialops-flightdeck:ci-smoke .
```

### 5. Live Containerized Smoke Tests (`docker-smoke` job)

Start the built container on loopback `127.0.0.1:8726` with safe non-secret CI environment variables (no external Qdrant, Ollama, or Cloudflare tunnel dependencies):

```bash
docker run -d \
  --name flightdeck-ci-smoke \
  -p 127.0.0.1:8726:8080 \
  -e QDRANT_API_KEY=ci-smoke-dummy-key \
  -e RSI_DAEMON_ENABLED=false \
  -e OLLAMA_MAX_TIMEOUT=2.0 \
  -e REQUIRE_CF_ACCESS_JWT=false \
  spatialops-flightdeck:ci-smoke
```

Wait until `/api/health` responds, run the full end-to-end smoke suite, and clean up the container:

```bash
for i in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8726/api/health | grep -q '"status"'; then
    break
  fi
  sleep 1
done

FLIGHTDECK_URL=http://127.0.0.1:8726 python3 scripts/smoke_test.py
```

Clean up the container when finished (inspect logs first if any check failed):

```bash
docker logs flightdeck-ci-smoke
docker rm -f flightdeck-ci-smoke
```

## Guardrails

- **No production secrets in CI or tests:** Use dummy values such as `QDRANT_API_KEY=ci-smoke-dummy-key` for local/CI smoke runs, and never start `flightdeck-tunnel` in CI.
- **Explicit local/CI auth opt-out:** `backend/app.py` fails closed on `/api/*` by default (`REQUIRE_CF_ACCESS_JWT=true`). Pass `-e REQUIRE_CF_ACCESS_JWT=false` only for loopback-bound (`127.0.0.1`) local/CI smoke testing when Cloudflare Access and `FLIGHTDECK_API_TOKEN` are not configured.
- **Keep `OLLAMA_MAX_TIMEOUT` low in offline CI:** Setting `OLLAMA_MAX_TIMEOUT=2.0` ensures fallback responses for `/api/matter/nickname` and `/api/stage01/discover` finish well within `scripts/smoke_test.py` HTTP timeouts when Ollama is absent.
- **Preserve security & build guardrails:** Do not remove or weaken existing unit tests, smoke assertions, or `Dockerfile` checksum verifications (`TAILWIND_SHA256`, `TYPST_SHA256`).
