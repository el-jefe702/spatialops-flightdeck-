# SpatialOps FlightDeck — Agent & Local Development Guide

This file documents the repository conventions, local verification commands, and CI guardrails for `spatialops-flightdeck-` so contributors and coding agents can reproduce `.github/workflows/ci.yml` and `.github/workflows/encoding-check.yml` locally before pushing changes.

## File Encoding & Line Ending Conventions

- **Encoding:** All tracked text files must use **UTF-8 without BOM** (no leading `0xEF 0xBB 0xBF` bytes).
- **Line endings:** Use **LF** (`\n`) line endings, matching `.gitattributes` and `.editorconfig`.
- **PowerShell 5.1 scripts:** `build-flightdeck-advert.ps1` and `generate-advert-audio.ps1` declare `#Requires -Version 5.1` and are kept ASCII-only so Windows PowerShell 5.1 reads them safely without a BOM. Keep future PowerShell 5.1 scripts ASCII-only (using ASCII escapes if needed) or add an explicit hook exclusion if non-ASCII characters are required.
- **Local `.env` loading:** Keep `encoding="utf-8-sig"` in `mcp/mcp_cad_server.py` when reading user-created local `.env` files on Windows, as untracked `.env` files may still include a BOM.

## Test Setup & Execution

Install the test runner dependency before running the test suite:

```bash
pip install -r requirements-dev.txt
```

Run the full unit test suite from the repository root:

```bash
pytest -v
```

`pyproject.toml` configures `[tool.pytest.ini_options]` with `testpaths = ["tests"]` so `pytest` discovers all test modules consistently.

## Colab Worker Test Parity

- `tests/test_colab_webhook.py` runs locally **without root privileges** and **without a Google Colab runtime**.
- Importing `colab/flightdeck_colab_cad.py` performs no filesystem directory creation and does not mount Google Drive at import time; model cache directory resolution and creation happen lazily inside `ModelManager.get_model`.
- Set `FLIGHTDECK_MODEL_DIR` to override the model cache directory explicitly. When unset or blank on non-Colab hosts where `/content` is absent or not writable, the worker falls back to a writable directory under `tempfile.gettempdir()`.

## CI Parity Commands

Run these commands from the repository root to match the three parallel GitHub Actions jobs in `.github/workflows/ci.yml` (`test`, `lint`, and `docker-build`) as well as `.github/workflows/encoding-check.yml`:

### 1. Unit Tests (`test` job)

```bash
pytest -v
```

- Runs all test modules in `tests/` in strict mode.
- Do not skip or ignore `tests/test_colab_webhook.py` or mask test failures.
- Requires only Python 3.12+ and `pytest` (`python -m pip install pytest`); no external secrets (`QDRANT_API_KEY`, `GEMINI_API_KEY`, etc.) are needed.

### 2. Syntax & Lint Checks (`lint` job)

```bash
find . -name '*.py' -not -path './.git/*' -not -path './.venv/*' -not -path './venv/*' -print0 | xargs -0 python -m py_compile
ruff check --select E9,F63,F7,F82 .
```

- Compiles all Python source files with `py_compile`.
- Runs Ruff in strict mode (`--select E9,F63,F7,F82`) to fail with a non-zero exit code on syntax errors, fatal Pyflakes issues, and undefined names (`python -m pip install ruff`).

### 3. Docker Image Build (`docker-build` job)

```bash
docker build .
```

- Validates that `Dockerfile` builds cleanly without pushing an image or booting live containers.
- Do not remove or weaken checksum verification steps in `Dockerfile` (such as `TAILWIND_SHA256` and `TYPST_SHA256`).

### 4. Encoding & Pre-commit Checks (`encoding-check` job)

Install and run the configured pre-commit hooks (`fix-byte-order-marker`, `check-json`):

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

- Keep job IDs (`test`, `lint`, `docker-build`) stable so they can be used as required status checks.
- Keep workflow permissions read-only (`contents: read`) and do not add secrets or image publishing to `.github/workflows/ci.yml`.
- Preserve pull-request concurrency cancellation (`cancel-in-progress: ${{ github.event_name == 'pull_request' }}`) so superseded PR runs cancel while `main` pushes run to completion.
