# SpatialOps Flight Deck — Agent & Local CI Parity Guide

This repository runs automated checks in `.github/workflows/ci.yml` on every pull request targeting `main` and every push to `main`. Use the commands below to reproduce every CI job locally before opening or updating a pull request.

## Local CI Parity Commands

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

### 3. Docker Image Build (`docker-smoke` job)

Build the production image locally from `Dockerfile`:

```bash
docker build -t spatialops-flightdeck:ci-smoke .
```

### 4. Live Containerized Smoke Tests (`docker-smoke` job)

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
