# AGENTS.md — SpatialOps FlightDeck

This file documents the repository conventions, local quality guardrails, verification commands, and CI parity checks for `spatialops-flightdeck-` so human contributors and coding agents can reproduce `.github/workflows/ci.yml` and `.github/workflows/encoding-check.yml` locally before pushing changes.

## Environment Setup

Install the project and development tooling (`pytest`, `pytest-xdist`, `ruff`, `mypy`, `pre-commit`) from `pyproject.toml`:

```bash
pip install -e ".[dev]"
```

Alternatively, install only the minimal pinned CI test and lint dependencies from `requirements-dev.txt`:

```bash
pip install -r requirements-dev.txt
```

(Optional) Install Git pre-commit hooks locally so checks run automatically before every commit:

```bash
pre-commit install
```

## Verification Commands

Run all checks from the repository root before opening a pull request:

```bash
# 1. Unit tests
pytest -n auto --dist worksteal -v

# 2. Lint (strict Ruff F, W, B rules configured in pyproject.toml)
ruff check .

# 3. Static type checking (explicit package bases; 5-module legacy ratchet in pyproject.toml)
mypy backend/ mcp/ scripts/ colab/

# 4. Standalone BOM, text-hygiene, ast.parse(), and json.loads() check (enforced by .github/workflows/encoding-check.yml)
python3 scripts/check_encoding.py

# 5. Pre-commit hooks (including local mypy), Ruff, and YAML validation across all tracked files (enforced by .github/workflows/ci.yml lint job)
pre-commit run --all-files --show-diff-on-failure

# 6. Build Python wheel and verify all backend/* subpackages are packaged (enforced by .github/workflows/ci.yml test job)
rm -rf /tmp/dist && python -m pip wheel --no-deps --wheel-dir /tmp/dist .
```

## Guardrails & Conventions

- **Ruff (`pyproject.toml`)**: `[tool.ruff.lint]` enforces strict `F`, `W`, and `B` rules (Pyflakes, pycodestyle warnings, and flake8-bugbear) with zero disabled rules. Do not suppress findings with `# noqa` or ignore non-zero exit codes.
- **Mypy ratchet (`pyproject.toml`)**: Only the 5 legacy modules (`backend.app`, `backend.billing`, `backend.db`, `backend.routes_stage02c_04`, `backend.whitelabel.engine`) have `ignore_errors = true`. All other modules are checked strictly; do not add new modules to the override list. The local `mypy` hook in `.pre-commit-config.yaml` runs `mypy backend/ mcp/ scripts/ colab/` on Python changes under those four directories using the pinned `mypy` installed from `requirements-dev.txt`.
- **Import compatibility**: `backend/app.py` adds `backend/` to `sys.path` at runtime while tests such as `tests/test_branding.py` import `from backend import branding`. Preserve both import paths and keep `backend/__init__.py` intact.
- **Clean working tree**: Local runs of `pytest`, `ruff check .`, and `mypy backend/ mcp/ scripts/ colab/` must leave zero untracked cache files in `git status`.

## File Encoding & Line Ending Conventions

- **Encoding:** All tracked text files must use **UTF-8 without BOM** (no leading `0xEF 0xBB 0xBF` bytes).
- **Line endings:** Use **LF** (`\n`) line endings, matching `.gitattributes` and `.editorconfig`.
- **PowerShell 5.1 scripts:** `build-flightdeck-advert.ps1` and `generate-advert-audio.ps1` declare `#Requires -Version 5.1` and are kept ASCII-only so Windows PowerShell 5.1 reads them safely without a BOM. Keep future PowerShell 5.1 scripts ASCII-only (using ASCII escapes if needed) or add an explicit hook exclusion if non-ASCII characters are required.
- **Local `.env` loading:** Keep `encoding="utf-8-sig"` in `mcp/mcp_cad_server.py` when reading user-created local `.env` files on Windows, as untracked `.env` files may still include a BOM.

## Test Setup & Execution

`pyproject.toml` configures `[tool.pytest.ini_options]` with `testpaths = ["tests"]` so `pytest` discovers all test modules consistently.

## Colab Worker Test Parity

- `tests/test_colab_webhook.py` runs locally **without root privileges** and **without a Google Colab runtime**.
- Importing `colab/flightdeck_colab_cad.py` performs no filesystem directory creation and does not mount Google Drive at import time; model cache directory resolution and creation happen lazily inside `ModelManager.get_model`.
- Set `FLIGHTDECK_MODEL_DIR` to override the model cache directory explicitly. When unset or blank on non-Colab hosts where `/content` is absent or not writable, the worker falls back to a writable directory under `tempfile.gettempdir()`.

