"""Tests for async background job runner, cooperative cancellation, step-level retry,
truthful /api/health dependency telemetry, pending queue replay firewall, redacted
diagnostics export, and frontend job runner / diagnostics drawer behavior.
"""
from __future__ import annotations

import gc
import http.client
import json
import shutil
import subprocess
import sys
import threading
import time
import warnings
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import app as flightdeck_app  # noqa: E402
import db  # noqa: E402
import health_diagnostics as hd  # noqa: E402
import integrations  # noqa: E402
import job_runner as jr  # noqa: E402
import ollama_helpers  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402
import request_helpers  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402

ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"


class _FakeHandler:
    def __init__(self, path: str, body: dict[str, Any] | None = None) -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self._body = body or {}
        self.status_code: int | None = None
        self.payload: Any = None
        self.raw_headers: dict[str, str] = {}
        self.raw_body: bytes = b""

    def _read_json(self) -> dict[str, Any]:
        return dict(self._body)

    def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = status_code
        self.payload = payload

    def _ollama_generate(self, prompt: str, *args: Any, **kwargs: Any) -> tuple[str | None, str]:
        return ("# Stub Artifact\nGenerated deterministically for test.", "stub")

    def send_response(self, status_code: int) -> None:
        self.status_code = status_code

    def send_header(self, k: str, v: str) -> None:
        self.raw_headers[k.lower()] = v

    def end_headers(self) -> None:
        pass

    @property
    def wfile(self) -> Any:
        parent = self

        class _Buf:
            def write(self, data: bytes) -> int:
                parent.raw_body += data
                return len(data)

        return _Buf()


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    jr.reset_job_runner()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    db.init_db()
    return data_dir


def _is_job_worker_active(job_id: str) -> bool:
    with jr.RUNNER._lock:
        rec = jr.RUNNER._jobs.get(job_id)
        return bool(rec and rec.worker_active)


