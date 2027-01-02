"""Regression tests for second-STATE_LOCK stage precondition re-checks across Stages 02, 02c, 03-m2, and 04."""
from __future__ import annotations

import hashlib
import io
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db
import doc_helpers
import integrations
import job_runner
import routes_stage02
import routes_stage02c_04
import stage_guards
import typst_runner
import zola_runner


class _DummyHandler:
    def __init__(self, path: str = "", ollama_fn: Any = None) -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int = 0
        self.json_body: Any = None
        self.wfile = io.BytesIO()
        self._custom_ollama_fn = ollama_fn

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        if self._custom_ollama_fn is not None:
            return self._custom_ollama_fn(*args, **kwargs)
        return "Generated spec body", "stub"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _seed_matter(
    mid: str,
    *,
    gates: dict[str, str],
    isolated: bool = False,
    entity: str = "SpatialOps",
) -> dict[str, Any]:
    db.create_matter("internal", mid)
    return db.update_state(
        "internal",
        {
            "matter_id": mid,
            "entity": entity,
            "nickname": "Second Lock Guard Rig",
            "intake_summary": "Precision aluminum mounting bracket for field telemetry sensor",
            "isolated": isolated,
            "pricing_tier": "PARTNER_25",
            "full_value_usd": 240.0,
            "quote_usd": 180.0,
            "gates": gates,
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )


def _wait_for_job(job_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = job_runner.get_job(job_id, tenant_id="internal")
        if last and last.get("status") in ("succeeded", "failed", "canceled"):
            return last
        time.sleep(0.02)
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s (last={last})")


def _make_fake_typst_compile(on_compile: Any = None):
    def _fake_compile_typst(
        typ_path: str,
        pdf_path: str,
        entity: str,
        **kwargs: Any,
    ) -> typst_runner.TypstCompileResult:
        pdf_bytes_raw = b"%PDF-1.7\n%stub-pdf-content\n"
        Path(pdf_path).write_bytes(pdf_bytes_raw)
        if on_compile is not None:
            on_compile()
        return typst_runner.TypstCompileResult(
            typst_version="0.15.1",
            entity=entity,
            exit_code=0,
            pdf_path=pdf_path,
            pdf_bytes=len(pdf_bytes_raw),
            pdf_sha256=hashlib.sha256(pdf_bytes_raw).hexdigest(),
            warnings=[],
            warning_count=0,
            build_log_path=kwargs.get("build_log_path"),
        )

    return _fake_compile_typst


# ---------------------------------------------------------------------------
# 1. PreconditionConflictError unit behavior
# ---------------------------------------------------------------------------


def test_precondition_conflict_error_carries_status_and_payload() -> None:
    payload = {"error": "MATTER_FROZEN", "message": "Matter is frozen", "matter_id": "MAT-20261228-001"}
    exc = stage_guards.PreconditionConflictError(409, payload)
    assert exc.http_status == 409
    assert exc.error_payload == payload
    assert exc.error_payload is not payload
    assert str(exc) == "Matter is frozen"

    fallback_exc = stage_guards.PreconditionConflictError(409, {"error": "STAGE_PRECONDITION_FAILED"})
    assert str(fallback_exc) == "STAGE_PRECONDITION_FAILED"


# ---------------------------------------------------------------------------
# 2. POST /api/stage02/generate (sync & async)
# ---------------------------------------------------------------------------


def test_stage02_generate_sync_blocks_overwrite_after_concurrent_hard_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-101"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "PENDING"})

    triggered = {"count": 0}

    def _freeze_mid_generation(*args: Any, **kwargs: Any) -> tuple[str, str]:
        if triggered["count"] == 0:
            triggered["count"] += 1
            db.record_hard_failure("internal", mid, "Operator aborted mid-generation")
        return "Generated spec text", "stub"

    h = _DummyHandler("/api/stage02/generate", ollama_fn=_freeze_mid_generation)
    routes_stage02.handle_post_stage02(h, "/api/stage02/generate", {"matter_id": mid, "kind": "spec"})

    assert triggered["count"] == 1
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    assert h.json_body["matter_id"] == mid

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "FAILED_HARD"
    assert persisted["frozenRelease"] is True


def test_stage02_generate_async_fails_job_after_concurrent_hard_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-102"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "PENDING"})

    def _freeze_mid_generation(*args: Any, **kwargs: Any) -> tuple[str, str]:
        db.record_hard_failure("internal", mid, "Async operator hard failure")
        return "Generated spec text", "stub"

    h = _DummyHandler("/api/stage02/generate", ollama_fn=_freeze_mid_generation)
    routes_stage02.handle_post_stage02(
        h,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "spec", "async": True},
    )
    assert h.status_code == 202
    job_id = h.json_body["job_id"]

    finished = _wait_for_job(job_id)
    assert finished["status"] == "failed"
    assert isinstance(finished.get("result"), dict)
    assert finished["result"]["error"] == "MATTER_FROZEN"
    assert finished["result"]["matter_id"] == mid

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "FAILED_HARD"
    assert persisted["frozenRelease"] is True


# ---------------------------------------------------------------------------
# 3. POST /api/stage02/revise (sync)
# ---------------------------------------------------------------------------


def test_stage02_revise_sync_blocks_overwrite_after_concurrent_freeze(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-103"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"})

    orig_put = doc_helpers.put_matter_text
    frozen_once = {"done": False}

    def _put_and_freeze(*args: Any, **kwargs: Any) -> dict[str, Any]:
        res = orig_put(*args, **kwargs)
        if not frozen_once["done"]:
            frozen_once["done"] = True
            db.update_state("internal", {"matter_id": mid, "frozenRelease": True})
        return res

    monkeypatch.setattr(doc_helpers, "put_matter_text", _put_and_freeze)

    h = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(
        h,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": "Widen base flange by 4mm"},
    )

    assert frozen_once["done"] is True
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"

    persisted = db.get_state("internal", mid)
    assert persisted["frozenRelease"] is True
    assert persisted["gates"]["02"] == "FILES_PRODUCED"
    assert persisted["revision"] == "v1.1"


