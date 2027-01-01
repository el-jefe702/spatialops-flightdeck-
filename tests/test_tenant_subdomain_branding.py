"""Unit and integration tests for wildcard *.fieldit.app Nginx brand proxy and DB-backed Typst profiles."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import brand_publisher  # noqa: E402
import branding  # noqa: E402
import db  # noqa: E402
import publish_tenant_brands  # noqa: E402
import routes_get  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402

_PARENT_MARKS = ("spatialops", "slcreations", "defiant fungi")

_SAMPLE_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf"
    b"\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _DummyHandler:
    def __init__(self, path: str = "", headers: dict[str, str] | None = None) -> None:
        self.path = path
        self.headers: dict[str, str] = headers or {}
        self.status_code: int = 0
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload


def _sample_tenant_config(
    display_name: str = "Acme Field Networks",
    primary: str = "#10B981",
    accent: str = "#F59E0B",
    logo_path: str = "",
) -> dict[str, str]:
    return {
        "entity": "it_whitelabel",
        "display_name": display_name,
        "tagline": "MANAGED RACK & FIBER OPERATIONS",
        "issuer_line": f"{display_name} · Field Operations",
        "logo_path": logo_path,
        "primary": primary,
        "background": "#0B132B",
        "accent": accent,
        "panel": "#1C2541",
        "masthead_text": "#F8FAFC",
        "rule": primary,
        "muted": "#94A3B8",
        "text": "#0F172A",
        "font_heading": "Inter",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }


def _setup_isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_LOGOS_DIR", str(data_dir / "tenant_logos"))
    db.init_db()
    return data_dir


def test_tenant_brands_table_crud_and_slug_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)

    cfg = _sample_tenant_config()
    saved = db.upsert_tenant_brand("acme-net", cfg)
    assert saved["subdomain_slug"] == "acme-net"
    assert saved["display_name"] == "Acme Field Networks"
    assert saved["primary"] == "#10B981"

    fetched = db.get_tenant_brand("acme-net")
    assert fetched is not None
    assert fetched["issuer_line"] == "Acme Field Networks · Field Operations"

    assert db.get_tenant_brand("unconfigured-tenant") is None
    assert [r["subdomain_slug"] for r in db.list_tenant_brands()] == ["acme-net"]

    for bad_slug in ("spatialops", "slcreations", "defiant-fungi", "admin", "www", "../etc", "BAD_SLUG!", ""):
        with pytest.raises(ValueError):
            db.validate_tenant_slug(bad_slug)

    assert db.delete_tenant_brand("acme-net") is True
    assert db.get_tenant_brand("acme-net") is None


def test_branding_loads_tenant_profile_and_stages_uploaded_logo_for_typst(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _setup_isolated_env(monkeypatch, tmp_path)
    logo_file = data_dir / "tenant_logos" / "acme" / "acme-mark.png"
    logo_file.parent.mkdir(parents=True, exist_ok=True)
    logo_file.write_bytes(_SAMPLE_PNG_BYTES)

    db.upsert_tenant_brand("acme", _sample_tenant_config(logo_path="acme-mark.png"))

    loaded = branding.load_brand("it_whitelabel", white_label=True, tenant_slug="acme")
    assert loaded["entity"] == "it_whitelabel"
    assert loaded["tenant_slug"] == "acme"
    assert loaded["display_name"] == "Acme Field Networks"
    assert Path(loaded["logo_path"]).resolve() == logo_file.resolve()

    # Unknown tenant slug must fail closed (never fall back to SpatialOps)
    with pytest.raises(LookupError, match="Unknown tenant brand"):
        branding.load_brand("it_whitelabel", white_label=True, tenant_slug="unknown-co")

    # Conflicting parent override on tenant slug must fail closed
    with pytest.raises(ValueError, match="conflicts with white-label lock"):
        branding.resolve_matter_brand("FieldIT", brand_override="SpatialOps", tenant_slug="acme")

    # prepare_typst_compile must stage tenant logo inside scoped temp --root
    typ_file = data_dir / "MAT-20261226-001_Deliverable_v1.1.typ"
    pdf_file = data_dir / "MAT-20261226-001_Deliverable_v1.1.pdf"
    typ_file.write_text('#import "/templates/brand_theme.typ": *\n= Test\n', encoding="utf-8")

    with branding.prepare_typst_compile(
        str(typ_file),
        str(pdf_file),
        "it_whitelabel",
        white_label=True,
        creation_timestamp=1735171200,
        tenant_slug="acme",
    ) as cmd:
        root_idx = cmd.index("--root")
        stage_root = Path(cmd[root_idx + 1])
        assert (stage_root / "templates" / "brand_theme.typ").is_file()
        assert (stage_root / "templates" / "assets" / "brand" / "acme-mark.png").is_file()
        joined = " ".join(cmd)
        assert "brand_name=Acme Field Networks" in joined
        assert "brand_primary=#10B981" in joined
        assert "brand_logo=/templates/assets/brand/acme-mark.png" in joined
        assert "--creation-timestamp 1735171200" in joined
        for forbidden in _PARENT_MARKS:
            assert forbidden not in joined.lower()


def test_brand_publisher_validates_rejects_parent_marks_and_publishes_atomically(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _setup_isolated_env(monkeypatch, tmp_path)
    tenants_out = tmp_path / "tenants"
    logo_file = data_dir / "tenant_logos" / "northstar" / "northstar.png"
    logo_file.parent.mkdir(parents=True, exist_ok=True)
    logo_file.write_bytes(_SAMPLE_PNG_BYTES)

    # Reject parent brand marks during validation
    bad_cfg = _sample_tenant_config(display_name="SpatialOps Partner Portal")
    with pytest.raises(ValueError, match="forbidden parent brand mark"):
        branding.validate_tenant_brand_config("northstar", bad_cfg)

    # Reject unknown schema keys
    extra_cfg = dict(_sample_tenant_config(), rogue_key="nope")
    with pytest.raises(ValueError, match="Unknown brand config key"):
        branding.validate_tenant_brand_config("northstar", extra_cfg)

    # Valid tenant publish via CLI
    db.upsert_tenant_brand("northstar", _sample_tenant_config(display_name="NorthStar Fiber", primary="#22C55E", logo_path="northstar.png"))
    rc = publish_tenant_brands.main(["--slug", "northstar", "--output-dir", str(tenants_out)])
    assert rc == 0

    bundle_dir = tenants_out / "northstar"
    assert bundle_dir.is_symlink()
    assert (bundle_dir / "brand.css").is_file()
    assert (bundle_dir / "site.webmanifest").is_file()
    assert (bundle_dir / "favicon.svg").is_file()
    assert (bundle_dir / "index.html").is_file()
    assert (bundle_dir / "brand.json").is_file()
    assert (bundle_dir / "brand" / "logo.png").is_file()

    # Zero SpatialOps / SLCreations / Defiant Fungi strings in any rendered file
    for fname in ("brand.css", "site.webmanifest", "favicon.svg", "index.html", "brand.json"):
        text = (bundle_dir / fname).read_text(encoding="utf-8")
        for forbidden in _PARENT_MARKS:
            assert forbidden not in text.lower(), f"Found {forbidden!r} in published {fname}"

    css_v1 = (bundle_dir / "brand.css").read_text(encoding="utf-8")
    assert "--fd-brand-primary: #22C55E;" in css_v1
    manifest_v1 = json.loads((bundle_dir / "site.webmanifest").read_text(encoding="utf-8"))
    assert manifest_v1["name"] == "NorthStar Fiber — Operations Portal"
    assert any(ic["src"] == "/brand/logo.png" for ic in manifest_v1["icons"])

    html_v1 = (bundle_dir / "index.html").read_text(encoding="utf-8")
    assert "<title>NorthStar Fiber — Operations Portal</title>" in html_v1
    assert 'data-tenant-slug="northstar"' in html_v1
    assert 'src="/brand/logo.png"' in html_v1

    # Updating tenant row and republishing atomically swaps both static bundle and Typst args
    db.upsert_tenant_brand("northstar", _sample_tenant_config(display_name="NorthStar Telecom", primary="#38BDF8", logo_path="northstar.png"))
    pub_v2 = brand_publisher.publish_tenant_brand("northstar", output_dir=str(tenants_out))
    assert pub_v2["subdomain_slug"] == "northstar"
    assert "--fd-brand-primary: #38BDF8;" in (bundle_dir / "brand.css").read_text(encoding="utf-8")
    typ_v2 = data_dir / "MAT-20261226-002_Deliverable_v1.1.typ"
    pdf_v2 = data_dir / "MAT-20261226-002_Deliverable_v1.1.pdf"
    typ_v2.write_text('#import "/templates/brand_theme.typ": *\n= Test\n', encoding="utf-8")
    with branding.prepare_typst_compile(
        str(typ_v2),
        str(pdf_v2),
        "it_whitelabel",
        white_label=True,
        creation_timestamp=1735171200,
        tenant_slug="northstar",
    ) as cmd_v2:
        typst_args = " ".join(cmd_v2)
        assert "brand_name=NorthStar Telecom" in typst_args
        assert "brand_primary=#38BDF8" in typst_args
        assert "brand_logo=/templates/assets/brand/northstar.png" in typst_args


def test_nginx_conf_wildcard_tenant_proxy_rules_and_header_stripping() -> None:
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")

    # Wildcard *.fieldit.app server block with tenant_slug capture
    assert r'server_name "~^(?<tenant_slug>[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.fieldit\.app$";' in nginx
    wildcard_block = nginx[nginx.index(r'server_name "~^(?<tenant_slug>') :]
    # Server-wide block must NOT gate /api/ or /healthz before first brand.css publish
    before_first_location = wildcard_block[: wildcard_block.index("location = / {")]
    assert "if (!-f /usr/share/nginx/tenants/$tenant_slug/brand.css)" not in before_first_location
    # Static/HTML tenant routes reject unknown/unpublished subdomains with 404 (no parent fallback)
    assert "if (!-f /usr/share/nginx/tenants/$tenant_slug/brand.css) { return 404; }" in wildcard_block
    api_block = wildcard_block[wildcard_block.index("location /api/ {") :]
    api_block = api_block[: api_block.index("}")]
    assert "brand.css" not in api_block
    healthz_block = wildcard_block[wildcard_block.index("location = /healthz {") :]
    healthz_block = healthz_block[: healthz_block.index("}")]
    assert "brand.css" not in healthz_block
    # Internal server strips spoofed X-Tenant-Slug; tenant server injects verified $tenant_slug
    assert 'proxy_set_header X-Tenant-Slug "";' in nginx
    assert "proxy_set_header X-Tenant-Slug $tenant_slug;" in nginx
    # Serves pre-rendered tenant assets
    assert "root /usr/share/nginx/tenants/$tenant_slug;" in nginx
    assert "alias /usr/share/nginx/tenants/$tenant_slug/brand/;" in nginx


def test_api_brand_and_stage02_files_and_openscad_have_zero_parent_marks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)
    db.upsert_tenant_brand("acme", _sample_tenant_config(display_name="Acme Field Networks", primary="#10B981", accent="#F59E0B"))

    # 1. GET /api/brand returns 200 for configured tenant and 404 for unknown/missing
    h_ok = _DummyHandler("/api/brand", headers={"X-Tenant-Slug": "acme"})
    routes_get.handle_get(h_ok)
    assert h_ok.status_code == 200
    assert h_ok.json_body["display_name"] == "Acme Field Networks"
    assert h_ok.json_body["primary"] == "#10B981"

    h_404 = _DummyHandler("/api/brand", headers={"X-Tenant-Slug": "does-not-exist"})
    routes_get.handle_get(h_404)
    assert h_404.status_code == 404

    h_none = _DummyHandler("/api/brand")
    routes_get.handle_get(h_none)
    assert h_none.status_code == 404

    # 2. GET /api/stage02/files does not leak Windows C:\spatialops-flightdeck path
    db.create_matter("internal", "MAT-20261226-001", entity="FieldIT-WhiteLabel", nickname="Switch Install")
    st = db.update_state(
        "internal",
        {
            "matter_id": "MAT-20261226-001",
            "entity": "FieldIT-WhiteLabel",
            "nickname": "Switch Install",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"},
        },
        allow_quote_approval=True,
    )
    h_files = _DummyHandler(f"/api/stage02/files?matter_id={st['matter_id']}", headers={"X-Tenant-Id": "internal"})
    routes_get.handle_get(h_files)
    assert h_files.status_code == 200
    assert "spatialops" not in h_files.json_body["host_folder"].lower()
    assert "C:\\" not in h_files.json_body["host_folder"]
    assert h_files.json_body["host_folder"] == f"data/tenants/internal/{st['matter_id']}"

    # 3. Stage 02 OpenSCAD helper uses tenant brand colors instead of hardcoded SpatialOps cyan/magenta
    pal = routes_stage02._svg_brand_palette("it_whitelabel", tenant_slug="acme")
    scad = routes_stage02._build_jewelry_tree_scad(
        header_lines=["Acme Field Networks — Test"],
        brand_palette=pal,
    )
    assert "[0.0, 0.95, 1.0, 0.9]" not in scad
    assert "[0.82, 0.19, 0.94, 0.9]" not in scad
    assert "color([0.06, 0.73, 0.51, 0.9])" in scad  # #10B981
    assert "color([0.96, 0.62, 0.04, 0.9])" in scad  # #F59E0B

    # 4. Stage 02c compile with unknown X-Tenant-Slug fails closed with 404
    h_comp_404 = _DummyHandler("/api/stage02c/compile", headers={"X-Tenant-Id": "internal", "X-Tenant-Slug": "ghost-tenant"})
    routes_stage02c_04.handle_post_stage02c_04(h_comp_404, "/api/stage02c/compile", {"matter_id": st["matter_id"]})
    assert h_comp_404.status_code == 404

    # 5. Stage 02c compile with X-Tenant-Slug + parent brand_override fails closed with 422
    h_comp_422 = _DummyHandler("/api/stage02c/compile", headers={"X-Tenant-Id": "internal", "X-Tenant-Slug": "acme"})
    routes_stage02c_04.handle_post_stage02c_04(
        h_comp_422,
        "/api/stage02c/compile",
        {"matter_id": st["matter_id"], "brand_override": "SpatialOps"},
    )
    assert h_comp_422.status_code == 422


def test_standalone_typst_theme_and_static_frontend_defaults_are_scrubbed() -> None:
    theme_src = (REPO_ROOT / "templates" / "brand_theme.typ").read_text(encoding="utf-8")
    for forbidden in ("SpatialOps", "#00F2FF", "#D030F0", 'default: "spatialops"'):
        assert forbidden not in theme_src

    manifest = json.loads((REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "site.webmanifest").read_text(encoding="utf-8"))
    for forbidden in _PARENT_MARKS:
        assert forbidden not in json.dumps(manifest).lower()

    index_head = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "index.html").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/brand.css" />' in index_head
    assert "SPATIALOPS, LLC" not in index_head
    assert "<title data-brand-slot=\"title\">Operations Hub — Flightdeck Command</title>" in index_head
    assert "var(--fd-accent-cyan" in index_head
    assert "var(--fd-accent-magenta" in index_head

    shell_js = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-shell.js").read_text(encoding="utf-8")
    assert "_fdIsTenantSubdomain" in shell_js
    assert "_fdResolveTenantEmblem" in shell_js
    assert "alt = 'SpatialOps, LLC'" not in shell_js


def test_put_tenant_brand_and_logo_resolution_block_cross_tenant_traversal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _setup_isolated_env(monkeypatch, tmp_path)
    assets_dir = tmp_path / "tenant_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")

    logos_dir = data_dir / "tenant_logos"
    tenant_a_logos = logos_dir / "tenant-a"
    tenant_b_logos = logos_dir / "tenant-b"
    tenant_a_logos.mkdir(parents=True, exist_ok=True)
    tenant_b_logos.mkdir(parents=True, exist_ok=True)

    tenant_a_logo = tenant_a_logos / "acme-mark.png"
    tenant_a_logo.write_bytes(_SAMPLE_PNG_BYTES)
    canary_path = tenant_b_logos / "canary-logo.png"
    canary_path.write_bytes(_SAMPLE_PNG_BYTES)

    tenant_a_assets = assets_dir / "tenant-a"
    tenant_b_assets = assets_dir / "tenant-b"
    tenant_a_assets.mkdir(parents=True, exist_ok=True)
    tenant_b_assets.mkdir(parents=True, exist_ok=True)
    tenant_a_asset_logo = tenant_a_assets / "logo.png"
    tenant_a_asset_logo.write_bytes(_SAMPLE_PNG_BYTES)
    canary_asset_path = tenant_b_assets / "canary-logo.png"
    canary_asset_path.write_bytes(_SAMPLE_PNG_BYTES)

    # Seed valid initial brand for tenant-a
    base_payload = _sample_tenant_config(display_name="Tenant A Ops", logo_path="")
    db.upsert_tenant_brand("tenant-a", base_payload)
    db.upsert_tenant_brand("tenant-b", _sample_tenant_config(display_name="Tenant B Ops", logo_path="canary-logo.png"))

    # 1. PUT /api/tenant/brand as tenant-a rejects cross-tenant, traversal, absolute, backslash, and null-byte logo_path values with 422
    forbidden_logo_paths = [
        "tenant-b/canary-logo.png",
        "../tenant-b/canary-logo.png",
        str(canary_path),
        str(canary_asset_path),
        "tenant-b\\canary-logo.png",
        "logo.png\x00.png",
        "tenant-a/../tenant-b/canary-logo.png",
        "tenant-a/nested/logo.png",
        "./acme-mark.png",
        "..",
    ]
    for bad_logo in forbidden_logo_paths:
        h_put = _DummyHandler("/api/tenant/brand", headers={"X-Tenant-Id": "tenant-a"})
        payload = dict(base_payload, logo_path=bad_logo)
        handled = routes_get.handle_put_tenant_brand(
            h_put,
            "/api/tenant/brand",
            {"tenant_id": ["tenant-a"]},
            payload,
        )
        assert handled is True
        assert h_put.status_code == 422, f"Expected 422 for logo_path={bad_logo!r}, got {h_put.status_code}: {h_put.json_body}"
        assert h_put.json_body["error"] == "invalid_brand_config"

    # Verify tenant-a never resolves to tenant-b's canary logo
    loaded_a = branding.load_brand("it_whitelabel", white_label=True, tenant_slug="tenant-a")
    assert loaded_a["logo_path"] == ""
    assert Path(loaded_a["logo_path"]).resolve() != canary_path.resolve()

    # 2. PUT /api/tenant/brand accepts empty logo_path, clean filename, and own-tenant prefix
    for valid_logo in ("", "acme-mark.png", "tenant-a/acme-mark.png", "tenant-a/logo.png"):
        h_ok = _DummyHandler("/api/tenant/brand", headers={"X-Tenant-Id": "tenant-a"})
        handled = routes_get.handle_put_tenant_brand(
            h_ok,
            "/api/tenant/brand",
            {"tenant_id": ["tenant-a"]},
            dict(base_payload, logo_path=valid_logo),
        )
        assert handled is True
        assert h_ok.status_code == 200, f"Expected 200 for logo_path={valid_logo!r}, got {h_ok.status_code}: {h_ok.json_body}"

    # 3. Legitimate single-tenant logos resolve normally in both tenant_logos and tenant_assets
    assert Path(branding._resolve_logo_path("acme-mark.png", tenant_slug="tenant-a")).resolve() == tenant_a_logo.resolve()
    assert Path(branding._resolve_logo_path("tenant-a/acme-mark.png", tenant_slug="tenant-a")).resolve() == tenant_a_logo.resolve()
    assert Path(branding._resolve_logo_path("logo.png", tenant_slug="tenant-a")).resolve() == tenant_a_asset_logo.resolve()
    assert Path(branding._resolve_logo_path("tenant-a/logo.png", tenant_slug="tenant-a")).resolve() == tenant_a_asset_logo.resolve()

    # 4. Symlink inside tenant-a pointing to tenant-b's canary is blocked
    symlink_escape = tenant_a_logos / "escape-link.png"
    symlink_escape.symlink_to(canary_path)
    assert branding._resolve_logo_path("escape-link.png", tenant_slug="tenant-a") == ""

    # 5. Even if a cross-tenant path is already stored directly in SQLite, _resolve_logo_path returns ""
    #    and validate_tenant_brand_config / publish_tenant_brand fail closed
    for tainted_logo in ("tenant-b/canary-logo.png", "../tenant-b/canary-logo.png", str(canary_path)):
        db.upsert_tenant_brand("tenant-a", dict(base_payload, logo_path=tainted_logo))
        stored_row = db.get_tenant_brand("tenant-a")
        assert stored_row is not None
        assert branding._resolve_logo_path(stored_row["logo_path"], tenant_slug="tenant-a") == ""
        assert branding._resolve_logo_path(stored_row["logo_path"], tenant_id="tenant-a") == ""
        assert branding.resolve_tenant_logo_path(stored_row["logo_path"], tenant_id="tenant-a") == ""
        with pytest.raises(ValueError):
            branding.validate_tenant_brand_config("tenant-a", stored_row)
        with pytest.raises(ValueError):
            brand_publisher.publish_tenant_brand("tenant-a", output_dir=str(tmp_path / "tenants_out"))


def test_publish_tenant_brands_cli_workers_flag_and_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)
    tenants_out = tmp_path / "tenants_workers"

    db.upsert_tenant_brand("alpha-ops", _sample_tenant_config(display_name="Alpha Ops", primary="#10B981"))
    db.upsert_tenant_brand("bravo-ops", _sample_tenant_config(display_name="Bravo Ops", primary="#38BDF8"))

    rc = publish_tenant_brands.main(["--output-dir", str(tenants_out), "--workers", "2"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["errors"] == []
    assert [item["subdomain_slug"] for item in payload["published"]] == ["alpha-ops", "bravo-ops"]
    for slug in ("alpha-ops", "bravo-ops"):
        bundle_dir = tenants_out / slug
        assert bundle_dir.is_symlink()
        for fname in ("brand.css", "brand.json", "index.html"):
            text = (bundle_dir / fname).read_text(encoding="utf-8")
            for forbidden in _PARENT_MARKS:
                assert forbidden not in text.lower()

    for bad_workers in ("0", "-1", "abc"):
        with pytest.raises(SystemExit) as exc_info:
            publish_tenant_brands.main(["--output-dir", str(tenants_out), "--workers", bad_workers])
        assert exc_info.value.code != 0

    with pytest.raises(ValueError, match="positive integer"):
        brand_publisher.publish_all_tenant_brands(output_dir=str(tenants_out), workers=0)


def test_brand_publisher_site_brand_hash_and_legacy_bundle_stale_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)
    tenants_out = tmp_path / "tenants_stale"

    db.upsert_tenant_brand(
        "acme-stale",
        _sample_tenant_config(display_name="Acme Stale Ops", primary="#38BDF8"),
        site_enabled=True,
        site_config={"enabled": True, "title": "Acme Portal", "contact_email": "ops@acme.example"},
    )

    # Compile a minimal valid static site directory
    site_src = tmp_path / "compiled_site"
    site_src.mkdir(parents=True, exist_ok=True)
    (site_src / "index.html").write_text("<!DOCTYPE html><html><body><h1>Acme Portal</h1></body></html>", encoding="utf-8")

    # 1. Publishing compiled site writes site/.brand-hash and reports site_stale=False
    res_site = brand_publisher.publish_tenant_site(
        "acme-stale",
        str(site_src),
        output_dir=str(tenants_out),
    )
    assert res_site["site_published"] is True
    assert res_site["site_stale"] is False
    assert "site/.brand-hash" in res_site["site_files"]
    brand_hash_path = tenants_out / "acme-stale" / "site" / ".brand-hash"
    assert brand_hash_path.is_file()
    stamped_hash = brand_hash_path.read_text(encoding="utf-8").strip()
    assert len(stamped_hash) == 64

    status_fresh = brand_publisher.get_tenant_publish_status("acme-stale", output_dir=str(tenants_out))
    assert status_fresh["published"] is True
    assert status_fresh["site_stale"] is False

    # 2. Republishing unchanged brand keeps site_stale=False
    res_same = brand_publisher.publish_tenant_brand("acme-stale", output_dir=str(tenants_out))
    assert res_same["site_published"] is True
    assert res_same["site_stale"] is False

    # 3. Updating brand color without rebuilding site flags site_stale=True
    db.upsert_tenant_brand(
        "acme-stale",
        _sample_tenant_config(display_name="Acme Stale Ops", primary="#F59E0B"),
        site_enabled=True,
        site_config={"enabled": True, "title": "Acme Portal", "contact_email": "ops@acme.example"},
    )
    status_before_pub = brand_publisher.get_tenant_publish_status("acme-stale", output_dir=str(tenants_out))
    assert status_before_pub["site_stale"] is True

    res_stale = brand_publisher.publish_tenant_brand("acme-stale", output_dir=str(tenants_out))
    assert res_stale["site_published"] is True
    assert res_stale["site_stale"] is True
    assert brand_publisher.get_tenant_publish_status("acme-stale", output_dir=str(tenants_out))["site_stale"] is True

    # 4. Legacy /site/ bundle missing .brand-hash is treated as site_stale=True
    db.upsert_tenant_brand(
        "acme-stale",
        _sample_tenant_config(display_name="Acme Stale Ops", primary="#38BDF8"),
        site_enabled=True,
        site_config={"enabled": True, "title": "Acme Portal", "contact_email": "ops@acme.example"},
    )
    brand_publisher.publish_tenant_site("acme-stale", str(site_src), output_dir=str(tenants_out))
    live_hash = (tenants_out / "acme-stale").resolve() / "site" / ".brand-hash"
    live_hash.unlink()
    assert brand_publisher.get_tenant_publish_status("acme-stale", output_dir=str(tenants_out))["site_stale"] is True
    res_legacy = brand_publisher.publish_tenant_brand("acme-stale", output_dir=str(tenants_out))
    assert res_legacy["site_published"] is True
    assert res_legacy["site_stale"] is True


def test_branding_ui_stale_site_status_handling() -> None:
    import shutil
    import subprocess

    ui_js_path = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-branding-ui.js"
    js_src = ui_js_path.read_text(encoding="utf-8")

    # Verify saveBrandKit, publishSubdomain, renderPublishStatus, and renderSiteBuildResult handle site_stale
    assert "site_stale" in js_src
    assert "dataset.siteStale" in js_src
    assert "Static site is stale" in js_src
    assert "STALE — Brand changed since last site build" in js_src

    node_bin = shutil.which("node")
    if node_bin:
        # Execute actual UI functions in Node to verify stale/fresh transitions across all branding flows
        script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');

function extractFn(name) {
  const re = new RegExp('function ' + name + '\\([^)]*\\) \\{[\\s\\S]*?\\n  \\}');
  const m = src.match(re);
  if (!m) throw new Error(name + ' not found');
  return m[0];
}

const code = [
  extractFn('buildSubdomainUrl'),
  extractFn('renderSiteBuildResult'),
  extractFn('renderPublishStatus'),
  extractFn('applyKitToState'),
  extractFn('loadTenantBySlug'),
  extractFn('uploadAsset'),
  extractFn('approveAndFreezeDraft'),
  extractFn('saveBrandKit'),
  'return { renderSiteBuildResult, renderPublishStatus, applyKitToState, loadTenantBySlug, uploadAsset, approveAndFreezeDraft, saveBrandKit };'
].join('\n\n');

const elems = {
  'site-build-result': { hidden: true, dataset: {} },
  'site-build-summary': { textContent: '', className: '' },
  'site-build-meta': { textContent: '' },
  'site-preview-link': { href: '', textContent: '' },
  'subdomain-publish-pill': { dataset: {}, className: '', title: '' },
  'subdomain-publish-pill-text': { textContent: '' },
  'subdomain-live-link': { hidden: true, href: '', textContent: '', className: '', setAttribute() {} },
  'btn-publish-subdomain': { disabled: false, textContent: '' },
  'btn-review-publish-subdomain': { disabled: false, textContent: '' },
  'asset-status-mark': { textContent: '' },
  'gen-asset-slot': { value: 'mark' },
};
const $ = (id) => elems[id] || null;

const DEFAULT_STUDIO_STATE = {
  identity: {},
  dossier: {},
  theme: {},
  schemas: {},
  visuals: { emblem_style: 'compass-grid', backdrop_style: 'coordinate-grid', custom_assets: {} },
};
const cloneDefaultSiteState = () => ({ extra_pages: [], last_build: null });

const state = {
  slug: 'acme-ops',
  isolation_mode: 'STANDARD',
  identity: {},
  dossier: {},
  theme: {},
  schemas: {},
  visuals: { emblem_style: 'compass-grid', backdrop_style: 'coordinate-grid', custom_assets: {} },
  document_schemas: [],
  currentStep: 1,
  sharedDefaults: { issuer_line: '' },
  site: { enabled: true, last_build: null },
  customAssetUrls: {},
  localAssetUrls: {},
  clearedSlots: {},
  lastSelectedTenant: '',
  latestKit: { slug: 'acme-ops', visuals: { asset_urls: {} } },
  wizardDirty: false,
  generative: { drafts: {}, previewDraftSlot: null, busyAction: null },
  publish: { slug: 'acme-ops', status: 'unpublished', subdomain_url: '', sha256: null, published_at: null, publishing: false, site_stale: false },
};

const statusLog = [];
const writeFormSnapshots = [];
let apiHandler = () => Promise.resolve({ ok: true, data: {} });

class MockFileReader {
  readAsDataURL(file) {
    this.result = 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=';
    if (typeof this.onload === 'function') this.onload();
  }
}

const helpers = {
  $: $,
  state: state,
  DEFAULT_STUDIO_STATE: DEFAULT_STUDIO_STATE,
  cloneDefaultSiteState: cloneDefaultSiteState,
  FB: {
    containsParentBrand: () => false,
    setActiveTenantSlug: () => {},
    hydrateBrandingStudioChrome: () => {},
    saveLocalDraft: () => {},
  },
  clearTemplatePdfPreview: () => {},
  writeTemplateDefaultsIntoForm: () => {},
  syncAssetStatusLabels: () => {},
  setPreviewMode: () => {},
  renderLivePreview: () => {},
  loadTemplateDefaults: () => {},
  setDirty: () => {},
  loadAssistantSession: () => {},
  loadSavedTemplateDefaults: () => {},
  loadGenerativeStatus: () => {},
  showStatus: (msg, isErr) => { statusLog.push({ msg, isErr }); },
  validateClientAssetFile: () => '',
  readFormIntoState: () => {},
  buildLocalBrandKit: (p) => p,
  buildRequestPayload: () => ({ slug: state.slug }),
  updateAssetSlotLabels: () => {},
  scheduleDraftSave: () => {},
  setGenerativeBusy: (action) => { state.generative.busyAction = action; },
  renderGenerativePanel: () => {},
  clearStepError: () => {},
  validateAllSteps: () => ({ step: 0, error: '' }),
  goToStep: () => {},
  showStepError: () => {},
  withBusyButtons: (_ids, _labels, fn) => fn(),
  buildDraftSnapshot: (p) => p,
  syncDirtyUI: () => {},
  loadSavedTenantsList: () => {},
  saveTemplateDefaults: () => {},
  FileReader: MockFileReader,
  SLUG_RE: /^[a-z0-9][a-z0-9-]{1,47}$/,
  apiFetch: (url, opts) => apiHandler(url, opts),
  writeStateIntoForm: () => {
    // Capture state.publish.site_stale before renderPublishStatus runs, then render site build result like real writeStateIntoForm
    fns.renderSiteBuildResult(state.site && state.site.last_build, state.slug);
    writeFormSnapshots.push({
      slug: state.slug,
      site_stale: state.publish.site_stale,
      hidden: elems['site-build-result'].hidden,
      datasetSiteStale: elems['site-build-result'].dataset.siteStale,
    });
  },
};

const argNames = Object.keys(helpers);
const argVals = argNames.map((k) => helpers[k]);
const fns = new Function(...argNames, code)(...argVals);

(async () => {
  // 1. renderSiteBuildResult stays hidden when neither last_build nor site_stale is set
  state.publish.site_stale = false;
  state.site.last_build = null;
  fns.renderSiteBuildResult(null, 'acme-ops');
  if (elems['site-build-result'].hidden !== true) throw new Error('box should stay hidden when no buildInfo and not stale');
  if (elems['site-build-result'].dataset.siteStale !== 'false') throw new Error('dataset.siteStale should be false when hidden');

  // 2. Stale state shows warning badge and rebuild prompt
  fns.renderSiteBuildResult({ published: true, zola_version: '0.23.6', file_count: 5, site_stale: true }, 'acme-ops');
  if (elems['site-build-result'].hidden !== false) throw new Error('box should be visible when stale');
  if (elems['site-build-result'].dataset.siteStale !== 'true') throw new Error('dataset.siteStale should be true');
  if (!elems['site-build-summary'].textContent.includes('STALE')) throw new Error('summary should show STALE');
  if (!elems['site-build-meta'].textContent.includes('Rebuild required')) throw new Error('meta should prompt rebuild');

  // 3. Fresh rebuild clears stale badge
  state.publish.site_stale = false;
  fns.renderSiteBuildResult({ published: true, zola_version: '0.23.6', file_count: 5, site_stale: false }, 'acme-ops');
  if (elems['site-build-result'].dataset.siteStale !== 'false') throw new Error('dataset.siteStale should be false');
  if (!elems['site-build-summary'].textContent.includes('Site compiled & atomically published')) throw new Error('summary should be fresh');

  // 4. renderPublishStatus updates site_stale and re-renders renderSiteBuildResult (including resetting omitted values)
  state.site.last_build = { published: true, zola_version: '0.23.6', file_count: 5 };
  fns.renderPublishStatus({ status: 'published', subdomain_slug: 'acme-ops', site_stale: true }, 'acme-ops');
  if (state.publish.site_stale !== true) throw new Error('renderPublishStatus should set site_stale=true');
  if (elems['site-build-result'].dataset.siteStale !== 'true') throw new Error('renderPublishStatus should re-render stale banner');

  state.site.last_build = null;
  fns.renderPublishStatus({ status: 'unpublished', subdomain_slug: 'brand-new' }, 'brand-new');
  if (state.publish.site_stale !== false) throw new Error('renderPublishStatus should reset site_stale=false when omitted');
  if (elems['site-build-result'].hidden !== true) throw new Error('renderPublishStatus should hide site banner when no build and not stale');

  // 5. loadTenantBySlug reload preserves stale warning from applyKitToState through renderPublishStatus
  writeFormSnapshots.length = 0;
  apiHandler = () => Promise.resolve({
    ok: true,
    data: {
      slug: 'stale-tenant',
      site: { enabled: true, last_build: { published: true, zola_version: '0.23.6', file_count: 4 } },
      publish: { status: 'published', subdomain_slug: 'stale-tenant', site_stale: true },
    },
  });
  await fns.loadTenantBySlug('stale-tenant');
  if (writeFormSnapshots.length !== 1 || writeFormSnapshots[0].site_stale !== true || writeFormSnapshots[0].datasetSiteStale !== 'true') {
    throw new Error('applyKitToState must propagate kit.publish.site_stale=true before writeStateIntoForm');
  }
  if (state.publish.site_stale !== true || elems['site-build-result'].dataset.siteStale !== 'true') {
    throw new Error('loadTenantBySlug reload should preserve stale warning');
  }

  // 6. loadTenantBySlug switching from stale tenant to fresh tenant resets site_stale=false
  writeFormSnapshots.length = 0;
  apiHandler = () => Promise.resolve({
    ok: true,
    data: {
      slug: 'fresh-tenant',
      site: { enabled: true, last_build: { published: true, zola_version: '0.23.6', file_count: 6 } },
      publish: { status: 'published', subdomain_slug: 'fresh-tenant', site_stale: false },
    },
  });
  await fns.loadTenantBySlug('fresh-tenant');
  if (writeFormSnapshots[0].site_stale !== false || writeFormSnapshots[0].datasetSiteStale !== 'false') {
    throw new Error('switching stale->fresh must reset site_stale before writeStateIntoForm');
  }
  if (state.publish.site_stale !== false || elems['site-build-result'].dataset.siteStale !== 'false') {
    throw new Error('switching stale->fresh must clear stale warning');
  }

  // 7. loadTenantBySlug switching from stale tenant to unpublished tenant resets site_stale=false and hides banner
  state.publish.site_stale = true;
  writeFormSnapshots.length = 0;
  apiHandler = () => Promise.resolve({
    ok: true,
    data: {
      slug: 'unpub-tenant',
      site: { enabled: false, last_build: null },
    },
  });
  await fns.loadTenantBySlug('unpub-tenant');
  if (writeFormSnapshots[0].site_stale !== false || writeFormSnapshots[0].hidden !== true) {
    throw new Error('switching stale->unpublished must reset site_stale and hide banner');
  }
  if (state.publish.site_stale !== false || elems['site-build-result'].hidden !== true) {
    throw new Error('unpublished tenant should keep site banner hidden');
  }

  // 8. uploadAsset propagates res.data.publish and appends stale prompt to showStatus
  state.slug = 'acme-ops';
  state.site.last_build = { published: true, zola_version: '0.23.6', file_count: 5 };
  state.publish.site_stale = false;
  statusLog.length = 0;
  apiHandler = () => Promise.resolve({
    ok: true,
    data: {
      asset: { url: '/assets/mark.svg', filename: 'mark.svg', bytes: 120 },
      publish: { status: 'published', subdomain_slug: 'acme-ops', site_stale: true },
    },
  });
  fns.uploadAsset('mark', { name: 'mark.svg', size: 120, type: 'image/svg+xml' });
  await new Promise((r) => setTimeout(r, 20));
  if (state.publish.site_stale !== true || elems['site-build-result'].dataset.siteStale !== 'true') {
    throw new Error('uploadAsset should mark site stale and update site banner');
  }
  if (!statusLog.some((s) => s.msg.includes('Static site is stale'))) {
    throw new Error('uploadAsset should append stale rebuild prompt to showStatus');
  }

  // 9. approveAndFreezeDraft propagates res.data.publish and appends stale prompt to showStatus
  state.publish.site_stale = false;
  fns.renderSiteBuildResult(state.site.last_build, 'acme-ops');
  statusLog.length = 0;
  apiHandler = () => Promise.resolve({
    ok: true,
    data: {
      asset: { url: '/assets/mark.png', filename: 'mark.png', bytes: 256, sha256: 'abcdef1234567890' },
      provenance: { status: 'approved' },
      publish: { status: 'published', subdomain_slug: 'acme-ops', site_stale: true },
    },
  });
  await fns.approveAndFreezeDraft();
  if (state.publish.site_stale !== true || elems['site-build-result'].dataset.siteStale !== 'true') {
    throw new Error('approveAndFreezeDraft should mark site stale and update site banner');
  }
  if (!statusLog.some((s) => s.msg.includes('Static site is stale'))) {
    throw new Error('approveAndFreezeDraft should append stale rebuild prompt to showStatus');
  }

  // 10. saveBrandKit parallel asset removals preserve site_stale=true even if a later removal returns site_stale=false
  state.publish.site_stale = false;
  state.clearedSlots = { mark: true, logo: true };
  statusLog.length = 0;
  apiHandler = (url, opts) => {
    if (url.endsWith('/brand')) {
      return Promise.resolve({
        ok: true,
        data: {
          brand_kit: {
            slug: 'acme-ops',
            visuals: {
              asset_urls: { mark: '/a', logo: '/b' },
              custom_assets: { mark: {}, logo: {} },
            },
          },
          publish: { status: 'published', subdomain_slug: 'acme-ops', sha256: '000000', site_stale: false },
        },
      });
    }
    const parsed = JSON.parse(opts.body);
    if (parsed.slot === 'mark') {
      return Promise.resolve({
        ok: true,
        data: { publish: { status: 'published', subdomain_slug: 'acme-ops', sha256: '111111', site_stale: true } },
      });
    }
    return new Promise((resolve) => {
      setTimeout(() => {
        resolve({
          ok: true,
          data: { publish: { status: 'published', subdomain_slug: 'acme-ops', sha256: '222222', site_stale: false } },
        });
      }, 15);
    });
  };
  await fns.saveBrandKit();
  if (state.publish.site_stale !== true) {
    throw new Error('saveBrandKit parallel removals must preserve site_stale=true');
  }
  if (elems['site-build-result'].dataset.siteStale !== 'true') {
    throw new Error('saveBrandKit parallel removals must render stale site banner');
  }
  if (!statusLog.some((s) => s.msg.includes('Static site is stale'))) {
    throw new Error('saveBrandKit parallel removals must append stale rebuild prompt to showStatus');
  }
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run([node_bin, "-e", script, str(ui_js_path)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"Node UI check failed: {proc.stderr}"


def test_render_tenant_html_rewrites_site_subdomain_hint_cleanly() -> None:
    branding_html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "branding.html").read_text(
        encoding="utf-8"
    )
    rendered = brand_publisher.render_tenant_html(
        "acme-net",
        _sample_tenant_config(),
        branding_html,
        page_name="branding.html",
    )
    assert '<span id="site-subdomain-hint" class="text-[#7DD3FC]">/site/</span>' in rendered
    assert "https://apex-field/site/" not in rendered
    assert ".fieldit.app/site/" not in rendered
