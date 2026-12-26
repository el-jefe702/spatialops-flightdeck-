# AGENTS.md — SpatialOps FlightDeck

Local quality guardrails and verification commands for human contributors and coding agents.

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

# 4. Pre-commit hooks across all tracked files
pre-commit run --all-files
```

## Guardrails & Conventions

- **Ruff (`pyproject.toml`)**: `[tool.ruff.lint]` enforces strict `F` rules with zero disabled rules. Do not suppress findings with `# noqa` or ignore non-zero exit codes.
- **Mypy ratchet (`pyproject.toml`)**: Only the 4 legacy modules (`backend.db`, `backend.routes_stage01`, `backend.routes_stage02`, `backend.routes_stage02c_04`) have `ignore_errors = true`. All other modules are checked strictly; do not add new modules to the override list.
- **Import compatibility**: `backend/app.py` adds `backend/` to `sys.path` at runtime while tests such as `tests/test_branding.py` import `from backend import branding`. Preserve both import paths and keep `backend/__init__.py` intact.
- **Clean working tree**: Local runs of `pytest`, `ruff check .`, and `mypy backend/` must leave zero untracked cache files in `git status`.
