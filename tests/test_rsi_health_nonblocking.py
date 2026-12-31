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


def test_rsi_daemon_recovers_from_transient_exceptions_and_propagates_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = 0
    sleeps: list[int] = []

    def fake_run_single_generation(**kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient sqlite lock")
        if calls == 2:
            return {
                "audit_cycle": 2,
                "generation": 0,
                "mode": "audit_only",
                "score_before": 95.0,
                "score_after": 95.0,
                "delta": 0.0,
                "applied_mutations": [],
                "pending_proposals": [],
                "remaining_findings": 0,
            }
        raise KeyboardInterrupt()

    def fake_sleep(seconds: int) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(rsi, "run_single_generation", fake_run_single_generation)
    monkeypatch.setattr(rsi.time, "sleep", fake_sleep)
    monkeypatch.setattr(sys, "argv", ["recursive_self_improve.py", "--daemon", "20", "--audit-only"])

    with pytest.raises(KeyboardInterrupt):
        rsi.main()

    captured = capsys.readouterr()
    assert calls == 3
    assert sleeps == [20, 20]
    assert "ERROR in audit iteration" in captured.err
    assert "transient sqlite lock" in captured.err
    assert "Audit 2 Gen 0" in captured.out


def test_rsi_main_returns_nonzero_on_rollback_or_invariant_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_entry = {
        "audit_cycle": 1,
        "generation": 0,
        "mode": "approved_mutate",
        "score_before": 90.0,
        "score_after": 90.0,
        "delta": 0.0,
        "applied_mutations": [],
        "pending_proposals": [],
        "rolled_back": False,
        "invariants_ok": True,
        "manifest_digest": "abcd1234",
    }

    # 1. Clean run -> 0
    monkeypatch.setattr(rsi, "run_single_generation", lambda **kwargs: dict(base_entry))
    monkeypatch.setattr(sys, "argv", ["recursive_self_improve.py", "--once"])
    assert rsi.main() == 0

    # 2. Rolled back -> 1 (requires RSI_MODE=mutate to honor --approve-mutations)
    monkeypatch.setenv("RSI_MODE", "mutate")
    monkeypatch.setattr(
        rsi,
        "run_single_generation",
        lambda **kwargs: {**base_entry, "rolled_back": True},
    )
    monkeypatch.setattr(sys, "argv", ["recursive_self_improve.py", "--once", "--approve-mutations"])
    assert rsi.main() == 1

    # 3. Invariant verification failed -> 1
    monkeypatch.setattr(
        rsi,
        "run_single_generation",
        lambda **kwargs: {**base_entry, "invariants_ok": False},
    )
    monkeypatch.setattr(sys, "argv", ["recursive_self_improve.py", "--once", "--approve-mutations"])
    assert rsi.main() == 1


def test_evaluate_fitness_is_strictly_read_only_on_sqlite_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "readonly_data"
    state_path = data_dir / "pipeline_state.json"
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "DB_PATH", str(data_dir / "missing.db"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(state_path))
    monkeypatch.setattr(rsi, "_read_sqlite_pipeline_state", lambda: None)

    ev = rsi.evaluate_fitness()
    assert ev["score"] >= 0.0
    assert not state_path.exists(), "evaluate_fitness() must not write pipeline_state.json on SQLite read failure"
    assert not data_dir.exists(), "evaluate_fitness() must not create DATA_DIR on read-only fallback"


def test_post_rsi_run_does_not_hold_state_lock_and_serializes_with_rsi_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import routes_stage01

    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()

    entered_rsi = threading.Event()
    release_rsi = threading.Event()
    active_count = 0
    max_concurrent = 0
    count_lock = threading.Lock()

    def slow_gen(**kwargs: Any) -> dict[str, Any]:
        nonlocal active_count, max_concurrent
        with count_lock:
            active_count += 1
            max_concurrent = max(max_concurrent, active_count)
        entered_rsi.set()
        release_rsi.wait(timeout=3.0)
        with count_lock:
            active_count -= 1
        return {"applied_mutations": [], "rolled_back": False, "invariants_ok": True}

    monkeypatch.setattr(routes_stage01.rsi, "run_single_generation", slow_gen)
    monkeypatch.setattr(routes_stage01.rsi, "get_rsi_status", lambda: {"generation": 1, "current_score": 98.0})

    class _FakePostHandler:
        def __init__(self) -> None:
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = status_code
            self.payload = payload

    h1 = _FakePostHandler()
    h2 = _FakePostHandler()
    t1 = threading.Thread(
        target=routes_stage01.handle_post_stage01,
        args=(h1, "/api/rsi/run", {"cycles": 1}),
        daemon=True,
    )
    t2 = threading.Thread(
        target=routes_stage01.handle_post_stage01,
        args=(h2, "/api/rsi/run", {"cycles": 1}),
        daemon=True,
    )
    t1.start()
    assert entered_rsi.wait(timeout=2.0)

    # While POST /api/rsi/run is mid-cycle, STATE_LOCK must be free!
    acquired_state = routes_stage01.STATE_LOCK.acquire(timeout=0.5)
    assert acquired_state, "POST /api/rsi/run held global STATE_LOCK during RSI cycle"
    routes_stage01.STATE_LOCK.release()

    # Concurrent POST /api/rsi/run must serialize on RSI_LOCK
    t2.start()
    release_rsi.set()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)

    assert max_concurrent == 1, f"Expected RSI_LOCK serialization (max_concurrent=1), got {max_concurrent}"
    assert h1.status_code == 200
    assert h2.status_code == 200
    assert "runs" in h1.payload and "rsi" in h1.payload and "state" in h1.payload


