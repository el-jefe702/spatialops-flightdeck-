"""Tests for Stage 05 bundle PDF .meta.json sidecar integrity verification."""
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
from backend import routes_get  # noqa: E402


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
    """In-memory S3 client matching the subset of boto3 S3 APIs used by doc_helpers."""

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

    def delete_objects(self, Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]:
        bucket_map = self.buckets.setdefault(Bucket, {})
        for obj in Delete.get("Objects", []):
            bucket_map.pop(obj["Key"], None)
        return {}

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
    monkeypatch.setenv("S3_BUCKET", "flightdeck-test-bucket")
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
            "entity": entity,
            "isolated": isolated,
            "intake_summary": "Stage 05 PDF sidecar verification test matter",
            "gates": {
                "03-m1": "APPROVED",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "04": "COMMITTED_V1_1",
            },
        },
        allow_quote_approval=True,
    )


def _stage02c_meta(
    *,
    tenant_id: str,
    matter_id: str,
    pdf_file: str,
    pdf_bytes: bytes,
    brand: str = "SpatialOps",
    typst_version: str = "typst 0.15.1",
    sha_upper: bool = False,
) -> dict[str, Any]:
    digest = hashlib.sha256(pdf_bytes).hexdigest()
    if sha_upper:
        digest = digest.upper()
    return {
        "tenant_id": tenant_id,
        "matter_id": matter_id,
        "revision": "v1.1",
        "stage": "02c",
        "brand": brand,
        "pdf_file": pdf_file,
        "pdf_bytes": len(pdf_bytes),
        "pdf_sha256": digest,
        "typst_version": typst_version,
    }


def _branding_meta(
    *,
    matter_id: str,
    pdf_file: str,
    pdf_bytes: bytes,
    brand: str = "SpatialOps",
) -> dict[str, Any]:
    return {
        "template": "proposal.typ",
        "pdf": pdf_file,
        "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "pdf_bytes": len(pdf_bytes),
        "brand": brand,
        "matter_id": matter_id,
    }


def test_stage05_bundle_verifies_both_sidecar_conventions_and_records_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-101"
    _enable_stage05_gates("internal", mid, entity="SpatialOps", isolated=True)

    # 1. Stage 02c convention: <stem>.meta.json (with uppercase hex digest to verify case-insensitivity)
    pdf_a_name = f"{mid}_Deliverable_v1.1.pdf"
    pdf_a_bytes = b"%PDF-1.4\n% stage02c deliverable\n%%EOF\n"
    meta_a_name = f"{mid}_Deliverable_v1.1.meta.json"
    meta_a = _stage02c_meta(
        tenant_id="internal",
        matter_id=mid,
        pdf_file=pdf_a_name,
        pdf_bytes=pdf_a_bytes,
        brand="SpatialOps",
        typst_version="typst 0.15.1",
        sha_upper=True,
    )
    doc_helpers.put_matter_bytes(mid, pdf_a_name, pdf_a_bytes, tenant_id="internal", content_type="application/pdf")
    doc_helpers.put_matter_text(mid, meta_a_name, json.dumps(meta_a, indent=2), tenant_id="internal")

    # 2. Branding / print_pack convention: <pdf_name>.meta.json
    pdf_b_name = f"{mid}_Proposal_v1.1.pdf"
    pdf_b_bytes = b"%PDF-1.4\n% branded proposal\n%%EOF\n"
    meta_b_name = f"{pdf_b_name}.meta.json"
    meta_b = _branding_meta(
        matter_id=mid,
        pdf_file=pdf_b_name,
        pdf_bytes=pdf_b_bytes,
        brand="SpatialOps",
    )
    doc_helpers.put_matter_bytes(mid, pdf_b_name, pdf_b_bytes, tenant_id="internal", content_type="application/pdf")
    doc_helpers.put_matter_text(mid, meta_b_name, json.dumps(meta_b, indent=2), tenant_id="internal")

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h)
    assert h.status_code == 200

    with zipfile.ZipFile(io.BytesIO(h.wfile.getvalue()), "r") as zf:
        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert manifest["sha256_verified"] is True
        pdf_verifs = manifest["pdf_verifications"]
        assert len(pdf_verifs) == 2

        by_path = {v["path"]: v for v in pdf_verifs}
        assert f"deliverables/{pdf_a_name}" in by_path
        assert f"deliverables/{pdf_b_name}" in by_path

        va = by_path[f"deliverables/{pdf_a_name}"]
        assert va["sidecar"] == meta_a_name
        assert va["pdf_sha256"] == hashlib.sha256(pdf_a_bytes).hexdigest()
        assert va["pdf_bytes"] == len(pdf_a_bytes)
        assert va["brand"] == "SpatialOps"
        assert va["typst_version"] == "typst 0.15.1"
        assert va["verified"] is True
        assert zf.read(f"deliverables/{pdf_a_name}") == pdf_a_bytes

        vb = by_path[f"deliverables/{pdf_b_name}"]
        assert vb["sidecar"] == meta_b_name
        assert vb["pdf_sha256"] == hashlib.sha256(pdf_b_bytes).hexdigest()
        assert vb["pdf_bytes"] == len(pdf_b_bytes)
        assert vb["brand"] == "SpatialOps"
        assert vb["typst_version"] is None
        assert vb["verified"] is True
        assert zf.read(f"deliverables/{pdf_b_name}") == pdf_b_bytes


