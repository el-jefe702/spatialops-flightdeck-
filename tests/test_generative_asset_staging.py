"""Unit and route tests for opt-in generative asset staging and human review gate."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import brand_publisher  # noqa: E402
import db  # noqa: E402
from backend import routes_get  # noqa: E402
from backend import typst_runner  # noqa: E402
from backend.whitelabel import asset_generator as ag  # noqa: E402
from backend.whitelabel import engine as tb  # noqa: E402
from backend.whitelabel import routes as routes_branding  # noqa: E402

VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + b"\x00" * 24
VALID_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    b'<circle cx="32" cy="32" r="24" fill="#38BDF8"/>'
    b"</svg>"
)


class _DummyHandler:
    def __init__(self, path: str = "", principal: Any | None = None) -> None:
        self.path = path
        self.headers: dict[str, str] = {}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()
        if principal is not None:
            self.principal = principal

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        pass


class _FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb_arg: Any) -> bool:
        return False


def _init_temp_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    data_dir = tmp_path / "data"
    assets_dir = tmp_path / "tenant_assets"
    tenants_dir = tmp_path / "published_tenants"
    data_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    tenants_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.setenv("FLIGHTDECK_TENANTS_DIR", str(tenants_dir))
    db.reset_init_state()
    db.init_db()
    ag.colab_cad_client.reset_cad_circuit_breakers()
    return data_dir, assets_dir


def _seed_tenant(slug: str = "apex-field") -> dict[str, Any]:
    return tb.save_tenant_brand(
        slug,
        {
            "slug": slug,
            "identity": {
                "brand_name": "Apex Field Systems",
                "workspace_title": "OPERATIONS COMMAND",
                "tagline": "Deterministic Partner Dispatch",
            },
        },
    )


def test_unconsented_tenant_returns_403_and_sends_zero_outbound_requests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    called = False

    def _forbid_urlopen(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("urllib.request.urlopen must not be called without tenant consent")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)

    h = _DummyHandler("/api/tenants/apex-field/generative/draft")
    handled = routes_branding.handle_post_branding(
        h,
        "/api/tenants/apex-field/generative/draft",
        {
            "slot": "mark",
            "prompt": "minimalist geometric avionics badge",
            "classification": "CLIENT-ISOLATED",
            "entity": "it_whitelabel",
        },
    )
    assert handled is True
    assert h.status_code == 403
    assert h.json_body["error"] == "cloud_egress_consent_required"
    assert called is False


@pytest.mark.parametrize(
    "bad_prompt",
    [
        "Emblem inspired by SpatialOps, LLC logo",
        "SLCreations geometric crest",
        "Defiant Fungi dark vector badge",
        "Logo for client jane.doe@example.com",
        "Call 555-867-5309 for dispatch emblem",
        "SSN 123-45-6789 badge",
        "Reference matter MAT-20261226-001",
        "Server 192.168.1.42 network crest",
    ],
)
def test_prompt_with_parent_brands_or_pii_fails_validation_before_http_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_prompt: str
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    ag.set_tenant_egress_consent("apex-field", True, updated_by="ops-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    called = False

    def _forbid_urlopen(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("urllib.request.urlopen must not be called for invalid prompts")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)

    h = _DummyHandler("/api/tenants/apex-field/generative/draft")
    handled = routes_branding.handle_post_branding(
        h,
        "/api/tenants/apex-field/generative/draft",
        {"slot": "mark", "prompt": bad_prompt},
    )
    assert handled is True
    assert h.status_code == 422
    assert h.json_body["error"] == "invalid_generation_prompt"
    assert called is False


def test_opted_in_draft_stages_only_in_staging_and_preserves_brand_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir = _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    brand_before = db.get_tenant_brand("apex-field")
    assert brand_before is not None

    # Opt in via route
    h_consent = _DummyHandler("/api/tenants/apex-field/generative/consent")
    assert routes_branding.handle_post_branding(
        h_consent,
        "/api/tenants/apex-field/generative/consent",
        {"cloud_egress_consent": True},
    ) is True
    assert h_consent.status_code == 200
    assert h_consent.json_body["consent"]["cloud_egress_consent"] is True

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")
    monkeypatch.setenv("GEMINI_IMAGE_MODEL", "nano-banana-3-preview")

    captured: dict[str, Any] = {}

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        captured["url"] = req.full_url
        captured["headers"] = {k.lower(): v for k, v in req.header_items()}
        captured["body"] = json.loads(req.data.decode("utf-8")) if req.data else {}
        return _FakeHTTPResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": base64.b64encode(VALID_PNG).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)

    h_draft = _DummyHandler("/api/tenants/apex-field/generative/draft")
    assert routes_branding.handle_post_branding(
        h_draft,
        "/api/tenants/apex-field/generative/draft",
        {"slot": "mark", "prompt": "minimalist geometric telemetry compass in cyan"},
    ) is True
    assert h_draft.status_code == 200
    draft = h_draft.json_body["draft"]
    assert draft["provider"] == "gemini"
    assert draft["model"] == "nano-banana-3-preview"
    assert draft["status"] == "staged"
    assert draft["approved_by"] is None
    assert draft["sha256"] == hashlib.sha256(VALID_PNG).hexdigest()
    assert len(draft["prompt_hash"]) == 64
    assert draft["created_at"]

    # Verify HTTP call pattern matches GEMINI_IMAGE_MODEL + x-goog-api-key
    assert captured["url"] == "https://generativelanguage.googleapis.com/v1beta/models/nano-banana-3-preview:generateContent"
    assert captured["headers"]["x-goog-api-key"] == "AIzaTestSecretKey1234567890"

    # Verify files exist ONLY in staging/ and tenant_brands DB record / live assets are untouched
    staging_dir = assets_dir / "apex-field" / "staging"
    assert (staging_dir / "mark.draft.png").is_file()
    assert (staging_dir / "mark.provenance.json").is_file()
    assert db.get_tenant_brand("apex-field") == brand_before
    assert not (_data_dir / "tenants" / "apex-field" / "brand.json").exists()
    assert not (assets_dir / "apex-field" / "mark.png").exists()

    # Verify preview route serves staged bytes with strict headers
    h_prev = _DummyHandler("/api/tenants/apex-field/generative/drafts/mark/preview")
    routes_get.handle_get(h_prev, send_body=True)
    assert h_prev.status_code == 200
    assert h_prev.wfile.getvalue() == VALID_PNG
    assert h_prev.headers_out["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in h_prev.headers_out["Content-Security-Policy"]


def test_approve_and_freeze_validates_freezes_sha256_and_records_approver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir = _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    ag.set_tenant_egress_consent("apex-field", True, updated_by="ops-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    # Return an SVG with an unsafe <script> tag to verify sanitizer enforcement
    dirty_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" onload="alert(1)">'
        b"<script>evil()</script>"
        b'<circle cx="32" cy="32" r="20" fill="#38BDF8"/>'
        b"</svg>"
    )

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/svg+xml",
                                        "data": base64.b64encode(dirty_svg).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)

    ag.generate_staged_draft("apex-field", "mark", "minimalist cyan circle emblem")

    operator = db.AuthPrincipal(
        user_id="reviewer@partner.example",
        tenant_id="apex-field",
        role="tenant_operator",
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )
    h_app = _DummyHandler("/api/tenants/apex-field/generative/approve", principal=operator)
    assert routes_branding.handle_post_branding(
        h_app,
        "/api/tenants/apex-field/generative/approve",
        {"slot": "mark"},
    ) is True
    assert h_app.status_code == 200
    asset = h_app.json_body["asset"]
    prov = h_app.json_body["provenance"]

    assert prov["status"] == "approved"
    assert prov["approved_by"] == "reviewer@partner.example"
    assert prov["sha256"] == asset["sha256"]

    # Frozen file exists in FLIGHTDECK_TENANT_ASSETS_DIR and is sanitized
    frozen_path = assets_dir / "apex-field" / "mark.svg"
    assert frozen_path.is_file()
    frozen_bytes = frozen_path.read_bytes()
    assert b"<script" not in frozen_bytes.lower()
    assert b"onload" not in frozen_bytes.lower()
    assert hashlib.sha256(frozen_bytes).hexdigest() == asset["sha256"]

    # Temporary draft file was removed after freezing
    assert not (assets_dir / "apex-field" / "staging" / "mark.draft.svg").exists()

    # Live asset slot serves frozen bytes
    h_live = _DummyHandler("/api/tenants/apex-field/assets/mark")
    routes_get.handle_get(h_live, send_body=True)
    assert h_live.status_code == 200
    assert h_live.wfile.getvalue() == frozen_bytes


def test_reject_draft_deletes_staged_files_and_leaves_active_svg_untouched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir = _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    ag.set_tenant_egress_consent("apex-field", True, updated_by="ops-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": base64.b64encode(VALID_PNG).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)

    ag.generate_staged_draft("apex-field", "mark", "minimalist hex grid emblem")
    staging_dir = assets_dir / "apex-field" / "staging"
    assert (staging_dir / "mark.draft.png").is_file()
    assert (staging_dir / "mark.provenance.json").is_file()

    h_rej = _DummyHandler("/api/tenants/apex-field/generative/reject")
    assert routes_branding.handle_post_branding(
        h_rej,
        "/api/tenants/apex-field/generative/reject",
        {"slot": "mark"},
    ) is True
    assert h_rej.status_code == 200
    assert h_rej.json_body["rejected"] is True
    assert not (staging_dir / "mark.draft.png").exists()
    assert not (staging_dir / "mark.provenance.json").exists()

    # Procedural SVG emblem remains active and unchanged
    raw_svg, ctype, _ = tb.resolve_tenant_asset("apex-field", "emblem", generated=True)
    assert ctype == "image/svg+xml"
    assert b"<svg" in raw_svg


def test_viewer_role_blocked_by_require_write_on_generative_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    viewer = db.AuthPrincipal(
        user_id="viewer@partner.example",
        tenant_id="apex-field",
        role="tenant_viewer",
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )
    for action, body in (
        ("consent", {"cloud_egress_consent": True}),
        ("draft", {"slot": "mark", "prompt": "cyan hexagon"}),
        ("approve", {"slot": "mark"}),
        ("reject", {"slot": "mark"}),
    ):
        h = _DummyHandler(f"/api/tenants/apex-field/generative/{action}", principal=viewer)
        assert routes_branding.handle_post_branding(
            h,
            f"/api/tenants/apex-field/generative/{action}",
            body,
        ) is True
        assert h.status_code == 403
        assert h.json_body["error"] == "FORBIDDEN_READ_ONLY"


def test_provider_errors_redact_api_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    ag.set_tenant_egress_consent("apex-field", True, updated_by="ops-admin")
    secret_key = "AIzaSuperSecretKey9876543210ABC"
    monkeypatch.setenv("GEMINI_API_KEY", secret_key)

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.URLError(f"upstream rejected x-goog-api-key={secret_key}")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)

    try:
        h = _DummyHandler("/api/tenants/apex-field/generative/draft")
        assert routes_branding.handle_post_branding(
            h,
            "/api/tenants/apex-field/generative/draft",
            {"slot": "mark", "prompt": "minimalist geometric emblem"},
        ) is True
        assert h.status_code == 502
        assert secret_key not in h.json_body["message"]
        assert "[REDACTED]" in h.json_body["message"]
    finally:
        ag.colab_cad_client.reset_cad_circuit_breakers()


def test_typst_and_zola_compile_paths_are_offline_and_deterministic_with_frozen_asset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir = _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")

    # Verify compile modules do not import asset_generator or read staging directories
    typst_src = (REPO_ROOT / "backend" / "typst_runner.py").read_text(encoding="utf-8")
    zola_src = (REPO_ROOT / "backend" / "zola_runner.py").read_text(encoding="utf-8")
    assert "asset_generator" not in typst_src
    assert "asset_generator" not in zola_src
    assert "staging" not in typst_src

    # Freeze a generative asset into tenant storage
    meta = tb.save_tenant_asset("apex-field", "mark", "mark.svg", "image/svg+xml", VALID_SVG)
    frozen_path = assets_dir / "apex-field" / meta["filename"]
    assert frozen_path.is_file()

    # Run two consecutive Typst 0.15.1 compile passes with fixed creation_timestamp
    typ_file = tmp_path / "doc.typ"
    typ_file.write_text('= Frozen Asset Doc\n', encoding="utf-8")
    pdf_a = tmp_path / "build_a.pdf"
    pdf_b = tmp_path / "build_b.pdf"

    monkeypatch.setattr(typst_runner, "verify_typst_version", lambda *a, **kw: "typst 0.15.1")

    def _deterministic_run_cmd(cmd: list[str]) -> tuple[int, str, str]:
        # Deterministic mock compiler that hashes the exact command args + frozen asset bytes
        out_pdf = Path(cmd[-1])
        hasher = hashlib.sha256()
        for arg in cmd[:-1]:
            if arg.startswith("--creation-timestamp=") or arg.startswith("--input"):
                hasher.update(arg.encode("utf-8"))
        hasher.update(frozen_path.read_bytes())
        out_pdf.write_bytes(b"%PDF-1.7\n%deterministic:" + hasher.hexdigest().encode("ascii") + b"\n")
        return 0, "", ""

    res_a = typst_runner.compile_typst(
        str(typ_file),
        str(pdf_a),
        "it_whitelabel",
        white_label=True,
        creation_timestamp=1700000000,
        assets={"mark.svg": str(frozen_path)},
        run_cmd=_deterministic_run_cmd,
    )
    res_b = typst_runner.compile_typst(
        str(typ_file),
        str(pdf_b),
        "it_whitelabel",
        white_label=True,
        creation_timestamp=1700000000,
        assets={"mark.svg": str(frozen_path)},
        run_cmd=_deterministic_run_cmd,
    )
    assert res_a.pdf_sha256 == res_b.pdf_sha256
    assert typst_runner.sha256_file(str(pdf_a)) == typst_runner.sha256_file(str(pdf_b))


def test_zero_new_dependencies_and_branding_html_controls_present() -> None:
    reqs = [
        line.strip()
        for line in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert reqs == ["psycopg[binary,pool]==3.2.13", "boto3==1.37.18"]

    html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "branding.html").read_text(encoding="utf-8")
    for elem_id in (
        "generative-staging-section",
        "gen-consent-pill",
        "gen-pending-count",
        "toggle-gen-consent",
        "gen-asset-slot",
        "gen-prompt-input",
        "btn-gen-draft",
        "gen-draft-review",
        "gen-draft-preview-img",
        "gen-provenance-badge",
        "btn-gen-preview-live",
        "btn-gen-approve",
        "btn-gen-reject",
        "preview-draft-badge",
    ):
        assert f'id="{elem_id}"' in html, f"Missing {elem_id} in branding.html"
    assert 'aria-pressed="false"' in html

    css = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-branding.css"
    ).read_text(encoding="utf-8")
    for selector in (
        "#preview-draft-badge",
        "#gen-pending-count",
        "#btn-gen-draft:disabled",
        "#btn-gen-approve:disabled",
        "#btn-gen-reject:disabled",
        "cursor: not-allowed",
    ):
        assert selector in css, f"Missing {selector} in flightdeck-branding.css"

    js = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-branding-ui.js"
    ).read_text(encoding="utf-8")
    for token in (
        "previewDraftSlot",
        "busyAction",
        "preview-draft-badge",
        "assetUrls[previewSlot] = getDraftPreviewUrl(previewSlot, previewRecord)",
        "gen-pending-count",
        "(Draft Pending)",
        "setGenerativeBusy(",
        "aria-busy",
        ".finally(",
    ):
        assert token in js, f"Missing {token} in flightdeck-branding-ui.js"


def test_cross_tenant_rejected_with_403_across_all_six_generative_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    _seed_tenant("rival-tenant")
    ag.set_tenant_egress_consent("apex-field", True, updated_by="ops-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": base64.b64encode(VALID_PNG).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)
    ag.generate_staged_draft("apex-field", "mark", "minimalist cyan telemetry badge")

    rival_admin = db.AuthPrincipal(
        user_id="admin@rival.example",
        tenant_id="rival-tenant",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )

    # GET /generative, GET /generative/status, GET /generative/drafts/mark/preview
    for get_path in (
        "/api/tenants/apex-field/generative",
        "/api/tenants/apex-field/generative/status",
        "/api/tenants/apex-field/generative/drafts/mark/preview",
    ):
        h_get = _DummyHandler(get_path, principal=rival_admin)
        assert routes_branding.handle_get_branding(h_get, get_path, {}, send_body=True) is True
        assert h_get.status_code == 403
        assert h_get.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # POST /consent, /draft, /approve, /reject
    for action, payload in (
        ("consent", {"cloud_egress_consent": False}),
        ("draft", {"slot": "mark", "prompt": "minimalist geometric emblem"}),
        ("approve", {"slot": "mark"}),
        ("reject", {"slot": "mark"}),
    ):
        post_path = f"/api/tenants/apex-field/generative/{action}"
        h_post = _DummyHandler(post_path, principal=rival_admin)
        assert routes_branding.handle_post_branding(h_post, post_path, payload) is True
        assert h_post.status_code == 403
        assert h_post.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"


def test_consent_route_rejects_tenant_operator_and_allows_own_tenant_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")

    operator = db.AuthPrincipal(
        user_id="operator@apex.example",
        tenant_id="apex-field",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )
    h_op = _DummyHandler("/api/tenants/apex-field/generative/consent", principal=operator)
    assert routes_branding.handle_post_branding(
        h_op,
        "/api/tenants/apex-field/generative/consent",
        {"cloud_egress_consent": True},
    ) is True
    assert h_op.status_code == 403
    assert h_op.json_body["error"] == "FORBIDDEN_ADMIN_ONLY"
    assert ag.get_tenant_egress_consent("apex-field")["cloud_egress_consent"] is False

    tenant_admin = db.AuthPrincipal(
        user_id="admin@apex.example",
        tenant_id="apex-field",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )
    h_adm = _DummyHandler("/api/tenants/apex-field/generative/consent", principal=tenant_admin)
    assert routes_branding.handle_post_branding(
        h_adm,
        "/api/tenants/apex-field/generative/consent",
        {"cloud_egress_consent": True},
    ) is True
    assert h_adm.status_code == 200
    assert h_adm.json_body["ok"] is True
    assert h_adm.json_body["consent"]["cloud_egress_consent"] is True
    assert h_adm.json_body["consent"]["updated_by"] == "admin@apex.example"
    assert ag.get_tenant_egress_consent("apex-field")["cloud_egress_consent"] is True


def test_gemini_image_api_blocks_3xx_redirects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    ag.set_tenant_egress_consent("apex-field", True, updated_by="ops-admin")
    secret_key = "AIzaRedirectSecretKey1234567890"
    monkeypatch.setenv("GEMINI_API_KEY", secret_key)

    class _FakeRedirectResponse:
        status = 302
        headers: dict[str, str] = {"Location": "https://evil.example/steal"}

        def close(self) -> None:
            pass

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0.0: _FakeRedirectResponse())

    h = _DummyHandler("/api/tenants/apex-field/generative/draft")
    assert routes_branding.handle_post_branding(
        h,
        "/api/tenants/apex-field/generative/draft",
        {"slot": "mark", "prompt": "minimalist geometric emblem"},
    ) is True
    assert h.status_code == 502
    assert h.json_body["error"] == "generative_provider_error"
    assert "redirect (302) blocked" in h.json_body["message"].lower()
    assert secret_key not in h.json_body["message"]


def test_cross_tenant_generative_routes_return_403_and_preserve_target_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir = _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("tenant-a")
    _seed_tenant("tenant-b")
    ag.set_tenant_egress_consent("tenant-b", True, updated_by="ops-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": base64.b64encode(VALID_PNG).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)
    ag.generate_staged_draft("tenant-b", "mark", "minimalist cyan geometric emblem")

    outbound_called = False

    def _forbid_urlopen(*args: Any, **kwargs: Any) -> Any:
        nonlocal outbound_called
        outbound_called = True
        raise AssertionError("Cross-tenant draft request must not call urllib.request.urlopen")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)

    operator_a = db.AuthPrincipal(
        user_id="op-a@tenant-a.example",
        tenant_id="tenant-a",
        role="tenant_operator",
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    viewer_a = db.AuthPrincipal(
        user_id="viewer-a@tenant-a.example",
        tenant_id="tenant-a",
        role="tenant_viewer",
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )

    # Cross-tenant GET (including HEAD / send_body=False) must return 403 FORBIDDEN_TENANT_SCOPE
    for principal in (operator_a, viewer_a):
        for path in (
            "/api/tenants/tenant-b/generative",
            "/api/tenants/tenant-b/generative/status",
            "/api/tenants/tenant-b/generative/drafts/mark/preview",
        ):
            for send_body in (True, False):
                h = _DummyHandler(path, principal=principal)
                handled = routes_branding.handle_get_branding(h, path, {}, send_body=send_body)
                assert handled is True
                assert h.status_code == 403
                assert h.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"
                assert h.wfile.getvalue() == b""

    # Cross-tenant POST by tenant_operator must return 403 FORBIDDEN_TENANT_SCOPE without side effects
    for action, payload in (
        ("consent", {"cloud_egress_consent": False}),
        ("draft", {"slot": "mark", "prompt": "cyan geometric hexagon"}),
        ("approve", {"slot": "mark"}),
        ("reject", {"slot": "mark"}),
    ):
        path = f"/api/tenants/tenant-b/generative/{action}"
        h = _DummyHandler(path, principal=operator_a)
        handled = routes_branding.handle_post_branding(h, path, payload, qs={})
        assert handled is True
        assert h.status_code == 403
        assert h.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Cross-tenant POST by tenant_viewer must also fail closed with 403
    for action, payload in (
        ("consent", {"cloud_egress_consent": False}),
        ("draft", {"slot": "mark", "prompt": "cyan geometric hexagon"}),
        ("approve", {"slot": "mark"}),
        ("reject", {"slot": "mark"}),
    ):
        path = f"/api/tenants/tenant-b/generative/{action}"
        h = _DummyHandler(path, principal=viewer_a)
        handled = routes_branding.handle_post_branding(h, path, payload, qs={})
        assert handled is True
        assert h.status_code == 403

    # Conflicting tenant_id in query string, header, or body on same-tenant slug must return 403
    h_qs = _DummyHandler("/api/tenants/tenant-a/generative/status?tenant_id=tenant-b", principal=operator_a)
    assert routes_branding.handle_get_branding(
        h_qs,
        "/api/tenants/tenant-a/generative/status",
        {"tenant_id": ["tenant-b"]},
        send_body=True,
    ) is True
    assert h_qs.status_code == 403
    assert h_qs.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    h_hdr = _DummyHandler("/api/tenants/tenant-a/generative/status", principal=operator_a)
    h_hdr.headers["X-Tenant-Id"] = "tenant-b"
    assert routes_branding.handle_get_branding(
        h_hdr,
        "/api/tenants/tenant-a/generative/status",
        {},
        send_body=True,
    ) is True
    assert h_hdr.status_code == 403
    assert h_hdr.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    h_body = _DummyHandler("/api/tenants/tenant-a/generative/consent", principal=operator_a)
    assert routes_branding.handle_post_branding(
        h_body,
        "/api/tenants/tenant-a/generative/consent",
        {"cloud_egress_consent": True, "tenant_id": "tenant-b"},
        qs={},
    ) is True
    assert h_body.status_code == 403
    assert h_body.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Confirm tenant-b state was untouched and no outbound call occurred
    assert outbound_called is False
    status_b = ag.get_staging_status("tenant-b")
    assert status_b["cloud_egress_consent"] is True
    assert (assets_dir / "tenant-b" / "staging" / "mark.draft.png").is_file()
    assert tb.load_tenant_brand("tenant-b")["visuals"]["custom_assets"] == {}


def test_same_tenant_and_internal_admin_retain_generative_route_access(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("tenant-b")
    ag.set_tenant_egress_consent("tenant-b", True, updated_by="ops-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": base64.b64encode(VALID_PNG).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)
    ag.generate_staged_draft("tenant-b", "mark", "minimalist cyan geometric emblem")

    admin_b = db.AuthPrincipal(
        user_id="admin-b@tenant-b.example",
        tenant_id="tenant-b",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    operator_b = db.AuthPrincipal(
        user_id="op-b@tenant-b.example",
        tenant_id="tenant-b",
        role="tenant_operator",
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    viewer_b = db.AuthPrincipal(
        user_id="viewer-b@tenant-b.example",
        tenant_id="tenant-b",
        role="tenant_viewer",
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    internal_admin = db.AuthPrincipal(
        user_id="admin@spatialops.example",
        tenant_id="tenant-a",
        role="internal_admin",
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )

    # Same-tenant viewer, same-tenant operator, and cross-tenant internal_admin can read status & preview
    for principal in (viewer_b, operator_b, internal_admin):
        h_status = _DummyHandler("/api/tenants/tenant-b/generative/status", principal=principal)
        assert routes_branding.handle_get_branding(
            h_status, "/api/tenants/tenant-b/generative/status", {}, send_body=True
        ) is True
        assert h_status.status_code == 200
        assert h_status.json_body["cloud_egress_consent"] is True

        h_prev = _DummyHandler("/api/tenants/tenant-b/generative/drafts/mark/preview", principal=principal)
        assert routes_branding.handle_get_branding(
            h_prev, "/api/tenants/tenant-b/generative/drafts/mark/preview", {}, send_body=True
        ) is True
        assert h_prev.status_code == 200
        assert h_prev.wfile.getvalue() == VALID_PNG

    # Same-tenant admin can update consent; same-tenant operator can approve draft
    h_consent = _DummyHandler("/api/tenants/tenant-b/generative/consent", principal=admin_b)
    assert routes_branding.handle_post_branding(
        h_consent, "/api/tenants/tenant-b/generative/consent", {"cloud_egress_consent": True}, qs={}
    ) is True
    assert h_consent.status_code == 200

    h_approve = _DummyHandler("/api/tenants/tenant-b/generative/approve", principal=operator_b)
    assert routes_branding.handle_post_branding(
        h_approve, "/api/tenants/tenant-b/generative/approve", {"slot": "mark"}, qs={}
    ) is True
    assert h_approve.status_code == 200

    # internal_admin can mutate across tenants
    h_admin_consent = _DummyHandler("/api/tenants/tenant-b/generative/consent", principal=internal_admin)
    assert routes_branding.handle_post_branding(
        h_admin_consent, "/api/tenants/tenant-b/generative/consent", {"cloud_egress_consent": False}, qs={}
    ) is True
    assert h_admin_consent.status_code == 200
    assert h_admin_consent.json_body["consent"]["cloud_egress_consent"] is False


def test_approve_publishes_tenant_brand_bundle_and_returns_publish_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    ag.set_tenant_egress_consent("apex-field", True, updated_by="ops-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": base64.b64encode(VALID_PNG).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)
    ag.generate_staged_draft("apex-field", "mark", "minimalist cyan compass emblem")

    published_slugs: list[str] = []
    real_publish = brand_publisher.publish_tenant_brand

    def _spy_publish(slug: str) -> dict[str, Any]:
        published_slugs.append(slug)
        return real_publish(slug)

    monkeypatch.setattr(brand_publisher, "publish_tenant_brand", _spy_publish)

    h_app = _DummyHandler("/api/tenants/apex-field/generative/approve")
    assert routes_branding.handle_post_branding(
        h_app,
        "/api/tenants/apex-field/generative/approve",
        {"slot": "mark"},
    ) is True
    assert h_app.status_code == 200
    assert published_slugs == ["apex-field"]
    assert h_app.json_body["ok"] is True
    assert h_app.json_body["publish_status"] == h_app.json_body["publish"]["status"]
    assert h_app.json_body["publish"]["published"] is True
    assert h_app.json_body["publish"]["subdomain_slug"] == "apex-field"


def test_approve_returns_200_with_publish_failed_when_publish_raises_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir = _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    ag.set_tenant_egress_consent("apex-field", True, updated_by="ops-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": base64.b64encode(VALID_PNG).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)
    ag.generate_staged_draft("apex-field", "mark", "minimalist cyan compass emblem")

    def _boom_publish(slug: str) -> dict[str, Any]:
        raise OSError(f"simulated publish I/O failure for {slug}")

    monkeypatch.setattr(brand_publisher, "publish_tenant_brand", _boom_publish)

    h_app = _DummyHandler("/api/tenants/apex-field/generative/approve")
    assert routes_branding.handle_post_branding(
        h_app,
        "/api/tenants/apex-field/generative/approve",
        {"slot": "mark"},
    ) is True
    assert h_app.status_code == 200
    assert h_app.json_body["ok"] is True
    assert h_app.json_body["publish_status"] == "publish_failed"
    assert h_app.json_body["publish"]["published"] is False
    assert h_app.json_body["publish"]["subdomain_slug"] == "apex-field"
    assert "simulated publish I/O failure" in h_app.json_body["publish"]["error"]
    # Frozen asset is preserved even when publish fails
    assert (assets_dir / "apex-field" / "mark.png").is_file()
    assert h_app.json_body["provenance"]["status"] == "approved"


def _seed_isolated_tenant(slug: str = "vault-ops") -> dict[str, Any]:
    return tb.save_tenant_brand(
        slug,
        {
            "slug": slug,
            "isolated": True,
            "isolation_mode": "CLIENT-ISOLATED",
            "identity": {
                "brand_name": "Vault Ops Systems",
                "workspace_title": "ISOLATED COMMAND",
                "tagline": "Zero-Egress Partner Workspace",
            },
        },
    )


def test_isolated_tenant_consent_enable_rejected_with_403_and_revoke_allowed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_isolated_tenant("vault-ops")

    h_enable = _DummyHandler("/api/tenants/vault-ops/generative/consent")
    assert routes_branding.handle_post_branding(
        h_enable,
        "/api/tenants/vault-ops/generative/consent",
        {"cloud_egress_consent": True},
    ) is True
    assert h_enable.status_code == 403
    assert h_enable.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"
    assert h_enable.json_body["isolated"] is True
    assert h_enable.json_body["isolation_mode"] == "CLIENT-ISOLATED"
    assert ag.get_tenant_egress_consent("vault-ops")["cloud_egress_consent"] is False

    # Revoking consent (enabled=False) must still succeed for isolated tenants
    h_revoke = _DummyHandler("/api/tenants/vault-ops/generative/consent")
    assert routes_branding.handle_post_branding(
        h_revoke,
        "/api/tenants/vault-ops/generative/consent",
        {"cloud_egress_consent": False},
    ) is True
    assert h_revoke.status_code == 200
    assert h_revoke.json_body["consent"]["cloud_egress_consent"] is False


def test_isolated_tenant_draft_blocked_even_with_preseeded_consent_on_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir = _init_temp_data(monkeypatch, tmp_path)
    _seed_isolated_tenant("vault-ops")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    # Pre-seed a stale consent.json directly on disk with cloud_egress_consent=True
    consent_path = assets_dir / "vault-ops" / "staging" / "consent.json"
    consent_path.parent.mkdir(parents=True, exist_ok=True)
    consent_path.write_text(
        json.dumps(
            {
                "slug": "vault-ops",
                "cloud_egress_consent": True,
                "updated_at": "2026-01-01T00:00:00Z",
                "updated_by": "legacy-admin",
            }
        ),
        encoding="utf-8",
    )

    called = False

    def _forbid_urlopen(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("urllib.request.urlopen must not be called for CLIENT-ISOLATED tenants")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)

    h_draft = _DummyHandler("/api/tenants/vault-ops/generative/draft")
    assert routes_branding.handle_post_branding(
        h_draft,
        "/api/tenants/vault-ops/generative/draft",
        {"slot": "mark", "prompt": "minimalist geometric emblem"},
    ) is True
    assert h_draft.status_code == 403
    assert h_draft.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"
    assert h_draft.json_body["isolated"] is True
    assert h_draft.json_body["isolation_mode"] == "CLIENT-ISOLATED"
    assert called is False


def test_brand_upgrade_to_client_isolated_revokes_persisted_consent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    ag.set_tenant_egress_consent("apex-field", True, updated_by="ops-admin")
    assert ag.get_tenant_egress_consent("apex-field")["cloud_egress_consent"] is True

    h_brand = _DummyHandler("/api/tenants/apex-field/brand")
    assert routes_branding.handle_post_branding(
        h_brand,
        "/api/tenants/apex-field/brand",
        {
            "slug": "apex-field",
            "isolated": True,
            "isolation_mode": "CLIENT-ISOLATED",
            "identity": {
                "brand_name": "Apex Field Systems",
                "workspace_title": "OPERATIONS COMMAND",
                "tagline": "Zero-Egress Partner Dispatch",
            },
        },
    ) is True
    assert h_brand.status_code == 200
    assert h_brand.json_body["ok"] is True

    # Persisted staging/consent.json must be revoked on disk
    consent_after = ag.get_tenant_egress_consent("apex-field")
    assert consent_after["cloud_egress_consent"] is False


def test_isolated_tenant_staging_status_reports_isolation_and_forces_consent_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir = _init_temp_data(monkeypatch, tmp_path)
    _seed_tenant("apex-field")
    _seed_isolated_tenant("vault-ops")

    # Pre-seed stale consent.json on disk for isolated tenant
    consent_path = assets_dir / "vault-ops" / "staging" / "consent.json"
    consent_path.parent.mkdir(parents=True, exist_ok=True)
    consent_path.write_text(
        json.dumps(
            {
                "slug": "vault-ops",
                "cloud_egress_consent": True,
                "updated_at": "2026-01-01T00:00:00Z",
                "updated_by": "legacy-admin",
            }
        ),
        encoding="utf-8",
    )

    h_iso = _DummyHandler("/api/tenants/vault-ops/generative/status")
    assert routes_branding.handle_get_branding(
        h_iso,
        "/api/tenants/vault-ops/generative/status",
        {},
        send_body=True,
    ) is True
    assert h_iso.status_code == 200
    assert h_iso.json_body["isolated"] is True
    assert h_iso.json_body["isolation_mode"] == "CLIENT-ISOLATED"
    assert h_iso.json_body["cloud_egress_consent"] is False
    assert h_iso.json_body["consent"]["cloud_egress_consent"] is False

    h_std = _DummyHandler("/api/tenants/apex-field/generative/status")
    assert routes_branding.handle_get_branding(
        h_std,
        "/api/tenants/apex-field/generative/status",
        {},
        send_body=True,
    ) is True
    assert h_std.status_code == 200
    assert h_std.json_body["isolated"] is False
    assert h_std.json_body["isolation_mode"] == "STANDARD"
    assert h_std.json_body["cloud_egress_consent"] is False


def test_unsaved_tenant_returns_409_tenant_not_saved_and_unsaved_status_with_zero_egress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir = _init_temp_data(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey1234567890")

    # Engine helper distinguishes missing rows from persisted CLIENT-ISOLATED while keeping fail-closed wrapper True
    assert tb.resolve_persisted_tenant_isolation_state("brand-new-co") == (False, False)
    assert tb.resolve_persisted_tenant_isolation("brand-new-co") is True

    # Even with a stale consent.json on disk, unsaved tenant status reports UNSAVED and forces consent=False
    consent_path = assets_dir / "brand-new-co" / "staging" / "consent.json"
    consent_path.parent.mkdir(parents=True, exist_ok=True)
    consent_path.write_text(
        json.dumps(
            {
                "slug": "brand-new-co",
                "cloud_egress_consent": True,
                "updated_at": "2026-01-01T00:00:00Z",
                "updated_by": "legacy-admin",
            }
        ),
        encoding="utf-8",
    )

    h_status = _DummyHandler("/api/tenants/brand-new-co/generative/status")
    assert routes_branding.handle_get_branding(
        h_status,
        "/api/tenants/brand-new-co/generative/status",
        {},
        send_body=True,
    ) is True
    assert h_status.status_code == 200
    assert h_status.json_body["persisted"] is False
    assert h_status.json_body["isolated"] is False
    assert h_status.json_body["isolation_mode"] == "UNSAVED"
    assert h_status.json_body["cloud_egress_consent"] is False
    assert h_status.json_body["consent"]["cloud_egress_consent"] is False

    # Enabling consent on an unsaved slug returns HTTP 409 TENANT_NOT_SAVED
    h_enable = _DummyHandler("/api/tenants/brand-new-co/generative/consent")
    assert routes_branding.handle_post_branding(
        h_enable,
        "/api/tenants/brand-new-co/generative/consent",
        {"cloud_egress_consent": True},
    ) is True
    assert h_enable.status_code == 409
    assert h_enable.json_body["error"] == "TENANT_NOT_SAVED"
    assert h_enable.json_body["persisted"] is False
    assert h_enable.json_body["isolated"] is False
    assert h_enable.json_body["isolation_mode"] == "UNSAVED"

    # Draft generation on an unsaved slug returns HTTP 409 TENANT_NOT_SAVED with zero network egress
    called = False

    def _forbid_urlopen(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("urllib.request.urlopen must not be called for unsaved tenants")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)

    h_draft = _DummyHandler("/api/tenants/brand-new-co/generative/draft")
    assert routes_branding.handle_post_branding(
        h_draft,
        "/api/tenants/brand-new-co/generative/draft",
        {"slot": "mark", "prompt": "minimalist geometric emblem"},
    ) is True
    assert h_draft.status_code == 409
    assert h_draft.json_body["error"] == "TENANT_NOT_SAVED"
    assert h_draft.json_body["persisted"] is False
    assert h_draft.json_body["isolated"] is False
    assert h_draft.json_body["isolation_mode"] == "UNSAVED"
    assert called is False

    # Revoking consent (False) must remain allowed even for an unsaved slug
    h_revoke = _DummyHandler("/api/tenants/brand-new-co/generative/consent")
    assert routes_branding.handle_post_branding(
        h_revoke,
        "/api/tenants/brand-new-co/generative/consent",
        {"cloud_egress_consent": False},
    ) is True
    assert h_revoke.status_code == 200
    assert h_revoke.json_body["consent"]["cloud_egress_consent"] is False


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: json.JSONDecodeError("corrupt", "{", 1),
        lambda: OSError("disk read failure"),
        lambda: ValueError("corrupt payload"),
    ],
)
def test_corrupt_persisted_record_fails_closed_as_client_isolated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exc_factory: Any
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    def _raise_corrupt(_slug: str) -> dict[str, Any]:
        raise exc_factory()

    monkeypatch.setattr(tb, "load_tenant_brand", _raise_corrupt)
    monkeypatch.setattr(ag.tb, "load_tenant_brand", _raise_corrupt)

    assert tb.resolve_persisted_tenant_isolation_state("corrupt-co") == (True, True)
    assert tb.resolve_persisted_tenant_isolation("corrupt-co") is True

    h_status = _DummyHandler("/api/tenants/corrupt-co/generative/status")
    assert routes_branding.handle_get_branding(
        h_status,
        "/api/tenants/corrupt-co/generative/status",
        {},
        send_body=True,
    ) is True
    assert h_status.status_code == 200
    assert h_status.json_body["persisted"] is True
    assert h_status.json_body["isolated"] is True
    assert h_status.json_body["isolation_mode"] == "CLIENT-ISOLATED"
    assert h_status.json_body["cloud_egress_consent"] is False

    h_enable = _DummyHandler("/api/tenants/corrupt-co/generative/consent")
    assert routes_branding.handle_post_branding(
        h_enable,
        "/api/tenants/corrupt-co/generative/consent",
        {"cloud_egress_consent": True},
    ) is True
    assert h_enable.status_code == 403
    assert h_enable.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"

    h_draft = _DummyHandler("/api/tenants/corrupt-co/generative/draft")
    assert routes_branding.handle_post_branding(
        h_draft,
        "/api/tenants/corrupt-co/generative/draft",
        {"slot": "mark", "prompt": "minimalist geometric emblem"},
    ) is True
    assert h_draft.status_code == 403
    assert h_draft.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"

