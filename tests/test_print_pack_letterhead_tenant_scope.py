"""Regression tests enforcing resolve_brand_tenant_scope on print-pack and letterhead compilation endpoints."""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import branding  # noqa: E402
import db  # noqa: E402
import print_pack  # noqa: E402
import routes_stage02c_04  # noqa: E402
import typst_runner  # noqa: E402

_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00"
    b"\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeHandler:
    """Minimal HTTP handler stub carrying an authenticated AuthPrincipal."""

    def __init__(
        self,
        principal: db.AuthPrincipal,
        *,
        path: str = "/",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.auth_principal = principal
        self.path = path
        self.headers: dict[str, str] = dict(headers or {})
        self.status_code: int = 0
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = int(code)
        self.json_body = payload
        if send_body:
            self.wfile.write(json.dumps(payload).encode("utf-8"))


def _init_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(data_dir / "tenant_assets"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_LOGOS_DIR", str(data_dir / "tenant_logos"))
    db.init_db()
    return data_dir


def _seed_tenant_with_logo(
    data_dir: Path,
    slug: str,
    display_name: str,
    logo_filename: str,
) -> None:
    logos_dir = data_dir / "tenants" / slug / "logos"
    logos_dir.mkdir(parents=True, exist_ok=True)
    (logos_dir / logo_filename).write_bytes(_MINIMAL_PNG)
    db.upsert_tenant_brand(
        slug,
        {
            "entity": "it_whitelabel",
            "display_name": display_name,
            "tagline": f"{display_name} Tagline",
            "issuer_line": f"{display_name} LLC",
            "logo_path": logo_filename,
            "primary": "#112233",
            "background": "#FFFFFF",
            "accent": "#38BDF8",
            "panel": "#F8FAFC",
            "masthead_text": "#0F172A",
            "rule": "#1E293B",
            "muted": "#64748B",
            "text": "#0F172A",
            "font_heading": "Inter",
            "font_body": "Inter",
            "font_mono": "JetBrains Mono",
            "font_caption": "Inter",
        },
    )


def _install_compile_spy(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Stub typst_runner.compile_typst while still resolving the real tenant brand kit."""
    captured: list[dict[str, Any]] = []

    def _fake_compile_typst(
        typ_path: str,
        pdf_path: str,
        entity: str,
        **kwargs: Any,
    ) -> typst_runner.TypstCompileResult:
        resolved_brand = branding.load_brand(
            entity,
            white_label=bool(kwargs.get("white_label", False)),
            tenant_id=kwargs.get("tenant_id"),
            tenant_slug=kwargs.get("tenant_slug"),
        )
        captured.append(
            {
                "typ_path": typ_path,
                "pdf_path": pdf_path,
                "entity": entity,
                "tenant_id": kwargs.get("tenant_id"),
                "tenant_slug": kwargs.get("tenant_slug"),
                "white_label": kwargs.get("white_label"),
                "brand": resolved_brand,
            }
        )
        os.makedirs(os.path.dirname(pdf_path), exist_ok=True)
        Path(pdf_path).write_bytes(b"%PDF-1.4 stub")
        return typst_runner.TypstCompileResult(
            typst_version="0.15.1",
            entity=entity,
            exit_code=0,
            pdf_path=pdf_path,
            pdf_bytes=13,
            pdf_sha256="b" * 64,
            warnings=[],
            warning_count=0,
            stderr="",
            stdout="",
            build_log_path=str(kwargs.get("build_log_path") or ""),
            timestamp="2026-12-28T00:00:00Z",
            strict_warnings=bool(kwargs.get("strict_warnings", False)),
        )

    monkeypatch.setattr(typst_runner, "compile_typst", _fake_compile_typst)
    return captured


def _tenant_operator(tenant_id: str) -> db.AuthPrincipal:
    return db.AuthPrincipal(
        user_id=f"op@{tenant_id}",
        tenant_id=tenant_id,
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="tenant_api_key",
    )


def _internal_admin() -> db.AuthPrincipal:
    return db.AuthPrincipal(
        user_id="admin@spatialops",
        tenant_id="spatialops-internal",
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=db.ALL_AVENUES,
        auth_method="oidc",
    )


def test_print_pack_compile_and_batch_block_cross_tenant_spoofing_before_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_env(monkeypatch, tmp_path)
    _seed_tenant_with_logo(data_dir, "tenant-a", "Alpha Field IT", "logo_a.png")
    _seed_tenant_with_logo(data_dir, "tenant-b", "CANARY_VICTIM_BRAND_B", "canary_logo_b.png")
    captured = _install_compile_spy(monkeypatch)
    op_a = _tenant_operator("tenant-a")

    compile_cases = [
        # 1. body.tenant_slug spoofing
        (
            {},
            {"template": "datasheet", "entity": "it_whitelabel", "tenant_slug": "tenant-b", "white_label": True, "payload": {}},
        ),
        # 2. X-Tenant-Slug header spoofing
        (
            {"X-Tenant-Slug": "tenant-b"},
            {"template": "datasheet", "entity": "it_whitelabel", "white_label": True, "payload": {}},
        ),
        # 3. Conflicting tenant_id + tenant_slug
        (
            {},
            {
                "template": "datasheet",
                "entity": "it_whitelabel",
                "tenant_id": "tenant-a",
                "tenant_slug": "tenant-b",
                "white_label": True,
                "payload": {},
            },
        ),
    ]
    for headers, body in compile_cases:
        h = _FakeHandler(op_a, path="/api/print-pack/compile", headers=headers)
        assert print_pack.handle_post_print_pack(h, "/api/print-pack/compile", body) is True
        assert h.status_code == 403, f"Expected 403 for compile headers={headers} body={body}, got {h.status_code}: {h.json_body}"
        assert h.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Top-level body.tenant_id spoofing also fails closed before writes
    h_tid = _FakeHandler(op_a, path="/api/print-pack/compile")
    assert print_pack.handle_post_print_pack(
        h_tid,
        "/api/print-pack/compile",
        {"template": "datasheet", "entity": "it_whitelabel", "tenant_id": "tenant-b", "white_label": True, "payload": {}},
    ) is True
    assert h_tid.status_code in (400, 403)

    batch_cases = [
        # 1. Top-level body.tenant_slug spoofing
        (
            {},
            {
                "entity": "it_whitelabel",
                "tenant_slug": "tenant-b",
                "white_label": True,
                "items": [{"template": "datasheet", "entity": "it_whitelabel", "payload": {}}],
            },
        ),
        # 2. X-Tenant-Slug header spoofing
        (
            {"X-Tenant-Slug": "tenant-b"},
            {
                "entity": "it_whitelabel",
                "white_label": True,
                "items": [{"template": "datasheet", "entity": "it_whitelabel", "payload": {}}],
            },
        ),
        # 3. Per-item tenant_slug spoofing
        (
            {},
            {
                "entity": "it_whitelabel",
                "white_label": True,
                "items": [{"template": "datasheet", "entity": "it_whitelabel", "tenant_slug": "tenant-b", "payload": {}}],
            },
        ),
        # 4. Per-item tenant_id spoofing
        (
            {},
            {
                "entity": "it_whitelabel",
                "white_label": True,
                "items": [{"template": "datasheet", "entity": "it_whitelabel", "tenant_id": "tenant-b", "payload": {}}],
            },
        ),
    ]
    for headers, body in batch_cases:
        h = _FakeHandler(op_a, path="/api/print-pack/batch", headers=headers)
        assert print_pack.handle_post_print_pack(h, "/api/print-pack/batch", body) is True
        assert h.status_code == 403, f"Expected 403 for batch headers={headers} body={body}, got {h.status_code}: {h.json_body}"
        assert h.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Top-level batch body.tenant_id spoofing fails closed before writes
    h_batch_tid = _FakeHandler(op_a, path="/api/print-pack/batch")
    assert print_pack.handle_post_print_pack(
        h_batch_tid,
        "/api/print-pack/batch",
        {
            "entity": "it_whitelabel",
            "tenant_id": "tenant-b",
            "white_label": True,
            "items": [{"template": "datasheet", "entity": "it_whitelabel", "payload": {}}],
        },
    ) is True
    assert h_batch_tid.status_code in (400, 403)

    # No compiler invocations and no print_pack output directories written before scope passes
    assert captured == []
    assert not (data_dir / "tenants" / "tenant-a" / "print_pack").exists()
    assert not (data_dir / "tenants" / "tenant-b" / "print_pack").exists()


def test_standalone_letterhead_blocks_cross_tenant_spoofing_before_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_env(monkeypatch, tmp_path)
    _seed_tenant_with_logo(data_dir, "tenant-a", "Alpha Field IT", "logo_a.png")
    _seed_tenant_with_logo(data_dir, "tenant-b", "CANARY_VICTIM_BRAND_B", "canary_logo_b.png")
    captured = _install_compile_spy(monkeypatch)
    op_a = _tenant_operator("tenant-a")

    cases = [
        # 1. X-Tenant-Slug header spoofing (wildcard portal Host-derived header)
        (
            {"X-Tenant-Slug": "tenant-b"},
            {"entity": "it_whitelabel", "white_label": True, "payload": {}},
        ),
        # 2. body.tenant_slug spoofing
        (
            {},
            {"entity": "it_whitelabel", "tenant_slug": "tenant-b", "white_label": True, "payload": {}},
        ),
        # 3. Conflicting tenant_id + tenant_slug
        (
            {},
            {
                "entity": "it_whitelabel",
                "tenant_id": "tenant-a",
                "tenant_slug": "tenant-b",
                "white_label": True,
                "payload": {},
            },
        ),
    ]
    for headers, body in cases:
        h = _FakeHandler(op_a, path="/api/templates/letterhead/compile", headers=headers)
        assert routes_stage02c_04.handle_post_stage02c_04(h, "/api/templates/letterhead/compile", body) is True
        assert h.status_code == 403, f"Expected 403 for letterhead headers={headers} body={body}, got {h.status_code}: {h.json_body}"
        assert h.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # body.tenant_id spoofing fails closed before writes
    h_lh_tid = _FakeHandler(op_a, path="/api/templates/letterhead/compile")
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_lh_tid,
        "/api/templates/letterhead/compile",
        {"entity": "it_whitelabel", "tenant_id": "tenant-b", "white_label": True, "payload": {}},
    ) is True
    assert h_lh_tid.status_code in (400, 403)

    # No compiler invocations and no letterhead output directories or payload files written
    assert captured == []
    assert not (data_dir / "tenants" / "tenant-a" / "letterheads").exists()
    assert not (data_dir / "tenants" / "tenant-b" / "letterheads").exists()


def test_own_tenant_non_admin_and_internal_admin_cross_tenant_compilations_succeed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_env(monkeypatch, tmp_path)
    _seed_tenant_with_logo(data_dir, "tenant-a", "Alpha Field IT", "logo_a.png")
    _seed_tenant_with_logo(data_dir, "tenant-b", "CANARY_VICTIM_BRAND_B", "canary_logo_b.png")
    captured = _install_compile_spy(monkeypatch)

    op_a = _tenant_operator("tenant-a")
    admin = _internal_admin()

    # Own-tenant non-admin: print-pack compile (omitted slug + explicit own slug)
    for body in (
        {"template": "datasheet", "entity": "it_whitelabel", "white_label": True, "payload": {}},
        {"template": "datasheet", "entity": "it_whitelabel", "tenant_slug": "tenant-a", "white_label": True, "payload": {}},
    ):
        h = _FakeHandler(op_a, path="/api/print-pack/compile")
        assert print_pack.handle_post_print_pack(h, "/api/print-pack/compile", body) is True
        assert h.status_code == 200, h.json_body
        assert captured[-1]["brand"]["display_name"] == "Alpha Field IT"
        assert "canary_logo_b.png" not in captured[-1]["brand"].get("logo_path", "")

    # Own-tenant non-admin: print-pack batch
    h_batch_a = _FakeHandler(op_a, path="/api/print-pack/batch")
    assert print_pack.handle_post_print_pack(
        h_batch_a,
        "/api/print-pack/batch",
        {
            "entity": "it_whitelabel",
            "tenant_slug": "tenant-a",
            "white_label": True,
            "items": [{"template": "datasheet", "entity": "it_whitelabel", "payload": {}}],
        },
    ) is True
    assert h_batch_a.status_code == 200, h_batch_a.json_body
    assert captured[-1]["brand"]["display_name"] == "Alpha Field IT"

    # Own-tenant non-admin: standalone letterhead
    h_lh_a = _FakeHandler(op_a, path="/api/templates/letterhead/compile", headers={"X-Tenant-Slug": "tenant-a"})
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_lh_a,
        "/api/templates/letterhead/compile",
        {"entity": "it_whitelabel", "white_label": True, "payload": {"doc_title": "Alpha Notice"}},
    ) is True
    assert h_lh_a.status_code == 200, h_lh_a.json_body
    assert captured[-1]["brand"]["display_name"] == "Alpha Field IT"
    assert captured[-1]["tenant_slug"] == "tenant-a"

    # Internal admin cross-tenant: print-pack compile targeting tenant-b
    h_adm_pp = _FakeHandler(admin, path="/api/print-pack/compile", headers={"X-Tenant-Id": "internal"})
    assert print_pack.handle_post_print_pack(
        h_adm_pp,
        "/api/print-pack/compile",
        {"template": "datasheet", "entity": "it_whitelabel", "tenant_slug": "tenant-b", "white_label": True, "payload": {}},
    ) is True
    assert h_adm_pp.status_code == 200, h_adm_pp.json_body
    assert captured[-1]["brand"]["display_name"] == "CANARY_VICTIM_BRAND_B"
    assert captured[-1]["tenant_slug"] == "tenant-b"

    # Internal admin cross-tenant: print-pack batch targeting tenant-b
    h_adm_batch = _FakeHandler(admin, path="/api/print-pack/batch", headers={"X-Tenant-Id": "internal"})
    assert print_pack.handle_post_print_pack(
        h_adm_batch,
        "/api/print-pack/batch",
        {
            "entity": "it_whitelabel",
            "tenant_slug": "tenant-b",
            "white_label": True,
            "items": [{"template": "datasheet", "entity": "it_whitelabel", "payload": {}}],
        },
    ) is True
    assert h_adm_batch.status_code == 200, h_adm_batch.json_body
    assert captured[-1]["brand"]["display_name"] == "CANARY_VICTIM_BRAND_B"

    # Internal admin cross-tenant: standalone letterhead targeting tenant-b
    h_adm_lh = _FakeHandler(admin, path="/api/templates/letterhead/compile", headers={"X-Tenant-Id": "internal"})
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_adm_lh,
        "/api/templates/letterhead/compile",
        {"entity": "it_whitelabel", "tenant_slug": "tenant-b", "white_label": True, "payload": {"doc_title": "Admin Beta"}},
    ) is True
    assert h_adm_lh.status_code == 200, h_adm_lh.json_body
    assert captured[-1]["brand"]["display_name"] == "CANARY_VICTIM_BRAND_B"
    assert captured[-1]["tenant_slug"] == "tenant-b"


def test_matter_scoped_letterhead_preserves_resolve_matter_brand_and_blocks_spoofing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_env(monkeypatch, tmp_path)
    _seed_tenant_with_logo(data_dir, "tenant-a", "Alpha Field IT", "logo_a.png")
    _seed_tenant_with_logo(data_dir, "tenant-b", "CANARY_VICTIM_BRAND_B", "canary_logo_b.png")
    captured = _install_compile_spy(monkeypatch)

    with db.STATE_LOCK:
        st = db.create_matter("tenant-a", entity="FieldIT-WhiteLabel", isolated=True, nickname="Alpha Matter")
        mid = st["matter_id"]

    op_a = _tenant_operator("tenant-a")

    # Cross-tenant X-Tenant-Slug or body.tenant_id on matter-scoped letterhead -> 403 FORBIDDEN_TENANT_SCOPE
    h_spoof_slug = _FakeHandler(op_a, path="/api/templates/letterhead/compile", headers={"X-Tenant-Slug": "tenant-b"})
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_spoof_slug,
        "/api/templates/letterhead/compile",
        {"matter_id": mid, "payload": {"doc_title": "Spoof"}},
    ) is True
    assert h_spoof_slug.status_code == 403
    assert h_spoof_slug.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    h_spoof_tid = _FakeHandler(op_a, path="/api/templates/letterhead/compile")
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_spoof_tid,
        "/api/templates/letterhead/compile",
        {"matter_id": mid, "tenant_id": "tenant-b", "payload": {"doc_title": "Spoof"}},
    ) is True
    assert h_spoof_tid.status_code in (400, 403)
    assert captured == []

    # Own-tenant matter-scoped letterhead succeeds with Alpha Field IT brand
    h_ok = _FakeHandler(op_a, path="/api/templates/letterhead/compile")
    with db.tenant_scope("tenant-a"):
        assert routes_stage02c_04.handle_post_stage02c_04(
            h_ok,
            "/api/templates/letterhead/compile",
            {"matter_id": mid, "payload": {"doc_title": "Matter Notice"}},
        ) is True
    assert h_ok.status_code == 200, h_ok.json_body
    assert captured[-1]["brand"]["display_name"] == "Alpha Field IT"
    assert captured[-1]["tenant_id"] == "tenant-a"