def test_stage05_bundle_without_pdfs_records_empty_pdf_verifications(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-102"
    _enable_stage05_gates("internal", mid)
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec Only\n", tenant_id="internal")

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h)
    assert h.status_code == 200
    with zipfile.ZipFile(io.BytesIO(h.wfile.getvalue()), "r") as zf:
        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert manifest["pdf_verifications"] == []
        assert manifest["sha256_verified"] is True


def test_stage05_bundle_rejects_missing_sidecar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-103"
    _enable_stage05_gates("internal", mid)

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    doc_helpers.put_matter_bytes(mid, pdf_name, b"%PDF-1.4 unattested\n", tenant_id="internal")

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h)
    assert h.status_code == 409
    assert h.json_body["error"] == "pdf_integrity_error"
    assert h.json_body["tenant_id"] == "internal"
    assert h.json_body["matter_id"] == mid
    assert h.json_body["pdf_file"] == pdf_name
    assert "Missing PDF sidecar" in h.json_body["detail"]


@pytest.mark.parametrize(
    "raw_sidecar,expected_detail",
    [
        (b"\xff\xfe\xfd", "Corrupt PDF sidecar"),
        (b"{not valid json", "Corrupt PDF sidecar"),
        (b'["not", "an", "object"]', "expected JSON object"),
    ],
)
def test_stage05_bundle_rejects_corrupt_or_non_object_sidecar(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    raw_sidecar: bytes,
    expected_detail: str,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-104"
    _enable_stage05_gates("internal", mid)

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    doc_helpers.put_matter_bytes(mid, pdf_name, b"%PDF-1.4 body\n", tenant_id="internal")
    doc_helpers.put_matter_bytes(mid, meta_name, raw_sidecar, tenant_id="internal")

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h)
    assert h.status_code == 409
    assert h.json_body["error"] == "pdf_integrity_error"
    assert h.json_body["pdf_file"] == pdf_name
    assert expected_detail in h.json_body["detail"]


