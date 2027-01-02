"""Regression tests for Stage 05 fail-closed hash, hard-fail, and matter quality gates."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import doc_helpers  # noqa: E402
import integrations  # noqa: E402
import quality_gates  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02c_04  # noqa: E402
import stage_guards  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str, tenant_id: str = "internal") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        return None


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_BUCKET", raising=False)
    doc_helpers.reset_storage_cache()
    db.reset_init_state()
    db.init_db()
    return data_dir


def _seed_committed_matter(
    tenant_id: str,
    matter_id: str,
    *,
    revision: str = "v1.1",
    frozen: bool = False,
) -> None:
    db.create_matter(tenant_id, matter_id, entity="SpatialOps", isolated=True)
    committed_verdict = stage_guards.format_committed_verdict(revision)
    db.update_state(
        tenant_id,
        {
            "matter_id": matter_id,
            "revision": revision,
            "isolated": True,
            "frozenRelease": frozen,
            "gates": {
                "03-m1": "APPROVED",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "04": committed_verdict,
            },
        },
        allow_quote_approval=True,
    )


def _write_pdf_and_sidecar(
    matter_id: str,
    tenant_id: str,
    pdf_name: str,
    meta_name: str,
    pdf_bytes: bytes,
    *,
    stage: str = "02c",
    revision: str = "v1.1",
    scope: str = "root",
) -> None:
    doc_helpers.put_matter_bytes(
        matter_id,
        pdf_name,
        pdf_bytes,
        tenant_id=tenant_id,
        content_type="application/pdf",
        scope=scope,
    )
    meta: dict[str, Any] = {
        "tenant_id": tenant_id,
        "matter_id": matter_id,
        "revision": revision,
        "stage": stage,
        "brand": "spatialops",
        "pdf_file": pdf_name,
        "pdf_bytes": len(pdf_bytes),
        "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "typst_version": "typst 0.15.1",
    }
    doc_helpers.put_matter_text(
        matter_id,
        meta_name,
        json.dumps(meta, indent=2),
        tenant_id=tenant_id,
        content_type="application/json; charset=utf-8",
        scope=scope,
    )


def _commit_stage04(
    monkeypatch: pytest.MonkeyPatch,
    tenant_id: str,
    matter_id: str,
) -> None:
    monkeypatch.setattr(integrations, "sync_drive_catalog", lambda manifest, path: {"status": "ok"})
    monkeypatch.setattr(integrations, "push_qdrant_768d", lambda manifest, state=None: {"status": "BLOCKED"})
    h = _DummyHandler("/api/stage04/commit", tenant_id=tenant_id)
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": matter_id})
    assert h.status_code == 200


# ---------------------------------------------------------------------------
# 1. record_hard_failure revokes Gate 04 in both SQLite and Postgres paths
# ---------------------------------------------------------------------------


def test_record_hard_failure_revokes_gate_04_in_sqlite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-001"
    _seed_committed_matter("internal", mid)
    assert db.get_state("internal", mid)["gates"]["04"] == "COMMITTED_V1_1"

    updated = db.record_hard_failure("internal", mid, "Post-commit structural failure")
    assert updated["frozenRelease"] is True
    assert updated["gates"]["02"] == "FAILED_HARD"
    assert updated["gates"]["04"] == "REVOKED"
    assert updated["gates"]["05"] == "TRIAGE_OPEN"


def test_record_hard_failure_revokes_gate_04_in_postgres_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-002"
    executed: list[tuple[str, tuple[Any, ...]]] = []

    class _FakeResult:
        def __init__(self, row: Any) -> None:
            self._row = row

        def fetchone(self) -> Any:
            return self._row

    class _FakePgConn:
        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakeResult:
            executed.append((sql, params))
            if sql.startswith("SELECT 1 FROM matters"):
                return _FakeResult((1,))
            return _FakeResult(None)

    @contextlib.contextmanager
    def _fake_pg_transaction(tenant_id: str):
        assert tenant_id == "internal"
        yield _FakePgConn()

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)
    monkeypatch.setattr(
        db,
        "_read_state",
        lambda conn, tid, m: {
            "tenant_id": tid,
            "matter_id": m,
            "frozenRelease": True,
            "gates": {"02": "FAILED_HARD", "04": "REVOKED", "05": "TRIAGE_OPEN"},
        },
    )

    state = db.record_hard_failure("internal", mid, "Postgres hard failure")
    assert state["gates"]["04"] == "REVOKED"

    gate_upserts = [
        (params[2], params[3])
        for sql, params in executed
        if "INSERT INTO stage_gates" in sql
    ]
    assert ("02", "FAILED_HARD") in gate_upserts
    assert ("04", "REVOKED") in gate_upserts
    assert ("05", "TRIAGE_OPEN") in gate_upserts


# ---------------------------------------------------------------------------
# 2. Hard-failed vs valid frozen release behavior on GET /api/stage05/bundle
# ---------------------------------------------------------------------------


def test_stage05_bundle_blocks_failed_hard_even_when_gate_04_committed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-003"
    _seed_committed_matter("internal", mid, frozen=True)
    # Force gate 02 to FAILED_HARD while keeping gate 04 COMMITTED_V1_1
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"02": "FAILED_HARD", "04": "COMMITTED_V1_1"}},
        allow_protected_gates=True,
    )

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h)
    assert h.status_code == 409
    assert h.wfile.getvalue() == b""
    assert h.json_body["error"] == "MATTER_FAILED_HARD"
    assert h.json_body["blocking_gate"]["stage"] == "02"
    assert h.json_body["blocking_gate"]["verdict"] == "FAILED_HARD"


def test_stage05_bundle_blocks_matter_marked_failed_hard_after_stage04_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-004"
    db.create_matter("internal", mid, entity="SpatialOps", isolated=True)
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
    )
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec\n", tenant_id="internal")
    _commit_stage04(monkeypatch, "internal", mid)

    # Trigger /api/matter/fail_hard after Stage 04 commit
    h_fail = _DummyHandler("/api/matter/fail_hard")
    routes_stage01.handle_post_stage01(
        h_fail, "/api/matter/fail_hard", {"matter_id": mid, "reason": "Late tolerance defect"}
    )
    assert h_fail.status_code == 200
    assert h_fail.json_body["state"]["gates"]["04"] == "REVOKED"

    h_bundle = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_bundle)
    assert h_bundle.status_code == 409
    assert h_bundle.wfile.getvalue() == b""
    assert h_bundle.json_body["error"] == "MATTER_FAILED_HARD"


def test_stage05_bundle_allows_valid_frozen_release_and_records_verified_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-005"
    db.create_matter("internal", mid, entity="SpatialOps", isolated=True)
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
    )
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Valid Spec\n", tenant_id="internal")
    _write_pdf_and_sidecar(
        mid, "internal", f"{mid}_Deliverable_v1.1.pdf", f"{mid}_Deliverable_v1.1.meta.json", b"%PDF-1.7 deliverable", stage="02c"
    )
    _write_pdf_and_sidecar(
        mid, "internal", f"{mid}_Invoice_v1.1.pdf", f"{mid}_Invoice_v1.1.meta.json", b"%PDF-1.7 invoice", stage="03-m2"
    )
    _commit_stage04(monkeypatch, "internal", mid)

    # Mark as a normal frozen release (not FAILED_HARD)
    db.update_state("internal", {"matter_id": mid, "frozenRelease": True})

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h)
    assert h.status_code == 200
    with zipfile.ZipFile(io.BytesIO(h.wfile.getvalue()), "r") as zf:
        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert manifest["sha256_verified"] is True
        assert manifest["frozen_release"] is True
        assert manifest["verified_sidecar_count"] == 2
        assert manifest["catalog_manifest_present"] is True
        assert manifest["verified_catalog_count"] == 5
        assert manifest["quality_gate_passed"] is True


# ---------------------------------------------------------------------------
# 3. Unreadable / missing flat object fails closed with HTTP 409
# ---------------------------------------------------------------------------


def test_stage05_bundle_returns_409_on_unreadable_or_missing_flat_object(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-006"
    _seed_committed_matter("internal", mid)
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec\n", tenant_id="internal")

    # Case A: get_matter_bytes returns None for a listed flat object
    monkeypatch.setattr(doc_helpers, "get_matter_bytes", lambda *a, **kw: None)
    h_none = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_none)
    assert h_none.status_code == 409
    assert h_none.wfile.getvalue() == b""
    assert h_none.json_body["error"] == "bundle_integrity_error"
    assert h_none.json_body["file"] == f"{mid}_Spec_v1.1.md"

    # Case B: get_matter_bytes raises ValueError / OSError
    def _raise_err(*_a: Any, **_kw: Any) -> bytes:
        raise ValueError("corrupted object key")

    monkeypatch.setattr(doc_helpers, "get_matter_bytes", _raise_err)
    h_err = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_err)
    assert h_err.status_code == 409
    assert h_err.wfile.getvalue() == b""
    assert h_err.json_body["error"] == "bundle_integrity_error"


# ---------------------------------------------------------------------------
# 4. .meta.json sidecar verification fails closed on tampering / mismatch
# ---------------------------------------------------------------------------


def test_stage05_bundle_returns_409_on_tampered_pdf_or_bad_sidecar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-007"
    _seed_committed_matter("internal", mid)
    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    _write_pdf_and_sidecar(mid, "internal", pdf_name, meta_name, b"%PDF-1.7 original")

    # 1. Tamper with PDF after compile without updating .meta.json
    doc_helpers.put_matter_bytes(mid, pdf_name, b"%PDF-1.7 TAMPERED!", tenant_id="internal", scope="root")
    h_tamper = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_tamper)
    assert h_tamper.status_code == 409
    assert h_tamper.wfile.getvalue() == b""
    assert h_tamper.json_body["error"] == "PDF_INTEGRITY_FAILED"
    assert h_tamper.json_body["sidecar"] == meta_name

    # 2. Mismatched tenant_id in sidecar
    _write_pdf_and_sidecar(mid, "internal", pdf_name, meta_name, b"%PDF-1.7 original")
    bad_meta = {
        "tenant_id": "other-tenant",
        "matter_id": mid,
        "pdf_file": pdf_name,
        "pdf_bytes": len(b"%PDF-1.7 original"),
        "pdf_sha256": hashlib.sha256(b"%PDF-1.7 original").hexdigest(),
    }
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(bad_meta), tenant_id="internal", scope="root")
    h_tenant = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_tenant)
    assert h_tenant.status_code == 409
    assert h_tenant.json_body["error"] == "PDF_INTEGRITY_FAILED"

    # 3. Missing target PDF referenced by sidecar
    orphan_meta = f"{mid}_Invoice_v1.1.meta.json"
    doc_helpers.put_matter_text(
        mid,
        orphan_meta,
        json.dumps(
            {
                "tenant_id": "internal",
                "matter_id": mid,
                "pdf_file": f"{mid}_Invoice_v1.1.pdf",
                "pdf_bytes": 12,
                "pdf_sha256": "a" * 64,
                "typst_version": "typst 0.15.1",
            }
        ),
        tenant_id="internal",
        scope="root",
    )
    _write_pdf_and_sidecar(mid, "internal", pdf_name, meta_name, b"%PDF-1.7 original")
    h_missing = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_missing)
    assert h_missing.status_code == 409
    assert h_missing.json_body["error"] == "sidecar_integrity_error"
    assert "Missing target PDF" in h_missing.json_body["detail"]


# ---------------------------------------------------------------------------
# 5. Stage 04 catalog manifest verification fails closed on deleted/altered artifacts
# ---------------------------------------------------------------------------


def test_stage05_bundle_returns_409_on_deleted_or_altered_catalog_artifact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-008"
    db.create_matter("internal", mid, entity="SpatialOps", isolated=True)
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
    )
    spec_name = f"{mid}_Spec_v1.1.md"
    doc_helpers.put_matter_text(mid, spec_name, "# Original Spec\n", tenant_id="internal")
    _commit_stage04(monkeypatch, "internal", mid)

    # 1. Alter artifact after Stage 04 commit
    doc_helpers.put_matter_text(mid, spec_name, "# Altered Spec!\n", tenant_id="internal")
    h_altered = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_altered)
    assert h_altered.status_code == 409
    assert h_altered.wfile.getvalue() == b""
    assert h_altered.json_body["error"] == "catalog_integrity_error"
    assert spec_name in h_altered.json_body["detail"]

    # 2. Delete artifact after Stage 04 commit
    spec_path = data_dir / "tenants" / "internal" / mid / spec_name
    spec_path.unlink()
    h_deleted = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_deleted)
    assert h_deleted.status_code == 409
    assert h_deleted.wfile.getvalue() == b""
    assert h_deleted.json_body["error"] == "catalog_integrity_error"
    assert "Missing committed catalog artifact" in h_deleted.json_body["detail"]


# ---------------------------------------------------------------------------
# 6. Matter-scoped FAILED_HARD_LESSON and CAD_TEMPLATE_MISMATCH quality gates
# ---------------------------------------------------------------------------


def test_stage05_bundle_blocks_failed_hard_lesson_and_preserves_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid_clean = "MAT-20261227-009"
    mid_bad = "MAT-20261227-010"
    _seed_committed_matter("internal", mid_clean)
    _seed_committed_matter("internal", mid_bad)
    doc_helpers.put_matter_text(mid_clean, f"{mid_clean}_Spec_v1.1.md", "# Clean\n", tenant_id="internal")
    doc_helpers.put_matter_text(mid_bad, f"{mid_bad}_Spec_v1.1.md", "# Bad\n", tenant_id="internal")

    # Write a FAILED_HARD lesson ONLY for mid_bad
    doc_helpers.append_lesson(mid_bad, "\n## FAILED_HARD Entry\n- Reason: failed\n", tenant_id="internal")

    # mid_bad is blocked with 409 quality_gate_failed
    h_bad = _DummyHandler(f"/api/stage05/bundle?matter_id={mid_bad}")
    routes_get.handle_get(h_bad)
    assert h_bad.status_code == 409
    assert h_bad.wfile.getvalue() == b""
    assert h_bad.json_body["error"] == "quality_gate_failed"
    assert any(fl["kind"] == "FAILED_HARD_LESSON" for fl in h_bad.json_body["flares"])

    # mid_clean in the same tenant is NOT affected by mid_bad's lesson
    h_clean = _DummyHandler(f"/api/stage05/bundle?matter_id={mid_clean}")
    routes_get.handle_get(h_clean)
    assert h_clean.status_code == 200


def test_stage05_bundle_blocks_cad_template_mismatch_and_allows_valid_enclosure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid_mismatch = "MAT-20261227-011"
    mid_ok = "MAT-20261227-012"
    _seed_committed_matter("internal", mid_mismatch)
    _seed_committed_matter("internal", mid_ok)

    doc_helpers.put_matter_text(
        mid_mismatch,
        f"{mid_mismatch}_Parametric_v1.1.scad",
        "// Parametric Enclosure / Mounting Plate\n// Project: Balsa Mustang Glider Wing\ncube([10,10,10]);\n",
        tenant_id="internal",
    )
    h_mismatch = _DummyHandler(f"/api/stage05/bundle?matter_id={mid_mismatch}")
    routes_get.handle_get(h_mismatch)
    assert h_mismatch.status_code == 409
    assert h_mismatch.wfile.getvalue() == b""
    assert h_mismatch.json_body["error"] == "quality_gate_failed"
    assert any(fl["kind"] == "CAD_TEMPLATE_MISMATCH" for fl in h_mismatch.json_body["flares"])

    # Legitimate enclosure SCAD without non-box keywords passes
    doc_helpers.put_matter_text(
        mid_ok,
        f"{mid_ok}_Parametric_v1.1.scad",
        "// Parametric Enclosure / Mounting Plate\n// Project: DIN Rail Sensor Box\ncube([50,40,20]);\n",
        tenant_id="internal",
    )
    h_ok = _DummyHandler(f"/api/stage05/bundle?matter_id={mid_ok}")
    routes_get.handle_get(h_ok)
    assert h_ok.status_code == 200
    assert quality_gates.detect_cad_template_mismatch("// Parametric Enclosure / Mounting Plate\n// Balsa flyer") is True
    assert quality_gates.detect_cad_template_mismatch("// Parametric Enclosure / Mounting Plate\n// Sensor box") is False


def test_verify_pdf_sidecars_pre_verified_still_enforces_tenant_matter_and_catches_orphans(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Pre-verified fast path must still fail closed with sidecar_integrity_error on orphans or missing tenant/matter."""
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-013"
    _seed_committed_matter("internal", mid)

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    pdf_bytes = b"%PDF-1.7 valid deliverable"
    pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()

    # 1. Direct verify_pdf_sidecars: incomplete pre_verified_pdfs (missing tenant_id/matter_id)
    #    must NOT bypass validation of a sidecar missing tenant_id or matter_id.
    for missing_field in ("tenant_id", "matter_id"):
        bad_meta = {
            "tenant_id": "internal",
            "matter_id": mid,
            "pdf_file": pdf_name,
            "pdf_bytes": len(pdf_bytes),
            "pdf_sha256": pdf_sha,
            "typst_version": "typst 0.15.1",
        }
        del bad_meta[missing_field]
        raw_bad_meta = json.dumps(bad_meta).encode("utf-8")
        bad_meta_sha = hashlib.sha256(raw_bad_meta).hexdigest()
        flat_by_name = {
            pdf_name: (pdf_bytes, pdf_sha),
            meta_name: (raw_bad_meta, bad_meta_sha),
        }
        incomplete_pre = [
            {
                "name": pdf_name,
                "sidecar": meta_name,
                "pdf_sha256": pdf_sha,
                "pdf_bytes": len(pdf_bytes),
                "sidecar_sha256": bad_meta_sha,
                "verified": True,
                # Deliberately omit tenant_id/matter_id on pre-verified record
            }
        ]
        with pytest.raises(quality_gates.BundleIntegrityError) as exc_info:
            quality_gates.verify_pdf_sidecars(
                mid, "internal", flat_by_name, pre_verified_pdfs=incomplete_pre
            )
        assert exc_info.value.error_code == "sidecar_integrity_error"
        assert f"missing required {missing_field}" in exc_info.value.detail

    # 2. End-to-end Stage 05 bundle: valid pre-verified PDF + extra sidecar missing tenant_id
    #    must still trigger HTTP 409 sidecar_integrity_error.
    _write_pdf_and_sidecar(mid, "internal", pdf_name, meta_name, pdf_bytes)
    extra_full_meta = f"{pdf_name}.meta.json"
    bad_extra = {
        "matter_id": mid,
        "pdf_file": pdf_name,
        "pdf_bytes": len(pdf_bytes),
        "pdf_sha256": pdf_sha,
        "typst_version": "typst 0.15.1",
    }
    doc_helpers.put_matter_text(mid, extra_full_meta, json.dumps(bad_extra), tenant_id="internal", scope="root")
    h_missing_tid = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_missing_tid)
    assert h_missing_tid.status_code == 409
    assert h_missing_tid.json_body["error"] == "sidecar_integrity_error"
    assert "missing required tenant_id" in h_missing_tid.json_body["detail"]

    # 3. End-to-end Stage 05 bundle: valid pre-verified PDF + extra sidecar missing matter_id
    bad_extra_mid = {
        "tenant_id": "internal",
        "pdf_file": pdf_name,
        "pdf_bytes": len(pdf_bytes),
        "pdf_sha256": pdf_sha,
        "typst_version": "typst 0.15.1",
    }
    doc_helpers.put_matter_text(mid, extra_full_meta, json.dumps(bad_extra_mid), tenant_id="internal", scope="root")
    h_missing_mid = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_missing_mid)
    assert h_missing_mid.status_code == 409
    assert h_missing_mid.json_body["error"] == "sidecar_integrity_error"
    assert "missing required matter_id" in h_missing_mid.json_body["detail"]