def test_save_json_atomic_thread_safe_and_cleans_up_temp_on_error(tmp_path: Path) -> None:
    target = tmp_path / "concurrent.json"
    errors: list[BaseException] = []

    def worker(idx: int) -> None:
        try:
            for j in range(15):
                rsi.save_json_atomic(str(target), {"thread": idx, "iter": j})
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert not errors, f"Concurrent save_json_atomic errors: {errors}"
    loaded = json.loads(target.read_text(encoding="utf-8"))
    assert "thread" in loaded and "iter" in loaded

    # Non-serializable payload must raise TypeError and leave zero temp files behind
    bad_target = tmp_path / "bad.json"
    with pytest.raises(TypeError):
        rsi.save_json_atomic(str(bad_target), {"unserializable": object()})
    assert not bad_target.exists()
    leftovers = [p.name for p in tmp_path.iterdir() if ".tmp." in p.name]
    assert not leftovers, f"Partial temp files left behind: {leftovers}"


def test_get_rsi_status_does_not_hold_state_lock_and_has_single_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    routes_src = (REPO_ROOT / "backend" / "routes_get.py").read_text(encoding="utf-8")
    assert routes_src.count('if path == "/api/rsi/status":') == 1

    entered = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    def slow_rsi_status(force_refresh: bool = False) -> dict[str, Any]:
        del force_refresh
        entered.set()
        release.wait(timeout=3.0)
        return {"generation": 4, "current_score": 97.5, "history": []}

    monkeypatch.setattr(routes_get.rsi, "get_rsi_status", slow_rsi_status)

    handler = _FakeGetHandler("/api/rsi/status")

    def run_status() -> None:
        try:
            routes_get.handle_get(handler)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t = threading.Thread(target=run_status, daemon=True)
    t.start()
    assert entered.wait(timeout=2.0), "GET /api/rsi/status did not enter get_rsi_status()"

    acquired = routes_get.STATE_LOCK.acquire(blocking=False)
    try:
        assert acquired, "GET /api/rsi/status held global STATE_LOCK while executing"
    finally:
        if acquired:
            routes_get.STATE_LOCK.release()
        release.set()

    t.join(timeout=3.0)
    assert not errors
    assert handler.status_code == 200
    assert handler.payload["generation"] == 4
    assert handler.payload["current_score"] == 97.5


