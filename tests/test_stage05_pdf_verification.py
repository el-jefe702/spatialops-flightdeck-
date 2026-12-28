"""Comprehensive tests for shared PDF sidecar verification and Stage 05 release bundle enforcement."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import sys
import types
import zipfile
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

import db  # noqa: E402
import doc_helpers  # noqa: E402
import routes_get  # noqa: E402
import stage_guards  # noqa: E402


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


class _FakeS3Client:
    """In-memory S3 client matching the boto3 S3 subset used by doc_helpers."""

    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, bytes]] = {}

    def head_bucket(self, Bucket: str) -> dict[str, Any]:
        self.buckets.setdefault(Bucket, {})
        return {}

    def create_bucket(self, Bucket: str, **_kwargs: Any) -> dict[str, Any]:
        self.buckets.setdefault(Bucket, {})
        return {}

    def put_object(
        self,
        Bucket: str,
        Key: str,
        Body: bytes,
        ContentType: str = "application/octet-stream",
        Metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self.buckets.setdefault(Bucket, {})[Key] = bytes(Body)
        return {}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        bucket_map = self.buckets.get(Bucket, {})
        if Key not in bucket_map:
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "Not found"}}, "GetObject")
        return {"Body": io.BytesIO(bucket_map[Key])}

    def get_paginator(self, op_name: str) -> Any:
        assert op_name == "list_objects_v2"
        parent = self

        class _Paginator:
            def paginate(self, Bucket: str, Prefix: str = "") -> list[dict[str, Any]]:
                bucket_map = parent.buckets.get(Bucket, {})
                contents = [
                    {
                        "Key": k,
                        "Size": len(v),
                        "LastModified": dt.datetime(2026, 12, 26, 12, 0, 0, tzinfo=dt.UTC),
                    }
                    for k, v in sorted(bucket_map.items())
                    if k.startswith(Prefix)
                ]
                return [{"Contents": contents}]

        return _Paginator()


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


def _install_fake_s3(monkeypatch: pytest.MonkeyPatch) -> _FakeS3Client:
    class _StubClientError(Exception):
        def __init__(self, error_response: dict[str, Any], operation_name: str) -> None:
            super().__init__(str(error_response))
            self.response = error_response
            self.operation_name = operation_name

    botocore_mod = types.ModuleType("botocore")
    botocore_exc_mod = types.ModuleType("botocore.exceptions")
    botocore_exc_mod.ClientError = _StubClientError  # type: ignore[attr-defined]
    botocore_mod.exceptions = botocore_exc_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "botocore", botocore_mod)
    monkeypatch.setitem(sys.modules, "botocore.exceptions", botocore_exc_mod)

    fake_s3 = _FakeS3Client()
    monkeypatch.setenv("S3_BUCKET", "flightdeck-pdf-verify-bucket")
    monkeypatch.setattr(doc_helpers, "_get_s3_client", lambda: fake_s3)
    return fake_s3


def _enable_stage05_gates(
    tenant_id: str,
    matter_id: str,
    *,
    entity: str = "SpatialOps",
    isolated: bool = True,
) -> None:
    db.create_matter(tenant_id, matter_id, entity=entity, isolated=isolated)
    db.update_state(
        tenant_id,
        {
            "matter_id": matter_id,
            "revision": "v1.1",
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


def _make_stage02c_meta(
    mid: str,
    pdf_name: str,
    pdf_bytes_data: bytes,
    *,
    tenant_id: str = "internal",
    brand: str = "spatialops",
    typst_version: str = "typst 0.15.1",
    stage: str = "02c",
) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id,
        "matter_id": mid,
        "revision": "v1.1",
        "stage": stage,
        "brand": brand,
        "pdf_file": pdf_name,
        "pdf_bytes": len(pdf_bytes_data),
        "pdf_sha256": hashlib.sha256(pdf_bytes_data).hexdigest(),
        "compiled_at": "2026-12-26T12:00:00Z",
        "build_timestamp": "2026-12-26T12:00:00Z",
        "typst_version": typst_version,
        "creation_timestamp": 1798286400,
    }


def _make_branding_meta(
    mid: str,
    pdf_name: str,
    pdf_bytes_data: bytes,
    *,
    tenant_id: str = "internal",
    brand: str = "spatialops",
    typst_version: str = "typst 0.15.1",
) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id,
        "template": "executive_brief.typ",
        "pdf": pdf_name,
        "pdf_file": pdf_name,
        "matter_id": mid,
        "compiled_at": "2026-12-26T12:00:00Z",
        "pdf_sha256": hashlib.sha256(pdf_bytes_data).hexdigest(),
        "pdf_bytes": len(pdf_bytes_data),
        "brand": brand,
        "white_label": False,
        "typst_version": typst_version,
    }


# ---------------------------------------------------------------------------
# 1. Shared Helper: verify_matter_pdf_sidecars
# ---------------------------------------------------------------------------


def test_verify_matter_pdf_sidecars_supports_both_naming_conventions_and_returns_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-101"

    pdf_a_name = f"{mid}_Deliverable_v1.1.pdf"
    pdf_a_data = b"%PDF-1.7 stage02c deliverable bytes"
    meta_a_name = f"{mid}_Deliverable_v1.1.meta.json"
    meta_a = _make_stage02c_meta(mid, pdf_a_name, pdf_a_data, tenant_id="internal", brand="spatialops")

    pdf_b_name = f"{mid}_PrintPack_v1.1.pdf"
    pdf_b_data = b"%PDF-1.7 print pack deliverable bytes"
    meta_b_name = f"{pdf_b_name}.meta.json"
    meta_b = _make_branding_meta(mid, pdf_b_name, pdf_b_data, brand="spatialops")

    doc_helpers.put_matter_bytes(mid, pdf_a_name, pdf_a_data, tenant_id="internal", scope="workspace")
    doc_helpers.put_matter_text(mid, meta_a_name, json.dumps(meta_a), tenant_id="internal", scope="workspace")
    doc_helpers.put_matter_bytes(mid, pdf_b_name, pdf_b_data, tenant_id="internal", scope="workspace")
    doc_helpers.put_matter_text(mid, meta_b_name, json.dumps(meta_b), tenant_id="internal", scope="workspace")

    ok, records, failure = doc_helpers.verify_matter_pdf_sidecars(
        mid, tenant_id="internal", expected_brand="SpatialOps"
    )
    assert ok is True
    assert failure is None
    assert len(records) == 2

    by_name = {r["name"]: r for r in records}
    assert by_name[pdf_a_name]["sidecar"] == meta_a_name
    assert by_name[pdf_a_name]["pdf_sha256"] == hashlib.sha256(pdf_a_data).hexdigest()
    assert by_name[pdf_a_name]["pdf_bytes"] == len(pdf_a_data)
    assert by_name[pdf_a_name]["brand"] == "spatialops"
    assert by_name[pdf_a_name]["typst_version"] == "typst 0.15.1"
    assert by_name[pdf_a_name]["verified"] is True
    assert by_name[pdf_a_name]["data"] == pdf_a_data

    assert by_name[pdf_b_name]["sidecar"] == meta_b_name
    assert by_name[pdf_b_name]["pdf_sha256"] == hashlib.sha256(pdf_b_data).hexdigest()
    assert by_name[pdf_b_name]["pdf_bytes"] == len(pdf_b_data)
    assert by_name[pdf_b_name]["brand"] == "spatialops"
    assert by_name[pdf_b_name]["typst_version"] == "typst 0.15.1"
    assert by_name[pdf_b_name]["verified"] is True
    assert by_name[pdf_b_name]["data"] == pdf_b_data


def test_verify_matter_pdf_sidecars_passes_when_matter_has_no_pdfs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-102"
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec\n", tenant_id="internal")

    ok, records, failure = doc_helpers.verify_matter_pdf_sidecars(
        mid, tenant_id="internal", expected_brand="SpatialOps"
    )
    assert ok is True
    assert records == []
    assert failure is None


@pytest.mark.parametrize(
    "mutation_name,mutate_fn,expected_substr",
    [
        (
            "corrupt_json",
            lambda _m: b"{not valid json",
            "Corrupt sidecar",
        ),
        (
            "non_utf8",
            lambda _m: b"\xff\xfe\xfd",
            "Corrupt sidecar",
        ),
        (
            "non_object_json",
            lambda _m: json.dumps(["not", "an", "object"]).encode("utf-8"),
            "must be a JSON object",
        ),
        (
            "missing_sha256",
            lambda m: json.dumps({k: v for k, v in m.items() if k != "pdf_sha256"}).encode("utf-8"),
            "missing required pdf_sha256",
        ),
        (
            "invalid_sha256_format",
            lambda m: json.dumps({**m, "pdf_sha256": "not-a-hex-digest"}).encode("utf-8"),
            "invalid pdf_sha256 format",
        ),
        (
            "mismatched_sha256",
            lambda m: json.dumps({**m, "pdf_sha256": "0" * 64}).encode("utf-8"),
            "SHA-256 mismatch",
        ),
        (
            "missing_pdf_bytes",
            lambda m: json.dumps({k: v for k, v in m.items() if k != "pdf_bytes"}).encode("utf-8"),
            "missing or invalid pdf_bytes",
        ),
        (
            "bool_pdf_bytes",
            lambda m: json.dumps({**m, "pdf_bytes": True}).encode("utf-8"),
            "missing or invalid pdf_bytes",
        ),
        (
            "mismatched_pdf_bytes",
            lambda m: json.dumps({**m, "pdf_bytes": m["pdf_bytes"] + 5}).encode("utf-8"),
            "Byte length mismatch",
        ),
        (
            "missing_matter_id",
            lambda m: json.dumps({k: v for k, v in m.items() if k != "matter_id"}).encode("utf-8"),
            "missing required matter_id",
        ),
        (
            "mismatched_matter_id",
            lambda m: json.dumps({**m, "matter_id": "MAT-20261226-999"}).encode("utf-8"),
            "matter_id mismatch",
        ),
        (
            "missing_tenant_id",
            lambda m: json.dumps({k: v for k, v in m.items() if k != "tenant_id"}).encode("utf-8"),
            "missing required tenant_id",
        ),
        (
            "mismatched_tenant_id",
            lambda m: json.dumps({**m, "tenant_id": "tenant-other"}).encode("utf-8"),
            "tenant_id mismatch",
        ),
        (
            "mismatched_pdf_file",
            lambda m: json.dumps({**m, "pdf_file": "other.pdf"}).encode("utf-8"),
            "pdf_file mismatch",
        ),
        (
            "mismatched_pdf_key",
            lambda m: json.dumps({**m, "pdf": "other.pdf"}).encode("utf-8"),
            "pdf mismatch",
        ),
        (
            "mismatched_brand",
            lambda m: json.dumps({**m, "brand": "defiant_fungi"}).encode("utf-8"),
            "brand mismatch",
        ),
        (
            "missing_typst_version_for_stage02c",
            lambda m: json.dumps({k: v for k, v in m.items() if k != "typst_version"}).encode("utf-8"),
            "missing required typst_version",
        ),
        (
            "missing_typst_version_non_02c",
            lambda m: json.dumps({k: v for k, v in m.items() if k != "typst_version"} | {"stage": "03-m2"}).encode("utf-8"),
            "missing required typst_version",
        ),
        (
            "blank_typst_version_for_stage02c",
            lambda m: json.dumps({**m, "typst_version": "   "}).encode("utf-8"),
            "missing required typst_version",
        ),
        (
            "unpinned_typst_version",
            lambda m: json.dumps({**m, "typst_version": "typst 0.14.0"}).encode("utf-8"),
            "typst_version mismatch",
        ),
        (
            "invalid_typst_version_non_02c",
            lambda m: json.dumps({**m, "stage": "print_pack", "typst_version": 123}).encode("utf-8"),
            "invalid typst_version",
        ),
    ],
)
def test_verify_matter_pdf_sidecars_rejects_all_failure_modes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mutation_name: str,
    mutate_fn: Any,
    expected_substr: str,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-103"
    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    pdf_data = b"%PDF-1.7 test content for " + mutation_name.encode("ascii")

    base_meta = _make_stage02c_meta(mid, pdf_name, pdf_data, tenant_id="internal", brand="spatialops")
    bad_raw = mutate_fn(base_meta)

    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_data, tenant_id="internal", scope="workspace")
    doc_helpers.put_matter_bytes(mid, meta_name, bad_raw, tenant_id="internal", scope="workspace")

    ok, records, failure = doc_helpers.verify_matter_pdf_sidecars(
        mid, tenant_id="internal", expected_brand="SpatialOps"
    )
    assert ok is False, f"Expected failure for {mutation_name}"
    assert records == []
    assert isinstance(failure, dict)
    assert failure["matter_id"] == mid
    assert failure["tenant_id"] == "internal"
    assert failure["pdf_file"] == pdf_name
    assert expected_substr in failure["detail"]


# ---------------------------------------------------------------------------
# 2. End-to-End GET /api/stage05/bundle (Local & S3 Parity)
# ---------------------------------------------------------------------------


def test_stage05_bundle_packs_verified_pdfs_without_second_read_and_writes_pdf_verifications(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-110"
    _enable_stage05_gates("internal", mid, entity="SpatialOps", isolated=True)

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    pdf_data = b"%PDF-1.7 verified release deliverable"
    meta = _make_stage02c_meta(mid, pdf_name, pdf_data, tenant_id="internal", brand="spatialops")

    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_data, tenant_id="internal", scope="workspace")
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(meta), tenant_id="internal", scope="workspace")

    # Track get_matter_bytes calls for the PDF to confirm zero redundant reads during ZIP packing
    orig_get = doc_helpers.get_matter_bytes
    pdf_reads: list[str] = []

    def _spy_get(matter_id: str, filename: str, *, tenant_id: str | None = None) -> bytes | None:
        if filename == pdf_name:
            pdf_reads.append(filename)
        return orig_get(matter_id, filename, tenant_id=tenant_id)

    monkeypatch.setattr(doc_helpers, "get_matter_bytes", _spy_get)

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h)
    assert h.status_code == 200
    assert pdf_reads == [pdf_name], f"Expected exactly 1 storage read for PDF, got {len(pdf_reads)}"

    with zipfile.ZipFile(io.BytesIO(h.wfile.getvalue()), "r") as zf:
        arc = f"deliverables/{pdf_name}"
        assert arc in zf.namelist()
        assert zf.read(arc) == pdf_data
        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert manifest["sha256_verified"] is True
        assert manifest["pdf_verifications"] == [
            {
                "path": arc,
                "sidecar": meta_name,
                "pdf_sha256": hashlib.sha256(pdf_data).hexdigest(),
                "pdf_bytes": len(pdf_data),
                "brand": "spatialops",
                "typst_version": "typst 0.15.1",
                "verified": True,
            }
        ]


def test_stage05_bundle_fails_closed_409_on_tampered_pdf_and_missing_sidecar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-111"
    _enable_stage05_gates("internal", mid, entity="SpatialOps", isolated=True)

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    pdf_data = b"%PDF-1.7 original compiled bytes"
    meta = _make_stage02c_meta(mid, pdf_name, pdf_data, tenant_id="internal", brand="spatialops")

    # 1. Missing sidecar -> 409 PDF_INTEGRITY_FAILED
    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_data, tenant_id="internal", scope="workspace")
    h_missing = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h_missing)
    assert h_missing.status_code == 409
    assert h_missing.json_body["error"] == "PDF_INTEGRITY_FAILED"
    assert h_missing.json_body["matter_id"] == mid
    assert h_missing.json_body["tenant_id"] == "internal"
    assert h_missing.json_body["pdf_file"] == pdf_name
    assert h_missing.json_body["blocking_gate"]["stage"] == "05"
    assert "Missing .meta.json sidecar" in h_missing.json_body["detail"]

    # 2. Tampered PDF bytes after sidecar written -> 409 PDF_INTEGRITY_FAILED
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(meta), tenant_id="internal", scope="workspace")
    doc_helpers.put_matter_bytes(mid, pdf_name, b"%PDF-1.7 TAMPERED BYTES", tenant_id="internal", scope="workspace")
    h_tamper = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h_tamper)
    assert h_tamper.status_code == 409
    assert h_tamper.json_body["error"] == "PDF_INTEGRITY_FAILED"
    assert h_tamper.json_body["matter_id"] == mid
    assert h_tamper.json_body["tenant_id"] == "internal"
    assert h_tamper.json_body["pdf_file"] == pdf_name
    assert h_tamper.json_body["blocking_gate"]["stage"] == "05"
    assert "SHA-256 mismatch" in h_tamper.json_body["detail"]


def test_stage05_bundle_pdf_verification_s3_parity_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    _install_fake_s3(monkeypatch)

    mid = "MAT-20261226-112"
    tenant_a = "tenant-alpha"
    tenant_b = "tenant-beta"
    _enable_stage05_gates(tenant_a, mid, entity="SpatialOps", isolated=True)
    _enable_stage05_gates(tenant_b, mid, entity="SpatialOps", isolated=True)

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{pdf_name}.meta.json"
    pdf_a = b"%PDF-1.7 tenant-alpha s3 deliverable"
    meta_a = _make_stage02c_meta(mid, pdf_name, pdf_a, tenant_id=tenant_a, brand="spatialops")

    # Store valid PDF + sidecar in tenant-alpha S3 prefix
    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_a, tenant_id=tenant_a, scope="workspace")
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(meta_a), tenant_id=tenant_a, scope="workspace")

    # Store PDF with mismatched tenant_id sidecar in tenant-beta S3 prefix
    pdf_b = b"%PDF-1.7 tenant-beta s3 deliverable"
    bad_meta_b = _make_stage02c_meta(mid, pdf_name, pdf_b, tenant_id=tenant_a, brand="spatialops")
    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_b, tenant_id=tenant_b, scope="workspace")
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(bad_meta_b), tenant_id=tenant_b, scope="workspace")

    # tenant-alpha succeeds in S3 mode
    h_a = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id=tenant_a)
    routes_get.handle_get(h_a)
    assert h_a.status_code == 200
    with zipfile.ZipFile(io.BytesIO(h_a.wfile.getvalue()), "r") as zf:
        assert zf.read(f"deliverables/{pdf_name}") == pdf_a
        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert manifest["sha256_verified"] is True
        assert len(manifest["pdf_verifications"]) == 1
        assert manifest["pdf_verifications"][0]["sidecar"] == meta_name
        assert manifest["pdf_verifications"][0]["verified"] is True

    # tenant-beta fails closed with 409 due to tenant_id mismatch in sidecar
    h_b = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id=tenant_b)
    routes_get.handle_get(h_b)
    assert h_b.status_code == 409
    assert h_b.json_body["error"] == "PDF_INTEGRITY_FAILED"
    assert h_b.json_body["tenant_id"] == tenant_b
    assert h_b.json_body["blocking_gate"]["stage"] == "05"
    assert "tenant_id mismatch" in h_b.json_body["detail"]


def test_stage_guards_artifact_precondition_reuse_for_other_route(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Confirm declarative require_pdf_sidecars can be enabled on any route without duplicating logic."""
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-113"
    pdf_name = f"{mid}_Closeout_v1.1.pdf"
    doc_helpers.put_matter_bytes(mid, pdf_name, b"%PDF-1.7 no sidecar", tenant_id="internal", scope="workspace")

    custom_table = dict(stage_guards.STAGE_ROUTE_PRECONDITIONS)
    custom_table["POST /api/stage05/closeout"] = stage_guards.RoutePrecondition(
        route_key="POST /api/stage05/closeout",
        stage_label="05",
        block_frozen=False,
        require_quote=True,
        required_predecessors=("04",),
        require_pdf_sidecars=True,
    )
    monkeypatch.setattr(stage_guards, "STAGE_ROUTE_PRECONDITIONS", custom_table)

    ok, code, payload = stage_guards.check_route_artifact_preconditions(
        "POST /api/stage05/closeout",
        {"matter_id": mid, "entity": "SpatialOps"},
        tenant_id="internal",
        matter_id=mid,
    )
    assert ok is False
    assert code == 409
    assert payload["error"] == "PDF_INTEGRITY_FAILED"
    assert payload["pdf_file"] == pdf_name
    assert payload["blocking_gate"]["stage"] == "05"


