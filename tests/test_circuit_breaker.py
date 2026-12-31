"""Unit tests for backend/circuit_breaker.py shared primitives and dual-import alias sharing."""
from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import types
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from backend import circuit_breaker  # noqa: E402
from backend import colab_cad_client  # noqa: E402
from backend import integrations  # noqa: E402
from backend import ollama_helpers  # noqa: E402


def _make_clock(start: float = 100.0) -> tuple[dict[str, float], Any]:
    clock = {"t": start}
    return clock, lambda: clock["t"]


def test_circuit_breaker_module_is_stdlib_only_leaf() -> None:
    src = (REPO_ROOT / "backend" / "circuit_breaker.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    stdlib = sys.stdlib_module_names
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])

    assert "backend" not in imported_roots
    non_stdlib = imported_roots - stdlib - {"__future__"}
    assert non_stdlib == set(), f"Non-stdlib imports found in circuit_breaker.py: {non_stdlib}"


# ---------------------------------------------------------------------------
# HalfOpenCircuitBreaker tests
# ---------------------------------------------------------------------------


def test_half_open_breaker_lifecycle_closed_open_half_open_closed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    clock, now_fn = _make_clock(100.0)
    breaker = circuit_breaker.HalfOpenCircuitBreaker(
        extra_defaults={"tags_cache": (0.0, [])},
        clock=now_fn,
        log_prefix="[test-breaker]",
    )

    assert breaker.is_open() is False
    assert breaker.acquire_slot() == (True, False)
    snap0 = breaker.get_state()
    assert snap0 == {
        "circuit_open": False,
        "state": "closed",
        "cooldown_remaining_s": 0.0,
        "probe_in_flight": False,
    }

    # Trip for 15s
    applied = breaker.trip(15.0, exc=TimeoutError("upstream down"), source="unit")
    assert applied == 15.0
    assert "unit tripped circuit breaker (15s): upstream down" in capsys.readouterr().out
    assert breaker.is_open() is True
    assert breaker.acquire_slot() == (False, False)

    snap_open = breaker.get_state()
    assert snap_open["circuit_open"] is True
    assert snap_open["state"] == "open"
    assert snap_open["cooldown_remaining_s"] == 15.0
    assert snap_open["probe_in_flight"] is False

    # Advance past cooldown -> single-flight half-open probe
    clock["t"] = 115.5
    assert breaker.is_open() is False
    assert breaker.acquire_slot() == (True, True)
    assert breaker.state["state"] == "half_open"
    assert breaker.state["probe_in_flight"] is True
    assert breaker.is_open() is True

    # Concurrent caller blocked while probe is in flight
    assert breaker.acquire_slot() == (False, False)
    snap_probe = breaker.get_state()
    assert snap_probe["circuit_open"] is True
    assert snap_probe["state"] == "half_open"
    assert snap_probe["probe_in_flight"] is True

    # Probe succeeds -> breaker closes
    breaker.record_success(is_probe=True)
    assert breaker.is_open() is False
    assert breaker.state["state"] == "closed"
    assert breaker.state["trip_until"] == 0.0
    assert breaker.state["probe_in_flight"] is False
    assert breaker.acquire_slot() == (True, False)


