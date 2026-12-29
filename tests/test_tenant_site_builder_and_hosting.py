"""Tests for multi-page white-label site builder, store_matter_site_tree wiring, subdomain hosting, and CI parity gate."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import brand_publisher  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import verify_zola_site_parity  # noqa: E402
import zola_runner  # noqa: E402
from backend.whitelabel import engine as tb  # noqa: E402
from backend.whitelabel import routes as routes_branding  # noqa: E402


class _FakeHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {}
        self.status_code: int = 0
        self.json_body: Any = None

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload


def _setup_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    data_dir = tmp_path / "data"
    tenants_dir = tmp_path / "tenants"
    data_dir.mkdir(parents=True, exist_ok=True)
    tenants_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setattr(brand_publisher, "DEFAULT_TENANTS_OUTPUT_DIR", str(tenants_dir))
    db.reset_init_state()
    db.init_db()
    return data_dir, tenants_dir


def _mock_zola_0236(
    monkeypatch: pytest.MonkeyPatch,
    *,
    inject_js: bool = False,
    inject_script_tag: bool = False,
    inject_parent_mark: bool = False,
    non_deterministic: bool = False,
) -> list[dict[str, Any]]:
    """Mock Zola 0.23.6 CLI that compiles _index.md + all extra_pages/*.md deterministically."""
    captured: list[dict[str, Any]] = []
    call_counter = {"n": 0}

    def _fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        exe = Path(cmd[0]).name.lower()
        if "zola" not in exe:
            raise AssertionError(f"Unexpected subprocess call: {cmd}")
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout=f"zola {zola_runner.REQUIRED_ZOLA_VERSION}\n", stderr="")

        call_counter["n"] += 1
        root_idx = cmd.index("--root") + 1
        out_idx = cmd.index("--output-dir") + 1
        stage_root = Path(cmd[root_idx])
        out_dir = Path(cmd[out_idx])
        out_dir.mkdir(parents=True, exist_ok=True)

        content_dir = stage_root / "content"
        staged_pages = sorted(p.name for p in content_dir.glob("*.md"))
        captured.append({"staged_pages": staged_pages, "config": (stage_root / "config.toml").read_text(encoding="utf-8")})

        extra_noise = f"<!-- build-{call_counter['n']} -->" if non_deterministic else ""
        script_part = "<script>alert(1)</script>" if inject_script_tag else ""
        parent_part = "Powered by SpatialOps, LLC" if inject_parent_mark else ""

        index_md = (content_dir / "_index.md").read_text(encoding="utf-8")
        (out_dir / "index.html").write_text(
            f"<!DOCTYPE html><html><body>{extra_noise}{script_part}{parent_part}<main>{index_md}</main></body></html>",
            encoding="utf-8",
        )
        for css_name in ("brand.css", "site.css"):
            css_src = stage_root / "static" / css_name
            if css_src.is_file():
                (out_dir / css_name).write_text(css_src.read_text(encoding="utf-8"), encoding="utf-8")

        for md_path in sorted(content_dir.glob("*.md")):
            if md_path.name == "_index.md":
                continue
            page_dir = out_dir / md_path.stem
            page_dir.mkdir(parents=True, exist_ok=True)
            (page_dir / "index.html").write_text(
                f"<!DOCTYPE html><html><body><article>{md_path.read_text(encoding='utf-8')}</article></body></html>",
                encoding="utf-8",
            )
        if inject_js:
            (out_dir / "analytics.js").write_text("console.log('bad');", encoding="utf-8")

        return subprocess.CompletedProcess(cmd, 0, stdout="Done in 10ms.\n", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    return captured


def _sample_brand_payload(slug: str = "apex-field", *, site_enabled: bool = True) -> dict[str, Any]:
    return {
        "slug": slug,
        "identity": {
            "brand_name": "Apex Field Systems",
            "workspace_title": "OPERATIONS COMMAND",
            "tagline": "Deterministic Field Engineering",
            "domain": "ops.apexfield.example",
            "footer_label": "Apex Field Systems · Private Workspace",
            "support_label": "noc@apexfield.example",
        },
        "theme": {
            "preset_id": "arctic-telemetry",
            "canvas": "#0B0D14",
            "surface": "#111827",
            "primary": "#38BDF8",
            "secondary": "#818CF8",
        },
        "site": {
            "enabled": site_enabled,
            "title": "Apex Field Systems — Home",
            "description": "Isolated white-label field services",
            "index_body": "## Welcome to Apex Field Systems\n\nPrecision infrastructure dispatch.",
            "extra_pages": [
                {
                    "slug": "services",
                    "title": "Services",
                    "description": "Rack & fiber services",
                    "body": "## Services\n\n- Rack integration\n- Fiber splicing",
                    "enabled": True,
                },
                {
                    "slug": "contact",
                    "title": "Contact",
                    "description": "24/7 dispatch desk",
                    "body": "## Contact\n\nEmail noc@apexfield.example.",
                    "enabled": True,
                },
                {
                    "slug": "terms",
                    "title": "Terms",
                    "description": "SLA & isolation terms",
                    "body": "## Terms\n\nClient-isolated engagements.",
                    "enabled": True,
                },
            ],
        },
    }


def test_db_site_enabled_and_config_persistence_and_route_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, tenants_dir = _setup_env(monkeypatch, tmp_path)
    captured = _mock_zola_0236(monkeypatch)

    # 1. Save tenant brand kit with website disabled initially -> DB persists site_enabled=False
    h_save = _FakeHandler("/api/tenants/apex-field/brand")
    assert routes_branding.handle_post_branding(
        h_save, "/api/tenants/apex-field/brand", _sample_brand_payload(site_enabled=False)
    ) is True
    assert h_save.status_code == 200
    row = db.get_tenant_brand("apex-field")
    assert row is not None
    assert row["site_enabled"] is False

    # 2. Attempt build while disabled -> fail closed with 409 site_disabled
    h_disabled = _FakeHandler("/api/tenants/apex-field/site/build")
    assert routes_branding.handle_post_branding(
        h_disabled, "/api/tenants/apex-field/site/build", {}
    ) is True
    assert h_disabled.status_code == 409
    assert h_disabled.json_body["error"] == "site_disabled"

    # 3. Enable site & build via POST /api/tenants/<slug>/site/build
    h_build = _FakeHandler("/api/tenants/apex-field/site/build")
    assert routes_branding.handle_post_branding(
        h_build,
        "/api/tenants/apex-field/site/build",
        {"site": _sample_brand_payload(site_enabled=True)["site"]},
    ) is True
    assert h_build.status_code == 200
    resp = h_build.json_body
    assert resp["ok"] is True
    assert zola_runner.REQUIRED_ZOLA_VERSION in resp["zola_version"]
    assert resp["pages"] == ["services", "contact", "terms"]
    assert resp["preview_path"] == "/site/"
    assert resp["preview_url"] == "https://apex-field.fieldit.app/site/"
    assert len(resp["manifest_sha256"]) == 64

    # Verify all 3 extra_pages were staged alongside _index.md
    assert captured
    assert set(captured[-1]["staged_pages"]) == {"_index.md", "services.md", "contact.md", "terms.md"}

    # Verify store_matter_site_tree persisted the site manifest and files
    stored_manifest_raw = doc_helpers.get_matter_text(
        tb.DEFAULT_SITE_MATTER_ID,
        resp["site_manifest_name"],
        tenant_id="apex-field",
    )
    assert stored_manifest_raw is not None
    stored_manifest = json.loads(stored_manifest_raw)
    stored_paths = {f["path"] for f in stored_manifest["files"]}
    assert {"index.html", "services/index.html", "contact/index.html", "terms/index.html"}.issubset(stored_paths)

    # Verify atomic publish under tenants_dir/<slug>/site/
    pub_site = tenants_dir / "apex-field" / "site"
    assert (tenants_dir / "apex-field").is_symlink()
    assert (pub_site / "index.html").is_file()
    assert (pub_site / "services" / "index.html").is_file()
    assert (pub_site / "contact" / "index.html").is_file()
    assert (pub_site / "terms" / "index.html").is_file()
    assert zola_runner.validate_compiled_site(str(pub_site), white_label=True) == []

    # Verify GET /api/tenants/<slug>/site returns updated site config + last_build
    h_get = _FakeHandler("/api/tenants/apex-field/site")
    assert routes_branding.handle_get_branding(h_get, "/api/tenants/apex-field/site", {}) is True
    assert h_get.status_code == 200
    assert h_get.json_body["site"]["enabled"] is True
    assert h_get.json_body["site"]["last_build"]["published"] is True


@pytest.mark.parametrize(
    ("bad_field", "bad_value"),
    [
        ("parent_brand_in_services", "Delivered by SpatialOps, LLC"),
        ("parent_brand_in_contact", "Email slcreations@example.com"),
        ("parent_brand_in_terms", "Defiant Fungi terms"),
        ("script_tag_in_body", "## Hi\n<script>alert('xss')</script>"),
        ("javascript_uri_in_body", "[Click](javascript:alert(1))"),
    ],
)
def test_strict_sanitization_rejects_parent_brands_and_script_tags_in_extra_pages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_field: str, bad_value: str
) -> None:
    _setup_env(monkeypatch, tmp_path)
    payload = _sample_brand_payload(site_enabled=True)
    if "services" in bad_field:
        payload["site"]["extra_pages"][0]["body"] = bad_value
    elif "contact" in bad_field:
        payload["site"]["extra_pages"][1]["body"] = bad_value
    else:
        payload["site"]["extra_pages"][2]["body"] = bad_value

    h = _FakeHandler("/api/tenants/apex-field/brand")
    assert routes_branding.handle_post_branding(h, "/api/tenants/apex-field/brand", payload) is True
    assert h.status_code == 422
    assert h.json_body["error"] == "invalid_brand_kit"


def test_brand_publisher_fail_closed_and_unpublish_on_disable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, tenants_dir = _setup_env(monkeypatch, tmp_path)
    _mock_zola_0236(monkeypatch)

    tb.save_tenant_brand("apex-field", _sample_brand_payload(site_enabled=True))
    tb.build_and_publish_tenant_site("apex-field", output_dir=str(tenants_dir))
    assert (tenants_dir / "apex-field" / "site" / "index.html").is_file()

    # Publishing a site containing a <script> tag must fail before atomic swap
    bad_site_dir = tmp_path / "bad_site"
    bad_site_dir.mkdir()
    (bad_site_dir / "index.html").write_text("<html><script>evil()</script></html>", encoding="utf-8")
    with pytest.raises(ValueError, match="zero-JS validation"):
        brand_publisher.publish_tenant_site("apex-field", str(bad_site_dir), output_dir=str(tenants_dir))
    # Existing published site remains intact after rejected swap
    assert (tenants_dir / "apex-field" / "site" / "index.html").is_file()

    # Disabling site_enabled and republishing atomically removes /site/ (fail-closed 404 on Nginx)
    db.update_tenant_site_settings("apex-field", site_enabled=False)
    repub = brand_publisher.publish_tenant_brand("apex-field", output_dir=str(tenants_dir))
    assert repub["site_published"] is False
    assert not (tenants_dir / "apex-field" / "site").exists()

    # Unknown tenant fails closed
    with pytest.raises(LookupError):
        brand_publisher.publish_tenant_site("unknown-tenant", str(bad_site_dir), output_dir=str(tenants_dir))


def test_nginx_conf_serves_tenant_site_and_fails_closed_404() -> None:
    nginx_text = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    wildcard_block = nginx_text[nginx_text.index(r'server_name "~^(?<tenant_slug>') :]
    before_first_location = wildcard_block[: wildcard_block.index("location = / {")]
    assert "if (!-f /usr/share/nginx/tenants/$tenant_slug/brand.css)" not in before_first_location
    assert "if (!-f /usr/share/nginx/tenants/$tenant_slug/brand.css) { return 404; }" in wildcard_block
    assert "location = /site {" in wildcard_block
    assert "try_files /site/index.html =404;" in wildcard_block
    assert "location ^~ /site/ {" in wildcard_block
    site_exact_block = wildcard_block[wildcard_block.index("location = /site {") :]
    site_exact_block = site_exact_block[: site_exact_block.index("}")]
    assert "include /etc/nginx/snippets/security-headers-html.conf;" in site_exact_block
    site_prefix_block = wildcard_block[wildcard_block.index("location ^~ /site/ {") :]
    site_prefix_block = site_prefix_block[: site_prefix_block.index("}")]
    assert "root /usr/share/nginx/tenants/$tenant_slug;" in site_prefix_block
    assert "alias " not in site_prefix_block
    assert "include /etc/nginx/snippets/security-headers-html.conf;" in site_prefix_block
    assert "try_files $uri $uri/ $uri/index.html =404;" in site_prefix_block
    api_block = wildcard_block[wildcard_block.index("location /api/ {") :]
    api_block = api_block[: api_block.index("}")]
    assert "brand.css" not in api_block


def test_ci_parity_gate_script_passes_clean_and_fails_on_violations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_zola_0236(monkeypatch)
    summary = verify_zola_site_parity.run_parity_check()
    assert summary["ok"] is True
    assert summary["deterministic"] is True
    assert zola_runner.REQUIRED_ZOLA_VERSION in summary["zola_version"]
    assert summary["pages"] == ["services", "contact", "terms"]

    # Fails if JS file is introduced
    _mock_zola_0236(monkeypatch, inject_js=True)
    with pytest.raises((RuntimeError, zola_runner.ZolaCompileError)):
        verify_zola_site_parity.run_parity_check()

    # Fails if <script> tag is introduced
    _mock_zola_0236(monkeypatch, inject_script_tag=True)
    with pytest.raises((RuntimeError, zola_runner.ZolaCompileError)):
        verify_zola_site_parity.run_parity_check()

    # Fails if parent-brand mark leaks
    _mock_zola_0236(monkeypatch, inject_parent_mark=True)
    with pytest.raises((RuntimeError, zola_runner.ZolaCompileError)):
        verify_zola_site_parity.run_parity_check()

    # Fails if manifest digest is non-deterministic
    _mock_zola_0236(monkeypatch, non_deterministic=True)
    with pytest.raises(RuntimeError, match="Non-deterministic"):
        verify_zola_site_parity.run_parity_check()


def test_ci_workflow_and_branding_ui_controls_present() -> None:
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "zola-site-parity:" in ci_text
    assert "verify_zola_site_parity.py" in ci_text
    assert "193db594222cd9c1097387ce17272cbbe672c3a894c263f6f4c436a7fedb379f" in ci_text

    html_text = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "branding.html").read_text(encoding="utf-8")
    for elem_id in (
        'id="tab-schemas"',
        'id="panel-schemas"',
        'id="toggle-zola-website"',
        'id="site-page-services-body"',
        'id="site-page-contact-body"',
        'id="site-page-terms-body"',
        'id="btn-build-site"',
        'id="site-preview-link"',
    ):
        assert elem_id in html_text, f"Missing {elem_id} in branding.html"
    assert not brand_publisher._HARD_PARENT_BRAND_RE.search(html_text)


def test_zola_templates_use_relative_urls_and_default_base_url_omits_fieldit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, tenants_dir = _setup_env(monkeypatch, tmp_path)
    captured_base_urls: list[str] = []

    orig_build = zola_runner.build_zola_site

    def _spy_build(out_dir: str, entity: str, **kwargs: Any) -> Any:
        captured_base_urls.append(str(kwargs.get("base_url") or ""))
        return orig_build(out_dir, entity, **kwargs)

    _mock_zola_0236(monkeypatch)
    monkeypatch.setattr(zola_runner, "build_zola_site", _spy_build)

    db.upsert_tenant_brand(
        "clean-export",
        {
            "entity": "it_whitelabel",
            "display_name": "Clean Export Ops",
            "tagline": "Managed Operations",
            "issuer_line": "Clean Export Ops · Operations",
            "logo_path": "",
            "primary": "#10B981",
            "background": "#0B132B",
            "accent": "#F59E0B",
            "panel": "#1C2541",
            "masthead_text": "#F8FAFC",
            "rule": "#10B981",
            "muted": "#94A3B8",
            "text": "#0F172A",
            "font_heading": "Inter",
            "font_body": "Inter",
            "font_mono": "JetBrains Mono",
            "font_caption": "Inter",
        },
    )
    res = tb.build_and_publish_tenant_site(
        "clean-export",
        {"site_enabled": True},
        output_dir=str(tenants_dir),
    )
    assert res["ok"] is True
    assert captured_base_urls, "Expected build_zola_site to be invoked"
    assert "fieldit.app" not in captured_base_urls[0].lower()
    assert "fieldit.app" not in str(res["base_url"]).lower()

    # Verify Zola templates emit purely relative asset/navigation links
    zola_tpl_dir = REPO_ROOT / "templates" / "zola" / "templates"
    for tpl_name in ("base.html", "index.html", "page.html"):
        tpl_text = (zola_tpl_dir / tpl_name).read_text(encoding="utf-8")
        assert "get_url(" not in tpl_text
        assert "config.base_url" not in tpl_text
        assert "page.permalink" not in tpl_text
    assert "trim_start(pat='/')" in (zola_tpl_dir / "index.html").read_text(encoding="utf-8")


def test_ci_parity_gate_verifies_all_four_canonical_brands_and_docker_zola_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_zola_0236(monkeypatch)
    summary = verify_zola_site_parity.run_parity_check()
    assert summary["ok"] is True
    assert summary["brand_count"] == 4
    expected_brands = ("spatialops", "slcreations", "defiant_fungi", "it_whitelabel")
    assert set(summary["brands"].keys()) == set(expected_brands)
    for brand_key in expected_brands:
        entry = summary["brands"][brand_key]
        assert entry["entity"] == brand_key
        assert entry["deterministic"] is True
        assert len(entry["manifest_sha256"]) == 64
        assert entry["file_count"] >= 4
        assert entry["white_label"] is (brand_key == "it_whitelabel")
    assert summary["brands"]["it_whitelabel"]["tenant_slug"] == verify_zola_site_parity.SAMPLE_SLUG
    assert summary["brands"]["it_whitelabel"]["published_files"] >= 4

    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "Run live Zola tests and 4-brand parity check in container" in ci_text
    assert "--junitxml=/tmp/zola-junit.xml" in ci_text
    assert "tests/test_zola_runner.py" in ci_text
    assert "tests/test_zola_compile_parity.py" in ci_text
    assert 'zola_version="$(zola --version)"' in ci_text
    assert "Expected 0 skipped tests in Zola container" in ci_text


def test_validate_compiled_site_allows_tenant_subdomain_urls_but_blocks_parent_brands(tmp_path: Path) -> None:
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    (clean_dir / "index.html").write_text(
        '<!DOCTYPE html><html><head>'
        '<link rel="stylesheet" href="https://parity-field.fieldit.app/site/brand.css" />'
        '</head><body>'
        '<a href="https://parity-field.fieldit.app/site">Parity Field Networks</a>'
        '<a href="https://parity-field.fieldit.app/site/services/">Services</a>'
        '</body></html>',
        encoding="utf-8",
    )
    (clean_dir / "sitemap.xml").write_text(
        '<urlset><url><loc>https://parity-field.fieldit.app/site/services/</loc></url></urlset>',
        encoding="utf-8",
    )
    assert zola_runner.validate_compiled_site(str(clean_dir), white_label=True) == []

    for label, bad_html in (
        ("prose_fieldit", "<p>Powered by FieldIT</p>"),
        ("apex_domain", '<a href="https://fieldit.app/">Home</a>'),
        ("forbidden_slug", '<a href="https://spatialops.fieldit.app/site/">Home</a>'),
        ("flightdeck_prose", "<p>Built on FlightDeck</p>"),
    ):
        bad_dir = tmp_path / label
        bad_dir.mkdir()
        (bad_dir / "index.html").write_text(f"<!DOCTYPE html><html><body>{bad_html}</body></html>", encoding="utf-8")
        violations = zola_runner.validate_compiled_site(str(bad_dir), white_label=True)
        assert violations, f"Expected parent-brand violation for {label}"
