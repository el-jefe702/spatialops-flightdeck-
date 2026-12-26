"""Regression tests for non-blocking /api/health, /api/esp32/hud, and RSI caching."""
from __future__ import annotations

import json
import sys
import threading
import warnings
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402
import routes_get  # noqa: E402


class _FakeGetHandler:
    def __init__(self, path: str) -> None:
        self.path = path
        self.headers = {"X-Tenant-Id": "internal"}
        self.status_code: int | None = None
        self.payload: Any = None

    def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = status_code
        self.payload = payload


def test_health_and_hud_use_cached_ledger_without_evaluate_fitness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    rsi.reset_rsi_summary_cache()

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    ledger_path = data_dir / "rsi_ledger.json"
    ledger_path.write_text(
        json.dumps({"generation": 7, "current_score": 96.5, "history": []}),
        encoding="utf-8",
    )

    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(ledger_path))
    db.init_db()

    def boom_eval() -> dict[str, Any]:
        raise AssertionError("evaluate_fitness must not be called when ledger is populated")

    monkeypatch.setattr(rsi, "evaluate_fitness", boom_eval)

    h_health = _FakeGetHandler("/api/health")
    routes_get.handle_get(h_health)
    assert h_health.status_code == 200
    assert h_health.payload["rsi_generation"] == 7
    assert h_health.payload["fitness_score"] == 96.5
    assert h_health.payload["status"] == "ok"

    h_hud = _FakeGetHandler("/api/esp32/hud")
    routes_get.handle_get(h_hud)
    assert h_hud.status_code == 200
    assert h_hud.payload["gen"] == 7
    assert h_hud.payload["fit"] == 96.5


def test_health_responds_immediately_while_state_lock_is_held(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rsi.reset_rsi_summary_cache()
    ledger_path = tmp_path / "rsi_ledger.json"
    ledger_path.write_text(json.dumps({"generation": 3, "current_score": 99.0}), encoding="utf-8")
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(ledger_path))

    handler = _FakeGetHandler("/api/health")
    done = threading.Event()
    errors: list[BaseException] = []

    def run_health() -> None:
        try:
            routes_get.handle_get(handler)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            done.set()

    with routes_get.STATE_LOCK:
        t = threading.Thread(target=run_health, daemon=True)
        t.start()
        completed = done.wait(timeout=1.5)
        t.join(timeout=1.5)

    assert completed, "/api/health deadlocked waiting on STATE_LOCK"
    assert not errors
    assert handler.status_code == 200
    assert handler.payload["rsi_generation"] == 3
    assert handler.payload["fitness_score"] == 99.0


def test_rsi_summary_cache_refreshes_after_run_single_generation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rsi.reset_rsi_summary_cache()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))

    scores = iter([82.0, 95.5])
    monkeypatch.setattr(
        rsi,
        "evaluate_fitness",
        lambda: {
            "score": next(scores),
            "max_score": 100.0,
            "breakdown": {},
            "findings": [],
            "inner_quality": {},
            "manifest_digest": "abcd1234ef567890",
            "evaluated_at": "2026-12-25T00:00:00Z",
        },
    )

    # Cold start evaluates once and caches 82.0
    first = rsi.get_rsi_summary()
    assert first == {"generation": 0, "current_score": 82.0}
    # Second call serves from cache without consuming the second score
    assert rsi.get_rsi_summary() == {"generation": 0, "current_score": 82.0}

    # Running a generation updates the ledger and immediately refreshes the summary cache
    rsi.run_single_generation(allow_mutations=False)
    updated = rsi.get_rsi_summary()
    assert updated["current_score"] == 95.5


def test_evaluate_fitness_single_pass_digest_and_no_woff2_resource_warnings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    db.init_db()

    expected_digest = rsi.compute_manifest_digest()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        ev = rsi.evaluate_fitness()

    assert ev["manifest_digest"] == expected_digest
    unclosed = [w for w in caught if issubclass(w.category, ResourceWarning)]
    assert not unclosed, f"Unexpected ResourceWarning(s): {unclosed}"