def test_audit_inner_quality_caches_by_mtime_and_size_and_recomputes_on_change(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rsi.reset_rsi_audit_cache()
    (tmp_path / "backend").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "dash" / "assets").mkdir(parents=True)
    (tmp_path / "data" / "MAT-1").mkdir(parents=True)

    py_file = tmp_path / "backend" / "sample_mod.py"
    py_file.write_text("def ok():\n    return 1\n", encoding="utf-8")

    lesson_file = tmp_path / "data" / "MAT-1" / "MAT-1_Lessons_01.md"
    lesson_file.write_text("All good\n", encoding="utf-8")

    scad_file = tmp_path / "data" / "MAT-1" / "MAT-1_Parametric_01.scad"
    scad_file.write_text("// Custom bracket\n", encoding="utf-8")

    monkeypatch.setattr(rsi, "PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "DASHBOARD_DIR", str(tmp_path / "dash"))
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path / "data"))

    orig_counter = rsi.count_python_silent_swallows
    ast_calls: list[str] = []

    def counting_swallows(source: str, filename: str = "<string>") -> int:
        ast_calls.append(filename)
        return orig_counter(source, filename)

    monkeypatch.setattr(rsi, "count_python_silent_swallows", counting_swallows)

    # First call populates cache
    first = rsi.audit_inner_quality()
    assert first["silent_swallows_total"] == 0
    assert first["failed_hard_count"] == 0
    assert first["cad_template_mismatches"] == 0
    assert len(ast_calls) == 1

    # Second call with unchanged files hits cache without re-running AST audit
    second = rsi.audit_inner_quality()
    assert second == first
    assert len(ast_calls) == 1

    # Modifying the Python file immediately invalidates its cache entry
    py_file.write_text(
        "def bad():\n    try:\n        return 1\n    except Exception:\n        return {}\n",
        encoding="utf-8",
    )
    lesson_file.write_text("Status: FAILED_HARD during compile\n", encoding="utf-8")
    scad_file.write_text("// Parametric Enclosure / Mounting Plate for balsa glider\n", encoding="utf-8")

    third = rsi.audit_inner_quality()
    assert len(ast_calls) == 2
    assert third["silent_swallows_total"] == 1
    assert third["failed_hard_count"] == 1
    assert third["cad_template_mismatches"] == 1

    # Resetting the audit cache forces a fresh parse even when files are unchanged
    rsi.reset_rsi_audit_cache()
    fourth = rsi.audit_inner_quality()
    assert len(ast_calls) == 3
    assert fourth["silent_swallows_total"] == 1


def test_evaluate_fitness_caches_static_assets_while_reading_live_sqlite_triage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    rsi.reset_rsi_audit_cache()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    db.init_db()
    db.seed_demo_matter()

    orig_nginx_check = rsi._nginx_has_shared_security_headers
    nginx_calls = 0

    def counting_nginx_check(ng: str) -> bool:
        nonlocal nginx_calls
        nginx_calls += 1
        return orig_nginx_check(ng)

    monkeypatch.setattr(rsi, "_nginx_has_shared_security_headers", counting_nginx_check)

    ev1 = rsi.evaluate_fitness()
    assert nginx_calls == 1
    assert ev1["breakdown"]["triage_closure"] == 15.0

    # Mutate SQLite triage state without touching static assets
    db.record_hard_failure("internal", "MAT-20261216-001", "Simulated P1 failure")
    ev2 = rsi.evaluate_fitness()
    assert nginx_calls == 1, "Static asset checks should be served from cache when files are unchanged"
    assert ev2["breakdown"]["triage_closure"] < 15.0
    assert any(f["id"] == "TRIAGE_P1_OPEN" for f in ev2["findings"])
    assert ev2["manifest_digest"] == ev1["manifest_digest"]


def test_rsi_status_uses_cached_ledger_and_supports_explicit_refresh(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rsi.reset_rsi_summary_cache()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = data_dir / "rsi_ledger.json"

    persisted_eval = {
        "score": 94.5,
        "max_score": 100.0,
        "breakdown": {"offline_sovereignty": 20.0},
        "findings": [],
        "inner_quality": {"flares": []},
        "manifest_digest": "persisted1234",
        "evaluated_at": "2026-12-26T00:00:00Z",
    }
    persisted_ledger = {
        "engine": "SpatialOps Recursive Self-Improvement Architect v1.1",
        "generation": 4,
        "audit_cycle": 9,
        "baseline_score": 88.0,
        "current_score": 94.5,
        "last_evaluation": persisted_eval,
        "history": [],
    }
    raw_before = json.dumps(persisted_ledger)
    ledger_path.write_text(raw_before, encoding="utf-8")

    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(ledger_path))

    eval_calls = 0

    def fake_evaluate_fitness() -> dict[str, Any]:
        nonlocal eval_calls
        eval_calls += 1
        return {
            "score": 97.25,
            "max_score": 100.0,
            "breakdown": {"offline_sovereignty": 20.0},
            "findings": [],
            "inner_quality": {"flares": []},
            "manifest_digest": "refreshed5678",
            "evaluated_at": "2026-12-27T00:00:00Z",
        }

    monkeypatch.setattr(rsi, "evaluate_fitness", fake_evaluate_fitness)

    # 1. Default GET /api/rsi/status serves persisted last_evaluation without calling evaluate_fitness()
    h1 = _FakeGetHandler("/api/rsi/status")
    routes_get.handle_get(h1)
    assert h1.status_code == 200
    assert eval_calls == 0
    assert h1.payload["generation"] == 4
    assert h1.payload["current_score"] == 94.5
    assert h1.payload["last_evaluation"]["manifest_digest"] == "persisted1234"

    # Mutating returned payload must not corrupt the in-memory status cache
    h1.payload["last_evaluation"]["manifest_digest"] = "mutated"
    h2 = _FakeGetHandler("/api/rsi/status")
    routes_get.handle_get(h2)
    assert h2.status_code == 200
    assert eval_calls == 0
    assert h2.payload["last_evaluation"]["manifest_digest"] == "persisted1234"

    # 2. Explicit ?refresh=1 runs evaluate_fitness(), updates caches, and does NOT write to rsi_ledger.json
    h_refresh = _FakeGetHandler("/api/rsi/status?refresh=1")
    routes_get.handle_get(h_refresh)
    assert h_refresh.status_code == 200
    assert eval_calls == 1
    assert h_refresh.payload["current_score"] == 97.25
    assert h_refresh.payload["last_evaluation"]["manifest_digest"] == "refreshed5678"
    assert ledger_path.read_text(encoding="utf-8") == raw_before

    # Subsequent default read serves the refreshed in-memory snapshot without re-evaluating
    h_after = _FakeGetHandler("/api/rsi/status")
    routes_get.handle_get(h_after)
    assert h_after.status_code == 200
    assert eval_calls == 1
    assert h_after.payload["current_score"] == 97.25
    assert rsi.get_rsi_summary() == {"generation": 4, "current_score": 97.25}

    # 3. ?refresh=true also forces live evaluation
    h_refresh_true = _FakeGetHandler("/api/rsi/status?refresh=true")
    routes_get.handle_get(h_refresh_true)
    assert h_refresh_true.status_code == 200
    assert eval_calls == 2