def test_stage05_bundle_rejects_tampered_pdf_and_byte_length_mismatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-105"
    _enable_stage05_gates("internal", mid)

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    orig_bytes = b"%PDF-1.4 original bytes\n"
    meta = _stage02c_meta(tenant_id="internal", matter_id=mid, pdf_file=pdf_name, pdf_bytes=orig_bytes)
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(meta), tenant_id="internal")

    # Tampered PDF bytes (SHA-256 mismatch)
    doc_helpers.put_matter_bytes(mid, pdf_name, b"%PDF-1.4 TAMPERED bytes\n", tenant_id="internal")
    h_sha = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h_sha)
    assert h_sha.status_code == 409
    assert h_sha.json_body["error"] == "pdf_integrity_error"
    assert "SHA-256 mismatch" in h_sha.json_body["detail"]

    # Matching SHA-256 but wrong pdf_bytes
    doc_helpers.put_matter_bytes(mid, pdf_name, orig_bytes, tenant_id="internal")
    bad_len_meta = dict(meta, pdf_bytes=len(orig_bytes) + 10)
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(bad_len_meta), tenant_id="internal")
    h_len = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h_len)
    assert h_len.status_code == 409
    assert h_len.json_body["error"] == "pdf_integrity_error"
    assert "Byte-length mismatch" in h_len.json_body["detail"]

    # Boolean pdf_bytes rejected
    bool_len_meta = dict(meta, pdf_bytes=True)
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(bool_len_meta), tenant_id="internal")
    h_bool = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h_bool)
    assert h_bool.status_code == 409
    assert h_bool.json_body["error"] == "pdf_integrity_error"
    assert "pdf_bytes" in h_bool.json_body["detail"]


@pytest.mark.parametrize(
    "override,expected_fragment",
    [
        ({"matter_id": "MAT-20261226-999"}, "matter_id mismatch"),
        ({"tenant_id": "tenant-other"}, "tenant_id mismatch"),
        ({"pdf_file": "MAT-20261226-106_Other_v1.1.pdf"}, "pdf_file mismatch"),
        ({"pdf": "MAT-20261226-106_Other_v1.1.pdf"}, "pdf mismatch"),
        ({"brand": "SLCreations"}, "brand mismatch"),
    ],
)
def test_stage05_bundle_rejects_identity_and_brand_mismatches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    override: dict[str, Any],
    expected_fragment: str,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-106"
    _enable_stage05_gates("internal", mid, entity="SpatialOps")

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    pdf_bytes = b"%PDF-1.4 identity test\n"
    meta = _stage02c_meta(
        tenant_id="internal",
        matter_id=mid,
        pdf_file=pdf_name,
        pdf_bytes=pdf_bytes,
        brand="SpatialOps",
    )
    meta.update(override)
    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_bytes, tenant_id="internal")
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(meta), tenant_id="internal")

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h)
    assert h.status_code == 409
    assert h.json_body["error"] == "pdf_integrity_error"
    assert h.json_body["pdf_file"] == pdf_name
    assert expected_fragment in h.json_body["detail"]


def test_stage05_bundle_validates_typst_version_rules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-107"
    _enable_stage05_gates("internal", mid, entity="SpatialOps")

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    pdf_bytes = b"%PDF-1.4 typst version test\n"
    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_bytes, tenant_id="internal")

    # Stage 02c missing typst_version -> 409
    meta_missing_tv = _stage02c_meta(
        tenant_id="internal", matter_id=mid, pdf_file=pdf_name, pdf_bytes=pdf_bytes
    )
    meta_missing_tv.pop("typst_version")
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(meta_missing_tv), tenant_id="internal")
    h1 = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h1)
    assert h1.status_code == 409
    assert h1.json_body["error"] == "pdf_integrity_error"
    assert "typst_version" in h1.json_body["detail"]

    # Stage 02c blank typst_version -> 409
    meta_blank_tv = _stage02c_meta(
        tenant_id="internal", matter_id=mid, pdf_file=pdf_name, pdf_bytes=pdf_bytes, typst_version="   "
    )
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(meta_blank_tv), tenant_id="internal")
    h2 = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h2)
    assert h2.status_code == 409
    assert h2.json_body["error"] == "pdf_integrity_error"
    assert "typst_version" in h2.json_body["detail"]

    # Non-02c sidecar with invalid (empty) typst_version -> 409
    meta_bad_non02c = _branding_meta(matter_id=mid, pdf_file=pdf_name, pdf_bytes=pdf_bytes)
    meta_bad_non02c["typst_version"] = ""
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(meta_bad_non02c), tenant_id="internal")
    h3 = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h3)
    assert h3.status_code == 409
    assert h3.json_body["error"] == "pdf_integrity_error"
    assert "typst_version" in h3.json_body["detail"]


