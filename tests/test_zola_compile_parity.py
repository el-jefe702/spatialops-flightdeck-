"""CI-safe Zola brand parity, white-label scrub, containment, and determinism tests."""
from __future__ import annotations

import ast
import hashlib
import json
import re
import shutil
import subprocess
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

import brand_publisher
import branding
import db
import doc_helpers
import integrations

ALL_ENTITIES: tuple[tuple[str, bool, str], ...] = (
    ("SpatialOps", False, "spatialops"),
    ("SLCreations", False, "slcreations"),
    ("Defiant Fungi", False, "defiant_fungi"),
    ("FieldIT", False, "it_whitelabel"),
    ("FieldIT-WhiteLabel", True, "it_whitelabel"),
)

_REQUIRES_ZOLA = pytest.mark.skipif(
    shutil.which("zola") is None,
    reason="zola binary not installed on PATH",
)

PINNED_ZOLA_VERSION = "0.19.2"
_ZOLA_VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+)\b")

# Canonical mapping from the 17 brand.schema.json keys to CSS custom properties
# matching backend/brand_publisher.py:L89-L103 and Zola [extra] token keys.
_SCHEMA_KEY_TO_CSS_VAR: dict[str, str] = {
    "entity": "--fd-brand-entity",
    "display_name": "--fd-tenant-name",
    "tagline": "--fd-brand-tagline",
    "issuer_line": "--fd-brand-issuer",
    "logo_path": "--fd-tenant-logo-url",
    "primary": "--fd-brand-primary",
    "background": "--fd-brand-bg",
    "accent": "--fd-brand-accent",
    "panel": "--fd-brand-panel",
    "masthead_text": "--fd-brand-masthead-text",
    "rule": "--fd-brand-rule",
    "muted": "--fd-brand-muted",
    "text": "--fd-brand-text",
    "font_heading": "--fd-font-heading",
    "font_body": "--fd-font-body",
    "font_mono": "--fd-font-mono",
    "font_caption": "--fd-font-caption",
}

_CANONICAL_PUBLISHER_CSS_VARS: dict[str, str] = {
    "primary": "--fd-brand-primary",
    "background": "--fd-brand-bg",
    "accent": "--fd-brand-accent",
    "panel": "--fd-brand-panel",
    "masthead_text": "--fd-brand-masthead-text",
    "rule": "--fd-brand-rule",
    "muted": "--fd-brand-muted",
    "text": "--fd-brand-text",
    "font_heading": "--fd-font-heading",
    "font_body": "--fd-font-body",
    "font_mono": "--fd-font-mono",
    "font_caption": "--fd-font-caption",
}

_FORBIDDEN_PARENT_MARKS: tuple[str, ...] = (
    "SpatialOps",
    "SpatialOps, LLC",
    "SLCreations",
    "SLCreations, LLC",
    "Defiant Fungi",
    "Defiant_Fungi",
    "defiant-fungi",
)


