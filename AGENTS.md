# AGENTS.md — SpatialOps FlightDeck

Local quality guardrails, encoding conventions, and verification commands for human contributors and coding agents.

## Environment Setup

Install the project and development tooling (`pytest`, `ruff`, `mypy`, `pre-commit`) from `pyproject.toml`:

```bash
pip install -e ".[dev]"
```

(Optional) Install Git pre-commit hooks locally so checks run automatically before every commit:

```bash
pre-commit install
```

## Verification Commands

Run all checks from the repository root before opening a pull request:

```bash
# 1. Unit tests
pytest

# 2. Lint (strict Ruff F-rule baseline configured in pyproject.toml)
ruff check .

# 3. Static type checking (explicit package bases; 4-file legacy ratchet in pyproject.toml)
mypy backend/ scripts/smoke_test.py

# 4. Standalone BOM, ast.parse(), and json.loads() check (enforced by .github/workflows/encoding-check.yml)
python3 scripts/check_encoding.py

# 5. Pre-commit hooks across all tracked files
pre-commit run --all-files
```

## Guardrails & Conventions

- **Ruff (`pyproject.toml`)**: `[tool.ruff.lint]` enforces strict `F` rules with zero disabled rules. Do not suppress findings with `# noqa` or ignore non-zero exit codes.
- **Mypy ratchet (`pyproject.toml`)**: Only the 4 legacy modules (`backend.db`, `backend.routes_stage01`, `backend.routes_stage02`, `backend.routes_stage02c_04`) have `ignore_errors = true`. All other modules are checked strictly; do not add new modules to the override list.
- **Import compatibility**: `backend/app.py` adds `backend/` to `sys.path` at runtime while tests such as `tests/test_branding.py` import `from backend import branding`. Preserve both import paths and keep `backend/__init__.py` intact.
- **Clean working tree**: Local runs of `pytest`, `ruff check .`, and `mypy backend/` must leave zero untracked cache files in `git status`.

## File Encoding & Line Ending Conventions

- **Encoding:** All tracked text files must use **UTF-8 without BOM** (no leading `0xEF 0xBB 0xBF` bytes).
- **Line endings:** Use **LF** (`\n`) line endings, matching `.gitattributes` and `.editorconfig`.
- **PowerShell 5.1 scripts:** `build-flightdeck-advert.ps1` and `generate-advert-audio.ps1` declare `#Requires -Version 5.1` and are kept ASCII-only so Windows PowerShell 5.1 reads them safely without a BOM. Keep future PowerShell 5.1 scripts ASCII-only (using ASCII escapes if needed) or add an explicit hook exclusion if non-ASCII characters are required.
- **Local `.env` loading:** Keep `encoding="utf-8-sig"` in `mcp/mcp_cad_server.py` when reading user-created local `.env` files on Windows, as untracked `.env` files may still include a BOM.