# ---------------------------------------------------------------------------
# 4. POST /api/stage02/save (sync)
# ---------------------------------------------------------------------------


def test_stage02_save_sync_blocks_overwrite_after_concurrent_hard_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-104"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "PENDING"})

    orig_put = doc_helpers.put_matter_text

    def _put_and_fail_hard(*args: Any, **kwargs: Any) -> dict[str, Any]:
        res = orig_put(*args, **kwargs)
        db.record_hard_failure("internal", mid, "Hard failure during file save")
        return res

    monkeypatch.setattr(doc_helpers, "put_matter_text", _put_and_fail_hard)

    h = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h,
        "/api/stage02/save",
        {"matter_id": mid, "name": "notes.md", "content": "# Build notes\n"},
    )

    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "FAILED_HARD"
    assert persisted["frozenRelease"] is True


# ---------------------------------------------------------------------------
# 5. POST /api/stage02c/compile (sync & async, PASS / HOLD / waiver writes)
# ---------------------------------------------------------------------------


def test_stage02c_compile_sync_blocks_pass_after_concurrent_parity_hold_and_skips_zola(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-105"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PENDING"})
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Clean Spec\nAll verified.\n", tenant_id="internal")

    zola_called = {"count": 0}

    def _spy_zola(*args: Any, **kwargs: Any) -> str:
        zola_called["count"] += 1
        return "unexpected"

    def _set_parity_hold() -> None:
        db.update_state("internal", {"matter_id": mid, "gates": {"02": "PARITY_HOLD"}})

    monkeypatch.setattr(typst_runner, "compile_typst", _make_fake_typst_compile(on_compile=_set_parity_hold))
    monkeypatch.setattr(routes_stage02c_04, "_run_stage02c_zola_site_build", _spy_zola)

    h = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "waive_cad_check": True, "include_static_site": True},
    )

    assert h.status_code == 409
    assert h.json_body["error"] == "STAGE_PRECONDITION_FAILED"
    assert h.json_body["blocking_gate"]["stage"] == "02"
    assert h.json_body["blocking_gate"]["verdict"] == "PARITY_HOLD"
    assert "site_build" not in h.json_body
    # Zola launches concurrently with Typst before _step_state_update sees PARITY_HOLD,
    # but _step_zola_site_build is skipped and no site_build payload is emitted.
    assert zola_called["count"] <= 1

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "PARITY_HOLD"
    assert persisted["gates"]["02c"] == "PENDING"
    assert not any("compiled static site" in str(ev).lower() for ev in persisted.get("events", []))