def test_half_open_breaker_release_probe_slot_reopen_and_noop(
    capsys: pytest.CaptureFixture[str],
) -> None:
    clock, now_fn = _make_clock(200.0)
    breaker = circuit_breaker.HalfOpenCircuitBreaker(clock=now_fn, log_prefix="[test-breaker]")

    # No-op when no probe is in flight
    assert breaker.release_probe_slot(reopen=True, cooldown=10.0) is False
    assert capsys.readouterr().out == ""

    # Trip, expire, acquire probe, then release with reopen=True
    breaker.trip(5.0, source="unit")
    capsys.readouterr()
    clock["t"] = 206.0
    assert breaker.acquire_slot() == (True, True)

    reopened = breaker.release_probe_slot(reopen=True, cooldown=12.0, reason="probe aborted")
    assert reopened is True
    assert "probe aborted; re-opened circuit breaker (12s)" in capsys.readouterr().out
    assert breaker.state["state"] == "open"
    assert breaker.state["probe_in_flight"] is False
    assert breaker.state["trip_until"] == pytest.approx(218.0)
    assert breaker.is_open() is True

    # Expire again, acquire probe, release with reopen=False (no new cooldown)
    clock["t"] = 220.0
    assert breaker.acquire_slot() == (True, True)
    reopened2 = breaker.release_probe_slot(reopen=False, cooldown=12.0, reason="cancelled")
    assert reopened2 is False
    assert capsys.readouterr().out == ""
    assert breaker.state["state"] == "open"
    assert breaker.state["probe_in_flight"] is False
    assert breaker.is_open() is False
    # Next caller can immediately probe
    assert breaker.acquire_slot() == (True, True)


def test_half_open_breaker_reset_restores_core_and_extra_values() -> None:
    clock, now_fn = _make_clock(300.0)
    breaker = circuit_breaker.HalfOpenCircuitBreaker(
        extra_defaults={"tags_cache": (0.0, [])},
        clock=now_fn,
        log_prefix="",
    )
    breaker.state["tags_cache"] = (300.0, ["qwen2.5:3b-instruct"])
    breaker.trip(20.0)
    assert breaker.is_open() is True

    breaker.reset(extra_values={"tags_cache": (0.0, [])})
    assert breaker.is_open() is False
    assert breaker.state["state"] == "closed"
    assert breaker.state["trip_until"] == 0.0
    assert breaker.state["probe_in_flight"] is False
    assert breaker.state["tags_cache"] == (0.0, [])


def test_half_open_breaker_single_flight_probe_under_concurrency() -> None:
    clock, now_fn = _make_clock(400.0)
    breaker = circuit_breaker.HalfOpenCircuitBreaker(clock=now_fn, log_prefix="")
    breaker.trip(5.0)
    clock["t"] = 410.0

    workers = 16
    barrier = threading.Barrier(workers, timeout=5.0)

    def _attempt(_idx: int) -> tuple[bool, bool]:
        barrier.wait()
        return breaker.acquire_slot()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_attempt, range(workers)))

    assert results.count((True, True)) == 1
    assert results.count((False, False)) == workers - 1


# ---------------------------------------------------------------------------
# CooldownTracker tests
# ---------------------------------------------------------------------------


def test_cooldown_tracker_trip_expiry_clear_and_reset() -> None:
    clock, now_fn = _make_clock(500.0)
    tracker = circuit_breaker.CooldownTracker(("colab", "gemini"), clock=now_fn)

    assert tracker.is_cooling_down("colab") is False
    assert tracker.is_cooling_down("gemini") is False
    assert tracker.is_cooling_down("unknown") is False

    assert tracker.trip("colab", 10.0) == 10.0
    assert tracker.is_cooling_down("colab") is True
    assert tracker.is_cooling_down("gemini") is False

    clock["t"] = 509.9
    assert tracker.is_cooling_down("colab") is True
    clock["t"] = 510.0
    assert tracker.is_cooling_down("colab") is False

    tracker.trip("colab", 20.0)
    tracker.trip("gemini", 20.0)
    tracker.clear("colab")
    assert tracker.is_cooling_down("colab") is False
    assert tracker.is_cooling_down("gemini") is True

    tracker.trip("colab", 20.0)
    tracker.reset(keys=("gemini",))
    assert tracker.is_cooling_down("gemini") is False
    assert tracker.is_cooling_down("colab") is True

    tracker.reset()
    assert tracker.is_cooling_down("colab") is False


