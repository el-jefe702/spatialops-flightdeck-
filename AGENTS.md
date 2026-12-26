# AGENTS.md

This file documents the local verification commands and CI guardrails for `spatialops-flightdeck-` so contributors and coding agents can reproduce `.github/workflows/ci.yml` locally before pushing changes.

## CI Parity Commands

Run these commands from the repository root to match the three parallel GitHub Actions jobs (`test`, `lint`, and `docker-build`):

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

## CI Guardrails

- Keep job IDs (`test`, `lint`, `docker-build`) stable so they can be used as required status checks.
- Keep workflow permissions read-only (`contents: read`) and do not add secrets or image publishing to `.github/workflows/ci.yml`.
- Preserve pull-request concurrency cancellation (`cancel-in-progress: ${{ github.event_name == 'pull_request' }}`) so superseded PR runs cancel while `main` pushes run to completion.