def _wait_for_job_terminal(
    job_id: str,
    timeout: float = 5.0,
    *,
    expected_status: str | None = None,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_status: str | None = None
    last_worker_active: bool | None = None
    while time.monotonic() < deadline:
        snap = jr.get_job(job_id)
        worker_active = _is_job_worker_active(job_id)
        last_status = snap["status"] if snap else None
        last_worker_active = worker_active
        if snap and snap["status"] in ("succeeded", "failed", "canceled") and not worker_active:
            if expected_status is not None and snap["status"] != expected_status:
                raise AssertionError(
                    f"Job {job_id} reached terminal status {snap['status']!r}, expected {expected_status!r}"
                )
            return snap
        time.sleep(0.02)
    raise AssertionError(
        f"Job {job_id} did not reach quiescent terminal state within {timeout}s "
        f"(last status={last_status!r}, worker_active={last_worker_active!r})"
    )


# ---------------------------------------------------------------------------
# 1. Core JobRunner: async execution, cancellation, subprocess termination, retry
# ---------------------------------------------------------------------------


def test_job_runner_cancel_halts_subsequent_steps() -> None:
    jr.reset_job_runner()
    step1_started = threading.Event()
    allow_step1_finish = threading.Event()
    executed: list[str] = []

    def step1(ctx: jr.JobContext) -> dict[str, Any]:
        executed.append("s1")
        step1_started.set()
        allow_step1_finish.wait(timeout=2.0)
        return {"ok": True}

    def step2(ctx: jr.JobContext) -> dict[str, Any]:
        executed.append("s2")
        return {"ok": True}

    snap = jr.start_job(
        stage="02",
        matter_id="MAT-20261225-001",
        steps=[("s1", "Step 1", step1), ("s2", "Step 2", step2)],
        tenant_id="internal",
    )
    assert step1_started.wait(timeout=2.0)
    canceled = jr.cancel_job(snap["job_id"])
    assert canceled is not None
    assert canceled["status"] == "canceled"
    allow_step1_finish.set()

    final = _wait_for_job_terminal(snap["job_id"])
    assert final["status"] == "canceled"
    assert executed == ["s1"]
    assert final["steps"][1]["status"] == "canceled"


def test_job_runner_subprocess_cancellable_terminates_cleanly() -> None:
    jr.reset_job_runner()
    started = threading.Event()

    def slow_subproc(ctx: jr.JobContext) -> dict[str, Any]:
        started.set()
        res = ctx.run_subprocess_cancellable(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=30.0,
        )
        return {"rc": res.returncode}

    snap = jr.start_job(
        stage="02c",
        matter_id="MAT-20261225-002",
        steps=[("typst_compile", "Compile Typst", slow_subproc)],
        tenant_id="internal",
    )
    assert started.wait(timeout=2.0)
    time.sleep(0.15)
    t0 = time.monotonic()
    jr.cancel_job(snap["job_id"])
    final = _wait_for_job_terminal(snap["job_id"], timeout=3.0)
    elapsed = time.monotonic() - t0
    assert final["status"] == "canceled"
    assert elapsed < 2.5


def test_job_runner_retry_resumes_from_failed_step_without_repeating_succeeded() -> None:
    jr.reset_job_runner()
    counts = {"spec": 0, "bom": 0, "cad": 0}
    fail_bom = {"should_fail": True}

    def run_spec(ctx: jr.JobContext) -> dict[str, Any]:
        counts["spec"] += 1
        ctx.data["spec_done"] = True
        return {"spec": True}

    def run_bom(ctx: jr.JobContext) -> dict[str, Any]:
        counts["bom"] += 1
        if fail_bom["should_fail"]:
            raise RuntimeError("Simulated BOM failure")
        return {"bom": True}

    def run_cad(ctx: jr.JobContext) -> dict[str, Any]:
        counts["cad"] += 1
        assert ctx.data.get("spec_done") is True
        return {"cad": True}

    snap = jr.start_job(
        stage="02",
        matter_id="MAT-20261225-003",
        steps=[
            ("spec", "Spec", run_spec),
            ("bom", "BOM", run_bom),
            ("cad", "CAD", run_cad),
        ],
        tenant_id="internal",
    )
    failed = _wait_for_job_terminal(snap["job_id"])
    assert failed["status"] == "failed"
    assert counts == {"spec": 1, "bom": 1, "cad": 0}

    # Retry succeeds and does NOT re-run spec
    fail_bom["should_fail"] = False
    retried, err = jr.retry_job(snap["job_id"])
    assert err is None
    assert retried is not None
    succeeded = _wait_for_job_terminal(snap["job_id"])
    assert succeeded["status"] == "succeeded"
    assert counts == {"spec": 1, "bom": 2, "cad": 1}


# ---------------------------------------------------------------------------
# 2. Stage Routes: Async HTTP 202 + Sync HTTP 200 compatibility
# ---------------------------------------------------------------------------


def test_stage02_async_202_and_sync_200(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    # Trip Ollama circuit breaker so Stage 02 uses fast deterministic fallback without network calls
    ollama_helpers.trip_ollama_circuit_breaker(RuntimeError("offline"))

    # Async mode -> HTTP 202
    db.create_matter("internal", "MAT-20261225-010", entity="SpatialOps")
    db.update_state(
        "internal",
        {"matter_id": "MAT-20261225-010", "entity": "SpatialOps", "gates": {"03-m1": "APPROVED"}},
        create_if_missing=True,
        allow_quote_approval=True,
    )
    body_async = {"matter_id": "MAT-20261225-010", "async": True, "entity": "SpatialOps", "cad_archetype": "enclosure_box"}
    h_async = _FakeHandler("/api/stage02/generate", body_async)
    routes_stage02.handle_post_stage02(h_async, "/api/stage02/generate", body_async)
    assert h_async.status_code == 202
    assert h_async.payload["job_id"]
    assert len(h_async.payload["steps"]) == 4

    final = _wait_for_job_terminal(h_async.payload["job_id"])
    assert final["status"] == "succeeded"
    assert len(final["result"]["generated"]) >= 1
    assert any((data_dir / "matters" / "mat_20261225_010").glob("*Spec*.md")) or any(
        data_dir.rglob("*Spec*.md")
    )

    # Sync mode (async omitted) -> HTTP 200
    db.create_matter("internal", "MAT-20261225-011", entity="SpatialOps")
    db.update_state(
        "internal",
        {"matter_id": "MAT-20261225-011", "entity": "SpatialOps", "gates": {"03-m1": "APPROVED"}},
        create_if_missing=True,
        allow_quote_approval=True,
    )
    body_sync = {"matter_id": "MAT-20261225-011", "entity": "SpatialOps", "cad_archetype": "enclosure_box"}
    h_sync = _FakeHandler("/api/stage02/generate", body_sync)
    routes_stage02.handle_post_stage02(h_sync, "/api/stage02/generate", body_sync)
    assert h_sync.status_code == 200
    assert len(h_sync.payload["generated"]) >= 1
    ollama_helpers.reset_ollama_circuit_breaker()


def test_stage04_async_202_and_retry_from_failed_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    db.create_matter("internal", "MAT-20261225-040", entity="SpatialOps", isolated=False)
    db.update_state(
        "internal",
        {
            "matter_id": "MAT-20261225-040",
            "entity": "SpatialOps",
            "isolated": False,
            "gates": {"03-m1": "APPROVED", "02c": "PASS"},
        },
        create_if_missing=True,
        allow_quote_approval=True,
    )
    calls = {"drive": 0, "qdrant": 0}
    should_fail = {"drive": True}

    def fake_drive(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["drive"] += 1
        if should_fail["drive"]:
            raise RuntimeError("Drive transient timeout")
        return {"status": "synced", "file": "ok"}

    def fake_qdrant(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["qdrant"] += 1
        return {"status": "upserted", "collection": "spatialops_vault_nomic"}

    monkeypatch.setattr(integrations, "sync_drive_catalog", fake_drive)
    monkeypatch.setattr(integrations, "push_qdrant_768d", fake_qdrant)

    body = {"matter_id": "MAT-20261225-040", "entity": "SpatialOps", "isolated": False, "async": True}
    h = _FakeHandler("/api/stage04/commit", body)
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", body)
    assert h.status_code == 202
    job_id = h.payload["job_id"]

    failed = _wait_for_job_terminal(job_id)
    assert failed["status"] == "failed"
    assert calls == {"drive": 1, "qdrant": 0}

    should_fail["drive"] = False
    retried, err = jr.retry_job(job_id)
    assert err is None
    assert retried is not None
    succeeded = _wait_for_job_terminal(job_id)
    assert succeeded["status"] == "succeeded"
    assert calls == {"drive": 2, "qdrant": 1}


def test_stage05_rsi_async_does_not_hold_state_lock_across_cycles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    cycle_started = threading.Event()
    allow_cycle = threading.Event()
    gen_counter = {"n": 0}

    def fake_gen(**kwargs: Any) -> dict[str, Any]:
        gen_counter["n"] += 1
        if gen_counter["n"] == 1:
            cycle_started.set()
            allow_cycle.wait(timeout=2.0)
        return {
            "generation": gen_counter["n"],
            "score_before": 97.5,
            "score_after": 98.0 + gen_counter["n"] * 0.1,
            "applied_mutations": ["mut1"],
        }

    monkeypatch.setattr(rsi, "run_single_generation", fake_gen)

    db.create_matter("internal", "MAT-20261225-050", entity="SpatialOps")
    body = {"cycles": 2, "async": True, "matter_id": "MAT-20261225-050"}
    h = _FakeHandler("/api/rsi/run", body)
    routes_stage01.handle_post_stage01(h, "/api/rsi/run", body)
    assert h.status_code == 202
    job_id = h.payload["job_id"]

    assert cycle_started.wait(timeout=2.0)
    # STATE_LOCK must be free while RSI cycle executes
    acquired = routes_stage01.STATE_LOCK.acquire(timeout=0.5)
    assert acquired, "STATE_LOCK was held during RSI cycle execution"
    routes_stage01.STATE_LOCK.release()

    allow_cycle.set()
    final = _wait_for_job_terminal(job_id)
    assert final["status"] == "succeeded"
    assert len(final["result"]["runs"]) == 2


# ---------------------------------------------------------------------------
# 3. Truthful /api/health, Pending Queue Replay Firewall, Redacted Exports
# ---------------------------------------------------------------------------


def test_health_exposes_breakers_queues_and_fast_cached_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    (data_dir / "rsi_ledger.json").write_text(
        json.dumps({"generation": 2, "current_score": 95.0}), encoding="utf-8"
    )
    stage_sub = data_dir / "qdrant_stage" / "mat_20261225_060"
    stage_sub.mkdir(parents=True, exist_ok=True)
    (stage_sub / "vault_nomic_pending.json").write_text(
        json.dumps([{"doc_id": "d1", "chunk_index": 0, "text": "v1"}]),
        encoding="utf-8",
    )
    (stage_sub / "shared_gemini_pending.json").write_text(
        json.dumps([{"doc_id": "d2", "chunk_index": 0, "text": "s1"}]),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        ollama_helpers,
        "get_ollama_gen_breaker_state",
        lambda: {
            "circuit_open": True,
            "cooldown_remaining_s": 42.5,
            "model": "qwen2.5:3b-instruct",
            "cached_models_count": 1,
            "tags_cache_age_s": 1.0,
        },
    )
    monkeypatch.setattr(
        integrations,
        "get_embed_breaker_state",
        lambda: {
            "ollama_embed": {"circuit_open": False, "cooldown_remaining_s": 0.0, "model": "nomic-embed-text"},
            "gemini_embed": {
                "circuit_open": True,
                "cooldown_remaining_s": 18.0,
                "model": "models/gemini-embedding-001",
                "configured": True,
            },
        },
    )

    # Warm cache once
    hd.get_health_telemetry(refresh_sync=False)

    t0 = time.monotonic()
    h = _FakeHandler("/api/health")
    routes_get.handle_get(h)
    elapsed_ms = (time.monotonic() - t0) * 1000.0

    assert h.status_code == 200
    assert elapsed_ms < 100.0, f"Cached /api/health took {elapsed_ms:.1f}ms (expected <100ms)"
    assert h.payload["status"] == "ok"
    assert h.payload["dependencies_status"] == "degraded"
    assert h.payload["dependencies"]["ollama_generate"]["cooldown_remaining_s"] == 42.5
    assert h.payload["dependencies"]["gemini_embed"]["cooldown_remaining_s"] == 18.0
    pq = h.payload["dependencies"]["pending_queues"]
    assert pq["vault_nomic_pending"] == 1
    assert pq["shared_gemini_pending"] == 1
    assert pq["total_pending"] == 2
    expected_top_keys = {
        "status",
        "service",
        "storage",
        "object_storage",
        "db_status",
        "db_ok",
        "rsi_generation",
        "fitness_score",
        "dependencies_status",
        "degraded_reasons",
        "dependencies",
        "active_jobs",
    }
    assert expected_top_keys.issubset(set(h.payload.keys()))


def test_pending_queue_scan_closes_handles_caches_and_invalidates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    hd.reset_health_probe_cache()
    db.create_matter("internal", "MAT-20261225-091", entity="SpatialOps", isolated=False)

    stage_sub = data_dir / "qdrant_stage" / "mat_20261225_091"
    stage_sub.mkdir(parents=True, exist_ok=True)
    v_file = stage_sub / "vault_nomic_pending.json"
    s_file = stage_sub / "shared_gemini_pending.json"
    v_file.write_text(json.dumps([{"doc_id": "d1", "chunk_index": 0, "text": "v1"}]), encoding="utf-8")
    s_file.write_text(json.dumps([{"doc_id": "d2", "chunk_index": 0, "text": "s1"}]), encoding="utf-8")

    # 1. Zero ResourceWarning warnings on scan_pending_vector_queues()
    load_calls = 0
    orig_json_load = json.load

    def spy_json_load(*args: Any, **kwargs: Any) -> Any:
        nonlocal load_calls
        load_calls += 1
        return orig_json_load(*args, **kwargs)

    monkeypatch.setattr(json, "load", spy_json_load)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        first = hd.scan_pending_vector_queues()
        second = hd.scan_pending_vector_queues()
        gc.collect()

    resource_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
    assert resource_warnings == [], f"Unexpected ResourceWarnings: {resource_warnings}"
    assert first == second
    assert first["total_pending"] == 2
    # Cache hit on second poll must not re-parse JSON files
    assert load_calls == 2

    # 2. Returned dict must be a deep copy so caller mutations do not pollute cache
    second["total_pending"] = 999
    second["matters"].append({"slug": "fake", "vault_nomic_pending": 9, "shared_gemini_pending": 0})
    third = hd.scan_pending_vector_queues()
    assert third["total_pending"] == 2
    assert len(third["matters"]) == 1
    assert load_calls == 2

    # 3. In-place modification of an existing queue file invalidates the cache immediately
    v_file.write_text(
        json.dumps(
            [
                {"doc_id": "d1", "chunk_index": 0, "text": "v1"},
                {"doc_id": "d1", "chunk_index": 1, "text": "v2-updated"},
            ]
        ),
        encoding="utf-8",
    )
    after_edit = hd.scan_pending_vector_queues()
    assert after_edit["vault_nomic_pending"] == 2
    assert after_edit["total_pending"] == 3
    assert load_calls == 4

    # 4. get_health_telemetry(refresh_sync=True) bypasses queue cache
    monkeypatch.setattr(hd, "_run_all_probes", lambda: {})
    hd.get_health_telemetry(refresh_sync=True)
    assert load_calls == 6

    # 5. replay_pending_queues() emits zero ResourceWarnings and invalidates cache
    monkeypatch.setattr(
        integrations,
        "embed_ollama_batch",
        lambda texts: [([0.1] * 768, "ollama") for _ in texts],
    )
    monkeypatch.setattr(
        integrations,
        "embed_gemini_batch",
        lambda texts: [([0.1] * 768, integrations.SHARED_REQUIRED_EMBED_MODEL) for _ in texts],
    )
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)

    with warnings.catch_warnings(record=True) as replay_caught:
        warnings.simplefilter("always", ResourceWarning)
        replay_res = hd.replay_pending_queues()
        gc.collect()

    replay_rw = [w for w in replay_caught if issubclass(w.category, ResourceWarning)]
    assert replay_rw == [], f"Unexpected replay ResourceWarnings: {replay_rw}"
    assert replay_res["replayed_vault"] == 2
    assert replay_res["replayed_shared"] == 1

    after_replay = hd.scan_pending_vector_queues()
    assert after_replay["total_pending"] == 0
    assert after_replay["matters"] == []


def test_replay_pending_enforces_client_isolated_firewall(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    # Seed one isolated matter and one internal matter in DB
    db.create_matter("internal", "MAT-20261225-081", entity="SpatialOps", isolated=True)
    db.create_matter("internal", "MAT-20261225-082", entity="SpatialOps", isolated=False)

    # Stage shared_gemini_pending.json for BOTH matters — isolated one MUST be blocked!
    iso_dir = data_dir / "qdrant_stage" / "mat_20261225_081"
    int_dir = data_dir / "qdrant_stage" / "mat_20261225_082"
    iso_dir.mkdir(parents=True, exist_ok=True)
    int_dir.mkdir(parents=True, exist_ok=True)

    (iso_dir / "shared_gemini_pending.json").write_text(
        json.dumps([{"doc_id": "iso_doc", "chunk_index": 0, "text": "Top secret client data"}]),
        encoding="utf-8",
    )
    (int_dir / "shared_gemini_pending.json").write_text(
        json.dumps([{"doc_id": "int_doc", "chunk_index": 0, "text": "Internal reference template"}]),
        encoding="utf-8",
    )

    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")
    upserted_texts: list[str] = []

    monkeypatch.setattr(
        integrations,
        "embed_gemini_batch",
        lambda texts: [([0.1] * 768, integrations.SHARED_REQUIRED_EMBED_MODEL) for _ in texts],
    )
    monkeypatch.setattr(integrations, "_ensure_qdrant_collection", lambda *a, **kw: True)

    def fake_qdrant_put(qdrant_url: str, qdrant_key: str, col: str, pts: list[dict[str, Any]]) -> None:
        for pt in pts:
            upserted_texts.append(str(pt.get("payload", {}).get("text", "")))

    monkeypatch.setattr(integrations, "_qdrant_put", fake_qdrant_put)

    result = hd.replay_pending_queues()
    assert "Internal reference template" in upserted_texts
    assert "Top secret client data" not in upserted_texts
    assert "mat_20261225_081" in result["blocked_isolated_matters"]
    assert result["replayed_shared"] == 1


def test_diagnostics_export_and_jsonl_events_are_redacted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    db.create_matter("internal", "MAT-20261225-070", entity="SpatialOps")
    db.update_state(
        "internal",
        {
            "matter_id": "MAT-20261225-070",
            "entity": "SpatialOps",
            "event": "Contact alice@example.com or 555-123-4567 with Bearer sk-secret-token-1234567890 api_key=AIzaSySuperSecretKey123456789",
        },
        create_if_missing=True,
    )

    # 1. GET /api/diagnostics/export
    h_exp = _FakeHandler("/api/diagnostics/export")
    routes_get.handle_get(h_exp)
    assert h_exp.status_code == 200
    dumped = h_exp.raw_body.decode("utf-8") if h_exp.raw_body else json.dumps(h_exp.payload)
    assert "AIzaSySuperSecretKey123456789" not in dumped
    assert "sk-secret-token-1234567890" not in dumped
    assert "alice@example.com" not in dumped
    assert "555-123-4567" not in dumped
    assert "[REDACTED" in dumped

    # 2. GET /api/events?format=jsonl
    h_jsonl = _FakeHandler("/api/events?format=jsonl")
    routes_get.handle_get(h_jsonl)
    assert h_jsonl.status_code == 200
    assert "ndjson" in h_jsonl.raw_headers.get("content-type", "")
    text = h_jsonl.raw_body.decode("utf-8")
    assert "alice@example.com" not in text
    assert "sk-secret-token-1234567890" not in text
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    assert len(lines) >= 1
    parsed = json.loads(lines[0])
    assert "msg" in parsed and "matter_id" in parsed


# ---------------------------------------------------------------------------
# 4. Frontend Node DOM Tests: JobRunner timeline, Health Badges, Diagnostics Drawer
# ---------------------------------------------------------------------------


def _run_node_json(script: str) -> dict[str, Any]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")
    res = subprocess.run([node_bin], input=script, capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_frontend_job_runner_health_badges_and_diagnostics_drawer() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    stage02c_html = (
        REPO_ROOT
        / "stitch_spatialops_flightdeck_dashboard"
        / "stage_02c_pre_compile_qa_colab_status"
        / "code.html"
    ).read_text(encoding="utf-8")

    # Verify Stage 02c HTML no longer hardcodes green Connected / HEARTBEAT: 12ms
    assert "T4 GPU · Connected" not in stage02c_html
    assert "HEARTBEAT: 12ms" not in stage02c_html
    assert 'id="colab-runtime-status"' in stage02c_html
    assert 'id="colab-runtime-heartbeat"' in stage02c_html

    script = f"""
function makeEl(tag, id) {{
  const el = {{
    tagName: String(tag || 'DIV').toUpperCase(),
    id: id || '',
    className: '',
    textContent: '',
    innerHTML: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attrs: {{}},
    children: [],
    listeners: {{}},
    classList: {{
      _set: new Set(),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); el.className = Array.from(this._set).join(' '); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); el.className = Array.from(this._set).join(' '); }},
      contains(c) {{ return this._set.has(c); }},
      toggle(c, f) {{ if (f === undefined ? !this._set.has(c) : f) this._set.add(c); else this._set.delete(c); el.className = Array.from(this._set).join(' '); }}
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] || null; }},
    addEventListener(ev, fn) {{ (this.listeners[ev] = this.listeners[ev] || []).push(fn); }},
    click() {{ (this.listeners.click || []).forEach(fn => fn({{ target: this, preventDefault() {{}}, stopPropagation() {{}} }})); }},
    focus() {{}},
    remove() {{}},
    appendChild(child) {{ this.children.push(child); return child; }},
    querySelector(sel) {{
      if (sel.startsWith('#')) {{
        const targetId = sel.slice(1);
        const found = findById(this, targetId);
        if (found) return found;
      }}
      if (sel === '[data-fd-job-cancel]') return this._cancelBtn || null;
      if (sel === '[data-fd-job-retry]') return this._retryBtn || null;
      return null;
    }},
    querySelectorAll() {{ return []; }},
    closest() {{ return null; }}
  }};
  return el;
}}

const byId = new Map();
function register(el) {{ if (el.id) byId.set(el.id, el); return el; }}
function findById(root, id) {{
  if (root.id === id) return root;
  for (const c of (root.children || [])) {{
    const f = findById(c, id);
    if (f) return f;
  }}
  return null;
}}

const beaconDot = register(makeEl('span', 'fd-health-beacon-dot'));
const healthPill = register(makeEl('button', 'fd-health-pill-btn'));
const colabCard = register(makeEl('div', 'colab-runtime-card'));
const colabIcon = register(makeEl('span', 'colab-runtime-icon'));
const colabStatus = register(makeEl('span', 'colab-runtime-status'));
const colabHeartbeat = register(makeEl('span', 'colab-runtime-heartbeat'));
const bodyEl = makeEl('body', '');

const store = new Map();
global.window = {{
  location: {{ pathname: '/stage_02c_pre_compile_qa_colab_status/code.html', hash: '' }},
  localStorage: {{
    getItem: k => store.has(k) ? store.get(k) : null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: k => store.delete(k)
  }},
  addEventListener() {{}},
  setTimeout,
  clearTimeout
}};
global.document = {{
  body: bodyEl,
  hidden: false,
  activeElement: healthPill,
  createElement: tag => makeEl(tag, ''),
  getElementById: id => byId.get(id) || findById(bodyEl, id) || null,
  querySelector: sel => sel.startsWith('#') ? (byId.get(sel.slice(1)) || null) : null,
  querySelectorAll: () => [],
  addEventListener() {{}}
}};

const fetchLog = [];
let jobPollCount = 0;
global.fetch = async (url, opts) => {{
  const method = (opts && opts.method) || 'GET';
  fetchLog.push(method + ' ' + url);
  if (url === '/api/stage02/generate' && method === 'POST') {{
    return {{
      ok: true,
      status: 202,
      text: async () => JSON.stringify({{
        job_id: 'job-test-1',
        status: 'running',
        steps: [
          {{ id: 'spec', label: 'Spec', status: 'running' }},
          {{ id: 'bom', label: 'BOM', status: 'queued' }}
        ]
      }})
    }};
  }}
  if (url === '/api/jobs/job-test-1' && method === 'GET') {{
    jobPollCount += 1;
    const status = jobPollCount >= 2 ? 'succeeded' : 'running';
    return {{
      ok: true,
      status: 200,
      text: async () => JSON.stringify({{
        job_id: 'job-test-1',
        status,
        steps: [
          {{ id: 'spec', label: 'Spec', status: 'succeeded' }},
          {{ id: 'bom', label: 'BOM', status: status === 'succeeded' ? 'succeeded' : 'running' }}
        ],
        result: status === 'succeeded' ? {{ status: 'generated' }} : null
      }})
    }};
  }}
  if (url.startsWith('/api/health')) {{
    return {{
      ok: true,
      status: 200,
      text: async () => JSON.stringify({{
        status: 'ok',
        dependencies_status: 'degraded',
        checked_at: '2026-12-25T23:00:00Z',
        dependencies: {{
          n8n: {{ status: 'offline', detail: 'Connection refused' }},
          colab: {{ status: 'degraded', gpu: 'T4 GPU', latency_ms: 420 }},
          ollama_generate: {{ status: 'degraded', cooldown_remaining_s: 30 }},
          ollama_embed: {{ status: 'ok', cooldown_remaining_s: 0 }},
          gemini_embed: {{ status: 'ok', cooldown_remaining_s: 0 }}
        }},
        pending_queues: {{
          total_pending: 3,
          vault_nomic: {{ pending_count: 1 }},
          shared_gemini: {{ pending_count: 2 }}
        }}
      }})
    }};
  }}
  return {{ ok: true, status: 200, text: async () => '{{}}' }};
}};

{core_js}
{shell_js}

(async () => {{
  // 1. Apply degraded health telemetry and verify truthful badges
  applyHealthTelemetryToUI({{
    status: 'ok',
    dependencies_status: 'degraded',
    degraded_reasons: ['n8n unreachable'],
    dependencies: {{
      n8n: {{ status: 'offline', detail: 'Refused' }},
      colab: {{ status: 'degraded', gpu: 'T4 GPU', latency_ms: 420 }}
    }}
  }});
  const beaconClass = beaconDot.className;
  const colabStatusText = colabStatus.textContent;
  const colabHbText = colabHeartbeat.textContent;
  const pillAriaLabel = healthPill.getAttribute('aria-label');
  const pillAriaDescribedBy = healthPill.getAttribute('aria-describedby');
  const pillTitle = healthPill.title || '';
  const pillDescEl = document.getElementById('fd-health-pill-desc');
  const pillDescText = pillDescEl ? pillDescEl.textContent : '';

  // 2. Run async job and verify polling to succeeded + duplicate-click lock
  const btn = makeEl('button', 'gen-btn');
  const host = makeEl('div', 'timeline-host');
  let onSuccessResult = null;
  const p1 = runAsyncStageJob({{
    stageKey: '02',
    url: '/api/stage02/generate',
    body: {{ matter_id: 'MAT-20261225-099' }},
    triggerBtn: btn,
    mountAnchor: host,
    mountPosition: 'append',
    pollMs: 10,
    onSuccess: (r) => {{ onSuccessResult = r; }}
  }});
  // Second concurrent call on same stage should be ignored while active
  const p2 = runAsyncStageJob({{
    stageKey: '02',
    url: '/api/stage02/generate',
    body: {{ matter_id: 'MAT-20261225-099' }},
    triggerBtn: btn,
    mountAnchor: host,
    mountPosition: 'append',
    pollMs: 10
  }});
  await Promise.all([p1, p2]);
  await new Promise(r => setTimeout(r, 80));

  // 3. Open System Diagnostics drawer
  openSystemDiagnosticsDrawer(healthPill);
  await new Promise(r => setTimeout(r, 20));
  const drawerExists = Boolean(document.getElementById('fd-diagnostics-backdrop'));

  console.log(JSON.stringify({{
    beaconClass,
    colabStatusText,
    colabHbText,
    pillAriaLabel,
    pillAriaDescribedBy,
    pillTitle,
    pillDescText,
    onSuccessResult,
    postCount: fetchLog.filter(x => x === 'POST /api/stage02/generate').length,
    pollCount: jobPollCount,
    drawerExists
  }}));
}})();
"""
    out = _run_node_json(script)
    assert "fd-dot-offline" in out["beaconClass"] or "fd-dot-degraded" in out["beaconClass"]
    assert "Degraded" in out["colabStatusText"]
    assert "DEGRADED" in out["colabHbText"] or "420ms" in out["colabHbText"]
    assert out["pillAriaLabel"] is None
    assert out["pillAriaDescribedBy"] == "fd-health-pill-desc"
    assert "System Diagnostics (OFFLINE: n8n unreachable)" in out["pillTitle"]
    assert out["pillDescText"] == out["pillTitle"]
    assert out["onSuccessResult"] == {"status": "generated"}
    assert out["postCount"] == 1
    assert out["pollCount"] >= 2
    assert out["drawerExists"] is True


def test_frontend_health_pill_wires_via_data_attribute_when_label_is_scrubbed() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")

    script = f"""
function makeEl(tag, id) {{
  const el = {{
    tagName: String(tag || 'DIV').toUpperCase(),
    id: id || '',
    className: '',
    textContent: '',
    innerHTML: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attrs: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    classList: {{
      _set: new Set(),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); el.className = Array.from(this._set).join(' '); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); el.className = Array.from(this._set).join(' '); }},
      contains(c) {{ return this._set.has(c); }},
      toggle(c, f) {{ if (f === undefined ? !this._set.has(c) : f) this._set.add(c); else this._set.delete(c); el.className = Array.from(this._set).join(' '); }}
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }},
    hasAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k); }},
    removeAttribute(k) {{ delete this.attrs[k]; }},
    addEventListener(ev, fn) {{ (this.listeners[ev] = this.listeners[ev] || []).push(fn); }},
    click() {{ (this.listeners.click || []).forEach(fn => fn({{ target: this, preventDefault() {{}}, stopPropagation() {{}} }})); }},
    focus() {{}},
    remove() {{}},
    appendChild(child) {{ child.parentElement = this; this.children.push(child); return child; }},
    insertBefore(newChild, refChild) {{
      newChild.parentElement = this;
      const idx = this.children.indexOf(refChild);
      if (idx === -1) this.children.push(newChild);
      else this.children.splice(idx, 0, newChild);
      return newChild;
    }},
    querySelector(sel) {{
      if (sel.startsWith('#')) {{
        return findById(this, sel.slice(1));
      }}
      if (sel === '.fd-live-dot') {{
        return findAll(this, n => (n.className || '').split(/\\s+/).includes('fd-live-dot'))[0] || null;
      }}
      return null;
    }},
    querySelectorAll(sel) {{
      if (sel === 'span') return findAll(this, n => n.tagName === 'SPAN');
      return [];
    }},
    closest(sel) {{
      let cur = this;
      while (cur) {{
        if (sel === 'button#fd-health-pill-btn' && cur.tagName === 'BUTTON' && cur.id === 'fd-health-pill-btn') return cur;
        cur = cur.parentElement;
      }}
      return null;
    }}
  }};
  return el;
}}

function findById(root, id) {{
  if (root.id === id) return root;
  for (const c of (root.children || [])) {{
    const f = findById(c, id);
    if (f) return f;
  }}
  return null;
}}

function findAll(root, pred, out = []) {{
  for (const c of (root.children || [])) {{
    if (pred(c)) out.push(c);
    findAll(c, pred, out);
  }}
  return out;
}}

const bodyEl = makeEl('body', '');
const headerEl = makeEl('header', '');
const pillBtn = makeEl('button', 'fd-health-pill-btn');
pillBtn.setAttribute('type', 'button');
pillBtn.setAttribute('aria-haspopup', 'dialog');
const innerWrap = makeEl('span', '');
const labelSpan = makeEl('span', '');
labelSpan.setAttribute('data-fd-health-label', 'true');
labelSpan.textContent = 'Automation / n8n';
const queueSpan = makeEl('span', '');
queueSpan.textContent = '0 QUEUED';
innerWrap.appendChild(labelSpan);
innerWrap.appendChild(queueSpan);
pillBtn.appendChild(innerWrap);
headerEl.appendChild(pillBtn);
bodyEl.appendChild(headerEl);

const store = new Map();
global.window = {{
  location: {{ pathname: '/pipeline.html', hash: '' }},
  localStorage: {{
    getItem: k => store.has(k) ? store.get(k) : null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: k => store.delete(k)
  }},
  addEventListener() {{}},
  setTimeout,
  clearTimeout
}};
global.document = {{
  body: bodyEl,
  hidden: false,
  activeElement: pillBtn,
  createElement: tag => makeEl(tag, ''),
  getElementById: id => findById(bodyEl, id),
  querySelector: sel => sel === 'header' ? headerEl : (sel.startsWith('#') ? findById(bodyEl, sel.slice(1)) : null),
  querySelectorAll: sel => sel === 'span' ? findAll(bodyEl, n => n.tagName === 'SPAN') : [],
  addEventListener() {{}}
}};
global.fetch = async (url) => {{
  if (url.startsWith('/api/health')) {{
    return {{
      ok: true,
      status: 200,
      text: async () => JSON.stringify({{
        status: 'ok',
        dependencies_status: 'healthy',
        dependencies: {{ n8n: {{ status: 'ok' }}, colab: {{ status: 'ok' }} }},
        pending_queues: {{ total_pending: 0 }}
      }})
    }};
  }}
  return {{ ok: true, status: 200, text: async () => '{{}}' }};
}};

{core_js}
{shell_js}

(async () => {{
  hydrateDynamicMatterDOM({{ matter_id: 'MAT-20261231-001', webhookQueueCount: 2, isolated: true }});
  const wiredBeforeClick = pillBtn.dataset.fdHealthWired || '';
  const ariaDescribedBy = pillBtn.getAttribute('aria-describedby');
  const ariaLabel = pillBtn.getAttribute('aria-label');
  const beaconDot = document.getElementById('fd-health-beacon-dot');
  const beaconBeforeLabel = Boolean(beaconDot && innerWrap.children[0] === beaconDot && innerWrap.children[1] === labelSpan);
  pillBtn.click();
  await new Promise(r => setTimeout(r, 20));
  const drawerOpened = Boolean(document.getElementById('fd-diagnostics-backdrop'));

  console.log(JSON.stringify({{
    labelText: labelSpan.textContent,
    queueText: queueSpan.textContent,
    wiredBeforeClick,
    ariaDescribedBy,
    ariaLabel,
    beaconExists: Boolean(beaconDot),
    beaconBeforeLabel,
    drawerOpened
  }}));
}})();
"""
    out = _run_node_json(script)
    assert out["labelText"] == "Automation / n8n"
    assert out["queueText"] == "2 QUEUED"
    assert out["wiredBeforeClick"] == "true"
    assert out["ariaDescribedBy"] == "fd-health-pill-desc"
    assert out["ariaLabel"] is None
    assert out["beaconExists"] is True
    assert out["beaconBeforeLabel"] is True
    assert out["drawerOpened"] is True


# ---------------------------------------------------------------------------
# 5. Zero Trust Gates: Diagnostics Admin Gate, Tenant-Scoped Jobs, Replay Hardening
# ---------------------------------------------------------------------------


def _make_post_handler(
    path: str,
    body: dict[str, Any],
    principal: db.AuthPrincipal,
    extra_headers: dict[str, str] | None = None,
) -> Any:
    import io
    import app as backend_app

    raw = json.dumps(body).encode("utf-8")
    headers: dict[str, str] = {"Content-Length": str(len(raw))}
    if principal.tenant_id:
        headers["X-Tenant-Id"] = principal.tenant_id
    if extra_headers:
        headers.update(extra_headers)

    class _PostHarness(backend_app.FlightDeckAPIHandler):
        def __init__(self) -> None:
            self.path = path
            self.headers = headers  # type: ignore[assignment]
            self.rfile = io.BytesIO(raw)
            self.principal = principal
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload

    return _PostHarness()


def test_diagnostics_export_and_replay_require_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app as backend_app

    _init_temp_db(monkeypatch, tmp_path)

    for role in (db.ROLE_TENANT_OPERATOR, db.ROLE_TENANT_VIEWER):
        principal = db.AuthPrincipal(
            user_id=f"user-{role}",
            tenant_id="tenant-alpha",
            role=role,
            allowed_avenues=("it_whitelabel",),
            auth_method="tenant_api_key",
        )
        # GET /api/diagnostics/export -> 403 FORBIDDEN_ADMIN_ONLY
        h_get = _FakeHandler("/api/diagnostics/export")
        h_get.headers = {"X-Tenant-Id": "tenant-alpha"}
        h_get.principal = principal  # type: ignore[attr-defined]
        routes_get.handle_get(h_get)
        assert h_get.status_code == 403
        assert h_get.payload["error"] == "FORBIDDEN_ADMIN_ONLY"

        # POST /api/diagnostics/replay-pending -> 403 FORBIDDEN_ADMIN_ONLY
        monkeypatch.setattr(
            backend_app,
            "check_request_auth",
            lambda _hdrs, _path="", _p=principal: db.AuthResult(True, 200, {}, principal=_p),
        )
        h_post = _make_post_handler("/api/diagnostics/replay-pending", {}, principal)
        h_post.do_POST()
        assert h_post.status_code == 403
        assert h_post.payload["error"] == "FORBIDDEN_ADMIN_ONLY"

    # internal_admin succeeds on both routes
    admin = db.AuthPrincipal(
        user_id="admin-1",
        tenant_id=db.INTERNAL_TENANT_ID,
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=db.ALL_AVENUES,
        auth_method="cf_access_jwt",
    )
    h_admin_get = _FakeHandler("/api/diagnostics/export")
    h_admin_get.principal = admin  # type: ignore[attr-defined]
    routes_get.handle_get(h_admin_get)
    assert h_admin_get.status_code == 200

    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=admin),
    )
    h_admin_post = _make_post_handler("/api/diagnostics/replay-pending", {}, admin)
    h_admin_post.do_POST()
    assert h_admin_post.status_code == 200
    assert "replayed_shared" in h_admin_post.payload


def test_jobs_tenant_scoping_viewer_blocking_and_admin_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app as backend_app

    _init_temp_db(monkeypatch, tmp_path)

    fail_flag = {"a": True, "b": True}
    hold_b = threading.Event()
    started_b = threading.Event()

    def step_fail_a(_ctx: jr.JobContext) -> dict[str, Any]:
        if fail_flag["a"]:
            raise RuntimeError("boom-a")
        return {"ok": "a"}

    def step_hold_b(_ctx: jr.JobContext) -> dict[str, Any]:
        started_b.set()
        hold_b.wait(timeout=5.0)
        if fail_flag["b"]:
            raise RuntimeError("boom-b")
        return {"ok": "b"}

    job_a = jr.start_job(
        matter_id="MAT-20261226-001",
        stage="02",
        steps=[("s1", "Step A", step_fail_a)],
        tenant_id="tenant-alpha",
    )
    job_b = jr.start_job(
        matter_id="MAT-20261226-002",
        stage="02",
        steps=[("s1", "Step B", step_hold_b)],
        tenant_id="tenant-beta",
    )
    with db.tenant_scope("tenant-alpha"):
        assert _wait_for_job_terminal(job_a["job_id"], expected_status="failed")["status"] == "failed"
    assert started_b.wait(timeout=5.0)

    op_alpha = db.AuthPrincipal(
        user_id="op-a",
        tenant_id="tenant-alpha",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="tenant_api_key",
    )
    viewer_alpha = db.AuthPrincipal(
        user_id="vw-a",
        tenant_id="tenant-alpha",
        role=db.ROLE_TENANT_VIEWER,
        allowed_avenues=("it_whitelabel",),
        auth_method="tenant_api_key",
    )
    admin = db.AuthPrincipal(
        user_id="admin-1",
        tenant_id=db.INTERNAL_TENANT_ID,
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=db.ALL_AVENUES,
        auth_method="cf_access_jwt",
    )

    # 1. tenant-alpha GET /api/jobs sees only job_a
    h_list = _FakeHandler("/api/jobs")
    h_list.headers = {"X-Tenant-Id": "tenant-alpha"}
    h_list.principal = op_alpha  # type: ignore[attr-defined]
    routes_get.handle_get(h_list)
    assert h_list.status_code == 200
    assert [j["job_id"] for j in h_list.payload["jobs"]] == [job_a["job_id"]]

    # 2. tenant-alpha GET /api/jobs/<job_a> -> 200, GET /api/jobs/<job_b> -> 404
    h_own = _FakeHandler(f"/api/jobs/{job_a['job_id']}")
    h_own.headers = {"X-Tenant-Id": "tenant-alpha"}
    h_own.principal = op_alpha  # type: ignore[attr-defined]
    routes_get.handle_get(h_own)
    assert h_own.status_code == 200
    assert h_own.payload["job_id"] == job_a["job_id"]

    h_foreign = _FakeHandler(f"/api/jobs/{job_b['job_id']}")
    h_foreign.headers = {"X-Tenant-Id": "tenant-alpha"}
    h_foreign.principal = op_alpha  # type: ignore[attr-defined]
    routes_get.handle_get(h_foreign)
    assert h_foreign.status_code == 404
    assert h_foreign.payload["error"] == "job_not_found"

    # 3. tenant-alpha operator POST cancel/retry on tenant-beta's job -> 404
    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=op_alpha),
    )
    h_cancel_foreign = _make_post_handler(f"/api/jobs/{job_b['job_id']}/cancel", {}, op_alpha)
    h_cancel_foreign.do_POST()
    assert h_cancel_foreign.status_code == 404
    assert h_cancel_foreign.payload["error"] == "job_not_found"

    h_retry_foreign = _make_post_handler(f"/api/jobs/{job_b['job_id']}/retry", {}, op_alpha)
    h_retry_foreign.do_POST()
    assert h_retry_foreign.status_code == 404
    assert h_retry_foreign.payload["error"] == "job_not_found"

    # 4. tenant_viewer POST cancel/retry on own job -> 403 FORBIDDEN_READ_ONLY
    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=viewer_alpha),
    )
    for act in ("cancel", "retry"):
        h_vw = _make_post_handler(f"/api/jobs/{job_a['job_id']}/{act}", {}, viewer_alpha)
        h_vw.do_POST()
        assert h_vw.status_code == 403
        assert h_vw.payload["error"] == "FORBIDDEN_READ_ONLY"

    # 5. tenant-alpha operator can retry its own failed job -> 202
    with db.tenant_scope("tenant-alpha"):
        _wait_for_job_terminal(job_a["job_id"], expected_status="failed")
    fail_flag["a"] = False
    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=op_alpha),
    )
    h_retry_own = _make_post_handler(f"/api/jobs/{job_a['job_id']}/retry", {}, op_alpha)
    h_retry_own.do_POST()
    assert h_retry_own.status_code == 202, (
        f"Expected 202 on retry, got {h_retry_own.status_code}: {h_retry_own.payload}"
    )
    with db.tenant_scope("tenant-alpha"):
        assert _wait_for_job_terminal(job_a["job_id"], expected_status="succeeded")["status"] == "succeeded"

    # 6. internal_admin lists across tenants with ?all_tenants=1, filters by explicit ?tenant_id=, and cancels job_b
    h_admin_all = _FakeHandler("/api/jobs?all_tenants=1")
    h_admin_all.principal = admin  # type: ignore[attr-defined]
    routes_get.handle_get(h_admin_all)
    assert h_admin_all.status_code == 200
    assert {j["job_id"] for j in h_admin_all.payload["jobs"]} == {job_a["job_id"], job_b["job_id"]}

    h_admin_filtered = _FakeHandler("/api/jobs?tenant_id=tenant-beta")
    h_admin_filtered.principal = admin  # type: ignore[attr-defined]
    routes_get.handle_get(h_admin_filtered)
    assert h_admin_filtered.status_code == 200
    assert [j["job_id"] for j in h_admin_filtered.payload["jobs"]] == [job_b["job_id"]]

    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=admin),
    )
    h_admin_cancel = _make_post_handler(f"/api/jobs/{job_b['job_id']}/cancel", {}, admin)
    h_admin_cancel.do_POST()
    assert h_admin_cancel.status_code == 200
    assert h_admin_cancel.payload["status"] == "canceled"
    hold_b.set()
    with db.tenant_scope("tenant-beta"):
        _wait_for_job_terminal(job_b["job_id"], expected_status="canceled")