class ZolaError(RuntimeError):
    """Structured error mirroring TypstError for Zola CLI invocations."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 1,
        stderr: str = "",
        stdout: str = "",
        zola_version: str = "",
    ) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.stderr = str(stderr or "")
        self.stdout = str(stdout or "")
        self.zola_version = str(zola_version or "")


class ZolaVersionError(ZolaError):
    """Raised when `zola` is missing or does not match the pinned version."""


class ZolaBuildError(ZolaError):
    """Raised when `zola build` returns a non-zero exit code."""


def _init_isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    data_dir = tmp_path / "data"
    assets_dir = tmp_path / "tenant_assets"
    data_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.setenv("FLIGHTDECK_TENANT_LOGOS_DIR", str(data_dir / "tenant_logos"))
    db.reset_init_state()
    db.init_db()
    return data_dir, assets_dir


def _valid_tenant_brand_payload(**overrides: Any) -> dict[str, str]:
    payload: dict[str, str] = {
        "entity": "it_whitelabel",
        "display_name": "Northstar Field IT",
        "tagline": "MANAGED INFRASTRUCTURE · 24/7 FIELD DISPATCH",
        "issuer_line": "Northstar Field IT · Technical Operations",
        "logo_path": "",
        "primary": "#10B981",
        "background": "#0F172A",
        "accent": "#64748B",
        "panel": "#1E293B",
        "masthead_text": "#F8FAFC",
        "rule": "#10B981",
        "muted": "#94A3B8",
        "text": "#0F172A",
        "font_heading": "Inter",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }
    payload.update(overrides)
    return payload


def _toml_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", "")


def _render_zola_theme_tokens_css(brand: dict[str, str], *, logo_url: str = "") -> str:
    """Render canonical Zola CSS custom properties covering all 17 brand.schema.json keys."""
    heading_font = brand_publisher._css_font_token(brand["font_heading"], "sans-serif")
    body_font = brand_publisher._css_font_token(brand["font_body"], "sans-serif")
    mono_font = brand_publisher._css_font_token(brand["font_mono"], "monospace")
    caption_font = brand_publisher._css_font_token(brand["font_caption"], "sans-serif")
    effective_logo = logo_url or brand.get("logo_path", "")
    logo_css = f'url("{brand_publisher._css_string_escape(effective_logo)}")' if effective_logo else "none"

    return (
        ":root {\n"
        f'  --fd-brand-entity: "{brand_publisher._css_string_escape(brand["entity"])}";\n'
        f'  --fd-tenant-name: "{brand_publisher._css_string_escape(brand["display_name"])}";\n'
        f'  --fd-brand-tagline: "{brand_publisher._css_string_escape(brand["tagline"])}";\n'
        f'  --fd-brand-issuer: "{brand_publisher._css_string_escape(brand["issuer_line"])}";\n'
        f"  --fd-tenant-logo-url: {logo_css};\n"
        f"  --fd-brand-primary: {brand['primary']};\n"
        f"  --fd-brand-bg: {brand['background']};\n"
        f"  --fd-brand-accent: {brand['accent']};\n"
        f"  --fd-brand-panel: {brand['panel']};\n"
        f"  --fd-brand-masthead-text: {brand['masthead_text']};\n"
        f"  --fd-brand-rule: {brand['rule']};\n"
        f"  --fd-brand-muted: {brand['muted']};\n"
        f"  --fd-brand-text: {brand['text']};\n"
        f"  --fd-font-heading: {heading_font};\n"
        f"  --fd-font-body: {body_font};\n"
        f"  --fd-font-mono: {mono_font};\n"
        f"  --fd-font-caption: {caption_font};\n"
        "}\n"
    )


def _render_zola_config_toml(
    brand: dict[str, str],
    *,
    build_timestamp_iso: str,
    build_epoch: int,
    base_url: str = "https://portal.example.invalid",
) -> str:
    """Render a deterministic Zola config.toml embedding all 17 brand keys under [extra]."""
    lines = [
        f'base_url = "{_toml_escape(base_url)}"',
        f'title = "{_toml_escape(brand["display_name"])}"',
        "compile_sass = false",
        "build_search_index = false",
        "generate_feeds = false",
        "",
        "[extra]",
        f'build_timestamp = "{_toml_escape(build_timestamp_iso)}"',
        f"build_epoch = {int(build_epoch)}",
    ]
    for key in branding._BRAND_SCHEMA_KEYS:
        lines.append(f'brand_{key} = "{_toml_escape(str(brand.get(key, "")))}"')
    return "\n".join(lines) + "\n"


def _verify_zola_version(
    expected_version: str = PINNED_ZOLA_VERSION,
    *,
    binary: str = "zola",
) -> str:
    """Verify `zola --version` using subprocess.run with structured exit_code reporting."""
    try:
        proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ZolaVersionError(
            f"Zola binary '{binary}' not found; required version is {expected_version}.",
            exit_code=127,
            stderr=str(exc),
        ) from exc

    stdout_text = (proc.stdout or "").strip()
    stderr_text = (proc.stderr or "").strip()
    if proc.returncode != 0:
        raise ZolaVersionError(
            f"Failed to query Zola version (required {expected_version}): "
            f"exit_code={proc.returncode} stderr={stderr_text or stdout_text}",
            exit_code=proc.returncode,
            stderr=stderr_text or stdout_text,
            stdout=stdout_text,
            zola_version=stdout_text,
        )

    match = _ZOLA_VERSION_RE.search(stdout_text)
    detected = match.group(1) if match else ""
    if detected != expected_version:
        raise ZolaVersionError(
            f"Zola version mismatch: required {expected_version}, found '{stdout_text or 'unknown'}'.",
            exit_code=1,
            stderr=stderr_text or f"Zola version mismatch: required {expected_version}, found '{stdout_text or 'unknown'}'.",
            stdout=stdout_text,
            zola_version=stdout_text,
        )
    return stdout_text


def _run_zola_build(
    site_root: Path,
    output_dir: Path,
    *,
    binary: str = "zola",
    expected_version: str | None = PINNED_ZOLA_VERSION,
) -> subprocess.CompletedProcess[str]:
    """Run `zola build` via subprocess.run and surface exact stderr and exit_code on failure."""
    zola_version = ""
    if expected_version is not None:
        zola_version = _verify_zola_version(expected_version, binary=binary)
    try:
        proc = subprocess.run(
            [binary, "--root", str(site_root), "build", "--output-dir", str(output_dir), "--force"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ZolaVersionError(
            f"Zola binary '{binary}' not found.",
            exit_code=127,
            stderr=str(exc),
        ) from exc

    if proc.returncode != 0:
        raise ZolaBuildError(
            f"Zola build failed with exit code {proc.returncode}: {(proc.stderr or '').strip() or 'no stderr'}",
            exit_code=proc.returncode,
            stderr=proc.stderr or "",
            stdout=proc.stdout or "",
            zola_version=zola_version,
        )
    return proc


def _hash_directory_tree(root: Path) -> str:
    """Compute a deterministic SHA-256 digest over all relative file paths and contents under root."""
    hasher = hashlib.sha256()
    files = sorted(p for p in root.rglob("*") if p.is_file())
    assert files, f"Expected rendered bundle files under {root}"
    for file_path in files:
        rel = file_path.relative_to(root).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(file_path.read_bytes())
        hasher.update(b"\x00")
    return hasher.hexdigest()


# ---------------------------------------------------------------------------
# 1. Brand-token parity checks (5-avenue matrix & 17-key schema contract)
# ---------------------------------------------------------------------------


def test_brand_schema_has_all_17_canonical_keys_mapped_for_zola() -> None:
    schema_path = REPO_ROOT / "backend" / "brands" / "brand.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    required_keys = list(schema["required"])
    assert len(required_keys) == 17
    assert set(required_keys) == set(branding._BRAND_SCHEMA_KEYS)
    assert set(required_keys) == set(_SCHEMA_KEY_TO_CSS_VAR.keys())


@pytest.mark.parametrize("entity_label,white_label,expected_canonical", ALL_ENTITIES)
def test_zola_brand_token_parity_all_five_avenues(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entity_label: str,
    white_label: bool,
    expected_canonical: str,
) -> None:
    _init_isolated_db(monkeypatch, tmp_path)

    brand = branding.load_brand(entity_label, white_label=white_label)
    assert brand["entity"] == expected_canonical

    schema_subset = {k: brand[k] for k in branding._BRAND_SCHEMA_KEYS}
    validated = branding.validate_brand_config(schema_subset, source=f"zola:{entity_label}")
    assert set(validated.keys()) == set(branding._BRAND_SCHEMA_KEYS)

    css = _render_zola_theme_tokens_css(validated)
    for schema_key, css_var in _SCHEMA_KEY_TO_CSS_VAR.items():
        assert f"{css_var}:" in css, f"Missing CSS variable {css_var} for key {schema_key}"
        if schema_key in (
            "primary",
            "background",
            "accent",
            "panel",
            "masthead_text",
            "rule",
            "muted",
            "text",
        ):
            assert f"{css_var}: {validated[schema_key]};" in css
        elif schema_key.startswith("font_"):
            assert f"'{validated[schema_key]}'" in css

    iso_ts, epoch_ts = branding.resolve_build_timestamp("2026-12-25T00:00:00Z")
    toml_text = _render_zola_config_toml(
        validated,
        build_timestamp_iso=iso_ts,
        build_epoch=epoch_ts,
    )
    for schema_key in branding._BRAND_SCHEMA_KEYS:
        assert f"brand_{schema_key} =" in toml_text

    # White-label avenues must also match brand_publisher.render_tenant_brand_css verbatim on --fd-brand-* / --fd-font-*
    if expected_canonical == "it_whitelabel":
        publisher_css = brand_publisher.render_tenant_brand_css("whitelabel-default", validated)
        for schema_key, css_var in _CANONICAL_PUBLISHER_CSS_VARS.items():
            assert f"{css_var}:" in publisher_css
            if not schema_key.startswith("font_"):
                expected_line = f"{css_var}: {validated[schema_key]};"
                assert expected_line in publisher_css
                assert expected_line in css


def test_zola_token_parity_db_backed_tenant_slug_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_isolated_db(monkeypatch, tmp_path)

    custom = _valid_tenant_brand_payload(
        display_name="Alpine Signal Works",
        primary="#22C55E",
        background="#090D16",
        accent="#38BDF8",
        font_heading="Space Grotesk",
    )
    db.upsert_tenant_brand("alpine-signal", custom)

    loaded = branding.load_brand("FieldIT-WhiteLabel", white_label=True, tenant_slug="alpine-signal")
    assert loaded["entity"] == "it_whitelabel"
    assert loaded["tenant_slug"] == "alpine-signal"
    assert loaded["display_name"] == "Alpine Signal Works"
    assert loaded["primary"] == "#22C55E"

    zola_css = _render_zola_theme_tokens_css(loaded)
    publisher_css = brand_publisher.render_tenant_brand_css("alpine-signal", loaded)
    for schema_key, css_var in _CANONICAL_PUBLISHER_CSS_VARS.items():
        if not schema_key.startswith("font_"):
            expected_decl = f"{css_var}: {loaded[schema_key]};"
            assert expected_decl in zola_css
            assert expected_decl in publisher_css
        else:
            assert f"'{loaded[schema_key]}'" in zola_css
            assert f"'{loaded[schema_key]}'" in publisher_css


# ---------------------------------------------------------------------------
# 2. it_whitelabel parent-mark scrub and containment tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("parent_mark", _FORBIDDEN_PARENT_MARKS)
def test_it_whitelabel_scrub_and_clean_output_reject_parent_marks(parent_mark: str) -> None:
    contaminated = f"Dispatch Portal powered by {parent_mark} Operations"
    scrubbed = branding.scrub_parent_brands(contaminated)
    assert not branding.contains_parent_brand(scrubbed)
    assert "Dispatch Portal" in scrubbed

    # assert_no_parent_brand_marks rejects every forbidden mark across all 4 text/logo fields
    for field in ("display_name", "tagline", "issuer_line", "logo_path"):
        bad_brand = _valid_tenant_brand_payload(**{field: f"Portal {parent_mark}"})
        with pytest.raises(ValueError, match="forbidden parent brand mark"):
            branding.assert_no_parent_brand_marks(bad_brand, source=f"zola:{field}")

    # brand_publisher._assert_clean_output rejects forbidden marks in rendered Zola assets
    zola_assets = {
        "brand.css": f":root {{ --fd-tenant-name: \"{parent_mark}\"; }}\n",
        "index.html": f"<html><title>{parent_mark} Portal</title></html>\n",
        "config.toml": f'title = "{parent_mark}"\n',
        "site.webmanifest": json.dumps({"name": f"{parent_mark} Portal"}),
        "brand.json": json.dumps({"display_name": parent_mark}),
    }
    for asset_name, content in zola_assets.items():
        with pytest.raises(ValueError, match="forbidden parent brand mark"):
            brand_publisher._assert_clean_output(content, f"zola-tenant/{asset_name}")


def test_static_it_whitelabel_and_db_tenant_slug_both_block_parent_leaks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_isolated_db(monkeypatch, tmp_path)

    # Static backend/brands/it_whitelabel.json defaults must contain zero parent marks
    static_defaults = branding.load_static_brand_defaults("it_whitelabel")
    branding.assert_no_parent_brand_marks(static_defaults, source="static:it_whitelabel")
    static_css = _render_zola_theme_tokens_css(static_defaults)
    static_toml = _render_zola_config_toml(
        static_defaults,
        build_timestamp_iso="2026-12-25T00:00:00Z",
        build_epoch=1766620800,
    )
    brand_publisher._assert_clean_output(static_css, "static/brand.css")
    brand_publisher._assert_clean_output(static_toml, "static/config.toml")

    # DB-backed tenant_slug override rejects parent marks on validation and load_brand
    leaked_payload = _valid_tenant_brand_payload(display_name="SpatialOps WhiteLabel Partner")
    with pytest.raises(ValueError, match="forbidden parent brand mark"):
        branding.validate_tenant_brand_config("acme-leak", leaked_payload, source="test:acme-leak")

    # Even if a contaminated row were written directly to SQLite, load_brand(tenant_slug=...) fails closed
    db.upsert_tenant_brand("acme-leak", leaked_payload)
    with pytest.raises(ValueError, match="forbidden parent brand mark"):
        branding.load_brand("FieldIT-WhiteLabel", white_label=True, tenant_slug="acme-leak")

    # Clean DB-backed tenant_slug passes both validation and rendered Zola output checks
    clean_payload = _valid_tenant_brand_payload(display_name="Summit Dispatch IT")
    db.upsert_tenant_brand("summit-it", clean_payload)
    loaded = branding.load_brand("FieldIT-WhiteLabel", white_label=True, tenant_slug="summit-it")
    clean_css = _render_zola_theme_tokens_css(loaded)
    clean_toml = _render_zola_config_toml(
        loaded,
        build_timestamp_iso="2026-12-25T00:00:00Z",
        build_epoch=1766620800,
    )
    brand_publisher._assert_clean_output(clean_css, "summit-it/brand.css")
    brand_publisher._assert_clean_output(clean_toml, "summit-it/config.toml")


def test_cross_tenant_directory_containment_and_traversal_rejection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, assets_dir = _init_isolated_db(monkeypatch, tmp_path)

    # Tenant-scoped output directories must live under tenants/<tenant_id>/<matter_id>
    mid = "MAT-20261225-301"
    dir_a = Path(doc_helpers.matter_dir("tenant-alpha", mid))
    dir_b = Path(doc_helpers.matter_dir("tenant-beta", mid))
    expected_a = (data_dir / "tenants" / "tenant-alpha" / mid).resolve()
    expected_b = (data_dir / "tenants" / "tenant-beta" / mid).resolve()
    assert dir_a.resolve() == expected_a
    assert dir_b.resolve() == expected_b
    assert branding._is_within_dir(str(dir_a), str(data_dir / "tenants" / "tenant-alpha"))
    assert not branding._is_within_dir(str(dir_a), str(data_dir / "tenants" / "tenant-beta"))

    # Path traversal and absolute path attempts must be rejected
    for bad_rel in ("../tenant-beta/secret.html", "../../flightdeck.db", "/etc/passwd", "sub/../../escape.css"):
        with pytest.raises(ValueError):
            doc_helpers.safe_join(str(dir_a), bad_rel)

    # Symlink escape outside tenant directory must be rejected by branding._is_within_dir
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("sensitive-data", encoding="utf-8")
    escape_link = dir_a / "escape_link.txt"
    escape_link.symlink_to(outside_secret)
    assert not branding._is_within_dir(str(escape_link), str(dir_a))

    # Cross-tenant asset reads must be blocked by resolve_tenant_logo_path / _resolve_logo_path
    logo_a_dir = assets_dir / "tenant-alpha"
    logo_b_dir = assets_dir / "tenant-beta"
    logo_a_dir.mkdir(parents=True, exist_ok=True)
    logo_b_dir.mkdir(parents=True, exist_ok=True)
    logo_a = logo_a_dir / "alpha-logo.svg"
    logo_b = logo_b_dir / "beta-logo.svg"
    logo_a.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
    logo_b.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")

    assert branding.resolve_tenant_logo_path("alpha-logo.svg", tenant_id="tenant-alpha") == str(logo_a.resolve())
    assert branding.resolve_tenant_logo_path(str(logo_b), tenant_id="tenant-alpha") == ""
    assert branding.resolve_tenant_logo_path("../tenant-beta/beta-logo.svg", tenant_id="tenant-alpha") == ""
    assert branding._resolve_logo_path("../tenant-beta/beta-logo.svg", tenant_slug="tenant-alpha") == ""


def test_client_isolated_blocks_external_sync_calls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, _ = _init_isolated_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-302"
    state = db.create_matter(
        "tenant-alpha",
        mid,
        entity="FieldIT-WhiteLabel",
        isolated=True,
        nickname="Isolated Zola Portal",
    )
    classification = "CLIENT-ISOLATED" if state.get("isolated") else "INTERNAL"
    assert classification == "CLIENT-ISOLATED"

    # Fail test if any outbound HTTP call is attempted while isolated=True
    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("External network call must never execute when isolated=True")

    monkeypatch.setattr(integrations.urllib.request, "urlopen", _forbid_network)

    gmail_res = integrations.create_gmail_draft(
        {
            "matter_id": mid,
            "tenant_id": "tenant-alpha",
            "classification": classification,
            "isolated": True,
            "subject": "Zola Portal Ready",
            "body": "Portal staged locally.",
        },
        str(data_dir / "tenants" / "tenant-alpha" / mid / "portal.pdf"),
        isolated=True,
    )
    assert gmail_res["mode"] == "blocked_client_isolated"
    assert gmail_res["status"] == "BLOCKED"

    drive_res = integrations.sync_drive_catalog(
        {
            "matter_id": mid,
            "tenant_id": "tenant-alpha",
            "classification": classification,
            "isolated": True,
        },
        str(data_dir / "tenants" / "tenant-alpha" / mid / "manifest.json"),
        isolated=True,
    )
    assert drive_res["mode"] == "blocked_client_isolated"
    assert drive_res["status"] == "BLOCKED"

    assert (
        integrations._shared_qdrant_block_reason(
            {"isolated": True, "classification": classification},
            state,
        )
        == "blocked_client_isolated"
    )


# ---------------------------------------------------------------------------
# 3. Mocked subprocess failure checks for CI without Zola + AST guardrail
# ---------------------------------------------------------------------------


def test_zola_routes_and_publishers_never_call_subprocess_check_call() -> None:
    """Static AST guardrail: Zola/brand route and publisher modules must never call subprocess.check_call."""
    backend_dir = REPO_ROOT / "backend"
    targets: list[Path] = [
        backend_dir / "routes_stage02c_04.py",
        backend_dir / "brand_publisher.py",
    ]
    targets.extend(sorted(backend_dir.glob("*zola*.py")))

    for path in targets:
        assert path.is_file(), f"Expected backend module at {path}"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "check_call":
                pytest.fail(f"{path.name} must not call subprocess.check_call")


def test_zola_missing_binary_returns_exit_code_127(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("zola not found")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ZolaVersionError) as exc_info:
        _verify_zola_version()
    assert exc_info.value.exit_code == 127
    assert PINNED_ZOLA_VERSION in str(exc_info.value)


def test_zola_version_mismatch_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="zola 0.17.2\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ZolaVersionError) as exc_info:
        _verify_zola_version()
    assert exc_info.value.exit_code == 1
    assert PINNED_ZOLA_VERSION in str(exc_info.value)
    assert "0.17.2" in str(exc_info.value)


def test_zola_nonzero_build_exit_reports_exact_stderr_and_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    expected_stderr = "Error: Failed to parse config.toml: invalid token at line 7\n"

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout=f"zola {PINNED_ZOLA_VERSION}\n", stderr="")
        return subprocess.CompletedProcess(cmd, 2, stdout="", stderr=expected_stderr)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ZolaBuildError) as exc_info:
        _run_zola_build(tmp_path / "site", tmp_path / "public")
    assert exc_info.value.exit_code == 2
    assert exc_info.value.stderr == expected_stderr


# ---------------------------------------------------------------------------
# 4. Deterministic timestamp contract & skipif-guarded live Zola determinism
# ---------------------------------------------------------------------------


def test_resolve_build_timestamp_is_deterministic_for_zola_builds() -> None:
    fixed_iso = "2026-12-25T15:30:00Z"
    iso_1, epoch_1 = branding.resolve_build_timestamp(fixed_iso)
    iso_2, epoch_2 = branding.resolve_build_timestamp(fixed_iso)
    assert (iso_1, epoch_1) == (iso_2, epoch_2)
    assert iso_1 == fixed_iso
    assert epoch_1 == 1798212600

    # Explicit override takes precedence over matter created_at
    ov_iso, ov_epoch = branding.resolve_build_timestamp("2025-01-01T00:00:00Z", override=fixed_iso)
    assert (ov_iso, ov_epoch) == (fixed_iso, epoch_1)


def _write_minimal_zola_site(
    site_root: Path,
    brand: dict[str, str],
    *,
    build_timestamp_iso: str,
    build_epoch: int,
) -> None:
    (site_root / "content").mkdir(parents=True, exist_ok=True)
    (site_root / "templates").mkdir(parents=True, exist_ok=True)
    (site_root / "static").mkdir(parents=True, exist_ok=True)

    (site_root / "config.toml").write_text(
        _render_zola_config_toml(
            brand,
            build_timestamp_iso=build_timestamp_iso,
            build_epoch=build_epoch,
        ),
        encoding="utf-8",
    )
    (site_root / "static" / "brand.css").write_text(
        _render_zola_theme_tokens_css(brand),
        encoding="utf-8",
    )
    (site_root / "content" / "_index.md").write_text(
        "+++\n"
        f'title = "{_toml_escape(brand["display_name"])}"\n'
        "+++\n\n"
        f"Deterministic portal bundle for {brand['entity']}.\n",
        encoding="utf-8",
    )
    (site_root / "templates" / "index.html").write_text(
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        "  <title>{{ config.title }}</title>\n"
        '  <link rel="stylesheet" href="/brand.css" />\n'
        "</head>\n"
        '<body data-build-ts="{{ config.extra.build_timestamp }}">\n'
        "  <h1>{{ section.title }}</h1>\n"
        "  <main>{{ section.content | safe }}</main>\n"
        "</body>\n"
        "</html>\n",
        encoding="utf-8",
    )


@_REQUIRES_ZOLA
def test_zola_build_is_byte_identical_across_all_avenues_with_delay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_isolated_db(monkeypatch, tmp_path)
    build_iso, build_epoch = branding.resolve_build_timestamp("2026-12-25T15:30:00Z")

    first_hashes: dict[str, str] = {}
    site_roots: dict[str, Path] = {}
    for entity_label, white_label, expected_canonical in ALL_ENTITIES:
        brand = branding.load_brand(entity_label, white_label=white_label)
        assert brand["entity"] == expected_canonical

        slug = doc_helpers.safe_slug(entity_label)
        site_root = tmp_path / f"site_{slug}"
        out_1 = tmp_path / f"public_{slug}_1"
        _write_minimal_zola_site(
            site_root,
            brand,
            build_timestamp_iso=build_iso,
            build_epoch=build_epoch,
        )
        _run_zola_build(site_root, out_1, expected_version=None)

        if expected_canonical == "it_whitelabel":
            for rendered in sorted(p for p in out_1.rglob("*") if p.is_file()):
                if rendered.suffix in (".html", ".css", ".xml", ".json", ".toml"):
                    brand_publisher._assert_clean_output(
                        rendered.read_text(encoding="utf-8"),
                        f"{slug}/{rendered.name}",
                    )

        first_hashes[entity_label] = _hash_directory_tree(out_1)
        site_roots[entity_label] = site_root

    # Advance wall-clock time cleanly before second build pass
    time.sleep(2.1)

    for entity_label, _white_label, _expected_canonical in ALL_ENTITIES:
        slug = doc_helpers.safe_slug(entity_label)
        out_2 = tmp_path / f"public_{slug}_2"
        _run_zola_build(site_roots[entity_label], out_2, expected_version=None)
        second_hash = _hash_directory_tree(out_2)
        assert second_hash == first_hashes[entity_label], (
            f"Zola build SHA-256 drift for {entity_label}: {first_hashes[entity_label]} != {second_hash}"
        )