def test_stage02c_compile_async_fails_after_concurrent_parity_hold_and_skips_zola(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-106"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PENDING"})
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Clean Spec\nAll verified.\n", tenant_id="internal")

    zola_called = {"count": 0}

    def _spy_zola(*args: Any, **kwargs: Any) -> str:
        zola_called["count"] += 1
        return "unexpected"

    def _set_parity_hold() -> None:
        db.update_state("internal", {"matter_id": mid, "gates": {"02": "PARITY_HOLD"}})

    monkeypatch.setattr(typst_runner, "compile_typst", _make_fake_typst_compile(on_compile=_set_parity_hold))
    monkeypatch.setattr(routes_stage02c_04, "_run_stage02c_zola_site_build", _spy_zola)

    h = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "waive_cad_check": True, "include_static_site": True, "async": True},
    )
    assert h.status_code == 202
    finished = _wait_for_job(h.json_body["job_id"])

    assert finished["status"] == "failed"
    assert finished["result"]["error"] == "STAGE_PRECONDITION_FAILED"
    assert finished["result"]["blocking_gate"]["stage"] == "02"
    assert finished["result"]["blocking_gate"]["verdict"] == "PARITY_HOLD"
    assert "site_build" not in finished["result"]
    zola_step = next(s for s in finished["steps"] if s["id"] == "zola_site_build")
    assert zola_step["status"] == "pending"
    # Zola launches concurrently with Typst before _step_state_update sees PARITY_HOLD,
    # so the background task is drained and the zola_site_build step never executes.
    assert zola_called["count"] <= 1

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "PARITY_HOLD"
    assert persisted["gates"]["02c"] == "PENDING"
    assert not any("compiled static site" in str(ev).lower() for ev in persisted.get("events", []))


def test_stage02c_compile_draining_zola_cannot_clobber_error_or_mutate_state_after_parity_hold(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-113"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PENDING"})
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Clean Spec\nAll verified.\n", tenant_id="internal")

    parity_set = threading.Event()
    zola_started = threading.Event()

    def _set_parity_hold() -> None:
        zola_started.wait(timeout=3.0)
        db.update_state("internal", {"matter_id": mid, "gates": {"02": "PARITY_HOLD"}})
        parity_set.set()

    def _slow_zola_build(out_dir: str, entity: str, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        zola_started.set()
        parity_set.wait(timeout=3.0)
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        index_html = b"<html><body>stub</body></html>"
        (out_path / "index.html").write_bytes(index_html)
        return zola_runner.ZolaBuildResult(
            zola_version="0.23.6",
            entity=entity,
            exit_code=0,
            out_dir=out_dir,
            file_count=1,
            total_bytes=len(index_html),
            index_sha256=hashlib.sha256(index_html).hexdigest(),
            manifest_sha256=hashlib.sha256(index_html).hexdigest(),
            build_log_path=kwargs.get("build_log_path"),
        )

    monkeypatch.setattr(typst_runner, "compile_typst", _make_fake_typst_compile(on_compile=_set_parity_hold))
    monkeypatch.setattr(zola_runner, "build_zola_site", _slow_zola_build)

    h = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "waive_cad_check": True, "include_static_site": True},
    )

    assert zola_started.is_set()
    assert h.status_code == 409
    assert h.json_body["error"] == "STAGE_PRECONDITION_FAILED"
    assert h.json_body["blocking_gate"]["stage"] == "02"
    assert h.json_body["blocking_gate"]["verdict"] == "PARITY_HOLD"
    assert "site_build" not in h.json_body

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "PARITY_HOLD"
    assert persisted["gates"]["02c"] == "PENDING"
    assert not any("static site" in str(ev).lower() for ev in persisted.get("events", []))