def test_replay_pending_nested_staging_and_pre_embedding_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import doc_helpers

    data_dir = _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")

    # 1. Eligible non-isolated matter under tenant-nested path qdrant_stage/<tenant_id>/<slug>/
    db.create_matter("tenant-ops", "MAT-20261226-101", entity="SpatialOps", isolated=False)
    # 2. Non-isolated matter whose catalog manifest opts out via qdrant_768d_indexing=False
    db.create_matter("tenant-ops", "MAT-20261226-102", entity="SpatialOps", isolated=False)
    doc_helpers.put_matter_bytes(
        "MAT-20261226-102",
        "MAT-20261226-102_catalog_manifest.json",
        json.dumps(
            {
                "matter_id": "MAT-20261226-102",
                "isolated": False,
                "qdrant_768d_indexing": False,
                "qdrant_firewall": "BLOCKED",
            }
        ).encode("utf-8"),
        tenant_id="tenant-ops",
    )
    # 3. Non-isolated matter with mixed shared_gemini_pending items containing it_whitelabel & unknown entity
    db.create_matter("tenant-ops", "MAT-20261226-103", entity="SpatialOps", isolated=False)
    # 4. FieldIT white-label matter with Tier 1 vault_nomic_pending.json
    db.create_matter("tenant-msp", "MAT-20261226-104", entity="FieldIT-WhiteLabel", isolated=True)

    stage_ok = data_dir / "qdrant_stage" / "tenant-ops" / "mat_20261226_101"
    stage_optout = data_dir / "qdrant_stage" / "tenant-ops" / "mat_20261226_102"
    stage_wl_item = data_dir / "qdrant_stage" / "tenant-ops" / "mat_20261226_103"
    stage_msp = data_dir / "qdrant_stage" / "tenant-msp" / "mat_20261226_104"
    for d in (stage_ok, stage_optout, stage_wl_item, stage_msp):
        d.mkdir(parents=True, exist_ok=True)

    (stage_ok / "shared_gemini_pending.json").write_text(
        json.dumps(
            [{"doc_id": "ok1", "chunk_index": 0, "entity": "SpatialOps", "text": "Eligible internal chunk"}]
        ),
        encoding="utf-8",
    )
    (stage_ok / "vault_nomic_pending.json").write_text(
        json.dumps(
            [{"doc_id": "okv1", "chunk_index": 0, "entity": "SpatialOps", "text": "Internal vault chunk"}]
        ),
        encoding="utf-8",
    )
    (stage_optout / "shared_gemini_pending.json").write_text(
        json.dumps(
            [{"doc_id": "opt1", "chunk_index": 0, "entity": "SpatialOps", "text": "Opted out chunk"}]
        ),
        encoding="utf-8",
    )
    (stage_wl_item / "shared_gemini_pending.json").write_text(
        json.dumps(
            [
                {"doc_id": "wl1", "chunk_index": 0, "entity": "FieldIT-WhiteLabel", "text": "MSP secret chunk"},
                {"doc_id": "unk1", "chunk_index": 1, "entity": "UnknownBrandXYZ", "text": "Unknown entity chunk"},
                {"doc_id": "iso1", "chunk_index": 2, "entity": "SpatialOps", "qdrant_768d_indexing": False, "text": "Item opt-out chunk"},
            ]
        ),
        encoding="utf-8",
    )
    (stage_msp / "vault_nomic_pending.json").write_text(
        json.dumps(
            [
                {
                    "doc_id": "msp1",
                    "chunk_index": 0,
                    "entity": "it_whitelabel",
                    "tenant_id": "tenant-msp",
                    "matter_id": "MAT-20261226-104",
                    "text": "MSP private local ollama chunk",
                }
            ]
        ),
        encoding="utf-8",
    )

    gemini_embedded_texts: list[str] = []
    qdrant_puts: list[tuple[str, list[dict[str, Any]]]] = []

    def fake_gemini(texts: list[str]) -> list[tuple[list[float], str]]:
        gemini_embedded_texts.extend(texts)
        return [([0.2] * 768, integrations.SHARED_REQUIRED_EMBED_MODEL) for _ in texts]

    def fake_ollama(texts: list[str]) -> list[tuple[list[float], str]]:
        return [([0.3] * 768, "ollama") for _ in texts]

    def fake_qdrant_put(_url: str, _key: str, col: str, pts: list[dict[str, Any]]) -> None:
        qdrant_puts.append((col, pts))

    monkeypatch.setattr(integrations, "embed_gemini_batch", fake_gemini)
    monkeypatch.setattr(integrations, "embed_ollama_batch", fake_ollama)
    monkeypatch.setattr(integrations, "_qdrant_put", fake_qdrant_put)

    # Health pending queue scan sees nested dirs before replay
    pre_scan = hd.scan_pending_vector_queues()
    assert pre_scan["shared_gemini_pending"] == 5
    assert pre_scan["vault_nomic_pending"] == 2

    res = hd.replay_pending_queues()

    # Only the single eligible internal item was ever passed to Gemini!
    assert gemini_embedded_texts == ["Eligible internal chunk"]
    assert res["replayed_shared"] == 1
    assert res["replayed_vault"] == 2
    assert res["remaining_shared"] == 4
    assert res["remaining_vault"] == 0
    assert "mat_20261226_102" in res["blocked_isolated_matters"]
    assert "mat_20261226_103" in res["blocked_isolated_matters"]

    # Eligible pending files were removed; blocked files remain on disk
    assert not (stage_ok / "shared_gemini_pending.json").exists()
    assert not (stage_ok / "vault_nomic_pending.json").exists()
    assert not (stage_msp / "vault_nomic_pending.json").exists()
    assert (stage_optout / "shared_gemini_pending.json").exists()
    assert (stage_wl_item / "shared_gemini_pending.json").exists()

    # Tier 1 Ollama collection naming: tenant_<tenant_id>_768d for it_whitelabel, client_<slug>_nomic_768d for internal
    cols = [c for c, _ in qdrant_puts]
    assert "tenant_tenant-msp_768d" in cols
    assert "client_mat_20261226_101_nomic_768d" in cols
    assert "flightdeck_spatialops_768d" in cols


