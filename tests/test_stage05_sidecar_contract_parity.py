"""Tests for the canonical PDF .meta.json sidecar contract and Stage 05 verification parity."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import print_pack  # noqa: E402
import quality_gates  # noqa: E402
import routes_get  # noqa: E402
import routes_stage02c_04  # noqa: E402
import stage_guards  # noqa: E402
import typst_runner  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str, tenant_id: str = "internal") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, key: str, value: str) -> None:
        self.headers_out[key] = value

    def end_headers(self) -> None:
        return None

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload


def _init_temp_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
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


def _install_fake_typst_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub subprocess.run for typst --version and typst compile while exercising compile_typst end-to-end."""

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, "typst 0.15.1 (test-build)\n", "")
        if len(cmd) >= 4 and cmd[1] == "compile":
            out_pdf = Path(cmd[-1])
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            out_pdf.write_bytes(f"%PDF-1.7 deterministic test bytes for {out_pdf.name}".encode("utf-8"))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"Unexpected subprocess command: {cmd}")

    monkeypatch.setattr(typst_runner.subprocess, "run", _fake_run)


def _seed_stage05_ready_matter(tenant_id: str, matter_id: str) -> None:
    db.create_matter(tenant_id, matter_id, entity="SpatialOps", isolated=True)
    db.update_state(
        tenant_id,
        {
            "matter_id": matter_id,
            "revision": "v1.1",
            "nickname": "Orbit Fixture",
            "intake_summary": "Precision fixture assembly",
            "gates": {
                "03-m1": "APPROVED",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "03-m2": "DRAFT_STAGED",
                "04": "COMMITTED_V1_1",
            },
        },
        allow_quote_approval=True,
    )


def _assert_canonical_matter_sidecar(
    meta: dict[str, Any],
    *,
    tenant_id: str,
    matter_id: str,
    pdf_path: Path,
) -> None:
    pdf_bytes = pdf_path.read_bytes()
    assert meta["tenant_id"] == tenant_id
    assert meta["matter_id"] == matter_id
    assert meta["pdf"] == pdf_path.name
    assert meta["pdf_file"] == pdf_path.name
    assert meta["pdf_bytes"] == len(pdf_bytes)
    assert meta["pdf_sha256"] == hashlib.sha256(pdf_bytes).hexdigest()
    assert isinstance(meta["compiled_at"], str) and meta["compiled_at"]
    assert isinstance(meta["build_timestamp"], str) and meta["build_timestamp"]
    assert isinstance(meta["creation_timestamp"], int)
    assert isinstance(meta["brand"], str) and meta["brand"]
    assert isinstance(meta["white_label"], bool)
    assert typst_runner.is_pinned_typst_version(meta["typst_version"])


def test_compile_typst_integrated_sidecar_writer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_fake_typst_subprocess(monkeypatch)
    typ_file = tmp_path / "sample.typ"
    typ_file.write_text("= Sample\n", encoding="utf-8")
    pdf_file = tmp_path / "MAT-20261228-001_Sample_v1.1.pdf"

    res = typst_runner.compile_typst(
        str(typ_file),
        str(pdf_file),
        "SpatialOps",
        tenant_id="tenant-acme",
        matter_id="MAT-20261228-001",
        build_timestamp="2026-12-28T00:00:00Z",
        creation_timestamp=1798416000,
        write_sidecar=True,
        sidecar_extra={"stage": "02c", "revision": "v1.1"},
    )
    assert res.meta_path is not None
    assert res.meta is not None
    meta_on_disk = json.loads(Path(res.meta_path).read_text(encoding="utf-8"))
    assert meta_on_disk == res.meta
    _assert_canonical_matter_sidecar(
        meta_on_disk,
        tenant_id="tenant-acme",
        matter_id="MAT-20261228-001",
        pdf_path=pdf_file,
    )
    assert meta_on_disk["stage"] == "02c"
    assert meta_on_disk["revision"] == "v1.1"


