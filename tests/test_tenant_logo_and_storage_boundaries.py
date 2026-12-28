"""Regression tests for strict tenant logo confinement and fail-closed storage boundaries."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402
import typst_runner  # noqa: E402

_SVG_A = '<svg xmlns="http://www.w3.org/2000/svg"><text>TENANT-A</text></svg>'
_SVG_B = '<svg xmlns="http://www.w3.org/2000/svg"><text>TENANT-B</text></svg>'


class _FakeHandler:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers: dict[str, str] = headers or {}
        self.status_code = 0
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.status_code = code
        self.payload = payload


def _setup_isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_LOGOS_DIR", str(data_dir / "tenant_logos"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(data_dir / "tenant_assets"))
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_BUCKET", raising=False)
    doc_helpers.reset_storage_cache()
    db.reset_init_state()
    db.init_db()
    return data_dir


def test_resolve_logo_path_confines_tenant_slug_to_tenant_subdir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _setup_isolated_env(monkeypatch, tmp_path)
    logos_root = data_dir / "tenant_logos"
    dir_a = logos_root / "tenant-a"
    dir_b = logos_root / "tenant-b"
    dir_a.mkdir(parents=True, exist_ok=True)
    dir_b.mkdir(parents=True, exist_ok=True)

    logo_a = dir_a / "logo.svg"
    logo_b = dir_b / "logo.svg"
    other_b = dir_b / "secret-b.svg"
    outside = tmp_path / "outside.svg"
    logo_a.write_text(_SVG_A, encoding="utf-8")
    logo_b.write_text(_SVG_B, encoding="utf-8")
    other_b.write_text(_SVG_B, encoding="utf-8")
    outside.write_text(_SVG_B, encoding="utf-8")

    # Symlinks inside tenant-a pointing to tenant-b, outside, and even same dir
    link_to_b = dir_a / "link-b.svg"
    link_to_b.symlink_to(logo_b)
    link_to_outside = dir_a / "link-out.svg"
    link_to_outside.symlink_to(outside)
    link_same = dir_a / "link-same.svg"
    link_same.symlink_to(logo_a)

    # Valid same-tenant resolutions
    assert branding._resolve_logo_path("logo.svg", tenant_slug="tenant-a") == str(logo_a.resolve())
    assert branding._resolve_logo_path("tenant-a/logo.svg", tenant_slug="tenant-a") == str(logo_a.resolve())
    assert branding._resolve_logo_path(str(logo_a), tenant_slug="tenant-a") == str(logo_a.resolve())

    # Cross-tenant relative, traversal, absolute, and symlink paths must all return ""
    # (including when tenant-a/logo.svg exists with the same basename!)
    forbidden_inputs = [
        "tenant-b/logo.svg",
        "tenant-b/secret-b.svg",
        "../tenant-b/logo.svg",
        "../tenant-b/secret-b.svg",
        "tenant-a/../tenant-b/logo.svg",
        r"..\tenant-b\logo.svg",
        r"tenant-b\logo.svg",
        str(logo_b),
        str(other_b),
        str(outside),
        "link-b.svg",
        "tenant-a/link-b.svg",
        str(link_to_b),
        "link-out.svg",
        str(link_to_outside),
        "link-same.svg",
    ]
    for bad in forbidden_inputs:
        assert branding._resolve_logo_path(bad, tenant_slug="tenant-a") == "", f"Should reject {bad!r}"


def test_resolve_tenant_logo_path_rejects_foreign_prefixes_traversal_absolute_and_symlinks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _setup_isolated_env(monkeypatch, tmp_path)
    assets_root = data_dir / "tenant_assets"
    dir_a = assets_root / "tenant-a"
    dir_b = assets_root / "tenant-b"
    dir_a.mkdir(parents=True, exist_ok=True)
    dir_b.mkdir(parents=True, exist_ok=True)

    logo_a = dir_a / "logo.svg"
    logo_b = dir_b / "logo.svg"
    other_b = dir_b / "secret-b.svg"
    outside = tmp_path / "outside.svg"
    logo_a.write_text(_SVG_A, encoding="utf-8")
    logo_b.write_text(_SVG_B, encoding="utf-8")
    other_b.write_text(_SVG_B, encoding="utf-8")
    outside.write_text(_SVG_B, encoding="utf-8")

    link_to_b = dir_a / "link-b.svg"
    link_to_b.symlink_to(logo_b)
    link_to_outside = dir_a / "link-out.svg"
    link_to_outside.symlink_to(outside)

    # Valid same-tenant resolutions
    assert branding.resolve_tenant_logo_path("logo.svg", tenant_id="tenant-a") == str(logo_a.resolve())
    assert branding.resolve_tenant_logo_path("tenant-a/logo.svg", tenant_id="tenant-a") == str(logo_a.resolve())
    assert branding.resolve_tenant_logo_path(str(logo_a), tenant_id="tenant-a") == str(logo_a.resolve())

    # Foreign prefixes must NOT fall back to os.path.basename even when tenant-a/logo.svg exists
    forbidden_inputs = [
        "tenant-b/logo.svg",
        "tenant-b/secret-b.svg",
        "../tenant-b/logo.svg",
        "../tenant-b/secret-b.svg",
        "tenant-a/../tenant-b/logo.svg",
        r"..\tenant-b\logo.svg",
        r"tenant-b\logo.svg",
        str(logo_b),
        str(other_b),
        str(outside),
        "link-b.svg",
        "tenant-a/link-b.svg",
        str(link_to_b),
        "link-out.svg",
        str(link_to_outside),
    ]
    for bad in forbidden_inputs:
        assert branding.resolve_tenant_logo_path(bad, tenant_id="tenant-a") == "", f"Should reject {bad!r}"


def test_doc_helpers_fails_closed_when_tenant_id_missing_or_blank(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)
    mid = "MAT-20261226-700"

    # Even inside an active tenant_scope("internal"), omitted/None/blank tenant_id must fail closed
    with db.tenant_scope("internal"):
        for bad_tid in (None, "", "   "):
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.put_matter_bytes(mid, "test.bin", b"data", tenant_id=bad_tid)
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.put_matter_text(mid, "test.txt", "data", tenant_id=bad_tid)
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.get_matter_bytes(mid, "test.bin", tenant_id=bad_tid)
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.get_matter_text(mid, "test.txt", tenant_id=bad_tid)
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.list_matter_objects(mid, tenant_id=bad_tid)
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.resolve_matter_artifact_name(mid, mid, "Spec", ".md", rev="v1.1", tenant_id=bad_tid)
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.matter_prefix(mid, tenant_id=bad_tid)
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.matter_object_key(mid, "test.txt", tenant_id=bad_tid)
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.lesson_object_key(mid, tenant_id=bad_tid)
            with pytest.raises(ValueError, match="tenant_id is required"):
                doc_helpers.compiled_pdf_key("job-1", tenant_id=bad_tid)

        # Also verify omitting tenant_id completely raises ValueError
        with pytest.raises(ValueError, match="tenant_id is required"):
            doc_helpers.put_matter_bytes(mid, "test.bin", b"data")
        with pytest.raises(ValueError, match="tenant_id is required"):
            doc_helpers.put_matter_text(mid, "test.txt", "data")
        with pytest.raises(ValueError, match="tenant_id is required"):
            doc_helpers.get_matter_bytes(mid, "test.bin")
        with pytest.raises(ValueError, match="tenant_id is required"):
            doc_helpers.get_matter_text(mid, "test.txt")
        with pytest.raises(ValueError, match="tenant_id is required"):
            doc_helpers.resolve_matter_artifact_name(mid, mid, "Spec", ".md", rev="v1.1")

    # Explicitly passing tenant_id=db.INTERNAL_TENANT_ID continues to work
    put_res = doc_helpers.put_matter_text(mid, "ok.txt", "hello", tenant_id=db.INTERNAL_TENANT_ID)
    assert put_res["key"] == f"tenants/internal/matters/{mid}/ok.txt"
    assert doc_helpers.get_matter_text(mid, "ok.txt", tenant_id=db.INTERNAL_TENANT_ID) == "hello"


def test_stage02_02c_03m2_and_04_store_all_artifacts_strictly_under_tenant_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _setup_isolated_env(monkeypatch, tmp_path)
    tenant_id = "tenant-a"
    mid = "MAT-20261226-701"

    db.create_matter(
        tenant_id,
        mid,
        entity="FieldIT-WhiteLabel",
        nickname="Edge Switch Rack",
        intake_summary="Managed network rack deployment for partner site.",
        isolated=True,
    )
    db.update_state(
        tenant_id,
        {
            "matter_id": mid,
            "full_value_usd": 1200.0,
            "quote_usd": 900.0,
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )

    compile_calls: list[dict[str, Any]] = []

    def _fake_compile_typst(
        typ_path: str,
        pdf_path: str,
        entity: str,
        *,
        white_label: bool = False,
        build_log_path: str | None = None,
        strict_warnings: bool | None = None,
        creation_timestamp: int | None = None,
        binary: str = "typst",
        assets: dict[str, str] | None = None,
        tenant_slug: str | None = None,
        tenant_id: str | None = None,
        run_cmd: Any | None = None,
    ) -> typst_runner.TypstCompileResult:
        compile_calls.append(
            {
                "entity": entity,
                "white_label": white_label,
                "tenant_id": tenant_id,
                "tenant_slug": tenant_slug,
                "typ_source": Path(typ_path).read_text(encoding="utf-8"),
            }
        )
        pdf_bytes = b"%PDF-1.4\n%tenant-a-mock\n"
        Path(pdf_path).write_bytes(pdf_bytes)
        if build_log_path:
            Path(build_log_path).write_text(
                json.dumps({"entity": entity, "tenant_id": tenant_id, "warnings": []}),
                encoding="utf-8",
            )
        return typst_runner.TypstCompileResult(
            typst_version="typst 0.15.1 (mock)",
            entity=entity,
            exit_code=0,
            pdf_path=pdf_path,
            pdf_bytes=len(pdf_bytes),
            pdf_sha256="deadbeef" * 8,
            warnings=[],
            stdout="",
            stderr="",
            build_log_path=build_log_path,
        )

    monkeypatch.setattr(typst_runner, "compile_typst", _fake_compile_typst)
    monkeypatch.setattr(
        routes_stage02.ollama_helpers,
        "_ollama_generate",
        lambda *a, **kw: ("", "fallback"),
    )

    # 1. Stage 02 generate (tenant_id resolved via X-Tenant-Id header, omitted from body)
    h_s02 = _FakeHandler(headers={"X-Tenant-Id": tenant_id})
    assert routes_stage02.handle_post_stage02(
        h_s02,
        "/api/stage02/generate",
        {"matter_id": mid, "async": False, "cad_archetype": "none"},
    ) is True
    assert h_s02.status_code == 200, h_s02.payload

    # 2. Stage 02c compile (body omits tenant_id to ensure resolved tenant_id is propagated)
    h_02c = _FakeHandler(headers={"X-Tenant-Id": tenant_id})
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_02c,
        "/api/stage02c/compile",
        {
            "matter_id": mid,
            "async": False,
            "waive_cad_check": True,
            "waive_reference_photo": True,
        },
    ) is True
    assert h_02c.status_code == 200, h_02c.payload

    # 3. Stage 03-M2 invoice
    h_03m2 = _FakeHandler(headers={"X-Tenant-Id": tenant_id})
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_03m2,
        "/api/stage03m2/invoice",
        {"matter_id": mid},
    ) is True
    assert h_03m2.status_code == 200, h_03m2.payload

    # 4. Stage 04 commit
    h_04 = _FakeHandler(headers={"X-Tenant-Id": tenant_id})
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_04,
        "/api/stage04/commit",
        {"matter_id": mid, "async": False, "qdrant_768d_indexing": False},
    ) is True
    assert h_04.status_code == 200, h_04.payload

    # Verify typst_runner.compile_typst received resolved tenant_id="tenant-a" in both 02c and 03-M2
    assert len(compile_calls) == 2
    assert [c["tenant_id"] for c in compile_calls] == [tenant_id, tenant_id]
    # Stage 02c Typst source must have loaded tenant-a's Spec/BOM (not empty!)
    assert "Fabrication & Tooling Checklist" in compile_calls[0]["typ_source"]

    # Zero writes under tenants/internal/
    internal_dir = data_dir / "tenants" / "internal"
    internal_files = [p for p in internal_dir.rglob("*") if p.is_file()] if internal_dir.exists() else []
    assert internal_files == [], f"Unexpected writes under tenants/internal/: {internal_files}"

    # All deliverables must live strictly under tenants/tenant-a/
    tenant_dir = data_dir / "tenants" / tenant_id
    tenant_files = {p.name for p in tenant_dir.rglob("*") if p.is_file()}
    expected_artifacts = {
        f"{mid}_Spec_v1.1.md",
        f"{mid}_BOM_Pricing_v1.1.csv",
        f"{mid}_Deliverable_v1.1.typ",
        f"{mid}_Deliverable_v1.1.pdf",
        f"{mid}_Deliverable_v1.1_build_log.json",
        f"{mid}_Deliverable_v1.1.meta.json",
        f"{mid}_catalog_manifest.json",
    }
    missing = expected_artifacts - tenant_files
    assert not missing, f"Missing expected artifacts under tenants/{tenant_id}/: {missing}"
    assert any(name.endswith(".typ") and "INV" in name.upper() for name in tenant_files), tenant_files
    assert any(name.endswith(".pdf") and "INV" in name.upper() for name in tenant_files), tenant_files
    assert any(name.endswith(".meta.json") and "INV" in name.upper() for name in tenant_files), tenant_files
    assert any(name.endswith("_gmail_draft.json") for name in tenant_files), tenant_files
