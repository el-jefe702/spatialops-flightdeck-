"""Regression tests for P0 tenant scoping, RBAC, avenue checks, brand spoofing, and fail-closed auth."""
from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import app as flightdeck_app  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import print_pack  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402
import typst_runner  # noqa: E402
from whitelabel import asset_generator as ag  # noqa: E402
from whitelabel import routes as whitelabel_routes  # noqa: E402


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
        self.headers_out: dict[str, str] = {}
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = int(code)
        self.json_body = payload
        if send_body:
            self.wfile.write(json.dumps(payload).encode("utf-8"))

    def send_response(self, code: int) -> None:
        self.status_code = int(code)

    def send_header(self, key: str, val: str) -> None:
        self.headers_out[key] = val

    def end_headers(self) -> None:
        pass

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"


def _init_isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(data_dir / "tenant_assets"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_LOGOS_DIR", str(data_dir / "tenant_logos"))
    db.init_db()


def _seed_tenant_brand(slug: str, display_name: str, primary: str = "#112233") -> None:
    db.upsert_tenant_brand(
        slug,
        {
            "entity": "it_whitelabel",
            "display_name": display_name,
            "tagline": f"{display_name} Tagline",
            "issuer_line": f"{display_name} LLC",
            "logo_path": "",
            "primary": primary,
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


def _make_principal(
    tenant_id: str,
    role: str = db.ROLE_TENANT_OPERATOR,
    allowed_avenues: tuple[str, ...] = ("it_whitelabel",),
) -> db.AuthPrincipal:
    return db.AuthPrincipal(
        user_id=f"{role}@{tenant_id}",
        tenant_id=tenant_id,
        role=role,
        allowed_avenues=allowed_avenues,
        auth_method="oidc",
        email=f"{role}@{tenant_id}.example",
    )


# ---------------------------------------------------------------------------
# 1. Generative routes tenant scoping (all 7 routes)
# ---------------------------------------------------------------------------


def test_generative_routes_enforce_tenant_scope_and_write_rbac(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_env(monkeypatch, tmp_path)
    _seed_tenant_brand("tenant-a", "Alpha Field IT")
    _seed_tenant_brand("tenant-b", "Beta Cyber Ops")

    # Stub Gemini provider to avoid external calls during draft generation
    monkeypatch.setenv("GEMINI_API_KEY", "test-stub-key")
    fake_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00"
        b"\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    monkeypatch.setattr(
        ag,
        "_call_gemini_image_api",
        lambda scrubbed_prompt, *, model, api_key, timeout=30.0: (fake_png, "image/png"),
    )

    op_a = _make_principal("tenant-a", db.ROLE_TENANT_OPERATOR)
    viewer_a = _make_principal("tenant-a", db.ROLE_TENANT_VIEWER)
    admin = _make_principal("spatialops-internal", db.ROLE_INTERNAL_ADMIN, db.ALL_AVENUES)

    # Admin seeds consent and a staged draft for tenant-b so preview/approve/reject have real data
    h_adm = _FakeHandler(admin)
    assert whitelabel_routes.handle_post_branding(
        h_adm, "/api/tenants/tenant-b/generative/consent", {"cloud_egress_consent": True}
    )
    assert h_adm.status_code == 200
    h_adm2 = _FakeHandler(admin)
    assert whitelabel_routes.handle_post_branding(
        h_adm2,
        "/api/tenants/tenant-b/generative/draft",
        {"slot": "mark", "prompt": "minimal geometric crest", "brand_name": "Beta Cyber Ops"},
    )
    assert h_adm2.status_code == 200

    # All 3 GET routes on tenant-b must return 403 FORBIDDEN_TENANT_SCOPE for both operator and viewer of tenant-a
    get_paths_b = [
        "/api/tenants/tenant-b/generative",
        "/api/tenants/tenant-b/generative/status",
        "/api/tenants/tenant-b/generative/drafts/mark/preview",
    ]
    for principal in (op_a, viewer_a):
        for path in get_paths_b:
            h = _FakeHandler(principal, path=path)
            assert whitelabel_routes.handle_get_branding(h, path, {})
            assert h.status_code == 403, f"Expected 403 for {principal.role} on GET {path}, got {h.status_code}"
            assert h.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # All 4 POST routes on tenant-b must return 403 FORBIDDEN_TENANT_SCOPE for tenant-a operator
    post_cases_b = [
        ("/api/tenants/tenant-b/generative/consent", {"cloud_egress_consent": False}),
        ("/api/tenants/tenant-b/generative/draft", {"slot": "mark", "prompt": "hijack"}),
        ("/api/tenants/tenant-b/generative/approve", {"slot": "mark"}),
        ("/api/tenants/tenant-b/generative/reject", {"slot": "mark"}),
    ]
    for path, payload in post_cases_b:
        h = _FakeHandler(op_a, path=path)
        assert whitelabel_routes.handle_post_branding(h, path, payload)
        assert h.status_code == 403, f"Expected 403 for op_a on POST {path}, got {h.status_code}"
        assert h.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # tenant_viewer must receive 403 FORBIDDEN_READ_ONLY on all 4 POST routes (require_write before _enforce_tenant_scope)
    for target_slug in ("tenant-a", "tenant-b"):
        for action, payload in [
            ("consent", {"cloud_egress_consent": True}),
            ("draft", {"slot": "mark", "prompt": "viewer attempt"}),
            ("approve", {"slot": "mark"}),
            ("reject", {"slot": "mark"}),
        ]:
            path = f"/api/tenants/{target_slug}/generative/{action}"
            h = _FakeHandler(viewer_a, path=path)
            assert whitelabel_routes.handle_post_branding(h, path, payload)
            assert h.status_code == 403
            assert h.json_body["error"] == "FORBIDDEN_READ_ONLY"

    # Own-tenant operator workflow succeeds across all 7 routes
    h_get_root = _FakeHandler(op_a, path="/api/tenants/tenant-a/generative")
    assert whitelabel_routes.handle_get_branding(h_get_root, "/api/tenants/tenant-a/generative", {})
    assert h_get_root.status_code == 200

    h_get_status = _FakeHandler(op_a, path="/api/tenants/tenant-a/generative/status")
    assert whitelabel_routes.handle_get_branding(h_get_status, "/api/tenants/tenant-a/generative/status", {})
    assert h_get_status.status_code == 200

    # Changing cloud-egress consent requires tenant_admin or internal_admin
    h_consent_op = _FakeHandler(op_a, path="/api/tenants/tenant-a/generative/consent")
    assert whitelabel_routes.handle_post_branding(
        h_consent_op, "/api/tenants/tenant-a/generative/consent", {"cloud_egress_consent": True}
    )
    assert h_consent_op.status_code == 403
    assert h_consent_op.json_body["error"] == "FORBIDDEN_ADMIN_ONLY"

    tenant_admin_a = _make_principal("tenant-a", db.ROLE_TENANT_ADMIN)
    h_consent = _FakeHandler(tenant_admin_a, path="/api/tenants/tenant-a/generative/consent")
    assert whitelabel_routes.handle_post_branding(
        h_consent, "/api/tenants/tenant-a/generative/consent", {"cloud_egress_consent": True}
    )
    assert h_consent.status_code == 200

    h_draft = _FakeHandler(op_a, path="/api/tenants/tenant-a/generative/draft")
    assert whitelabel_routes.handle_post_branding(
        h_draft,
        "/api/tenants/tenant-a/generative/draft",
        {"slot": "mark", "prompt": "alpha emblem", "brand_name": "Alpha Field IT"},
    )
    assert h_draft.status_code == 200

    h_preview = _FakeHandler(op_a, path="/api/tenants/tenant-a/generative/drafts/mark/preview")
    assert whitelabel_routes.handle_get_branding(
        h_preview, "/api/tenants/tenant-a/generative/drafts/mark/preview", {}
    )
    assert h_preview.status_code == 200

    h_approve = _FakeHandler(op_a, path="/api/tenants/tenant-a/generative/approve")
    assert whitelabel_routes.handle_post_branding(
        h_approve, "/api/tenants/tenant-a/generative/approve", {"slot": "mark"}
    )
    assert h_approve.status_code == 200

    # Generate another draft and reject it on own tenant
    h_draft2 = _FakeHandler(op_a, path="/api/tenants/tenant-a/generative/draft")
    assert whitelabel_routes.handle_post_branding(
        h_draft2,
        "/api/tenants/tenant-a/generative/draft",
        {"slot": "mark", "prompt": "alpha emblem v2", "brand_name": "Alpha Field IT"},
    )
    assert h_draft2.status_code == 200
    h_reject = _FakeHandler(op_a, path="/api/tenants/tenant-a/generative/reject")
    assert whitelabel_routes.handle_post_branding(
        h_reject, "/api/tenants/tenant-a/generative/reject", {"slot": "mark"}
    )
    assert h_reject.status_code == 200


# ---------------------------------------------------------------------------
# 2. Diagnostics export & replay-pending admin-only enforcement
# ---------------------------------------------------------------------------


def test_diagnostics_routes_require_internal_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_env(monkeypatch, tmp_path)
    assert "/api/diagnostics/export" in auth.INTERNAL_ADMIN_PATHS
    assert "/api/diagnostics/replay-pending" in auth.INTERNAL_ADMIN_PATHS
    assert auth.is_internal_admin_path("/api/diagnostics/export")
    assert auth.is_internal_admin_path("/api/diagnostics/replay-pending")

    for role in (db.ROLE_TENANT_VIEWER, db.ROLE_TENANT_OPERATOR, db.ROLE_TENANT_ADMIN):
        p = _make_principal("tenant-a", role)
        h_exp = _FakeHandler(p, path="/api/diagnostics/export")
        routes_get.handle_get(h_exp, send_body=True)
        assert h_exp.status_code == 403
        assert h_exp.json_body["error"] == "FORBIDDEN_ADMIN_ONLY"

        assert not db.require_admin(_FakeHandler(p, path="/api/diagnostics/replay-pending"))

    # Internal admin succeeds on GET /api/diagnostics/export
    admin = _make_principal("spatialops-internal", db.ROLE_INTERNAL_ADMIN, db.ALL_AVENUES)
    h_adm = _FakeHandler(admin, path="/api/diagnostics/export")
    routes_get.handle_get(h_adm, send_body=True)
    assert h_adm.status_code == 200


# ---------------------------------------------------------------------------
# 3. Print-pack write/avenue/matter guards & tenant-partitioned standalone output
# ---------------------------------------------------------------------------


def test_print_pack_enforces_rbac_avenue_and_tenant_partitioned_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_env(monkeypatch, tmp_path)
    captured_paths: list[str] = []

    def _fake_compile_print_pack(template_key: str, payload: dict[str, Any], out_pdf: str, **kwargs: Any) -> dict[str, Any]:
        captured_paths.append(out_pdf)
        os.makedirs(os.path.dirname(out_pdf), exist_ok=True)
        Path(out_pdf).write_bytes(b"%PDF-1.4 stub")
        return {
            "status": "PASS",
            "template": template_key,
            "entity": kwargs.get("entity"),
            "pdf_path": out_pdf,
            "pdf_bytes": 13,
            "pdf_sha256": "0" * 64,
        }

    monkeypatch.setattr(print_pack, "compile_print_pack", _fake_compile_print_pack)

    viewer = _make_principal("tenant-a", db.ROLE_TENANT_VIEWER)
    op_a = _make_principal("tenant-a", db.ROLE_TENANT_OPERATOR, ("it_whitelabel",))
    admin = _make_principal("spatialops-internal", db.ROLE_INTERNAL_ADMIN, db.ALL_AVENUES)

    # Viewer gets 403 FORBIDDEN_READ_ONLY on both compile and batch
    for path in ("/api/print-pack/compile", "/api/print-pack/batch"):
        h = _FakeHandler(viewer, path=path, headers={"X-Tenant-Id": "tenant-a"})
        assert print_pack.handle_post_print_pack(h, path, {"template": "cards", "entity": "FieldIT-WhiteLabel"})
        assert h.status_code == 403
        assert h.json_body["error"] == "FORBIDDEN_READ_ONLY"

    # FieldIT operator cannot compile or batch for SpatialOps
    h_bad_ent = _FakeHandler(op_a, path="/api/print-pack/compile", headers={"X-Tenant-Id": "tenant-a"})
    assert print_pack.handle_post_print_pack(
        h_bad_ent,
        "/api/print-pack/compile",
        {"template": "cards", "entity": "SpatialOps"},
    )
    assert h_bad_ent.status_code == 403
    assert h_bad_ent.json_body["error"] == "FORBIDDEN_AVENUE"

    h_bad_batch = _FakeHandler(op_a, path="/api/print-pack/batch", headers={"X-Tenant-Id": "tenant-a"})
    assert print_pack.handle_post_print_pack(
        h_bad_batch,
        "/api/print-pack/batch",
        {
            "entity": "FieldIT-WhiteLabel",
            "items": [{"template": "cards", "entity": "SpatialOps"}],
        },
    )
    assert h_bad_batch.status_code == 403
    assert h_bad_batch.json_body["error"] == "FORBIDDEN_AVENUE"

    # Standalone compile for FieldIT operator writes under data/tenants/tenant-a/print_pack/
    h_ok = _FakeHandler(op_a, path="/api/print-pack/compile", headers={"X-Tenant-Id": "tenant-a"})
    assert print_pack.handle_post_print_pack(
        h_ok,
        "/api/print-pack/compile",
        {"template": "cards", "entity": "FieldIT-WhiteLabel", "payload": {"name": "Alpha"}},
    )
    assert h_ok.status_code == 200
    assert len(captured_paths) == 1
    expected_dir = os.path.realpath(os.path.join(db.DATA_DIR, "tenants", "tenant-a", "print_pack"))
    assert os.path.realpath(os.path.dirname(captured_paths[0])) == expected_dir
    assert not os.path.exists(os.path.join(db.DATA_DIR, "print_pack"))

    # Internal admin can compile for SpatialOps
    h_adm = _FakeHandler(admin, path="/api/print-pack/compile", headers={"X-Tenant-Id": "internal"})
    assert print_pack.handle_post_print_pack(
        h_adm,
        "/api/print-pack/compile",
        {"template": "cards", "entity": "SpatialOps", "payload": {"name": "SpatialOps"}},
    )
    assert h_adm.status_code == 200


# ---------------------------------------------------------------------------
# 4. Matter import avenue enforcement & non-admin default entity
# ---------------------------------------------------------------------------


def test_matters_import_enforces_avenue_per_row_and_derives_non_admin_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_env(monkeypatch, tmp_path)
    op_a = _make_principal("tenant-a", db.ROLE_TENANT_OPERATOR, ("it_whitelabel",))
    admin = _make_principal("spatialops-internal", db.ROLE_INTERNAL_ADMIN, db.ALL_AVENUES)

    # Unauthorized avenue rejected with 403 FORBIDDEN_AVENUE
    h_forbid = _FakeHandler(op_a, path="/api/matters/import", headers={"X-Tenant-Id": "tenant-a"})
    assert routes_stage01.handle_post_stage01(
        h_forbid,
        "/api/matters/import",
        {"rows": [{"nickname": "Hijack SpatialOps", "entity": "SpatialOps"}]},
    )
    assert h_forbid.status_code == 403
    assert h_forbid.json_body["error"] == "FORBIDDEN_AVENUE"
    assert h_forbid.json_body["imported_count"] == 0
    assert h_forbid.json_body["errors"][0]["error"] == "FORBIDDEN_AVENUE"

    # Omitted entity for non-admin FieldIT operator derives from allowed avenue (never SpatialOps)
    h_default = _FakeHandler(op_a, path="/api/matters/import", headers={"X-Tenant-Id": "tenant-a"})
    assert routes_stage01.handle_post_stage01(
        h_default,
        "/api/matters/import",
        {"rows": [{"nickname": "Tenant Default Avenue"}]},
    )
    assert h_default.status_code == 201
    assert h_default.json_body["imported_count"] == 1
    assert h_default.json_body["created"][0]["entity"] in ("FieldIT", "FieldIT-WhiteLabel")
    assert h_default.json_body["created"][0]["entity"] != "SpatialOps"
    assert h_default.json_body["created"][0]["isolated"] is True

    # Internal admin omitted entity still defaults to SpatialOps
    h_adm = _FakeHandler(admin, path="/api/matters/import", headers={"X-Tenant-Id": "internal"})
    assert routes_stage01.handle_post_stage01(
        h_adm,
        "/api/matters/import",
        {"rows": [{"nickname": "Admin Default Avenue"}]},
    )
    assert h_adm.status_code == 201
    assert h_adm.json_body["created"][0]["entity"] == "SpatialOps"


# ---------------------------------------------------------------------------
# 5. Stage 02, Stage 02c, and Stage 03m2 brand/tenant spoofing prevention
# ---------------------------------------------------------------------------


def test_stage02_generate_and_revise_reject_spoofed_tenant_slug_header(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_env(monkeypatch, tmp_path)
    _seed_tenant_brand("tenant-a", "Alpha Field IT", primary="#112233")
    _seed_tenant_brand("tenant-b", "Beta Cyber Ops", primary="#990000")

    with db.STATE_LOCK:
        st = db.create_matter("tenant-a", entity="FieldIT-WhiteLabel", isolated=True, nickname="Rack Mount")
        mid = st["matter_id"]
        db.update_state(
            "tenant-a",
            {
                "matter_id": mid,
                "selectedStage": "02",
                "gates": {"00": "PASS", "01": "LOCKED", "02": "IN_PROGRESS", "03-m1": "APPROVED"},
                "intake_summary": "Rack mount bracket for Alpha client",
            },
            allow_quote_approval=True,
        )

    op_a = _make_principal("tenant-a", db.ROLE_TENANT_OPERATOR, ("it_whitelabel",))

    # Spoofed X-Tenant-Slug: tenant-b on Stage 02 generate -> 403 FORBIDDEN_TENANT_SCOPE
    h_gen_spoof = _FakeHandler(
        op_a,
        path="/api/stage02/generate",
        headers={"X-Tenant-Id": "tenant-a", "X-Tenant-Slug": "tenant-b"},
    )
    assert routes_stage02.handle_post_stage02(
        h_gen_spoof, "/api/stage02/generate", {"matter_id": mid, "kind": "spec"}
    )
    assert h_gen_spoof.status_code == 403
    assert h_gen_spoof.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Own-tenant Stage 02 generate succeeds and uses Alpha Field IT (never Beta Cyber Ops)
    h_gen_ok = _FakeHandler(
        op_a,
        path="/api/stage02/generate",
        headers={"X-Tenant-Id": "tenant-a", "X-Tenant-Slug": "tenant-a"},
    )
    with db.tenant_scope("tenant-a"):
        assert routes_stage02.handle_post_stage02(
            h_gen_ok, "/api/stage02/generate", {"matter_id": mid, "kind": "all"}
        )
        assert h_gen_ok.status_code == 200
        spec_text = doc_helpers.get_matter_text(mid, f"{mid}_Spec_v1.1.md", tenant_id="tenant-a") or ""
    assert "Alpha Field IT" in spec_text
    assert "Beta Cyber Ops" not in spec_text

    # Spoofed X-Tenant-Slug: tenant-b on Stage 02 revise -> 403 FORBIDDEN_TENANT_SCOPE
    h_rev_spoof = _FakeHandler(
        op_a,
        path="/api/stage02/revise",
        headers={"X-Tenant-Id": "tenant-a", "X-Tenant-Slug": "tenant-b"},
    )
    assert routes_stage02.handle_post_stage02(
        h_rev_spoof,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": "increase wall thickness by 2mm"},
    )
    assert h_rev_spoof.status_code == 403
    assert h_rev_spoof.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"


def test_stage02c_and_stage03m2_prevent_brand_and_typst_tenant_spoofing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_env(monkeypatch, tmp_path)
    _seed_tenant_brand("tenant-a", "Alpha Field IT", primary="#112233")
    _seed_tenant_brand("tenant-b", "Beta Cyber Ops", primary="#990000")

    with db.STATE_LOCK:
        st = db.create_matter("tenant-a", entity="FieldIT-WhiteLabel", isolated=True, nickname="Field Kit")
        mid = st["matter_id"]
        db.update_state(
            "tenant-a",
            {
                "matter_id": mid,
                "selectedStage": "02c",
                "gates": {"00": "PASS", "01": "LOCKED", "02": "FILES_PRODUCED", "02c": "READY", "03-m1": "APPROVED"},
                "intake_summary": "Field kit deliverable",
                "quote_usd": 450.0,
                "full_value_usd": 500.0,
            },
            allow_quote_approval=True,
        )
        state = db.get_state("tenant-a", mid)

    op_a = _make_principal("tenant-a", db.ROLE_TENANT_OPERATOR, ("it_whitelabel",))

    # Direct _resolve_matter_brand rejects spoofed X-Tenant-Slug and spoofed body.tenant_id
    h_brand_slug = _FakeHandler(op_a, headers={"X-Tenant-Id": "tenant-a", "X-Tenant-Slug": "tenant-b"})
    ok, brand, _ = routes_stage02c_04._resolve_matter_brand(h_brand_slug, state, {})
    assert not ok and brand is None
    assert h_brand_slug.status_code == 403
    assert h_brand_slug.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    h_brand_tid = _FakeHandler(op_a, headers={"X-Tenant-Id": "tenant-a"})
    ok2, brand2, _ = routes_stage02c_04._resolve_matter_brand(h_brand_tid, state, {"tenant_id": "tenant-b"})
    assert not ok2 and brand2 is None
    assert h_brand_tid.status_code == 403
    assert h_brand_tid.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Without body.tenant_id, _resolve_matter_brand derives tenant-a from principal and loads Alpha Field IT
    h_brand_ok = _FakeHandler(op_a, headers={"X-Tenant-Id": "tenant-a"})
    ok3, brand3, wl3 = routes_stage02c_04._resolve_matter_brand(h_brand_ok, state, {})
    assert ok3 and wl3 and brand3 is not None
    assert brand3["display_name"] == "Alpha Field IT"

    # Capture compile_typst calls for Stage 02c and Stage 03m2
    typst_calls: list[dict[str, Any]] = []

    def _fake_compile_typst(
        typ_path: str,
        pdf_path: str,
        entity: str,
        **kwargs: Any,
    ) -> typst_runner.TypstCompileResult:
        typst_calls.append({"entity": entity, **kwargs})
        Path(pdf_path).write_bytes(b"%PDF-1.4 stub")
        return typst_runner.TypstCompileResult(
            typst_version="0.15.1",
            entity=entity,
            exit_code=0,
            pdf_path=pdf_path,
            pdf_bytes=13,
            pdf_sha256="a" * 64,
            warnings=[],
            warning_count=0,
            stderr="",
            stdout="",
            build_log_path=str(kwargs.get("build_log_path") or ""),
            timestamp="2026-12-27T00:00:00Z",
            strict_warnings=bool(kwargs.get("strict_warnings", False)),
        )

    monkeypatch.setattr(typst_runner, "compile_typst", _fake_compile_typst)

    # Spoofed X-Tenant-Slug on Stage 02c compile -> 403, compile_typst never called
    h_02c_spoof = _FakeHandler(
        op_a,
        path="/api/stage02c/compile",
        headers={"X-Tenant-Id": "tenant-a", "X-Tenant-Slug": "tenant-b"},
    )
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_02c_spoof, "/api/stage02c/compile", {"matter_id": mid}
    )
    assert h_02c_spoof.status_code == 403
    assert h_02c_spoof.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"
    assert typst_calls == []

    # Spoofed body.tenant_id on Stage 02c compile -> rejected, compile_typst never called
    h_02c_tid_spoof = _FakeHandler(
        op_a,
        path="/api/stage02c/compile",
        headers={"X-Tenant-Id": "tenant-a"},
    )
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_02c_tid_spoof, "/api/stage02c/compile", {"matter_id": mid, "tenant_id": "tenant-b"}
    )
    assert h_02c_tid_spoof.status_code in (400, 403)
    assert typst_calls == []

    # Own-tenant Stage 02c compile passes principal.tenant_id ("tenant-a") to compile_typst even when body omits tenant_id
    h_02c_ok = _FakeHandler(
        op_a,
        path="/api/stage02c/compile",
        headers={"X-Tenant-Id": "tenant-a"},
    )
    with db.tenant_scope("tenant-a"):
        assert routes_stage02c_04.handle_post_stage02c_04(
            h_02c_ok, "/api/stage02c/compile", {"matter_id": mid}
        )
    assert h_02c_ok.status_code == 200
    assert len(typst_calls) == 1
    assert typst_calls[0]["tenant_id"] == "tenant-a"

    # Spoofed X-Tenant-Slug on Stage 03m2 invoice -> 403, compile_typst not called again
    h_inv_spoof = _FakeHandler(
        op_a,
        path="/api/stage03m2/invoice",
        headers={"X-Tenant-Id": "tenant-a", "X-Tenant-Slug": "tenant-b"},
    )
    with db.tenant_scope("tenant-a"):
        assert routes_stage02c_04.handle_post_stage02c_04(
            h_inv_spoof, "/api/stage03m2/invoice", {"matter_id": mid}
        )
    assert h_inv_spoof.status_code == 403
    assert h_inv_spoof.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"
    assert len(typst_calls) == 1

    # Spoofed body.tenant_id on Stage 03m2 invoice -> rejected
    h_inv_tid_spoof = _FakeHandler(
        op_a,
        path="/api/stage03m2/invoice",
        headers={"X-Tenant-Id": "tenant-a"},
    )
    with db.tenant_scope("tenant-a"):
        assert routes_stage02c_04.handle_post_stage02c_04(
            h_inv_tid_spoof, "/api/stage03m2/invoice", {"matter_id": mid, "tenant_id": "tenant-b"}
        )
    assert h_inv_tid_spoof.status_code in (400, 403)
    assert len(typst_calls) == 1

    # Own-tenant Stage 03m2 invoice passes principal.tenant_id ("tenant-a") to compile_typst
    h_inv_ok = _FakeHandler(
        op_a,
        path="/api/stage03m2/invoice",
        headers={"X-Tenant-Id": "tenant-a"},
    )
    with db.tenant_scope("tenant-a"):
        assert routes_stage02c_04.handle_post_stage02c_04(
            h_inv_ok, "/api/stage03m2/invoice", {"matter_id": mid}
        )
    assert h_inv_ok.status_code == 200
    assert len(typst_calls) == 2
    assert typst_calls[1]["tenant_id"] == "tenant-a"


# ---------------------------------------------------------------------------
# 6 & 7. Fail-closed Cloudflare Access JWT & local dev admin opt-in
# ---------------------------------------------------------------------------


def test_cf_jwt_unmapped_and_local_dev_admin_fail_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_env(monkeypatch, tmp_path)
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.delenv("CF_ACCESS_IDENTITY_MAP", raising=False)
    monkeypatch.delenv("CF_ACCESS_ADMIN_EMAILS", raising=False)
    monkeypatch.delenv("CF_ACCESS_ALLOW_UNMAPPED_ADMIN", raising=False)
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    monkeypatch.delenv("OIDC_AUDIENCE", raising=False)

    # 6. _resolve_cf_jwt_principal fails closed when maps/allowlists are unset and JWT has no tenant/role claims
    principal, err = flightdeck_app._resolve_cf_jwt_principal(
        {"sub": "unmapped-user", "email": "stranger@example.com", "exp": int(time.time()) + 300}
    )
    assert principal is None
    assert "not mapped" in err.lower()

    # 7. Loopback fallback fails closed without FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN=true
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", raising=False)
    res_closed = flightdeck_app.check_request_auth({}, "/api/matters")
    assert res_closed[0] is False
    assert res_closed[1] == 403
    assert res_closed[2]["error"] == "CF_ACCESS_REQUIRED"
    assert res_closed.principal is None

    # Explicit opt-in on loopback issues db.LOCAL_ADMIN_PRINCIPAL
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    res_open = flightdeck_app.check_request_auth({}, "/api/matters")
    assert res_open[0] is True
    assert res_open[1] == 200
    assert res_open.principal == db.LOCAL_ADMIN_PRINCIPAL

    # Non-loopback host still fails closed even with FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN=true
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "0.0.0.0")
    res_nonlocal = flightdeck_app.check_request_auth({}, "/api/matters")
    assert res_nonlocal[0] is False
    assert res_nonlocal[1] == 403
    assert res_nonlocal[2]["error"] == "CF_ACCESS_REQUIRED"


# ---------------------------------------------------------------------------
# 8. FieldIT prefixed principal.tenant_id (tenant-fieldit-<slug>) normalization
# ---------------------------------------------------------------------------


def test_fieldit_prefixed_principal_allows_canonical_slug_and_rejects_spoofing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_env(monkeypatch, tmp_path)
    _seed_tenant_brand("acme", "Acme Field Networks", primary="#10B981")
    _seed_tenant_brand("tenant-fieldit-acme", "Acme Field Networks", primary="#10B981")
    _seed_tenant_brand("beta", "Beta Field Ops", primary="#EF4444")

    acme_op = _make_principal("tenant-fieldit-acme", db.ROLE_TENANT_OPERATOR)
    other_prefix_op = _make_principal("tenant-other-acme", db.ROLE_TENANT_OPERATOR)
    reserved_slug_op = _make_principal("tenant-fieldit-admin", db.ROLE_TENANT_OPERATOR)

    # 1. GET /api/brand accepts X-Tenant-Slug: acme for principal tenant-fieldit-acme
    h_brand_ok = _FakeHandler(acme_op, path="/api/brand", headers={"X-Tenant-Slug": "acme"})
    routes_get.handle_get(h_brand_ok)
    assert h_brand_ok.status_code == 200
    assert h_brand_ok.json_body["subdomain_slug"] == "acme"
    assert h_brand_ok.json_body["display_name"] == "Acme Field Networks"

    # GET /api/brand rejects cross-tenant slug, spoofed X-Tenant-Id, arbitrary prefix, and reserved slug
    for bad_principal, bad_headers in (
        (acme_op, {"X-Tenant-Slug": "beta"}),
        (acme_op, {"X-Tenant-Slug": "acme", "X-Tenant-Id": "acme"}),
        (acme_op, {"X-Tenant-Slug": "acme", "X-Tenant-Id": "tenant-fieldit-beta"}),
        (other_prefix_op, {"X-Tenant-Slug": "acme"}),
        (reserved_slug_op, {"X-Tenant-Slug": "admin"}),
    ):
        h_bad = _FakeHandler(bad_principal, path="/api/brand", headers=bad_headers)
        routes_get.handle_get(h_bad)
        assert h_bad.status_code == 403, f"Expected 403 for {bad_principal.tenant_id} + {bad_headers}"
        assert h_bad.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 2. _extract_tenant_id / GET /api/tenant/brand accepts X-Tenant-Slug: acme and returns bound tenant_id
    h_tb_ok = _FakeHandler(acme_op, path="/api/tenant/brand", headers={"X-Tenant-Slug": "acme"})
    assert routes_get._extract_tenant_id(h_tb_ok, {"tenant_slug": ["acme"]}) == "tenant-fieldit-acme"
    assert routes_get.handle_get_tenant_brand(h_tb_ok, "/api/tenant/brand", {}) is True
    assert h_tb_ok.status_code == 200
    assert h_tb_ok.json_body["tenant_id"] == "tenant-fieldit-acme"

    # _extract_tenant_id rejects cross-tenant slug, spoofed X-Tenant-Id, arbitrary prefix, and reserved slug
    for bad_principal, bad_headers, bad_qs, bad_body in (
        (acme_op, {"X-Tenant-Slug": "beta"}, {}, None),
        (acme_op, {"X-Tenant-Slug": "acme", "X-Tenant-Id": "acme"}, {}, None),
        (acme_op, {"X-Tenant-Slug": "acme"}, {"tenant_id": ["acme"]}, None),
        (acme_op, {"X-Tenant-Slug": "acme"}, {}, {"tenant_id": "acme"}),
        (other_prefix_op, {"X-Tenant-Slug": "acme"}, {}, None),
        (reserved_slug_op, {"X-Tenant-Slug": "admin"}, {}, None),
    ):
        h_bad_tb = _FakeHandler(bad_principal, path="/api/tenant/brand", headers=bad_headers)
        with pytest.raises(PermissionError):
            routes_get._extract_tenant_id(h_bad_tb, bad_qs, bad_body)

    # 3. whitelabel/routes.py allows canonical slug on /api/tenants/<slug>/brand and /api/tenants/preview
    h_wl_get = _FakeHandler(acme_op, path="/api/tenants/acme/brand", headers={"X-Tenant-Slug": "acme"})
    assert whitelabel_routes.handle_get_branding(h_wl_get, "/api/tenants/acme/brand", {}) is True
    assert h_wl_get.status_code == 200

    h_wl_prev = _FakeHandler(acme_op, path="/api/tenants/preview", headers={"X-Tenant-Slug": "acme"})
    assert whitelabel_routes.handle_post_branding(
        h_wl_prev, "/api/tenants/preview", {"slug": "acme", "brand_name": "Acme Field Networks"}
    ) is True
    assert h_wl_prev.status_code == 200

    # whitelabel/routes.py rejects cross-tenant slug, spoofed X-Tenant-Id, arbitrary prefix, and reserved slug
    for bad_principal, req_path, bad_headers in (
        (acme_op, "/api/tenants/beta/brand", {"X-Tenant-Slug": "acme"}),
        (acme_op, "/api/tenants/acme/brand", {"X-Tenant-Slug": "beta"}),
        (acme_op, "/api/tenants/acme/brand", {"X-Tenant-Slug": "acme", "X-Tenant-Id": "acme"}),
        (other_prefix_op, "/api/tenants/acme/brand", {"X-Tenant-Slug": "acme"}),
        (reserved_slug_op, "/api/tenants/admin/brand", {"X-Tenant-Slug": "admin"}),
    ):
        h_wl_bad = _FakeHandler(bad_principal, path=req_path, headers=bad_headers)
        assert whitelabel_routes.handle_get_branding(h_wl_bad, req_path, {}) is True
        assert h_wl_bad.status_code == 403, f"Expected 403 for {bad_principal.tenant_id} on {req_path}"
        assert h_wl_bad.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"