def test_rsi_status_cold_start_and_run_single_generation_cache_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rsi.reset_rsi_summary_cache()
    data_dir = tmp_path / "cold_data"
    ledger_path = data_dir / "rsi_ledger.json"
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(ledger_path))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))

    scores = iter([81.0, 92.5, 96.0])
    eval_calls = 0

    def fake_eval() -> dict[str, Any]:
        nonlocal eval_calls
        eval_calls += 1
        sc = next(scores)
        return {
            "score": sc,
            "max_score": 100.0,
            "breakdown": {},
            "findings": [],
            "inner_quality": {},
            "manifest_digest": f"digest-{eval_calls}",
            "evaluated_at": "2026-12-27T00:00:00Z",
        }

    monkeypatch.setattr(rsi, "evaluate_fitness", fake_eval)

    # Cold start with no rsi_ledger.json evaluates once without creating files on disk
    first = rsi.get_rsi_status()
    assert eval_calls == 1
    assert first["current_score"] == 81.0
    assert first["baseline_score"] == 81.0
    assert not ledger_path.exists()

    # Second read hits in-memory cache without re-evaluating
    second = rsi.get_rsi_status()
    assert eval_calls == 1
    assert second["current_score"] == 81.0

    # run_single_generation persists rsi_ledger.json and refreshes _STATUS_CACHE
    rsi.run_single_generation(allow_mutations=False)
    after_gen = rsi.get_rsi_status()
    assert after_gen["current_score"] == 92.5
    assert after_gen["audit_cycle"] == 1
    calls_after_gen = eval_calls
    assert rsi.get_rsi_status()["current_score"] == 92.5
    assert eval_calls == calls_after_gen

    # CLI --status always calls get_rsi_status(force_refresh=True)
    cli_calls: list[bool] = []
    monkeypatch.setattr(
        rsi,
        "get_rsi_status",
        lambda force_refresh=False: (cli_calls.append(force_refresh) or {"ok": True}),
    )
    monkeypatch.setattr(sys, "argv", ["recursive_self_improve.py", "--status"])
    assert rsi.main() == 0
    assert cli_calls == [True]