## CI Parity Commands

Run these commands from the repository root to match the parallel GitHub Actions jobs in `.github/workflows/ci.yml` (`test`, `lint`, `n8n-drift-check`, `zola-site-parity`, `docker-build`, and `postgres-s3-integration`) as well as `.github/workflows/encoding-check.yml`:

### 1. Unit Tests (`test` job)

```bash
typst --version # must report 0.15.1 (matching Dockerfile TYPST_SHA256)
pytest -n auto --dist worksteal -v
rm -rf /tmp/dist && python -m pip wheel --no-deps --wheel-dir /tmp/dist .
python scripts/verify_typst_parity.py
```

- Runs all test modules in `tests/` in strict mode, including all Typst live-compilation, determinism, and white-label brand tests (zero Typst skips).
- Builds a wheel via `python -m pip wheel --no-deps --wheel-dir /tmp/dist .` and inspects the resulting `.whl` with `zipfile` to verify every tracked `backend/` Python file (including `backend.auth`, `backend.print_pack`, `backend.template_schemas`, and `backend.whitelabel`) is included and non-package top-level directories (`tests/`, `scripts/`, `mcp/`, `colab/`) are excluded.
- Runs `python scripts/verify_typst_parity.py` to confirm deterministic PDF compilation (`"status": "PASS"`) across all five brand entities (`SpatialOps`, `SLCreations`, `Defiant Fungi`, `FieldIT`, `FieldIT-WhiteLabel`).
- Do not skip or ignore `tests/test_colab_webhook.py` or mask test failures.
- Requires Python 3.12+, pinned CI dev dependencies (`python -m pip install -r requirements-dev.txt`), and the pinned `typst` `0.15.1` binary on `PATH` (SHA-256 `a6d077d0a95eed5a2eba715b2dae06be954f624ccbf85758a03f389ded33118c` for `typst-x86_64-unknown-linux-musl.tar.xz`, matching `Dockerfile` and `REQUIRED_TYPST_VERSION` in `backend/typst_runner.py`), plus the pinned brand fonts (`Inter`, `JetBrains Mono`, `Space Grotesk`, `UnifrakturMaguntia`, `UnifrakturCook`, `Barlow`, `Lora` — installed locally or via `TYPST_FONT_PATHS`, matching `Dockerfile`) so zero-warning template tests pass; no external secrets (`QDRANT_API_KEY`, `GEMINI_API_KEY`, etc.) are needed.

### 2. Syntax & Lint Checks (`lint` job)

```bash
find . -name '*.py' -not -path './.git/*' -not -path './.venv/*' -not -path './venv/*' -print0 | xargs -0 python -m py_compile
ruff check .
mypy backend/ mcp/ scripts/ colab/
pre-commit run --all-files --show-diff-on-failure
```

- Compiles all Python source files with `py_compile`.
- Runs Ruff (`ruff` pinned in `requirements-dev.txt`, installed via `python -m pip install -r requirements-dev.txt`) using `[tool.ruff.lint]` (`select = ["F", "W", "B"]`) in `pyproject.toml` to fail with a non-zero exit code on any Pyflakes, pycodestyle warning, or flake8-bugbear defect.
- Runs `mypy` (`mypy` pinned in `requirements-dev.txt`, installed via `python -m pip install -r requirements-dev.txt`) using `[tool.mypy]` and the 5-module legacy ratchet in `pyproject.toml` to fail with a non-zero exit code on type errors in any non-excluded module.
- Runs `pre-commit run --all-files --show-diff-on-failure` (`pre-commit` pinned in `requirements-dev.txt`, installed via `python -m pip install -r requirements-dev.txt`) to enforce all configured hooks in `.pre-commit-config.yaml` (`fix-byte-order-marker`, `trailing-whitespace`, `end-of-file-fixer`, `check-yaml`, `check-json`, `check-merge-conflict`, `ruff-check`, and local `mypy`) across all tracked files including all YAML files.

### 3. Docker Image Build (`docker-build` job)

```bash
docker build .
```

- Validates that `Dockerfile` builds cleanly without pushing an image or booting live containers.
- Do not remove or weaken checksum verification steps in `Dockerfile` (such as `TAILWIND_SHA256` and `TYPST_SHA256`).

### 4. PostgreSQL RLS & S3 Integration (`postgres-s3-integration` job)