def test_cooldown_tracker_thread_safety() -> None:
    tracker = circuit_breaker.CooldownTracker(("colab",))

    def _worker(idx: int) -> bool:
        if idx % 3 == 0:
            tracker.trip("colab", 5.0)
        elif idx % 3 == 1:
            tracker.clear("colab")
        return tracker.is_cooling_down("colab")

    with ThreadPoolExecutor(max_workers=12) as pool:
        outcomes = list(pool.map(_worker, range(48)))
    assert len(outcomes) == 48
    tracker.reset()
    assert tracker.is_cooling_down("colab") is False


# ---------------------------------------------------------------------------
# Dual-import alias sharing tests
# ---------------------------------------------------------------------------


def test_dual_import_alias_helpers_share_attributes() -> None:
    bare_name = "_test_cb_alias_mod"
    pkg_name = f"backend.{bare_name}"
    fake_mod = types.ModuleType(pkg_name)
    sentinel = object()
    fake_mod.__dict__["_SHARED_OBJ"] = sentinel

    sys.modules[pkg_name] = fake_mod
    try:
        assert circuit_breaker.get_dual_import_module(bare_name) is fake_mod
        assert circuit_breaker.get_dual_import_module(pkg_name) is None

        resolved = circuit_breaker.resolve_shared_attr(bare_name, "_SHARED_OBJ", object)
        assert resolved is sentinel

        created = circuit_breaker.resolve_shared_attr(bare_name, "_MISSING_OBJ", lambda: "fresh")
        assert created == "fresh"
    finally:
        sys.modules.pop(pkg_name, None)


def test_dual_import_client_modules_share_breaker_state() -> None:
    import colab_cad_client as bare_cad
    import integrations as bare_integrations
    import ollama_helpers as bare_ollama

    try:
        # 1. ollama_helpers <-> backend.ollama_helpers
        assert bare_ollama._BREAKER is ollama_helpers._BREAKER
        assert bare_ollama._BREAKER_LOCK is ollama_helpers._BREAKER_LOCK
        assert bare_ollama._BREAKER_STATE is ollama_helpers._BREAKER_STATE

        bare_ollama.trip_ollama_circuit_breaker(TimeoutError("dual ollama"), source="dual-test")
        assert ollama_helpers.is_ollama_circuit_open() is True
        ollama_helpers.reset_ollama_circuit_breaker()
        assert bare_ollama.is_ollama_circuit_open() is False

        # 2. integrations <-> backend.integrations
        assert bare_integrations._CIRCUIT_LOCK is integrations._CIRCUIT_LOCK
        assert bare_integrations._EMBED_BREAKER_STATE is integrations._EMBED_BREAKER_STATE

        bare_integrations._trip_gemini_embed_circuit_breaker(25.0)
        assert integrations.is_gemini_embed_circuit_open() is True
        assert integrations._GEMINI_EMBED_TRIP_UNTIL == bare_integrations._GEMINI_EMBED_TRIP_UNTIL
        integrations.reset_embed_circuit_breaker()
        assert bare_integrations.is_gemini_embed_circuit_open() is False
        assert bare_integrations._GEMINI_EMBED_TRIP_UNTIL == 0.0

        # 3. colab_cad_client <-> backend.colab_cad_client
        assert bare_cad._CAD_COOLDOWN_TRACKER is colab_cad_client._CAD_COOLDOWN_TRACKER
        assert bare_cad._CAD_BREAKER_LOCK is colab_cad_client._CAD_BREAKER_LOCK
        assert bare_cad._CAD_COOLDOWN_UNTIL is colab_cad_client._CAD_COOLDOWN_UNTIL

        bare_cad._trip_cad_backend_cooldown("colab", "COLAB_CAD_CIRCUIT_COOLDOWN")
        assert colab_cad_client._is_cad_backend_cooling_down("colab") is True
        colab_cad_client.reset_cad_circuit_breakers()
        assert bare_cad._is_cad_backend_cooling_down("colab") is False
    finally:
        ollama_helpers.reset_ollama_circuit_breaker()
        integrations.reset_embed_circuit_breaker()
        colab_cad_client.reset_cad_circuit_breakers()