def test_all_six_pdf_producers_emit_canonical_sidecars_and_pass_stage05_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_env(monkeypatch, tmp_path)
    _install_fake_typst_subprocess(monkeypatch)

    tenant_id = "tenant-parity"
    mid = "MAT-20261228-100"
    _seed_stage05_ready_matter(tenant_id, mid)
    tdir = data_dir / "tenants" / tenant_id
    mdir = tdir / mid
    mdir.mkdir(parents=True, exist_ok=True)

    # 1. Stage 01 Discovery Brief, Stage 03-M1 Quote/SOW, Stage 04 Handoff Sign-Off (lifecycle compiler)
    for route_path, _template_key in (
        ("/api/stage01/discovery_brief", "discovery_brief"),
        ("/api/stage03m1/quote_sow", "quote_sow"),
        ("/api/stage04/handoff_signoff", "handoff_signoff"),
    ):
        h = _DummyHandler(route_path, tenant_id=tenant_id)
        handled = routes_stage02c_04.handle_post_stage02c_04(
            h,
            route_path,
            {"matter_id": mid, "rev": "v1.1"},
        )
        assert handled is True
        assert h.status_code == 200, f"{route_path} failed: {h.json_body}"
        pdf_path = mdir / h.json_body["pdf_file"]
        meta_path = mdir / h.json_body["meta_file"]
        assert pdf_path.is_file()
        assert meta_path.is_file()
        _assert_canonical_matter_sidecar(
            json.loads(meta_path.read_text(encoding="utf-8")),
            tenant_id=tenant_id,
            matter_id=mid,
            pdf_path=pdf_path,
        )

    # 2. Dynamic template via POST /api/templates/compile
    h_dyn = _DummyHandler("/api/templates/compile", tenant_id=tenant_id)
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_dyn,
        "/api/templates/compile",
        {"matter_id": mid, "template": "field_runsheet", "revision": "v1.1"},
    )
    assert h_dyn.status_code == 200, f"/api/templates/compile failed: {h_dyn.json_body}"
    dyn_pdf = mdir / h_dyn.json_body["pdf_file"]
    dyn_meta = mdir / h_dyn.json_body["meta_file"]
    _assert_canonical_matter_sidecar(
        json.loads(dyn_meta.read_text(encoding="utf-8")),
        tenant_id=tenant_id,
        matter_id=mid,
        pdf_path=dyn_pdf,
    )

    # 3. Matter-scoped Print Pack single via POST /api/print-pack/compile
    h_pp = _DummyHandler("/api/print-pack/compile", tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_pp,
        "/api/print-pack/compile",
        {
            "matter_id": mid,
            "template": "datasheet",
            "filename_prefix": f"{mid}_datasheet_v1_1",
            "payload": {"title": "Orbit Fixture Overview"},
        },
    )
    assert h_pp.status_code == 200, f"/api/print-pack/compile failed: {h_pp.json_body}"
    pp_pdf = mdir / h_pp.json_body["pdf_file"]
    pp_meta = mdir / h_pp.json_body["meta_file"]
    _assert_canonical_matter_sidecar(
        json.loads(pp_meta.read_text(encoding="utf-8")),
        tenant_id=tenant_id,
        matter_id=mid,
        pdf_path=pp_pdf,
    )

    # 4. Matter-scoped Print Pack batch via POST /api/print-pack/batch
    h_batch = _DummyHandler("/api/print-pack/batch", tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_batch,
        "/api/print-pack/batch",
        {
            "matter_id": mid,
            "items": [
                {
                    "template": "datasheet",
                    "filename_prefix": f"{mid}_batch_datasheet_v1_1",
                    "payload": {"title": "Batch Datasheet"},
                }
            ],
        },
    )
    assert h_batch.status_code == 200, f"/api/print-pack/batch failed: {h_batch.json_body}"
    batch_item = h_batch.json_body["items"][0]
    batch_pdf = mdir / batch_item["pdf_file"]
    batch_meta = mdir / batch_item["meta_file"]
    _assert_canonical_matter_sidecar(
        json.loads(batch_meta.read_text(encoding="utf-8")),
        tenant_id=tenant_id,
        matter_id=mid,
        pdf_path=batch_pdf,
    )

    # 5. Stage 03-M2 Invoice via POST /api/stage03m2/invoice
    h_inv = _DummyHandler("/api/stage03m2/invoice", tenant_id=tenant_id)
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_inv,
        "/api/stage03m2/invoice",
        {"matter_id": mid, "revision": "v1.1", "amount_usd": 1250},
    )
    assert h_inv.status_code == 200, f"/api/stage03m2/invoice failed: {h_inv.json_body}"
    inv_pdf = tdir / f"INV-{mid}_v1.1.pdf"
    inv_meta = tdir / f"INV-{mid}_v1.1.meta.json"
    _assert_canonical_matter_sidecar(
        json.loads(inv_meta.read_text(encoding="utf-8")),
        tenant_id=tenant_id,
        matter_id=mid,
        pdf_path=inv_pdf,
    )

    # 6. Stage 02c Deliverable via POST /api/stage02c/compile
    h_02c = _DummyHandler("/api/stage02c/compile", tenant_id=tenant_id)
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_02c,
        "/api/stage02c/compile",
        {"matter_id": mid, "revision": "v1.1"},
    )
    assert h_02c.status_code == 200, f"/api/stage02c/compile failed: {h_02c.json_body}"
    deliv_pdf = mdir / f"{mid}_Deliverable_v1.1.pdf"
    deliv_meta = mdir / f"{mid}_Deliverable_v1.1.meta.json"
    _assert_canonical_matter_sidecar(
        json.loads(deliv_meta.read_text(encoding="utf-8")),
        tenant_id=tenant_id,
        matter_id=mid,
        pdf_path=deliv_pdf,
    )

    # Re-confirm Gate 04 committed so Stage 05 export runs cleanly
    db.update_state(
        tenant_id,
        {"matter_id": mid, "gates": {"04": "COMMITTED_V1_1"}},
        allow_protected_gates=True,
    )
    state = db.get_state(tenant_id, mid)

    # Both pre-export stage guard AND GET /api/stage05/bundle pass with all 8 compiled PDFs
    ok_guard, guard_status, guard_payload = stage_guards.check_route_artifact_preconditions(
        "GET /api/stage05/bundle", state, tenant_id=tenant_id, matter_id=mid
    )
    assert ok_guard is True
    assert guard_status == 200
    assert len(guard_payload["pdf_verifications"]) == 8

    h_bundle = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id=tenant_id)
    routes_get.handle_get(h_bundle)
    assert h_bundle.status_code == 200, f"Stage 05 bundle failed: {h_bundle.json_body}"
    with zipfile.ZipFile(io.BytesIO(h_bundle.wfile.getvalue()), "r") as zf:
        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert manifest["sha256_verified"] is True
        assert manifest["verified_sidecar_count"] == 8
        assert len(manifest["pdf_verifications"]) == 8