Start the digest-pinned PostgreSQL 16 (`postgres:16-alpine`) and RustFS (`rustfs/rustfs`) services (matching `docker-compose.yml`), install both `requirements.txt` and `requirements-dev.txt`, bootstrap the non-superuser `flightdeck_app` role and RLS tables via `deploy/postgres/01-init-rls.sh`, and run the live integration suite:

```bash
# 1. Install runtime (psycopg, boto3) and dev (pytest) dependencies
python -m pip install -r requirements.txt -r requirements-dev.txt

# 2. Start PostgreSQL 16 and RustFS (ephemeral local CI parity containers)
docker run -d --rm --name flightdeck-ci-pg -p 127.0.0.1:5432:5432 \
  -e POSTGRES_DB=flightdeck \
  -e POSTGRES_USER=postgres \
  -e POSTGRES_PASSWORD=ci-postgres-super-password \
  postgres:16-alpine@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93

docker run -d --rm --name flightdeck-ci-s3 -p 127.0.0.1:9000:9000 \
  -e RUSTFS_ACCESS_KEY=ci-rustfs-access-key \
  -e RUSTFS_SECRET_KEY=ci-rustfs-secret-key \
  -e RUSTFS_VOLUMES=/data \
  rustfs/rustfs@sha256:2b7ab5b97481d4670de29826b09999ec809ad94e1825cec39642023477742620

# 3. Bootstrap the non-superuser flightdeck_app role and FORCE ROW LEVEL SECURITY tables
PGHOST=127.0.0.1 \
PGPORT=5432 \
POSTGRES_USER=postgres \
POSTGRES_DB=flightdeck \
PGPASSWORD=ci-postgres-super-password \
FLIGHTDECK_APP_DB_PASSWORD=ci-flightdeck-app-password \
FLIGHTDECK_INIT_RLS_SQL=deploy/postgres/init-rls.sql \
  sh deploy/postgres/01-init-rls.sh

# 4. Run all 6 live PostgreSQL RLS & S3 integration tests (zero skips)
DATABASE_URL=postgresql://flightdeck_app:ci-flightdeck-app-password@127.0.0.1:5432/flightdeck \
S3_ENDPOINT_URL=http://127.0.0.1:9000 \
S3_BUCKET=flightdeck-ci-artifacts \
S3_REGION=us-east-1 \
S3_ACCESS_KEY_ID=ci-rustfs-access-key \
S3_SECRET_ACCESS_KEY=ci-rustfs-secret-key \
S3_FORCE_PATH_STYLE=true \
  pytest -v --junitxml=/tmp/pg-s3-junit.xml tests/test_postgres_rls_and_s3_integration.py
```

- Requires `psql` (`postgresql-client`) on `PATH` for the `deploy/postgres/01-init-rls.sh` bootstrap step.
- `ensure_s3_bucket` in `backend/doc_helpers.py` automatically creates `S3_BUCKET` on RustFS when missing; no pre-seeding or external cloud secrets are required.
- All 6 tests in `tests/test_postgres_rls_and_s3_integration.py` must execute with `0` skipped, `0` failures, and `0` errors (enforced in CI by parsing `/tmp/pg-s3-junit.xml`).

### 5. Encoding & Offline Hygiene Checks (`encoding-check` job)

Run the stdlib-only, offline check script enforced by `.github/workflows/encoding-check.yml` (`scripts/check_encoding.py`), which verifies zero UTF-8 BOMs, valid Python/JSON syntax, no trailing whitespace, trailing EOF newlines, and no merge-conflict markers across tracked UTF-8 text files (skipping binary assets and `stitch_spatialops_flightdeck_dashboard/assets/(vendor|fonts)/`):

```bash
python3 scripts/check_encoding.py
```

Note: `pre-commit run --all-files --show-diff-on-failure` (including `check-yaml`) runs in `.github/workflows/ci.yml`'s `lint` job above.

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

### 6. Release Container Verification Parity (`release.yml`)

To reproduce the release Buildx image build and unified container verification gate from `.github/workflows/release.yml` (which verifies both Typst `0.15.1` and Zola `0.23.6` in a single container run with a single `pip3 install` without bundling `tests/` or `requirements-dev.txt` into the release tarball):

