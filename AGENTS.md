# AGENTS.md — SpatialOps FlightDeck

This file documents the repository conventions, local quality guardrails, verification commands, and CI parity checks for `spatialops-flightdeck-` so human contributors and coding agents can reproduce `.github/workflows/ci.yml` and `.github/workflows/encoding-check.yml` locally before pushing changes.

## Environment Setup

Install the project and development tooling (`pytest`, `ruff`, `mypy`, `pre-commit`) from `pyproject.toml`:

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
pytest -v

# 2. Lint (strict Ruff F-rule baseline configured in pyproject.toml)
ruff check .

# 3. Static type checking (explicit package bases; 10-module legacy ratchet in pyproject.toml)
mypy backend/ scripts/smoke_test.py

# 4. Standalone BOM, ast.parse(), and json.loads() check (enforced by .github/workflows/encoding-check.yml)
python3 scripts/check_encoding.py

# 5. Pre-commit hooks across all tracked files
pre-commit run --all-files
```

## Guardrails & Conventions

- **Ruff (`pyproject.toml`)**: `[tool.ruff.lint]` enforces strict `F` rules with zero disabled rules. Do not suppress findings with `# noqa` or ignore non-zero exit codes.
- **Mypy ratchet (`pyproject.toml`)**: Only the 10 legacy modules (`backend.app`, `backend.auth`, `backend.billing`, `backend.db`, `backend.print_pack`, `backend.routes_get`, `backend.routes_stage01`, `backend.routes_stage02`, `backend.routes_stage02c_04`, `backend.whitelabel.engine`) have `ignore_errors = true`. All other modules are checked strictly; do not add new modules to the override list.
- **Import compatibility**: `backend/app.py` adds `backend/` to `sys.path` at runtime while tests such as `tests/test_branding.py` import `from backend import branding`. Preserve both import paths and keep `backend/__init__.py` intact.
- **Clean working tree**: Local runs of `pytest`, `ruff check .`, and `mypy backend/` must leave zero untracked cache files in `git status`.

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
pytest -v
python scripts/verify_typst_parity.py
```

- Runs all test modules in `tests/` in strict mode, including all Typst live-compilation, determinism, and white-label brand tests (zero Typst skips).
- Runs `python scripts/verify_typst_parity.py` to confirm deterministic PDF compilation (`"status": "PASS"`) across all five brand entities (`SpatialOps`, `SLCreations`, `Defiant Fungi`, `FieldIT`, `FieldIT-WhiteLabel`).
- Do not skip or ignore `tests/test_colab_webhook.py` or mask test failures.
- Requires Python 3.12+, pinned CI dev dependencies (`python -m pip install -r requirements-dev.txt`), and the pinned `typst` `0.15.1` binary on `PATH` (SHA-256 `a6d077d0a95eed5a2eba715b2dae06be954f624ccbf85758a03f389ded33118c` for `typst-x86_64-unknown-linux-musl.tar.xz`, matching `Dockerfile` and `REQUIRED_TYPST_VERSION` in `backend/typst_runner.py`), plus the pinned brand fonts (`Inter`, `JetBrains Mono`, `Space Grotesk`, `UnifrakturMaguntia`, `UnifrakturCook`, `Barlow`, `Lora` — installed locally or via `TYPST_FONT_PATHS`, matching `Dockerfile`) so zero-warning template tests pass; no external secrets (`QDRANT_API_KEY`, `GEMINI_API_KEY`, etc.) are needed.

### 2. Syntax & Lint Checks (`lint` job)

```bash
find . -name '*.py' -not -path './.git/*' -not -path './.venv/*' -not -path './venv/*' -print0 | xargs -0 python -m py_compile
ruff check .
mypy backend/ scripts/smoke_test.py
```

- Compiles all Python source files with `py_compile`.
- Runs Ruff (`ruff` pinned in `requirements-dev.txt`, installed via `python -m pip install -r requirements-dev.txt`) using `[tool.ruff.lint]` (`select = ["F"]`) in `pyproject.toml` to fail with a non-zero exit code on any Pyflakes defect.
- Runs `mypy` (`mypy` pinned in `requirements-dev.txt`, installed via `python -m pip install -r requirements-dev.txt`) using `[tool.mypy]` and the 10-module legacy ratchet in `pyproject.toml` to fail with a non-zero exit code on type errors in any non-excluded module.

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

### 5. Encoding & Pre-commit Checks (`encoding-check` job)

Install and run the configured pre-commit hooks (`fix-byte-order-marker`, `check-json`, `trailing-whitespace`, `end-of-file-fixer`, `check-yaml`, `check-merge-conflict`, `ruff-check`):

```bash
pre-commit run --all-files
```

Run the same check script enforced by `.github/workflows/encoding-check.yml`:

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

## CI Guardrails

- Keep job IDs (`test`, `lint`, `n8n-drift-check`, `zola-site-parity`, `docker-build`, `postgres-s3-integration`) stable so they can be used as required status checks.
- Keep workflow permissions read-only (`contents: read`) and do not add secrets or image publishing to `.github/workflows/ci.yml`.
- Preserve pull-request concurrency cancellation (`cancel-in-progress: ${{ github.event_name == 'pull_request' }}`) so superseded PR runs cancel while `main` pushes run to completion.