def test_stage02c_compile_sync_blocks_qa_hold_write_after_concurrent_hard_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-107"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PENDING"})
    # Require a reference photo (none attached) so _step_qa_scan enters the QA HOLD branch
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec\nAll verified.\n", tenant_id="internal")

    orig_list = doc_helpers.list_matter_objects
    mutated = {"done": False}

    def _list_and_fail_hard(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        items = orig_list(*args, **kwargs)
        if not mutated["done"]:
            mutated["done"] = True
            db.record_hard_failure("internal", mid, "Hard failure during QA scan")
        return items

    monkeypatch.setattr(doc_helpers, "list_matter_objects", _list_and_fail_hard)

    h = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "require_reference_photo": True},
    )

    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "FAILED_HARD"
    assert persisted["gates"]["02c"] != "HOLD"


def test_stage02c_compile_sync_blocks_qa_waiver_write_after_concurrent_freeze(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-108"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PENDING"})
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Clean Spec\n", tenant_id="internal")

    orig_list = doc_helpers.list_matter_objects
    mutated = {"done": False}
    compile_called = {"count": 0}

    def _list_and_freeze(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        items = orig_list(*args, **kwargs)
        if not mutated["done"]:
            mutated["done"] = True
            db.update_state("internal", {"matter_id": mid, "frozenRelease": True})
        return items

    def _spy_compile(*args: Any, **kwargs: Any) -> Any:
        compile_called["count"] += 1
        raise AssertionError("Typst compile must not run after waiver precondition conflict")

    monkeypatch.setattr(doc_helpers, "list_matter_objects", _list_and_freeze)
    monkeypatch.setattr(typst_runner, "compile_typst", _spy_compile)

    h = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "waive_cad_check": True},
    )

    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    assert compile_called["count"] == 0

    persisted = db.get_state("internal", mid)
    assert persisted["frozenRelease"] is True
    assert persisted["gates"]["02c"] == "PENDING"
    assert not any("waiver applied" in str(ev).lower() for ev in persisted.get("events", []))


# ---------------------------------------------------------------------------
# 6. POST /api/stage03m2/invoice (sync)
# ---------------------------------------------------------------------------


def test_stage03m2_invoice_sync_blocks_draft_staged_after_concurrent_hold_and_skips_gmail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-109"
    _seed_matter(
        mid,
        gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "03-m2": "PENDING"},
        isolated=False,
    )

    gmail_called = {"count": 0}

    def _spy_gmail(*args: Any, **kwargs: Any) -> dict[str, Any]:
        gmail_called["count"] += 1
        return {"status": "unexpected"}

    def _hold_02c() -> None:
        db.update_state("internal", {"matter_id": mid, "gates": {"02c": "HOLD"}})

    monkeypatch.setattr(typst_runner, "compile_typst", _make_fake_typst_compile(on_compile=_hold_02c))
    monkeypatch.setattr(integrations, "create_gmail_draft", _spy_gmail)

    h = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage03m2/invoice", {"matter_id": mid})

    assert h.status_code == 409
    assert h.json_body["error"] == "STAGE_PRECONDITION_FAILED"
    assert h.json_body["blocking_gate"]["stage"] == "02c"
    assert h.json_body["blocking_gate"]["verdict"] == "HOLD"
    assert gmail_called["count"] == 0

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02c"] == "HOLD"
    assert persisted["gates"]["03-m2"] == "PENDING"


def test_stage03m2_invoice_sync_blocks_after_concurrent_freeze_and_skips_gmail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-110"
    _seed_matter(
        mid,
        gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "03-m2": "PENDING"},
        isolated=False,
    )

    gmail_called = {"count": 0}

    def _spy_gmail(*args: Any, **kwargs: Any) -> dict[str, Any]:
        gmail_called["count"] += 1
        return {"status": "unexpected"}

    def _freeze_matter() -> None:
        db.update_state("internal", {"matter_id": mid, "frozenRelease": True})

    monkeypatch.setattr(typst_runner, "compile_typst", _make_fake_typst_compile(on_compile=_freeze_matter))
    monkeypatch.setattr(integrations, "create_gmail_draft", _spy_gmail)

    h = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage03m2/invoice", {"matter_id": mid})

    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    assert gmail_called["count"] == 0

    persisted = db.get_state("internal", mid)
    assert persisted["frozenRelease"] is True
    assert persisted["gates"]["03-m2"] == "PENDING"


