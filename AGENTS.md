# SpatialOps FlightDeck — Agent & Local Development Guide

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