def test_is_slug_client_isolated_checks_flags_and_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import doc_helpers

    _init_temp_db(monkeypatch, tmp_path)

    # Verify _is_slug_client_isolated fails closed on qdrant_768d_indexing=False,
    # classification=CLIENT-ISOLATED, and qdrant_firewall in {BLOCKED, ISOLATED}
    for flag_override in (
        {"isolated": True},
        {"isolated": False, "qdrant_768d_indexing": False},
        {"isolated": False, "qdrant_768d_indexing": "false"},
        {"isolated": False, "classification": "CLIENT-ISOLATED"},
        {"isolated": False, "qdrant_firewall": "BLOCKED"},
        {"isolated": False, "qdrant_firewall": "ISOLATED"},
        {"isolated": False, "entity": "it_whitelabel"},
    ):
        matter = {"matter_id": "MAT-20261226-200", "entity": "SpatialOps", **flag_override}
        monkeypatch.setattr(
            db,
            "list_matter_isolation_records",
            lambda tid, _m=matter: [_m] if tid == "tenant-x" else [],
        )
        assert hd._is_slug_client_isolated("mat_20261226_200", tenant_id="tenant-x") is True
        # Missing under other tenant also fails closed
        assert hd._is_slug_client_isolated("mat_20261226_200", tenant_id="tenant-y") is True

    # Verify manifest-level flags also fail closed even when DB matter record is non-isolated
    clean_matter = {"matter_id": "MAT-20261226-201", "entity": "SpatialOps", "isolated": False}
    monkeypatch.setattr(
        db,
        "list_matter_isolation_records",
        lambda tid: [clean_matter] if tid == "tenant-x" else [],
    )
    assert hd._is_slug_client_isolated("mat_20261226_201", tenant_id="tenant-x") is False
    for manifest_override in (
        {"qdrant_768d_indexing": False},
        {"classification": "CLIENT-ISOLATED"},
        {"qdrant_firewall": "BLOCKED"},
        {"entity": "it_whitelabel"},
    ):
        doc_helpers.put_matter_bytes(
            "MAT-20261226-201",
            "MAT-20261226-201_catalog_manifest.json",
            json.dumps({"matter_id": "MAT-20261226-201", "isolated": False, **manifest_override}).encode("utf-8"),
            tenant_id="tenant-x",
        )
        assert hd._is_slug_client_isolated("mat_20261226_201", tenant_id="tenant-x") is True

    # Invalid tenant_id fails closed
    assert hd._is_slug_client_isolated("mat_20261226_200", tenant_id="../evil") is True