def test_rsi_status_does_not_hold_state_lock_on_default_or_refresh(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rsi.reset_rsi_summary_cache()
    ledger_path = tmp_path / "rsi_ledger.json"
    ledger_path.write_text(
        json.dumps({
            "generation": 2,
            "current_score": 95.0,
            "baseline_score": 90.0,
            "history": [],
            "last_evaluation": {
                "score": 95.0,
                "max_score": 100.0,
                "breakdown": {},
                "findings": [],
                "inner_quality": {},
                "manifest_digest": "cached95",
                "evaluated_at": "2026-12-27T00:00:00Z",
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(ledger_path))

    # 1. Default GET /api/rsi/status must respond immediately while STATE_LOCK is held
    h_default = _FakeGetHandler("/api/rsi/status")
    done_default = threading.Event()
    errors: list[BaseException] = []

    def run_default() -> None:
        try:
            routes_get.handle_get(h_default)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            done_default.set()

    with routes_get.STATE_LOCK:
        t_default = threading.Thread(target=run_default, daemon=True)
        t_default.start()
        completed_default = done_default.wait(timeout=1.5)
        t_default.join(timeout=1.5)

    assert completed_default, "GET /api/rsi/status deadlocked waiting on STATE_LOCK"
    assert not errors
    assert h_default.status_code == 200
    assert h_default.payload["current_score"] == 95.0

    # 2. Refresh GET /api/rsi/status?refresh=1 must keep STATE_LOCK free during evaluate_fitness()
    entered_eval = threading.Event()
    release_eval = threading.Event()

    def blocking_eval() -> dict[str, Any]:
        entered_eval.set()
        release_eval.wait(timeout=3.0)
        return {
            "score": 98.5,
            "max_score": 100.0,
            "breakdown": {},
            "findings": [],
            "inner_quality": {},
            "manifest_digest": "live985",
            "evaluated_at": "2026-12-27T00:00:01Z",
        }

    monkeypatch.setattr(rsi, "evaluate_fitness", blocking_eval)

    h_refresh = _FakeGetHandler("/api/rsi/status?refresh=1")
    t_refresh = threading.Thread(target=routes_get.handle_get, args=(h_refresh,), daemon=True)
    t_refresh.start()
    assert entered_eval.wait(timeout=2.0)

    acquired = routes_get.STATE_LOCK.acquire(timeout=0.5)
    assert acquired, "GET /api/rsi/status?refresh=1 held global STATE_LOCK during evaluate_fitness()"
    routes_get.STATE_LOCK.release()

    release_eval.set()
    t_refresh.join(timeout=3.0)
    assert h_refresh.status_code == 200
    assert h_refresh.payload["current_score"] == 98.5

    # 3. Verify backend/routes_get.py only defines a single GET /api/rsi/status handler
    routes_src = (REPO_ROOT / "backend" / "routes_get.py").read_text(encoding="utf-8")
    assert routes_src.count('if path == "/api/rsi/status":') == 1


def test_post_rsi_run_validates_params_matter_without_tenant_hint_and_async_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import db
    import routes_stage01

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_DATABASE_URL", raising=False)
    db.reset_init_state()
    db.init_db()

    mid = "MAT-20261228-001"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="RSI Run Matter")

    monkeypatch.setattr(db, "require_admin", lambda handler: True)
    monkeypatch.setattr(
        rsi,
        "run_single_generation",
        lambda **kwargs: {
            "generation": 1,
            "audit_cycle": 1,
            "score_before": 95.0,
            "score_after": 95.0,
            "applied_mutations": [],
        },
    )
    monkeypatch.setattr(rsi, "get_rsi_status", lambda: {"generation": 1, "current_score": 95.0})

    class _FakeRsiHandler:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {}
            self.path = "/api/rsi/run"
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload

    # 1. Invalid cycles / max_mutations return HTTP 400 instead of 500
    for bad_body in (
        {"cycles": "abc"},
        {"cycles": True},
        {"max_mutations": "nope"},
        {"max_mutations": False},
    ):
        h_bad = _FakeRsiHandler()
        routes_stage01.handle_post_stage01(h_bad, "/api/rsi/run", bad_body)
        assert h_bad.status_code == 400
        assert h_bad.payload["error"] == "invalid_parameter"

    # 2. matter_id without tenant hint succeeds and resolves DEFAULT_TENANT_ID state
    h_ok = _FakeRsiHandler()
    routes_stage01.handle_post_stage01(h_ok, "/api/rsi/run", {"matter_id": mid, "cycles": "1"})
    assert h_ok.status_code == 200
    assert h_ok.payload["state"]["matter_id"] == mid

    # 3. Async /api/rsi/run forwards tenant_id to job_runner.start_job
    captured_start: dict[str, Any] = {}

    def _fake_start_job(**kwargs: Any) -> dict[str, Any]:
        captured_start.update(kwargs)
        return {"job_id": "job_rsi_test", "status": "queued"}

    monkeypatch.setattr(routes_stage01.job_runner, "start_job", _fake_start_job)
    h_async = _FakeRsiHandler()
    routes_stage01.handle_post_stage01(
        h_async, "/api/rsi/run", {"tenant_id": "internal", "matter_id": mid, "cycles": 1, "async": True}
    )
    assert h_async.status_code == 202
    assert captured_start["tenant_id"] == "internal"


def test_rsi_snapshot_and_rollback_restore_sqlite_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sqlite3

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "flightdeck.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE triage_items (id TEXT PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO triage_items (id, status) VALUES ('TRIAGE-P1-001', 'OPEN')")
        conn.commit()

    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    monkeypatch.setattr(rsi, "_resolve_sqlite_db_path", lambda: str(db_file))
    monkeypatch.setattr(rsi, "html_files", lambda: [])

    backup_dir = tmp_path / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    rsi.snapshot_targets(str(backup_dir))

    with sqlite3.connect(db_file) as conn:
        conn.execute("UPDATE triage_items SET status = 'HARDENED' WHERE id = 'TRIAGE-P1-001'")
        conn.commit()

    rsi.rollback_targets(str(backup_dir))

    with sqlite3.connect(db_file) as conn:
        row = conn.execute("SELECT status FROM triage_items WHERE id = 'TRIAGE-P1-001'").fetchone()
    assert row is not None and row[0] == "OPEN"


class _FakePgConn:
    """In-memory SQLite-backed stand-in for psycopg dict_row connections."""

    def __init__(self, sqlite_conn: Any) -> None:
        self._conn = sqlite_conn

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        return self._conn.execute(sql.replace("%s", "?"), params)


def _make_fake_pg_db(sqlite_conn: Any, tx_log: list[str]) -> Any:
    import contextlib

    class _FakePgDb:
        @staticmethod
        def is_postgres_enabled() -> bool:
            return True

        @staticmethod
        def validate_tenant_id(tenant_id: Any) -> str:
            return str(tenant_id).strip().lower()

        @staticmethod
        def _resolve_tenant(tenant_id: Any = None) -> str:
            return str(tenant_id or "internal").strip().lower()

        @staticmethod
        @contextlib.contextmanager
        def pg_transaction(tenant_id: str | None = None) -> Any:
            tx_log.append(str(tenant_id or "internal"))
            try:
                yield _FakePgConn(sqlite_conn)
                sqlite_conn.commit()
            except BaseException:
                sqlite_conn.rollback()
                raise

    return _FakePgDb()


def _init_fake_pg_schema(sqlite_conn: Any) -> None:
    sqlite_conn.row_factory = lambda cursor, row: {
        col[0]: row[idx] for idx, col in enumerate(cursor.description)
    }
    sqlite_conn.executescript(
        """
        CREATE TABLE matters (
            tenant_id TEXT NOT NULL,
            matter_id TEXT NOT NULL,
            idempotency_locked INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (tenant_id, matter_id)
        );
        CREATE TABLE triage_items (
            tenant_id TEXT NOT NULL,
            id TEXT NOT NULL,
            matter_id TEXT NOT NULL,
            priority TEXT NOT NULL,
            title TEXT NOT NULL,
            detail TEXT NOT NULL,
            status TEXT NOT NULL,
            resolved_at TEXT,
            PRIMARY KEY (tenant_id, id)
        );
        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id TEXT NOT NULL,
            matter_id TEXT NOT NULL,
            ts TEXT NOT NULL,
            actor TEXT NOT NULL,
            msg TEXT NOT NULL
        );
        """
    )
    sqlite_conn.commit()


def test_rsi_snapshot_and_rollback_restore_postgres_state_and_preserve_non_rsi_events(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sqlite3

    pg_conn = sqlite3.connect(":memory:")
    _init_fake_pg_schema(pg_conn)
    pg_conn.execute(
        "INSERT INTO matters (tenant_id, matter_id, idempotency_locked, updated_at) VALUES (?, ?, ?, ?)",
        ("tenant-a", "MAT-001", 0, "2026-01-01T00:00:00Z"),
    )
    pg_conn.execute(
        "INSERT INTO matters (tenant_id, matter_id, idempotency_locked, updated_at) VALUES (?, ?, ?, ?)",
        ("tenant-b", "MAT-999", 0, "2026-01-01T00:00:00Z"),
    )
    pg_conn.execute(
        "INSERT INTO triage_items (tenant_id, id, matter_id, priority, title, detail, status, resolved_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("tenant-a", "TRIAGE-P1-001", "MAT-001", "P1", "Idempotency", "detail", "OPEN", None),
    )
    pg_conn.execute(
        "INSERT INTO triage_items (tenant_id, id, matter_id, priority, title, detail, status, resolved_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("tenant-a", "TRIAGE-P2-001", "MAT-001", "P2", "Checksum", "detail", "OPEN", None),
    )
    pg_conn.execute(
        "INSERT INTO triage_items (tenant_id, id, matter_id, priority, title, detail, status, resolved_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("tenant-b", "TRIAGE-P1-001", "MAT-999", "P1", "Other", "detail", "OPEN", None),
    )
    pg_conn.execute(
        "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, ?, ?)",
        ("tenant-a", "MAT-001", "2026-01-01T00:00:00Z", "rsi-engine", "prior rsi event"),
    )
    pg_conn.commit()

    tx_log: list[str] = []
    fake_db = _make_fake_pg_db(pg_conn, tx_log)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(rsi, "_get_db_module", lambda: fake_db)
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    monkeypatch.setattr(rsi, "NGINX_CONF", str(tmp_path / "nginx.conf"))
    monkeypatch.setattr(rsi, "_resolve_sqlite_db_path", lambda: str(data_dir / "absent.db"))
    monkeypatch.setattr(rsi, "html_files", lambda: [])

    backup_dir = tmp_path / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    rsi.snapshot_targets(str(backup_dir), tenant_id="tenant-a")

    snap_file = backup_dir / "pg_snapshot.json"
    assert snap_file.is_file()
    snap = json.loads(snap_file.read_text(encoding="utf-8"))
    assert snap["tenant_id"] == "tenant-a"
    assert snap["max_event_id"] == 1
    assert len(snap["matters"]) == 1
    assert len(snap["triage_items"]) == 2

    # Apply live RSI PostgreSQL mutations plus a concurrent non-RSI event and cross-tenant event
    did_p1, _ = rsi.mutation_remediate_p1_idempotency(tenant_id="tenant-a")
    did_p2, _ = rsi.mutation_remediate_p2_optimizations(tenant_id="tenant-a")
    assert did_p1 is True
    assert did_p2 is True
    pg_conn.execute(
        "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, ?, ?)",
        ("tenant-a", "MAT-001", "2026-01-01T00:05:00Z", "operator", "concurrent operator note"),
    )
    pg_conn.execute(
        "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, ?, ?)",
        ("tenant-b", "MAT-999", "2026-01-01T00:05:00Z", "rsi-engine", "other tenant rsi event"),
    )
    pg_conn.commit()

    tx_count_before_rollback = len(tx_log)
    rsi.rollback_targets(str(backup_dir))
    # Rollback executes inside a single pg_transaction for the snapshotted tenant
    assert tx_log[tx_count_before_rollback:] == ["tenant-a"]

    matter_a = pg_conn.execute(
        "SELECT idempotency_locked, updated_at FROM matters WHERE tenant_id = ? AND matter_id = ?",
        ("tenant-a", "MAT-001"),
    ).fetchone()
    assert matter_a == {"idempotency_locked": 0, "updated_at": "2026-01-01T00:00:00Z"}

    triage_a = pg_conn.execute(
        "SELECT id, status, resolved_at FROM triage_items WHERE tenant_id = ? ORDER BY id",
        ("tenant-a",),
    ).fetchall()
    assert triage_a == [
        {"id": "TRIAGE-P1-001", "status": "OPEN", "resolved_at": None},
        {"id": "TRIAGE-P2-001", "status": "OPEN", "resolved_at": None},
    ]

    events_a = pg_conn.execute(
        "SELECT actor, msg FROM events WHERE tenant_id = ? ORDER BY id",
        ("tenant-a",),
    ).fetchall()
    assert events_a == [
        {"actor": "rsi-engine", "msg": "prior rsi event"},
        {"actor": "operator", "msg": "concurrent operator note"},
    ]

    events_b = pg_conn.execute(
        "SELECT actor, msg FROM events WHERE tenant_id = ? ORDER BY id",
        ("tenant-b",),
    ).fetchall()
    assert events_b == [{"actor": "rsi-engine", "msg": "other tenant rsi event"}]
    pg_conn.close()


def test_rsi_postgres_snapshot_handles_empty_events_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import contextlib
    import sqlite3

    pg_conn = sqlite3.connect(":memory:")
    _init_fake_pg_schema(pg_conn)
    pg_conn.execute(
        "INSERT INTO matters (tenant_id, matter_id, idempotency_locked, updated_at) VALUES (?, ?, ?, ?)",
        ("internal", "MAT-EMPTY", 0, "2026-01-01T00:00:00Z"),
    )
    pg_conn.commit()

    tx_log: list[str] = []
    fake_db = _make_fake_pg_db(pg_conn, tx_log)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(rsi, "_get_db_module", lambda: fake_db)
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    monkeypatch.setattr(rsi, "NGINX_CONF", str(tmp_path / "nginx.conf"))
    monkeypatch.setattr(rsi, "_resolve_sqlite_db_path", lambda: str(data_dir / "absent.db"))
    monkeypatch.setattr(rsi, "html_files", lambda: [])

    # 1. Empty events table produces max_event_id == 0 and prunes post-snapshot rsi-engine events
    backup_dir = tmp_path / "backup_empty"
    backup_dir.mkdir(parents=True, exist_ok=True)
    rsi.snapshot_targets(str(backup_dir), tenant_id="internal")
    snap = json.loads((backup_dir / "pg_snapshot.json").read_text(encoding="utf-8"))
    assert snap["max_event_id"] == 0

    pg_conn.execute(
        "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, ?, ?)",
        ("internal", "MAT-EMPTY", "2026-01-01T00:01:00Z", "rsi-engine", "should be deleted"),
    )
    pg_conn.execute(
        "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, ?, ?)",
        ("internal", "MAT-EMPTY", "2026-01-01T00:01:05Z", "operator", "should survive"),
    )
    pg_conn.commit()

    rsi.rollback_targets(str(backup_dir))
    remaining = pg_conn.execute(
        "SELECT actor, msg FROM events WHERE tenant_id = ? ORDER BY id",
        ("internal",),
    ).fetchall()
    assert remaining == [{"actor": "operator", "msg": "should survive"}]
    pg_conn.close()

    # 2. Fail-closed: snapshot error raises and prevents MUTATION_PIPELINE from executing
    class _FailingPgDb:
        @staticmethod
        def is_postgres_enabled() -> bool:
            return True

        @staticmethod
        def validate_tenant_id(tenant_id: Any) -> str:
            return str(tenant_id).strip().lower()

        @staticmethod
        def _resolve_tenant(tenant_id: Any = None) -> str:
            return str(tenant_id or "internal").strip().lower()

        @staticmethod
        @contextlib.contextmanager
        def pg_transaction(tenant_id: str | None = None) -> Any:
            raise RuntimeError("postgres snapshot unavailable")
            yield  # pragma: no cover

    monkeypatch.setattr(rsi, "_get_db_module", lambda: _FailingPgDb())
    backup_fail = tmp_path / "backup_fail"
    backup_fail.mkdir(parents=True, exist_ok=True)
    with pytest.raises(RuntimeError, match="postgres snapshot unavailable"):
        rsi.snapshot_targets(str(backup_fail), tenant_id="internal")

    mutation_called = False

    def _sentinel_mutation() -> tuple[bool, str]:
        nonlocal mutation_called
        mutation_called = True
        return True, "should not run"

    monkeypatch.setattr(rsi, "MUTATION_PIPELINE", [("MUT-SENTINEL", _sentinel_mutation)])
    monkeypatch.setattr(
        rsi,
        "evaluate_fitness",
        lambda tenant_id=None: {
            "score": 80.0,
            "findings": [],
            "manifest_digest": "abc",
            "breakdown": {},
        },
    )
    with pytest.raises(RuntimeError, match="postgres snapshot unavailable"):
        rsi.run_single_generation(allow_mutations=True, tenant_id="internal")
    assert mutation_called is False


def test_rsi_snapshot_and_rollback_nginx_security_headers_new_and_preexisting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    nginx_conf = tmp_path / "nginx.conf"
    nginx_conf.write_text("server {\n    absolute_redirect off;\n}\n", encoding="utf-8")
    snippet_path = tmp_path / "nginx-security-headers.conf"

    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    monkeypatch.setattr(rsi, "NGINX_CONF", str(nginx_conf))
    monkeypatch.setattr(rsi, "_resolve_nginx_security_headers_path", lambda: str(snippet_path))
    monkeypatch.setattr(rsi, "_resolve_sqlite_db_path", lambda: str(data_dir / "absent.db"))
    monkeypatch.setattr(rsi, "html_files", lambda: [])

    # 1. Newly created nginx-security-headers.conf is deleted on rollback (and idempotent if already absent)
    assert not snippet_path.exists()
    backup_new = tmp_path / "backup_new"
    backup_new.mkdir(parents=True, exist_ok=True)
    rsi.snapshot_targets(str(backup_new))

    did_apply, _ = rsi.mutation_harden_nginx_delivery()
    assert did_apply is True
    assert snippet_path.is_file()

    rsi.rollback_targets(str(backup_new))
    assert not snippet_path.exists()
    # Second rollback ignores FileNotFoundError cleanly
    rsi.rollback_targets(str(backup_new))
    assert not snippet_path.exists()

    # 2. Pre-existing nginx-security-headers.conf is restored to its original contents
    original_content = 'add_header X-Custom-Original "1" always;\n'
    snippet_path.write_text(original_content, encoding="utf-8")
    backup_existing = tmp_path / "backup_existing"
    backup_existing.mkdir(parents=True, exist_ok=True)
    rsi.snapshot_targets(str(backup_existing))

    snippet_path.write_text('add_header X-Mutated "1" always;\n', encoding="utf-8")
    rsi.rollback_targets(str(backup_existing))
    assert snippet_path.read_text(encoding="utf-8") == original_content