def test_verify_matter_pdf_sidecars_skips_missing_probes_and_bundle_reuses_meta_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Confirm verify_matter_pdf_sidecars skips absent candidate probes and bundle reuses meta_data bytes."""
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-114"
    _enable_stage05_gates("internal", mid, entity="SpatialOps", isolated=False)

    pdf_name = f"{mid}_PrintPack_v1.1.pdf"
    pdf_data = b"%PDF-1.7 cached sidecar bundle check"
    full_meta_name = f"{pdf_name}.meta.json"
    stem_meta_name = f"{mid}_PrintPack_v1.1.meta.json"
    meta = _make_branding_meta(mid, pdf_name, pdf_data, brand="spatialops")

    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_data, tenant_id="internal", scope="workspace")
    doc_helpers.put_matter_text(mid, full_meta_name, json.dumps(meta), tenant_id="internal", scope="workspace")

    seen_reads: list[str] = []
    real_get = doc_helpers.get_matter_bytes

    def _spy_get(matter_id: str, filename: str, *, tenant_id: str | None = None) -> bytes | None:
        seen_reads.append(filename)
        return real_get(matter_id, filename, tenant_id=tenant_id)

    monkeypatch.setattr(doc_helpers, "get_matter_bytes", _spy_get)

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h)
    assert h.status_code == 200
    assert stem_meta_name not in seen_reads, f"Unexpected probe for absent stem sidecar: {seen_reads}"
    assert seen_reads.count(pdf_name) == 1
    assert seen_reads.count(full_meta_name) == 1