# ---------------------------------------------------------------------------
# 7. POST /api/stage04/commit (sync & async)
# ---------------------------------------------------------------------------


def test_stage04_commit_sync_blocks_commit_after_concurrent_parity_hold_and_skips_sync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-111"
    _seed_matter(
        mid,
        gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "PENDING"},
        isolated=False,
    )
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec\n", tenant_id="internal")

    orig_put = doc_helpers.put_matter_text
    sync_calls = {"drive": 0, "qdrant": 0, "two_tier": 0}

    def _put_manifest_and_hold(*args: Any, **kwargs: Any) -> dict[str, Any]:
        res = orig_put(*args, **kwargs)
        db.update_state("internal", {"matter_id": mid, "gates": {"02c": "PARITY_HOLD"}})
        return res

    def _spy_drive(*args: Any, **kwargs: Any) -> dict[str, Any]:
        sync_calls["drive"] += 1
        return {"status": "unexpected"}

    def _spy_qdrant(*args: Any, **kwargs: Any) -> dict[str, Any]:
        sync_calls["qdrant"] += 1
        return {"status": "unexpected"}

    def _spy_two_tier(*args: Any, **kwargs: Any) -> dict[str, Any]:
        sync_calls["two_tier"] += 1
        return {"mode": "unexpected"}

    monkeypatch.setattr(doc_helpers, "put_matter_text", _put_manifest_and_hold)
    monkeypatch.setattr(integrations, "sync_drive_catalog", _spy_drive)
    monkeypatch.setattr(integrations, "push_qdrant_768d", _spy_qdrant)
    monkeypatch.setattr(integrations, "push_two_tier", _spy_two_tier)

    h = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": mid})

    assert h.status_code == 409
    assert h.json_body["error"] == "STAGE_PRECONDITION_FAILED"
    assert h.json_body["blocking_gate"]["stage"] == "02c"
    assert h.json_body["blocking_gate"]["verdict"] == "PARITY_HOLD"
    assert sync_calls == {"drive": 0, "qdrant": 0, "two_tier": 0}

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02c"] == "PARITY_HOLD"
    assert persisted["gates"]["04"] == "PENDING"


def test_stage04_commit_async_fails_after_concurrent_hard_failure_and_skips_sync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-112"
    _seed_matter(
        mid,
        gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "PENDING"},
        isolated=False,
    )
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec\n", tenant_id="internal")

    orig_put = doc_helpers.put_matter_text
    sync_calls = {"drive": 0, "qdrant": 0, "two_tier": 0}

    def _put_manifest_and_fail_hard(*args: Any, **kwargs: Any) -> dict[str, Any]:
        res = orig_put(*args, **kwargs)
        db.record_hard_failure("internal", mid, "Hard failure during async Stage 04 commit")
        return res

    def _spy_drive(*args: Any, **kwargs: Any) -> dict[str, Any]:
        sync_calls["drive"] += 1
        return {"status": "unexpected"}

    def _spy_qdrant(*args: Any, **kwargs: Any) -> dict[str, Any]:
        sync_calls["qdrant"] += 1
        return {"status": "unexpected"}

    def _spy_two_tier(*args: Any, **kwargs: Any) -> dict[str, Any]:
        sync_calls["two_tier"] += 1
        return {"mode": "unexpected"}

    monkeypatch.setattr(doc_helpers, "put_matter_text", _put_manifest_and_fail_hard)
    monkeypatch.setattr(integrations, "sync_drive_catalog", _spy_drive)
    monkeypatch.setattr(integrations, "push_qdrant_768d", _spy_qdrant)
    monkeypatch.setattr(integrations, "push_two_tier", _spy_two_tier)

    h = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage04/commit",
        {"matter_id": mid, "async": True},
    )
    assert h.status_code == 202
    finished = _wait_for_job(h.json_body["job_id"])

    assert finished["status"] == "failed"
    assert finished["result"]["error"] == "MATTER_FROZEN"
    assert finished["result"]["matter_id"] == mid
    assert sync_calls == {"drive": 0, "qdrant": 0, "two_tier": 0}

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "FAILED_HARD"
    assert persisted["frozenRelease"] is True
    assert persisted["gates"]["04"] == "REVOKED"