# ---------------------------------------------------------------------------
# 6. Tenant Scoping & Write RBAC on Jobs API and Diagnostics Export (E2E)
# ---------------------------------------------------------------------------


def _start_api_server() -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _http_json(
    port: int,
    method: str,
    path: str,
    *,
    token: str,
    body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers: dict[str, str] = {"Authorization": f"Bearer {token}"}
    if extra_headers:
        headers.update(extra_headers)
    raw_body: bytes | None = None
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=raw_body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            parsed = raw.decode("utf-8", errors="replace")
        return resp.status, parsed
    finally:
        conn.close()


def test_job_runner_tenant_scoping_unit() -> None:
    jr.reset_job_runner()
    step_started = threading.Event()
    release_step = threading.Event()

    def victim_step(ctx: jr.JobContext) -> str:
        step_started.set()
        release_step.wait(timeout=3.0)
        return "done"

    def fail_step(ctx: jr.JobContext) -> str:
        raise RuntimeError("boom")

    with db.tenant_scope("tenant-victim"):
        active_snap = jr.start_job(
            stage="02",
            matter_id="MAT-20261225-201",
            steps=[("s1", "Victim Step", victim_step)],
            tenant_id="tenant-victim",
        )
        failed_snap = jr.start_job(
            stage="04",
            matter_id="MAT-20261225-202",
            steps=[("s1", "Fail Step", fail_step)],
            tenant_id="tenant-victim",
        )

    assert step_started.wait(timeout=2.0)
    with db.tenant_scope("tenant-victim"):
        _wait_for_job_terminal(failed_snap["job_id"])

    # Cross-tenant caller cannot see, cancel, or retry victim jobs
    with db.tenant_scope("tenant-attacker"):
        assert jr.get_job(active_snap["job_id"]) is None
        assert jr.list_jobs() == []
        assert jr.cancel_job(active_snap["job_id"]) is None
        retried, err = jr.retry_job(failed_snap["job_id"])
        assert retried is None
        assert err == "job_not_found"

    # Explicit allow_all_tenants=True or matching tenant_id can inspect victim jobs
    with db.tenant_scope("tenant-attacker"):
        assert jr.get_job(active_snap["job_id"], allow_all_tenants=True) is not None
        all_ids = {j["job_id"] for j in jr.list_jobs(allow_all_tenants=True)}
        assert active_snap["job_id"] in all_ids
        assert failed_snap["job_id"] in all_ids
        assert jr.get_job(active_snap["job_id"], tenant_id="tenant-victim") is not None

    # Victim job was NOT canceled by attacker
    with db.tenant_scope("tenant-victim"):
        still_running = jr.get_job(active_snap["job_id"])
        assert still_running is not None
        assert still_running["status"] in ("pending", "running")

    release_step.set()
    with db.tenant_scope("tenant-victim"):
        final = _wait_for_job_terminal(active_snap["job_id"])
        assert final["status"] == "succeeded"


def test_jobs_api_tenant_scoping_and_write_rbac_e2e(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    victim_op_key = db.create_tenant_api_key(
        tenant_id="tenant-victim",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        label="Victim Operator",
    )["api_key"]
    victim_viewer_key = db.create_tenant_api_key(
        tenant_id="tenant-victim",
        role="tenant_viewer",
        allowed_avenues=["FieldIT"],
        label="Victim Viewer",
    )["api_key"]
    attacker_viewer_key = db.create_tenant_api_key(
        tenant_id="tenant-attacker",
        role="tenant_viewer",
        allowed_avenues=["FieldIT"],
        label="Attacker Viewer",
    )["api_key"]
    attacker_op_key = db.create_tenant_api_key(
        tenant_id="tenant-attacker",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        label="Attacker Operator",
    )["api_key"]
    admin_key = db.create_tenant_api_key(
        tenant_id="internal",
        role="internal_admin",
        allowed_avenues=["SpatialOps", "FieldIT"],
        label="Internal Admin",
    )["api_key"]

    step_started = threading.Event()
    allow_finish = threading.Event()

    def victim_step(ctx: jr.JobContext) -> str:
        step_started.set()
        allow_finish.wait(timeout=5.0)
        return "ok"

    def internal_step(ctx: jr.JobContext) -> str:
        return "internal-ok"

    with db.tenant_scope("tenant-victim"):
        victim_job = jr.start_job(
            stage="02",
            matter_id="MAT-20261225-301",
            steps=[("s1", "Victim Step", victim_step)],
            tenant_id="tenant-victim",
        )
    victim_job_id = victim_job["job_id"]
    assert step_started.wait(timeout=2.0)

    with db.tenant_scope("internal"):
        internal_job = jr.start_job(
            stage="02",
            matter_id="MAT-20261225-302",
            steps=[("s1", "Internal Step", internal_step)],
            tenant_id="internal",
        )
        _wait_for_job_terminal(internal_job["job_id"])
    internal_job_id = internal_job["job_id"]

    server, port = _start_api_server()
    try:
        # 1. Cross-tenant tenant_viewer: hidden from list/get, 403 on cancel/retry
        st_list, list_resp = _http_json(port, "GET", "/api/jobs?all_tenants=1", token=attacker_viewer_key)
        assert st_list == 200
        assert all(j["job_id"] != victim_job_id for j in list_resp["jobs"])

        st_get, get_resp = _http_json(port, "GET", f"/api/jobs/{victim_job_id}?all_tenants=1", token=attacker_viewer_key)
        assert st_get == 404
        assert get_resp["error"] == "job_not_found"

        st_cancel, cancel_resp = _http_json(
            port, "POST", f"/api/jobs/{victim_job_id}/cancel", token=attacker_viewer_key, body={}
        )
        assert st_cancel == 403
        assert cancel_resp["error"] == "FORBIDDEN_READ_ONLY"

        st_retry, retry_resp = _http_json(
            port, "POST", f"/api/jobs/{victim_job_id}/retry", token=attacker_viewer_key, body={}
        )
        assert st_retry == 403
        assert retry_resp["error"] == "FORBIDDEN_READ_ONLY"

        # 2. Cross-tenant tenant_operator: hidden from list/get, 404 on cancel/retry (no IDOR probing)
        st_list, list_resp = _http_json(port, "GET", "/api/jobs?all_tenants=1", token=attacker_op_key)
        assert st_list == 200
        assert all(j["job_id"] != victim_job_id for j in list_resp["jobs"])

        st_get, get_resp = _http_json(port, "GET", f"/api/jobs/{victim_job_id}", token=attacker_op_key)
        assert st_get == 404
        assert get_resp["error"] == "job_not_found"

        st_cancel, cancel_resp = _http_json(
            port, "POST", f"/api/jobs/{victim_job_id}/cancel", token=attacker_op_key, body={}
        )
        assert st_cancel == 404
        assert cancel_resp["error"] == "job_not_found"

        st_retry, retry_resp = _http_json(
            port, "POST", f"/api/jobs/{victim_job_id}/retry", token=attacker_op_key, body={}
        )
        assert st_retry == 404
        assert retry_resp["error"] == "job_not_found"

        # 3. Same-tenant tenant_viewer: can read own tenant jobs, but 403 on cancel/retry
        st_list, list_resp = _http_json(port, "GET", "/api/jobs", token=victim_viewer_key)
        assert st_list == 200
        assert [j["job_id"] for j in list_resp["jobs"]] == [victim_job_id]

        st_get, get_resp = _http_json(port, "GET", f"/api/jobs/{victim_job_id}", token=victim_viewer_key)
        assert st_get == 200
        assert get_resp["job_id"] == victim_job_id

        st_cancel, cancel_resp = _http_json(
            port, "POST", f"/api/jobs/{victim_job_id}/cancel", token=victim_viewer_key, body={}
        )
        assert st_cancel == 403
        assert cancel_resp["error"] == "FORBIDDEN_READ_ONLY"

        st_retry, retry_resp = _http_json(
            port, "POST", f"/api/jobs/{victim_job_id}/retry", token=victim_viewer_key, body={}
        )
        assert st_retry == 403
        assert retry_resp["error"] == "FORBIDDEN_READ_ONLY"

        # 4. internal_admin: scoped to internal by default; cross-tenant only when explicitly requested
        st_list, list_resp = _http_json(port, "GET", "/api/jobs", token=admin_key)
        assert st_list == 200
        assert {j["job_id"] for j in list_resp["jobs"]} == {internal_job_id}

        st_get, _ = _http_json(port, "GET", f"/api/jobs/{victim_job_id}", token=admin_key)
        assert st_get == 404

        st_list_all, list_all_resp = _http_json(port, "GET", "/api/jobs?all_tenants=1", token=admin_key)
        assert st_list_all == 200
        assert {j["job_id"] for j in list_all_resp["jobs"]} == {internal_job_id, victim_job_id}

        st_get_all, get_all_resp = _http_json(
            port, "GET", f"/api/jobs/{victim_job_id}?all_tenants=1", token=admin_key
        )
        assert st_get_all == 200
        assert get_all_resp["job_id"] == victim_job_id

        st_get_hdr, get_hdr_resp = _http_json(
            port,
            "GET",
            f"/api/jobs/{victim_job_id}",
            token=admin_key,
            extra_headers={"X-Tenant-Id": "tenant-victim"},
        )
        assert st_get_hdr == 200
        assert get_hdr_resp["job_id"] == victim_job_id

        # 5. Same-tenant tenant_operator: can cancel (200) and retry (202) own tenant's job
        st_cancel, cancel_resp = _http_json(
            port, "POST", f"/api/jobs/{victim_job_id}/cancel", token=victim_op_key, body={}
        )
        assert st_cancel == 200
        assert cancel_resp["status"] == "canceled"

        allow_finish.set()
        with db.tenant_scope("tenant-victim"):
            _wait_for_job_terminal(victim_job_id)

        st_retry, retry_resp = _http_json(
            port, "POST", f"/api/jobs/{victim_job_id}/retry", token=victim_op_key, body={}
        )
        assert st_retry == 202
        assert retry_resp["retry_count"] == 1
        with db.tenant_scope("tenant-victim"):
            final = _wait_for_job_terminal(victim_job_id)
            assert final["status"] == "succeeded"
    finally:
        allow_finish.set()
        server.shutdown()
        server.server_close()


def test_diagnostics_export_includes_all_tenant_jobs_and_requires_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    with db.tenant_scope("tenant-victim"):
        victim_job = jr.start_job(
            stage="02",
            matter_id="MAT-20261225-401",
            steps=[("s1", "Victim Step", lambda ctx: "victim")],
            tenant_id="tenant-victim",
        )
        _wait_for_job_terminal(victim_job["job_id"])

    with db.tenant_scope("tenant-attacker"):
        attacker_job = jr.start_job(
            stage="02",
            matter_id="MAT-20261225-402",
            steps=[("s1", "Attacker Step", lambda ctx: "attacker")],
            tenant_id="tenant-attacker",
        )
        _wait_for_job_terminal(attacker_job["job_id"])
        bundle = hd.build_diagnostics_export()

    exported_ids = {j["job_id"] for j in bundle["jobs"]}
    assert attacker_job["job_id"] in exported_ids
    assert victim_job["job_id"] in exported_ids

    admin_key = db.create_tenant_api_key(
        tenant_id="internal",
        role="internal_admin",
        allowed_avenues=["SpatialOps"],
        label="Diagnostics Admin",
    )["api_key"]
    non_admin_key = db.create_tenant_api_key(
        tenant_id="tenant-attacker",
        role="tenant_operator",
        allowed_avenues=["SpatialOps"],
        label="Diagnostics Non-Admin",
    )["api_key"]

    server, port = _start_api_server()
    try:
        st_forbidden, _ = _http_json(port, "GET", "/api/diagnostics/export", token=non_admin_key)
        assert st_forbidden == 403

        st_ok, export_resp = _http_json(port, "GET", "/api/diagnostics/export", token=admin_key)
        assert st_ok == 200
        http_job_ids = {j["job_id"] for j in export_resp["jobs"]}
        assert attacker_job["job_id"] in http_job_ids
        assert victim_job["job_id"] in http_job_ids
    finally:
        server.shutdown()
        server.server_close()


def test_is_record_shared_blocked_variants() -> None:
    # Underscore, hyphen, alias label, and boolean flag variants must all fail closed
    for blocked_record in (
        {"classification": "CLIENT_ISOLATED"},
        {"classification": "CLIENT-ISOLATED"},
        {"isolation": "CLIENT-ISOLATED"},
        {"isolation": "CLIENT_ISOLATED"},
        {"client_isolated": True},
        {"is_client_isolated": True},
        {"isolated": True},
        {"qdrant_firewall": "BLOCKED"},
        {"qdrant_firewall": "ISOLATED"},
        {"qdrant_768d_indexing": False},
        {"qdrant_768d_indexing": "false"},
        {"entity": "it_whitelabel"},
        {"entity": "FieldIT-WhiteLabel"},
        {"entity": "UnknownEntityXYZ"},
    ):
        assert hd._is_record_shared_blocked(blocked_record, default_isolated=False) is True, (
            f"Expected blocked=True for {blocked_record!r}"
        )

    # default_isolated=True fails closed when 'isolated' key is absent
    assert hd._is_record_shared_blocked({"classification": "INTERNAL", "entity": "SpatialOps"}, default_isolated=True) is True
    # Explicit non-isolated internal record passes
    assert (
        hd._is_record_shared_blocked(
            {"isolated": False, "classification": "INTERNAL", "entity": "SpatialOps"},
            default_isolated=True,
        )
        is False
    )


def test_replay_pending_blocks_alias_isolation_keys_and_vault_indexing_opt_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import doc_helpers

    data_dir = _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")

    # 1. Non-isolated matter with staged items carrying alias isolation keys (shared) and item-level opt-out (vault)
    db.create_matter("internal", "MAT-20261228-501", entity="SpatialOps", isolated=False)
    stage_item = data_dir / "qdrant_stage" / "mat_20261228_501"
    stage_item.mkdir(parents=True, exist_ok=True)
    (stage_item / "shared_gemini_pending.json").write_text(
        json.dumps(
            [
                {"doc_id": "d1", "chunk_index": 0, "classification": "CLIENT_ISOLATED", "text": "underscore"},
                {"doc_id": "d2", "chunk_index": 1, "isolation": "CLIENT-ISOLATED", "text": "isolation-alias"},
                {"doc_id": "d3", "chunk_index": 2, "client_isolated": True, "text": "client-isolated-flag"},
                {"doc_id": "d4", "chunk_index": 3, "is_client_isolated": True, "text": "is-client-isolated-flag"},
            ]
        ),
        encoding="utf-8",
    )
    (stage_item / "vault_nomic_pending.json").write_text(
        json.dumps(
            [
                {
                    "doc_id": "v1",
                    "chunk_index": 0,
                    "entity": "SpatialOps",
                    "qdrant_768d_indexing": False,
                    "text": "item-level vault opt-out",
                }
            ]
        ),
        encoding="utf-8",
    )

    # 2. Matter whose catalog manifest opts out via qdrant_768d_indexing=False
    db.create_matter("internal", "MAT-20261228-502", entity="SpatialOps", isolated=False)
    doc_helpers.put_matter_bytes(
        "MAT-20261228-502",
        "MAT-20261228-502_catalog_manifest.json",
        json.dumps({"matter_id": "MAT-20261228-502", "isolated": False, "qdrant_768d_indexing": False}).encode("utf-8"),
        tenant_id="internal",
    )
    stage_manifest = data_dir / "qdrant_stage" / "mat_20261228_502"
    stage_manifest.mkdir(parents=True, exist_ok=True)
    (stage_manifest / "vault_nomic_pending.json").write_text(
        json.dumps([{"doc_id": "v2", "chunk_index": 0, "entity": "SpatialOps", "text": "manifest vault opt-out"}]),
        encoding="utf-8",
    )

    # 3. Matter record itself opts out via qdrant_768d_indexing=False
    orig_list_isolation = db.list_matter_isolation_records
    db.create_matter("internal", "MAT-20261228-503", entity="SpatialOps", isolated=False)
    stage_matter = data_dir / "qdrant_stage" / "mat_20261228_503"
    stage_matter.mkdir(parents=True, exist_ok=True)
    (stage_matter / "vault_nomic_pending.json").write_text(
        json.dumps([{"doc_id": "v3", "chunk_index": 0, "entity": "SpatialOps", "text": "matter vault opt-out"}]),
        encoding="utf-8",
    )

    def _list_isolation_with_optout(tid: str) -> list[dict[str, Any]]:
        rows = orig_list_isolation(tid)
        for row in rows:
            if row.get("matter_id") == "MAT-20261228-503":
                row["qdrant_768d_indexing"] = False
        return rows

    monkeypatch.setattr(db, "list_matter_isolation_records", _list_isolation_with_optout)

    ollama_calls: list[list[str]] = []
    gemini_calls: list[list[str]] = []
    qdrant_calls: list[tuple[str, list[dict[str, Any]]]] = []

    monkeypatch.setattr(
        integrations,
        "embed_ollama_batch",
        lambda texts: (ollama_calls.append(list(texts)) or [([0.1] * 768, "ollama") for _ in texts]),
    )
    monkeypatch.setattr(
        integrations,
        "embed_gemini_batch",
        lambda texts: (gemini_calls.append(list(texts)) or [([0.2] * 768, integrations.SHARED_REQUIRED_EMBED_MODEL) for _ in texts]),
    )
    monkeypatch.setattr(
        integrations,
        "_qdrant_put",
        lambda _u, _k, col, pts: qdrant_calls.append((col, pts)),
    )

    res = hd.replay_pending_queues()
    assert ollama_calls == []
    assert gemini_calls == []
    assert qdrant_calls == []
    assert res["replayed_vault"] == 0
    assert res["replayed_shared"] == 0
    assert res["remaining_vault"] == 3
    assert res["remaining_shared"] == 4
    assert "mat_20261228_501" in res["blocked_isolated_matters"]

    for stage_dir in (stage_item, stage_manifest, stage_matter):
        remaining = json.loads((stage_dir / "vault_nomic_pending.json").read_text(encoding="utf-8"))
        assert len(remaining) == 1
        assert remaining[0]["reason"] == "blocked_qdrant_indexing_opted_out"


def test_async_stage_jobs_body_only_tenant_id_enforces_isolation_e2e(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Async stage endpoints with tenant_id only in JSON body must register and isolate jobs under that tenant."""
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    ollama_helpers.trip_ollama_circuit_breaker(RuntimeError("offline"))
    monkeypatch.setattr(
        integrations,
        "sync_drive_catalog",
        lambda *args, **kwargs: {"status": "synced", "file": "ok"},
    )
    monkeypatch.setattr(
        integrations,
        "push_qdrant_768d",
        lambda *args, **kwargs: {"status": "upserted", "collection": "spatialops_vault_nomic"},
    )

    matter_id = "MAT-20261229-001"
    db.create_matter("tenant-acme", matter_id, entity="SpatialOps", isolated=False)
    db.update_state(
        "tenant-acme",
        {
            "matter_id": matter_id,
            "entity": "SpatialOps",
            "isolated": False,
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        create_if_missing=True,
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    admin_key = db.create_tenant_api_key(
        tenant_id="internal",
        role="internal_admin",
        allowed_avenues=["SpatialOps", "FieldIT"],
        label="Admin Body Tenant Test",
    )["api_key"]
    internal_key = db.create_tenant_api_key(
        tenant_id="internal",
        role="tenant_operator",
        allowed_avenues=["SpatialOps", "FieldIT"],
        label="Internal Non-Admin Operator",
    )["api_key"]
    acme_key = db.create_tenant_api_key(
        tenant_id="tenant-acme",
        role="tenant_operator",
        allowed_avenues=["SpatialOps", "FieldIT"],
        label="Acme Non-Admin Operator",
    )["api_key"]

    endpoints: list[tuple[str, dict[str, Any]]] = [
        (
            "/api/stage02/generate",
            {"tenant_id": "tenant-acme", "matter_id": matter_id, "kind": "bom", "async": True},
        ),
        (
            "/api/stage02c/compile",
            {"tenant_id": "tenant-acme", "matter_id": matter_id, "async": True},
        ),
        (
            "/api/stage02c/compile-site",
            {"tenant_id": "tenant-acme", "matter_id": matter_id, "async": True},
        ),
        (
            "/api/stage04/commit",
            {
                "tenant_id": "tenant-acme",
                "matter_id": matter_id,
                "entity": "SpatialOps",
                "isolated": False,
                "async": True,
            },
        ),
    ]

    server, port = _start_api_server()
    try:
        started_job_ids: list[str] = []
        for endpoint, payload in endpoints:
            # Call as internal_admin with tenant_id ONLY in JSON body (no X-Tenant-Id header or query param)
            st_post, job_resp = _http_json(port, "POST", endpoint, token=admin_key, body=payload)
            assert st_post == 202, f"{endpoint} returned {st_post}: {job_resp}"
            job_id = job_resp["job_id"]
            started_job_ids.append(job_id)

            # Job must be registered and reach terminal state under tenant-acme
            with db.tenant_scope("tenant-acme"):
                final = _wait_for_job_terminal(job_id, timeout=10.0)
                assert final["job_id"] == job_id

            # Non-admin internal caller must get 404 on get/cancel/retry and never see the job in GET /api/jobs
            st_int_list, int_list = _http_json(port, "GET", "/api/jobs", token=internal_key)
            assert st_int_list == 200
            assert all(j["job_id"] != job_id for j in int_list["jobs"]), (
                f"{endpoint} leaked job {job_id} to internal tenant in GET /api/jobs"
            )

            st_int_get, int_get = _http_json(port, "GET", f"/api/jobs/{job_id}", token=internal_key)
            assert st_int_get == 404, f"{endpoint} GET /api/jobs/{job_id} returned {st_int_get}: {int_get}"

            st_int_cancel, int_cancel = _http_json(
                port, "POST", f"/api/jobs/{job_id}/cancel", token=internal_key, body={}
            )
            assert st_int_cancel == 404, (
                f"{endpoint} POST /api/jobs/{job_id}/cancel returned {st_int_cancel}: {int_cancel}"
            )

            st_int_retry, int_retry = _http_json(
                port, "POST", f"/api/jobs/{job_id}/retry", token=internal_key, body={}
            )
            assert st_int_retry == 404, (
                f"{endpoint} POST /api/jobs/{job_id}/retry returned {st_int_retry}: {int_retry}"
            )

            # Non-admin tenant-acme caller must get 200 on GET /api/jobs/<job_id> and see it in GET /api/jobs
            st_acme_get, acme_get = _http_json(port, "GET", f"/api/jobs/{job_id}", token=acme_key)
            assert st_acme_get == 200, f"{endpoint} tenant-acme GET returned {st_acme_get}: {acme_get}"
            assert acme_get["job_id"] == job_id

            st_acme_list, acme_list = _http_json(port, "GET", "/api/jobs", token=acme_key)
            assert st_acme_list == 200
            assert any(j["job_id"] == job_id for j in acme_list["jobs"]), (
                f"{endpoint} job {job_id} missing from tenant-acme GET /api/jobs"
            )

        assert len(started_job_ids) == 4
    finally:
        ollama_helpers.reset_ollama_circuit_breaker()
        server.shutdown()
        server.server_close()
        jr.reset_job_runner()


def test_numeric_request_helpers_reject_invalid_values() -> None:
    assert request_helpers.parse_query_limit({}, default=50) == 50
    assert request_helpers.parse_query_limit({"limit": [""]}, default=50) == 50
    assert request_helpers.parse_query_limit({"limit": ["25"]}, default=50) == 25
    assert request_helpers.parse_query_limit({"limit": 10}, default=50) == 10

    for bad_lim in (
        {"limit": ["abc"]},
        {"limit": ["true"]},
        {"limit": ["false"]},
        {"limit": ["nan"]},
        {"limit": ["inf"]},
        {"limit": ["-inf"]},
        {"limit": ["1.5"]},
        {"limit": True},
        {"limit": False},
        {"limit": [True]},
        {"limit": float("nan")},
        {"limit": float("inf")},
    ):
        with pytest.raises(ValueError):
            request_helpers.parse_query_limit(bad_lim, default=50)

    assert request_helpers.parse_float_field(0, field="x") == 0.0
    assert request_helpers.parse_float_field(12.5, field="x") == 12.5
    assert request_helpers.parse_float_field(" 8.25 ", field="x") == 8.25
    assert request_helpers.parse_float_field(None, field="x", default=3.5) == 3.5

    for bad_val in (
        None,
        True,
        False,
        "true",
        "false",
        "abc",
        "",
        "   ",
        "NaN",
        "Infinity",
        "-Infinity",
        "inf",
        "-inf",
        float("nan"),
        float("inf"),
        float("-inf"),
        [],
        {},
    ):
        with pytest.raises(ValueError):
            request_helpers.parse_float_field(bad_val, field="x")


@pytest.mark.parametrize("bad_limit", ["abc", "true", "false", "nan", "inf", "-inf", "1.5"])
def test_malformed_limit_query_returns_400_invalid_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_limit: str,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")

    for route in ("/api/jobs", "/api/diagnostics/export", "/api/events"):
        h_bad = _FakeHandler(f"{route}?limit={bad_limit}")
        routes_get.handle_get(h_bad)
        assert h_bad.status_code == 400, f"{route}?limit={bad_limit} returned {h_bad.status_code}"
        assert h_bad.payload["error"] == "invalid_limit"

    # Valid and empty limits keep working
    for route in ("/api/jobs?limit=5", "/api/jobs?limit=", "/api/diagnostics/export?limit=10", "/api/events?limit=10"):
        h_ok = _FakeHandler(route)
        routes_get.handle_get(h_ok)
        assert h_ok.status_code == 200, f"{route} returned {h_ok.status_code}: {h_ok.payload}"


def test_stage01b_stage03m1_and_stage03m2_reject_invalid_numeric_payloads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")

    mid = "MAT-20261230-901"
    db.create_matter("internal", mid, entity="SpatialOps", isolated=False)
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "intake_summary": "Numeric validation test matter",
            "gates": {"01": "LOCKED", "01b": "PILOT_PASS"},
        },
        allow_protected_gates=True,
    )

    bad_values: tuple[Any, ...] = ("not-a-number", True, False, None, float("nan"), float("inf"), float("-inf"), "NaN", "Infinity")

    # 1. Stage 01b score
    for field in ("margin", "repeatability", "speed"):
        for bad_val in bad_values:
            h = _FakeHandler("/api/stage01b/score")
            body: dict[str, Any] = {"matter_id": mid, "margin": 80, "repeatability": 75, "speed": 70}
            body[field] = bad_val
            assert routes_stage01.handle_post_stage01(h, "/api/stage01b/score", body) is True
            assert h.status_code == 400, f"stage01b {field}={bad_val!r} returned {h.status_code}"

    # 2. Stage 03-M1 quote
    for field in ("overhead_floor_usd", "tax_rate_pct", "deposit_value", "full_value_usd"):
        for bad_val in bad_values:
            h = _FakeHandler("/api/stage03m1/quote")
            body = {"matter_id": mid, field: bad_val}
            assert routes_stage01.handle_post_stage01(h, "/api/stage03m1/quote", body) is True
            assert h.status_code == 400, f"stage03m1 {field}={bad_val!r} returned {h.status_code}"
            assert h.payload["error"] == "invalid_parameter"

    # Valid numeric strings/ints/floats on Stage 03-M1 still succeed
    h_q_ok = _FakeHandler("/api/stage03m1/quote")
    assert (
        routes_stage01.handle_post_stage01(
            h_q_ok,
            "/api/stage03m1/quote",
            {
                "matter_id": mid,
                "overhead_floor_usd": "100.5",
                "tax_rate_pct": 8.25,
                "deposit_value": 50,
                "full_value_usd": "500",
            },
        )
        is True
    )
    assert h_q_ok.status_code == 200

    # Approve 03-m1 and satisfy upstream gates so Stage 03-M2 invoice precondition passes
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    # 3. Stage 03-M2 invoice
    for field in ("tax_rate_pct", "deposit_value", "overhead_floor_usd", "full_value_usd", "quote_usd"):
        for bad_val in bad_values:
            h = _FakeHandler("/api/stage03m2/invoice")
            body = {"matter_id": mid, field: bad_val}
            assert routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage03m2/invoice", body) is True
            assert h.status_code == 400, f"stage03m2 {field}={bad_val!r} returned {h.status_code}"
            assert h.payload["error"] == "invalid_parameter"


def test_tenant_template_defaults_reads_use_readonly_sqlite_connection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    db.upsert_tenant_template_default(
        "internal",
        "invoice_pdf",
        {"payment_terms": "Net 30"},
        enabled=True,
    )

    orig_get_conn = db.get_conn
    readonly_flags: list[bool] = []

    def _spy_get_conn(*, readonly: bool = False) -> Any:
        readonly_flags.append(readonly)
        return orig_get_conn(readonly=readonly)

    monkeypatch.setattr(db, "get_conn", _spy_get_conn)

    rows = db.list_tenant_template_defaults("internal")
    assert len(rows) == 1
    assert rows[0]["template_name"] == "invoice_pdf"

    single = db.get_tenant_template_default("internal", "invoice_pdf")
    assert single is not None
    assert single["defaults"] == {"payment_terms": "Net 30"}

    assert readonly_flags == [True, True]


def test_is_slug_client_isolated_targeted_lookup_beyond_row_100(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    now = db.utc_now()
    with db.get_write_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            ("internal", "internal", "internal", now, now),
        )
        rows = []
        for i in range(1, 131):
            mid = f"MAT-202606{(i // 50) + 1:02d}-{(i % 50) + 1:03d}"
            # Make matters #1..#120 newest (updated_at higher), and #121..#130 older (beyond row 100)
            isolated = 1
            archived = 0
            if i == 125:
                isolated = 0
                archived = 0
            elif i == 126:
                isolated = 0
                archived = 1
            elif i == 127:
                isolated = 1
                archived = 1
            ts_idx = 200 - i
            rows.append(
                (
                    "internal",
                    mid,
                    "v1.1",
                    "SpatialOps",
                    isolated,
                    "03-m1",
                    0,
                    "PARTNER_25",
                    4800.0,
                    1420.0,
                    3600.0,
                    "",
                    0,
                    1,
                    f"Matter {i}",
                    "Large intake body " * 50,
                    "",
                    None,
                    "",
                    0.0,
                    0,
                    archived,
                    0,
                    now,
                    f"2026-06-01T{ts_idx // 3600:02d}:{(ts_idx % 3600) // 60:02d}:{ts_idx % 60:02d}Z",
                )
            )
        conn.executemany(
            """INSERT INTO matters (
                tenant_id, matter_id, revision, entity, isolated,
                selected_stage, frozen_release, pricing_tier, full_value_usd,
                overhead_floor_usd, quote_usd, quote_breakdown, webhook_queue_count,
                idempotency_locked, nickname, intake_summary, discovery_json,
                viability_score, viability_factors, tax_rate_pct, tax_exempt,
                archived, is_demo, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )

    def _forbid_list_matters(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unbounded db.list_matters must not be called by _is_slug_client_isolated")

    monkeypatch.setattr(db, "list_matters", _forbid_list_matters)

    # Row #125: active, non-isolated beyond row 100
    mid_125 = f"mat_202606{(125 // 50) + 1:02d}_{(125 % 50) + 1:03d}"
    assert hd._is_slug_client_isolated(mid_125, tenant_id="internal") is False

    # Row #126: archived, non-isolated beyond row 100
    mid_126 = f"mat_202606{(126 // 50) + 1:02d}_{(126 % 50) + 1:03d}"
    assert hd._is_slug_client_isolated(mid_126, tenant_id="internal") is False

    # Row #127: archived, isolated beyond row 100 -> must stay isolated (True)
    mid_127 = f"mat_202606{(127 // 50) + 1:02d}_{(127 % 50) + 1:03d}"
    assert hd._is_slug_client_isolated(mid_127, tenant_id="internal") is True

    # Unknown slug -> fails closed (True)
    assert hd._is_slug_client_isolated("mat_20269999_999", tenant_id="internal") is True

    # Lookup error -> fails closed (True)
    monkeypatch.setattr(
        db,
        "list_matter_isolation_records",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert hd._is_slug_client_isolated(mid_125, tenant_id="internal") is True


def test_replay_pending_queues_batches_isolation_queries_per_tenant(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")

    # Seed matters across 2 distinct tenants (internal + tenant-ops), including active,
    # archived, isolated, non-isolated, and an unknown staged directory.
    db.create_matter("internal", "MAT-20261229-001", entity="SpatialOps", isolated=False)
    db.create_matter("internal", "MAT-20261229-002", entity="SpatialOps", isolated=True)
    db.create_matter("internal", "MAT-20261229-003", entity="SpatialOps", isolated=False)
    with db.get_write_conn() as conn:
        conn.execute(
            "UPDATE matters SET archived = 1 WHERE tenant_id = ? AND matter_id = ?",
            ("internal", "MAT-20261229-003"),
        )
    db.create_matter("tenant-ops", "MAT-20261229-101", entity="SpatialOps", isolated=False)
    db.create_matter("tenant-ops", "MAT-20261229-102", entity="SpatialOps", isolated=True)

    # Create Q = 6 staged directories across T = 2 tenants (4 under internal, 2 under tenant-ops).
    staged_specs = [
        (None, "mat_20261229_001", "eligible internal active"),
        ("internal", "mat_20261229_002", "isolated internal"),
        ("internal", "mat_20261229_003", "eligible internal archived"),
        ("internal", "mat_20261229_999", "unknown internal slug"),
        ("tenant-ops", "mat_20261229_101", "eligible tenant-ops"),
        ("tenant-ops", "mat_20261229_102", "isolated tenant-ops"),
    ]
    for tid, slug, text in staged_specs:
        stage_dir = (
            data_dir / "qdrant_stage" / slug
            if tid is None
            else data_dir / "qdrant_stage" / tid / slug
        )
        stage_dir.mkdir(parents=True, exist_ok=True)
        (stage_dir / "shared_gemini_pending.json").write_text(
            json.dumps([{"doc_id": slug, "chunk_index": 0, "entity": "SpatialOps", "text": text}]),
            encoding="utf-8",
        )

    orig_list_isolation = db.list_matter_isolation_records
    isolation_calls: list[str] = []

    def _counting_list_isolation(tid: str) -> list[dict[str, Any]]:
        isolation_calls.append(tid)
        return orig_list_isolation(tid)

    class _CountingLock:
        def __init__(self, inner: threading.Lock) -> None:
            self._inner = inner
            self.acquires = 0

        def __enter__(self) -> _CountingLock:
            self.acquires += 1
            self._inner.acquire()
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            self._inner.release()

    counting_lock = _CountingLock(db.STATE_LOCK)

    def _forbid(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("Per-directory list_matters/get_matter_by_slug must not be called during replay")

    monkeypatch.setattr(db, "list_matter_isolation_records", _counting_list_isolation)
    monkeypatch.setattr(db, "list_matters", _forbid)
    monkeypatch.setattr(db, "get_matter_by_slug", _forbid)
    monkeypatch.setattr(db, "STATE_LOCK", counting_lock)
    monkeypatch.setattr(
        integrations,
        "embed_gemini_batch",
        lambda texts: [([0.2] * 768, integrations.SHARED_REQUIRED_EMBED_MODEL) for _ in texts],
    )
    monkeypatch.setattr(integrations, "_qdrant_put", lambda *_a, **_kw: None)

    res = hd.replay_pending_queues()

    # T = 2 distinct tenants -> at most T isolation DB queries and <= T STATE_LOCK acquisitions
    assert len(isolation_calls) == 2
    assert set(isolation_calls) == {"internal", "tenant-ops"}
    assert counting_lock.acquires <= 2

    # 3 eligible matters replayed (001, 003 archived, 101); 3 blocked (002, 999 unknown, 102)
    assert res["replayed_shared"] == 3
    assert res["remaining_shared"] == 3
    assert set(res["blocked_isolated_matters"]) == {
        "mat_20261229_002",
        "mat_20261229_999",
        "mat_20261229_102",
    }


def test_is_slug_client_isolated_standalone_and_preindexed_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import doc_helpers

    _init_temp_db(monkeypatch, tmp_path)
    db.create_matter("tenant-z", "MAT-20261229-301", entity="SpatialOps", isolated=False)
    db.create_matter("tenant-z", "MAT-20261229-302", entity="SpatialOps", isolated=True)
    db.create_matter("tenant-z", "MAT-20261229-303", entity="IT White-Label", isolated=False)

    # Standalone lookup (no pre-built map)
    assert hd._is_slug_client_isolated("mat_20261229_301", tenant_id="tenant-z") is False
    assert hd._is_slug_client_isolated("mat_20261229_302", tenant_id="tenant-z") is True
    assert hd._is_slug_client_isolated("mat_20261229_303", tenant_id="tenant-z") is True
    assert hd._is_slug_client_isolated("mat_20261229_999", tenant_id="tenant-z") is True
    assert hd._is_slug_client_isolated("mat_20261229_301", tenant_id="../bad-tenant") is True

    # Pre-indexed O(1) lookup does not hit DB at all
    slug_map = hd._build_tenant_slug_index("tenant-z")
    monkeypatch.setattr(
        db,
        "list_matter_isolation_records",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("DB must not be called when slug_map is supplied")),
    )
    assert hd._is_slug_client_isolated("mat_20261229_301", tenant_id="tenant-z", slug_map=slug_map) is False
    assert hd._is_slug_client_isolated("mat_20261229_302", tenant_id="tenant-z", slug_map=slug_map) is True
    assert hd._is_slug_client_isolated("mat_20261229_999", tenant_id="tenant-z", slug_map=slug_map) is True
    # Empty pre-built map must also fail closed without hitting DB
    assert hd._is_slug_client_isolated("mat_20261229_301", tenant_id="tenant-z", slug_map={}) is True
    # Invalid tenant_id still fails closed even when slug_map is supplied
    assert hd._is_slug_client_isolated("mat_20261229_301", tenant_id="../bad-tenant", slug_map=slug_map) is True

    # Corrupt or opted-out manifest fails closed even with pre-indexed slug_map
    doc_helpers.put_matter_bytes(
        "MAT-20261229-301",
        "MAT-20261229-301_catalog_manifest.json",
        b"{corrupt-json",
        tenant_id="tenant-z",
    )
    assert hd._is_slug_client_isolated("mat_20261229_301", tenant_id="tenant-z", slug_map=slug_map) is True


def test_list_matter_isolation_records_sqlite_and_postgres_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from contextlib import contextmanager

    _init_temp_db(monkeypatch, tmp_path)
    db.create_matter("tenant-a", "MAT-20261229-401", entity="SpatialOps", isolated=False)
    db.create_matter("tenant-a", "MAT-20261229-402", entity="SpatialOps", isolated=True)
    db.create_matter("tenant-b", "MAT-20261229-403", entity="SpatialOps", isolated=False)
    with db.get_write_conn() as conn:
        conn.execute(
            "UPDATE matters SET archived = 1 WHERE tenant_id = ? AND matter_id = ?",
            ("tenant-a", "MAT-20261229-402"),
        )

    # 1. SQLite path: readonly=True, single query, 3 columns, active + archived, tenant-scoped
    orig_get_conn = db.get_conn
    executed_sql: list[str] = []
    readonly_flags: list[bool] = []

    class _SpyConn:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            executed_sql.append(sql)
            return self._inner.execute(sql, *args, **kwargs)

    @contextmanager
    def _spy_get_conn(*, readonly: bool = False):
        readonly_flags.append(readonly)
        with orig_get_conn(readonly=readonly) as conn:
            yield _SpyConn(conn)

    monkeypatch.setattr(db, "get_conn", _spy_get_conn)
    sqlite_rows = db.list_matter_isolation_records("tenant-a")
    assert readonly_flags == [True]
    assert len(executed_sql) == 1
    assert "COUNT(" not in executed_sql[0].upper()
    assert "ORDER BY" not in executed_sql[0].upper()
    assert "SELECT matter_id, entity, isolated FROM matters WHERE tenant_id = ?" == executed_sql[0]
    assert {r["matter_id"] for r in sqlite_rows} == {"MAT-20261229-401", "MAT-20261229-402"}
    assert all(set(r.keys()) == {"matter_id", "entity", "isolated"} for r in sqlite_rows)
    by_mid = {r["matter_id"]: r for r in sqlite_rows}
    assert by_mid["MAT-20261229-401"]["isolated"] is False
    assert by_mid["MAT-20261229-402"]["isolated"] is True

    # 2. PostgreSQL path: uses pg_transaction(tid) and %s placeholder in a single query
    pg_calls: list[tuple[str, str, tuple[Any, ...]]] = []

    class _FakePgCursor:
        def fetchall(self) -> list[dict[str, Any]]:
            return [
                {"matter_id": "MAT-20261229-501", "entity": "SpatialOps", "isolated": 0},
                {"matter_id": "MAT-20261229-502", "entity": "IT White-Label", "isolated": 1},
            ]

    class _FakePgConn:
        def __init__(self, tid: str) -> None:
            self._tid = tid

        def execute(self, sql: str, params: tuple[Any, ...]) -> _FakePgCursor:
            pg_calls.append((self._tid, sql, params))
            return _FakePgCursor()

    @contextmanager
    def _fake_pg_transaction(tid: str):
        yield _FakePgConn(tid)

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)
    pg_rows = db.list_matter_isolation_records("tenant-pg")
    assert len(pg_calls) == 1
    assert pg_calls[0] == (
        "tenant-pg",
        "SELECT matter_id, entity, isolated FROM matters WHERE tenant_id = %s",
        ("tenant-pg",),
    )
    assert pg_rows == [
        {"matter_id": "MAT-20261229-501", "entity": "SpatialOps", "isolated": False},
        {"matter_id": "MAT-20261229-502", "entity": "IT White-Label", "isolated": True},
    ]