```bash
# 1. Verify extracted release bundle operator files (.env.example, n8n/, mcp/, README.md), Compose config, and n8n parity
# (Run from the extracted release tarball directory, e.g. ${VERIFY_DIR}/spatialops-flightdeck-${TAG})
test -f .env.example && test -f README.md && test -d n8n && test -d mcp
docker compose --env-file .env.example config --quiet
python3 scripts/check_n8n_drift.py n8n --repo-root .

# 2. Build and load the release verification image with Buildx (CI uses --cache-from type=gha --cache-to type=gha,mode=max --load)
docker buildx build --load -t spatialops-flightdeck:release-verify .

# 3. Verify Typst 0.15.1, Zola 0.23.6, all 8 Typst + 2 Zola container pytest modules (0 skipped), and strict parity in one container run
docker run --rm -i --entrypoint sh \
  -v "${PWD}:/workspace:ro" \
  -w /workspace \
  -e PYTHONDONTWRITEBYTECODE=1 \
  spatialops-flightdeck:release-verify -es <<'EOF'
typst --version
zola --version
pip3 install --no-cache-dir --break-system-packages -r /workspace/requirements-dev.txt
pytest -v -o cache_dir=/tmp/pytest_cache \
  tests/test_doc_helpers.py \
  tests/test_letterhead.py \
  tests/test_lifecycle_templates.py \
  tests/test_pdf_determinism.py \
  tests/test_print_pack_templates.py \
  tests/test_typst_compile_parity.py \
  tests/test_typst_determinism.py \
  tests/test_whitelabel_field_qa_templates.py
python3 scripts/verify_typst_parity.py --strict-warnings
pytest -v -o cache_dir=/tmp/pytest_cache \
  tests/test_zola_runner.py \
  tests/test_zola_compile_parity.py
python3 scripts/verify_zola_site_parity.py
EOF
```

- **Pre-publish CI gates:** `.github/workflows/release.yml` runs the full `test`, `lint`, `n8n-drift-check`, `encoding-check`, and `build-and-verify` jobs before `publish-release` can start.
- **Tag & ancestry validation:** On `push` tag events, `build-and-verify` rejects any tag not matching strict semantic versioning (`^v[0-9]+\.[0-9]+\.[0-9]+$`, blocking slash-containing tags like `v1/beta` and pre-release suffixes) and verifies the tagged commit is an ancestor of `origin/main` (`git merge-base --is-ancestor HEAD origin/main`) before tarball staging or Docker builds start.
- **Dry-run mode (`workflow_dispatch`):** Maintainers can trigger `.github/workflows/release.yml` manually via `workflow_dispatch` on `main` to run all verification gates, Buildx caching, and container parity checks using the sanitized bundle label `dry-run` (`release-bundle-dry-run`). `publish-release` is guarded by `if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')` so dry-runs never attest or publish a GitHub Release.
- **Environment protection:** `publish-release` declares `environment: release` (requiring GitHub deployment environment approval when configured in repository settings) and grants `contents: write`, `id-token: write`, and `attestations: write` only to that job.
- **Tarball verification:** `build-and-verify` builds from the extracted deterministic release tarball (`${VERIFY_DIR}/spatialops-flightdeck-${TAG}`) with `docker buildx build --cache-from type=gha --cache-to type=gha,mode=max --load`, then mounts `${{ github.workspace }}:/workspace:ro` read-only to execute the unified Typst and Zola test/parity gate before uploading the release artifact.

### 7. n8n Workflow Drift & Guard Check (`n8n-drift-check` job)

```bash
python scripts/lint_n8n_workflows.py n8n --repo-root .
python scripts/check_n8n_drift.py n8n --repo-root .
```

- Verifies n8n Code v2 syntax/patterns and enforces workflow inventory, schema, secret hygiene, HTTP resilience, and tenant isolation guards.

### 8. Zola 0.23.6 Site Build & Scrub Parity Gate (`zola-site-parity` job)

```bash
ZOLA_BIN=/path/to/zola python scripts/verify_zola_site_parity.py
```

- Builds the pinned Zola `0.23.6` white-label static sites (`ZOLA_SOURCE_SHA256` `193db594222cd9c1097387ce17272cbbe672c3a894c263f6f4c436a7fedb379f`), runs parent-mark scrub verification, and asserts deterministic output manifests.

## CI Guardrails

- Keep job IDs (`test`, `lint`, `n8n-drift-check`, `zola-site-parity`, `docker-build`, `postgres-s3-integration`) stable so they can be used as required status checks.
- Keep workflow permissions read-only (`contents: read`) and do not add secrets or image publishing to `.github/workflows/ci.yml`.
- Preserve pull-request concurrency cancellation (`cancel-in-progress: ${{ github.event_name == 'pull_request' }}`) so superseded PR runs cancel while `main` pushes run to completion, and keep `cancel-in-progress: false` in `.github/workflows/release.yml` so duplicate tag runs queue safely without canceling an active release.