def test_stage05_bundle_packs_exact_verified_pdf_bytes_without_second_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-108"
    _enable_stage05_gates("internal", mid)

    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    pdf_bytes = b"%PDF-1.4 immutable verified bytes\n"
    meta = _stage02c_meta(tenant_id="internal", matter_id=mid, pdf_file=pdf_name, pdf_bytes=pdf_bytes)
    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_bytes, tenant_id="internal")
    doc_helpers.put_matter_text(mid, meta_name, json.dumps(meta), tenant_id="internal")

    real_get = doc_helpers.get_matter_bytes
    pdf_reads = 0

    def _counting_get(matter_id: str, filename: str, *, tenant_id: str | None = None) -> bytes | None:
        nonlocal pdf_reads
        if filename == pdf_name:
            pdf_reads += 1
            if pdf_reads > 1:
                return b"%PDF-1.4 DRIFTED ON SECOND READ\n"
        return real_get(matter_id, filename, tenant_id=tenant_id)

    monkeypatch.setattr(doc_helpers, "get_matter_bytes", _counting_get)
    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h)
    assert h.status_code == 200
    assert pdf_reads == 1
    with zipfile.ZipFile(io.BytesIO(h.wfile.getvalue()), "r") as zf:
        assert zf.read(f"deliverables/{pdf_name}") == pdf_bytes


def test_stage05_bundle_pdf_verification_in_s3_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    _install_fake_s3(monkeypatch)

    mid = "MAT-20261226-109"
    tid = "tenant-alpha"
    _enable_stage05_gates(tid, mid, entity="SpatialOps", isolated=True)

    pdf_a = f"{mid}_Deliverable_v1.1.pdf"
    pdf_a_bytes = b"%PDF-1.4 s3 deliverable\n"
    meta_a = _stage02c_meta(tenant_id=tid, matter_id=mid, pdf_file=pdf_a, pdf_bytes=pdf_a_bytes)
    doc_helpers.put_matter_bytes(mid, pdf_a, pdf_a_bytes, tenant_id=tid, content_type="application/pdf")
    doc_helpers.put_matter_text(mid, f"{mid}_Deliverable_v1.1.meta.json", json.dumps(meta_a), tenant_id=tid)

    pdf_b = f"{mid}_PrintCard_v1.1.pdf"
    pdf_b_bytes = b"%PDF-1.4 s3 print card\n"
    meta_b = _branding_meta(matter_id=mid, pdf_file=pdf_b, pdf_bytes=pdf_b_bytes)
    doc_helpers.put_matter_bytes(mid, pdf_b, pdf_b_bytes, tenant_id=tid, content_type="application/pdf")
    doc_helpers.put_matter_text(mid, f"{pdf_b}.meta.json", json.dumps(meta_b), tenant_id=tid)

    h_ok = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id=tid)
    routes_get.handle_get(h_ok)
    assert h_ok.status_code == 200
    with zipfile.ZipFile(io.BytesIO(h_ok.wfile.getvalue()), "r") as zf:
        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert manifest["sha256_verified"] is True
        assert len(manifest["pdf_verifications"]) == 2

    # Tamper with S3 PDF object -> fail closed 409
    doc_helpers.put_matter_bytes(mid, pdf_a, b"%PDF-1.4 s3 tampered\n", tenant_id=tid, content_type="application/pdf")
    h_bad = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id=tid)
    routes_get.handle_get(h_bad)
    assert h_bad.status_code == 409
    assert h_bad.json_body["error"] == "pdf_integrity_error"
    assert h_bad.json_body["tenant_id"] == tid
    assert h_bad.json_body["matter_id"] == mid
    assert h_bad.json_body["pdf_file"] == pdf_a