def test_standalone_print_pack_writes_tenant_and_typst_version_without_matter_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_env(monkeypatch, tmp_path)
    _install_fake_typst_subprocess(monkeypatch)
    tenant_id = "tenant-standalone"

    h = _DummyHandler("/api/print-pack/compile", tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h,
        "/api/print-pack/compile",
        {
            "template": "datasheet",
            "filename_prefix": "standalone_datasheet",
            "payload": {"title": "Tenant Promo Datasheet"},
        },
    )
    assert h.status_code == 200, f"Standalone print pack failed: {h.json_body}"

    pp_dir = data_dir / "tenants" / tenant_id / "print_pack"
    pdf_path = pp_dir / h.json_body["pdf_file"]
    meta_path = pp_dir / h.json_body["meta_file"]
    assert pdf_path.is_file()
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["tenant_id"] == tenant_id
    assert "matter_id" not in meta
    assert typst_runner.is_pinned_typst_version(meta["typst_version"])
    assert meta["pdf"] == pdf_path.name
    assert meta["pdf_file"] == pdf_path.name
    assert meta["pdf_bytes"] == len(pdf_path.read_bytes())
    assert meta["pdf_sha256"] == hashlib.sha256(pdf_path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "case_name,mutate_meta,expected_substr",
    [
        (
            "missing_tenant_id",
            lambda m: {k: v for k, v in m.items() if k != "tenant_id"},
            "missing required tenant_id",
        ),
        (
            "mismatched_tenant_id",
            lambda m: {**m, "tenant_id": "tenant-wrong"},
            "tenant_id mismatch",
        ),
        (
            "missing_matter_id",
            lambda m: {k: v for k, v in m.items() if k != "matter_id"},
            "missing required matter_id",
        ),
        (
            "mismatched_matter_id",
            lambda m: {**m, "matter_id": "MAT-20261228-999"},
            "matter_id mismatch",
        ),
        (
            "missing_typst_version",
            lambda m: {k: v for k, v in m.items() if k != "typst_version"},
            "missing required typst_version",
        ),
        (
            "unpinned_typst_version",
            lambda m: {**m, "typst_version": "typst 0.14.0"},
            "typst_version mismatch",
        ),
        (
            "tampered_sha256",
            lambda m: {**m, "pdf_sha256": "0" * 64},
            "SHA-256 mismatch",
        ),
    ],
)
def test_stage05_parity_between_stage_guards_quality_gates_and_bundle_export(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case_name: str,
    mutate_meta: Any,
    expected_substr: str,
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    tenant_id = "tenant-alpha"
    mid = "MAT-20261228-200"
    _seed_stage05_ready_matter(tenant_id, mid)

    pdf_name = f"{mid}_QuoteSOW_v1.1.pdf"
    meta_name = f"{mid}_QuoteSOW_v1.1.meta.json"
    pdf_bytes = f"%PDF-1.7 parity test {case_name}".encode("utf-8")
    valid_meta = typst_runner.build_sidecar_metadata(
        pdf_name,
        pdf_bytes=len(pdf_bytes),
        pdf_sha256=hashlib.sha256(pdf_bytes).hexdigest(),
        typst_version="typst 0.15.1",
        brand="spatialops",
        white_label=False,
        tenant_id=tenant_id,
        matter_id=mid,
        extra={"stage": "03-m1", "revision": "v1.1"},
    )
    bad_meta = mutate_meta(valid_meta)
    bad_meta_bytes = json.dumps(bad_meta).encode("utf-8")

    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_bytes, tenant_id=tenant_id, scope="workspace")
    doc_helpers.put_matter_bytes(mid, meta_name, bad_meta_bytes, tenant_id=tenant_id, scope="workspace")

    # 1. stage_guards.check_route_artifact_preconditions fails with 409 PDF_INTEGRITY_FAILED
    state = db.get_state(tenant_id, mid)
    ok_guard, code, payload = stage_guards.check_route_artifact_preconditions(
        "GET /api/stage05/bundle", state, tenant_id=tenant_id, matter_id=mid
    )
    assert ok_guard is False
    assert code == 409
    assert payload["error"] == "PDF_INTEGRITY_FAILED"
    assert expected_substr in payload["detail"]

    # 2. quality_gates.verify_pdf_sidecars fails with sidecar_integrity_error and identical reason
    flat_by_name = {
        pdf_name: (pdf_bytes, hashlib.sha256(pdf_bytes).hexdigest()),
        meta_name: (bad_meta_bytes, hashlib.sha256(bad_meta_bytes).hexdigest()),
    }
    with pytest.raises(quality_gates.BundleIntegrityError) as exc_info:
        quality_gates.verify_pdf_sidecars(mid, tenant_id, flat_by_name)
    assert exc_info.value.error_code == "sidecar_integrity_error"
    assert expected_substr in exc_info.value.detail

    # 3. GET /api/stage05/bundle fails closed with HTTP 409 and zero ZIP bytes
    h_bundle = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id=tenant_id)
    routes_get.handle_get(h_bundle)
    assert h_bundle.status_code == 409
    assert h_bundle.wfile.getvalue() == b""
    assert h_bundle.json_body["error"] == "PDF_INTEGRITY_FAILED"
    assert expected_substr in h_bundle.json_body["detail"]


def test_branding_compile_dynamic_template_emits_canonical_sidecar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    _install_fake_typst_subprocess(monkeypatch)
    out_pdf = tmp_path / "MAT-20261228-300_FieldRunsheet_v1.1.pdf"

    res = branding.compile_dynamic_template(
        "field_runsheet",
        str(out_pdf),
        "SpatialOps",
        tenant_id="tenant-dyn",
        matter_id="MAT-20261228-300",
    )
    meta = json.loads(Path(res["meta_path"]).read_text(encoding="utf-8"))
    _assert_canonical_matter_sidecar(
        meta,
        tenant_id="tenant-dyn",
        matter_id="MAT-20261228-300",
        pdf_path=out_pdf,
    )
