"""WCAG 2.2 AA contrast token and keyboard-navigation accessibility tests for Zola white-label sites."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from backend import brand_publisher, branding, zola_runner

BRANDS_DIR = REPO_ROOT / "backend" / "brands"
ZOLA_DIR = REPO_ROOT / "templates" / "zola"
SITE_CSS_PATH = ZOLA_DIR / "static" / "site.css"
BASE_HTML_PATH = ZOLA_DIR / "templates" / "base.html"
PAGE_HTML_PATH = ZOLA_DIR / "templates" / "page.html"

CANONICAL_PRESETS: tuple[str, ...] = (
    "it_whitelabel",
    "defiant_fungi",
    "slcreations",
    "spatialops",
)

AA_SEMANTIC_VARS: tuple[str, ...] = (
    "--fd-brand-link-text",
    "--fd-brand-muted-text",
    "--fd-brand-accent-text",
    "--fd-focus-ring",
)


def _extract_css_vars(css: str) -> dict[str, str]:
    root_match = re.search(r":root\s*\{([^}]*)\}", css, re.DOTALL)
    assert root_match is not None, "Missing :root block in generated CSS"
    parsed: dict[str, str] = {}
    for line in root_match.group(1).splitlines():
        m = re.match(r"\s*(--[a-z0-9-]+)\s*:\s*([^;]+);", line)
        if m:
            parsed[m.group(1)] = m.group(2).strip()
    return parsed


def _load_preset(name: str) -> dict[str, str]:
    raw: dict[str, str] = json.loads((BRANDS_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return raw


def _make_brand(**overrides: Any) -> dict[str, str]:
    base: dict[str, str] = {
        "entity": "it_whitelabel",
        "display_name": "Acme Technical Services",
        "tagline": "MANAGED INFRASTRUCTURE · FIELD DISPATCH",
        "issuer_line": "Acme Technical Services · Operations",
        "logo_path": "",
        "primary": "#38BDF8",
        "background": "#0F172A",
        "accent": "#64748B",
        "panel": "#1E293B",
        "masthead_text": "#F8FAFC",
        "rule": "#38BDF8",
        "muted": "#94A3B8",
        "text": "#0F172A",
        "font_heading": "Inter",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. WCAG 2.2 relative luminance & contrast helper unit tests
# ---------------------------------------------------------------------------


def test_relative_luminance_and_contrast_ratio_math() -> None:
    assert brand_publisher.relative_luminance((0, 0, 0)) == pytest.approx(0.0, abs=1e-6)
    assert brand_publisher.relative_luminance((255, 255, 255)) == pytest.approx(1.0, abs=1e-6)
    assert brand_publisher.contrast_ratio((255, 255, 255), (0, 0, 0)) == pytest.approx(21.0, abs=1e-4)
    assert brand_publisher.contrast_ratio((15, 23, 42), (15, 23, 42)) == pytest.approx(1.0, abs=1e-6)
    # Known WCAG AA mid-gray #767676 on white is >= 4.5:1 (~4.54:1)
    assert brand_publisher.contrast_ratio((118, 118, 118), (255, 255, 255)) >= 4.5


def test_ensure_aa_contrast_handles_passing_dark_light_mixed_shorthand_and_malformed() -> None:
    # Already-passing color is preserved verbatim
    assert brand_publisher.ensure_aa_contrast("#38BDF8", ("#0F172A", "#1E293B")) == "#38BDF8"

    # Low-contrast dark-on-dark is lightened to >= 4.5:1 against both surfaces
    dark_fixed = brand_publisher.ensure_aa_contrast("#1C3A2A", ("#0B0B0B", "#1C3A2A"))
    fixed_rgb = brand_publisher._parse_hex_rgb(dark_fixed)
    assert fixed_rgb is not None
    assert brand_publisher.contrast_ratio(fixed_rgb, (11, 11, 11)) >= 4.5
    assert brand_publisher.contrast_ratio(fixed_rgb, (28, 58, 42)) >= 4.5

    # Low-contrast light-on-light is darkened to >= 4.5:1 against both light surfaces
    light_fixed = brand_publisher.ensure_aa_contrast("#CBD5E1", ("#FFFFFF", "#F1F5F9"))
    light_rgb = brand_publisher._parse_hex_rgb(light_fixed)
    assert light_rgb is not None
    assert brand_publisher.contrast_ratio(light_rgb, (255, 255, 255)) >= 4.5
    assert brand_publisher.contrast_ratio(light_rgb, (241, 245, 249)) >= 4.5

    # 3-digit shorthand hex is parsed and normalized cleanly
    short_fixed = brand_publisher.ensure_aa_contrast("#0ff", ("#000", "#111"))
    assert short_fixed == "#00FFFF"

    # Mixed pure black + pure white surfaces find an interior mid-tone >= 4.5:1 against both
    mixed_fixed = brand_publisher.ensure_aa_contrast("#336699", ("#000000", "#FFFFFF"))
    mixed_rgb = brand_publisher._parse_hex_rgb(mixed_fixed)
    assert mixed_rgb is not None
    assert brand_publisher.contrast_ratio(mixed_rgb, (0, 0, 0)) >= 4.5
    assert brand_publisher.contrast_ratio(mixed_rgb, (255, 255, 255)) >= 4.5

    # Malformed / empty inputs never crash and fall back to masthead_text or #FFFFFF/#000000
    for bad_hex in ("", "not-a-hex", "#12345", "#GGGGGG", "   "):
        fallback_result = brand_publisher.ensure_aa_contrast(
            bad_hex,
            ("#0F172A", "#1E293B"),
            fallback_hex="#F8FAFC",
        )
        assert fallback_result == "#F8FAFC"
        neutral_result = brand_publisher.ensure_aa_contrast(
            bad_hex,
            ("#FFFFFF", "#F8FAFC"),
            fallback_hex="invalid",
        )
        assert neutral_result == "#000000"

    # Malformed surface inputs fall back to default dark surfaces without crashing
    bad_surface_result = brand_publisher.ensure_aa_contrast("#38BDF8", ("not-hex", ""))
    assert bad_surface_result == "#38BDF8"


def test_color_utils_borderline_wcag_2_2_parity_across_brand_publisher_and_whitelabel() -> None:
    import ast
    from backend import color_utils
    from backend.whitelabel import engine as wl_engine

    # color_utils must remain pure stdlib with zero sibling/app imports
    color_utils_src = (REPO_ROOT / "backend" / "color_utils.py").read_text(encoding="utf-8")
    tree = ast.parse(color_utils_src)
    forbidden = {"db", "branding", "zola_runner", "brand_publisher", "whitelabel", "backend"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported.isdisjoint(forbidden), f"color_utils must stay pure stdlib, found {imported & forbidden}"

    # Canonical helpers on color_utils
    assert color_utils.parse_hex_rgb("#7e8081") == (126, 128, 129)
    assert color_utils.parse_hex_rgb("#0f172a") == (15, 23, 42)
    assert color_utils.rgb_to_hex((126, 128, 129)) == "#7E8081"
    assert color_utils.mix_hex("#000000", "#FFFFFF", 0.5) == "#808080"

    # Borderline WCAG 2.2 pair: #7E8081 on #0F172A is ~4.498659:1 (< 4.5 unrounded)
    fg_hex, bg_hex = "#7E8081", "#0F172A"
    fg_rgb = color_utils.parse_hex_rgb(fg_hex)
    bg_rgb = color_utils.parse_hex_rgb(bg_hex)
    assert fg_rgb is not None and bg_rgb is not None

    cu_ratio = color_utils.contrast_ratio(fg_rgb, bg_rgb)
    bp_ratio = brand_publisher.contrast_ratio(fg_rgb, bg_rgb)
    wl_ratio = wl_engine.contrast_ratio(fg_hex, bg_hex)

    assert cu_ratio == pytest.approx(4.498659, abs=1e-5)
    assert bp_ratio == pytest.approx(cu_ratio, abs=1e-12)
    assert wl_ratio == pytest.approx(cu_ratio, abs=1e-12)
    assert bp_ratio < 4.5
    assert wl_ratio < 4.5
    assert color_utils.contrast_ratio(fg_rgb, bg_rgb, round_digits=2) == 4.5

    # Both publisher clamping and whitelabel nudging reject #7E8081 at 4.5:1 and adjust it
    bp_clamped = brand_publisher.ensure_aa_contrast(fg_hex, (bg_hex,))
    wl_nudged = wl_engine._ensure_min_contrast(fg_hex, bg_hex, 4.5, "#FFFFFF")
    assert bp_clamped != fg_hex
    assert wl_nudged != fg_hex
    bp_clamped_rgb = brand_publisher._parse_hex_rgb(bp_clamped)
    assert bp_clamped_rgb is not None
    assert brand_publisher.contrast_ratio(bp_clamped_rgb, bg_rgb) >= 4.5
    assert wl_engine.contrast_ratio(wl_nudged, bg_hex) >= 4.5

    # render_tenant_pwa_icons uses shared parse_hex_rgb cleanly (including invalid hex fallbacks)
    icons = brand_publisher.render_tenant_pwa_icons(
        _make_brand(background="#000000", primary="not-a-hex", accent="#0ff")
    )
    assert set(icons.keys()) == {"apple-touch-icon.png", "icon-192.png", "icon-512.png"}
    for png_bytes in icons.values():
        assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")


# ---------------------------------------------------------------------------
# 2. All four canonical brand presets & byte-for-byte parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("preset_name", CANONICAL_PRESETS)
def test_canonical_presets_emit_aa_safe_tokens_with_4_5_contrast_against_bg_and_panel(
    preset_name: str,
) -> None:
    brand = _load_preset(preset_name)
    is_wl = preset_name == "it_whitelabel"
    zola_css = zola_runner.render_zola_brand_css(brand, white_label=is_wl)
    shared_css = brand_publisher.render_brand_css(
        preset_name,
        brand,
        header_label=(
            "Pre-rendered white-label brand variables for tenant"
            if is_wl
            else "Pre-rendered brand variables for entity"
        ),
        hide_internal_only=is_wl,
        assert_clean=is_wl,
    )
    assert zola_css == shared_css

    if is_wl:
        tenant_css = brand_publisher.render_tenant_brand_css(preset_name, brand)
        assert tenant_css == zola_css

    css_vars = _extract_css_vars(zola_css)
    bg_rgb = brand_publisher._parse_hex_rgb(brand["background"])
    panel_rgb = brand_publisher._parse_hex_rgb(brand["panel"])
    assert bg_rgb is not None and panel_rgb is not None

    for token_name in AA_SEMANTIC_VARS:
        assert token_name in css_vars, f"{preset_name} missing {token_name}"
        token_hex = css_vars[token_name]
        token_rgb = brand_publisher._parse_hex_rgb(token_hex)
        assert token_rgb is not None, f"{preset_name} emitted invalid hex {token_hex} for {token_name}"
        bg_ratio = brand_publisher.contrast_ratio(token_rgb, bg_rgb)
        panel_ratio = brand_publisher.contrast_ratio(token_rgb, panel_rgb)
        assert bg_ratio >= 4.5, (
            f"{preset_name} {token_name}={token_hex} vs background={brand['background']} "
            f"has contrast {bg_ratio:.2f}:1 (< 4.5:1)"
        )
        assert panel_ratio >= 4.5, (
            f"{preset_name} {token_name}={token_hex} vs panel={brand['panel']} "
            f"has contrast {panel_ratio:.2f}:1 (< 4.5:1)"
        )


def test_white_label_render_tenant_and_zola_brand_css_byte_for_byte_parity() -> None:
    custom = _make_brand(
        tenant_slug="northstar-ops",
        display_name="Northstar Field Ops",
        primary="#1D4ED8",  # low contrast on dark navy
        accent="#475569",   # low contrast on dark slate
        muted="#64748B",    # low contrast on dark slate
        background="#0F172A",
        panel="#1E293B",
        masthead_text="#F8FAFC",
    )
    tenant_css = brand_publisher.render_tenant_brand_css("northstar-ops", custom, logo_url="/logo.svg")
    zola_css = zola_runner.render_zola_brand_css(custom, white_label=True, logo_url="/logo.svg")
    assert tenant_css == zola_css

    css_vars = _extract_css_vars(zola_css)
    bg_rgb = (15, 23, 42)
    panel_rgb = (30, 41, 59)
    for token_name in AA_SEMANTIC_VARS:
        rgb = brand_publisher._parse_hex_rgb(css_vars[token_name])
        assert rgb is not None
        assert brand_publisher.contrast_ratio(rgb, bg_rgb) >= 4.5
        assert brand_publisher.contrast_ratio(rgb, panel_rgb) >= 4.5


@pytest.mark.parametrize(
    "label,overrides",
    [
        (
            "synthetic_dark_low_contrast",
            {
                "background": "#05070B",
                "panel": "#111827",
                "primary": "#1E3A8A",
                "accent": "#374151",
                "muted": "#4B5563",
                "masthead_text": "#F9FAFB",
            },
        ),
        (
            "synthetic_light_palette",
            {
                "background": "#FFFFFF",
                "panel": "#F1F5F9",
                "primary": "#38BDF8",
                "accent": "#FBBF24",
                "muted": "#94A3B8",
                "masthead_text": "#0F172A",
            },
        ),
        (
            "synthetic_mixed_black_and_white_surfaces",
            {
                "background": "#000000",
                "panel": "#FFFFFF",
                "primary": "#2563EB",
                "accent": "#DC2626",
                "muted": "#9CA3AF",
                "masthead_text": "#767676",
            },
        ),
        (
            "synthetic_shorthand_hex",
            {
                "background": "#111",
                "panel": "#222",
                "primary": "#345",
                "accent": "#543",
                "muted": "#666",
                "masthead_text": "#fff",
            },
        ),
    ],
)
def test_synthetic_palettes_emit_aa_safe_tokens(
    label: str,
    overrides: dict[str, str],
) -> None:
    brand = _make_brand(**overrides)
    css = brand_publisher.render_tenant_brand_css(label.replace("_", "-"), brand)
    css_vars = _extract_css_vars(css)
    bg_rgb = brand_publisher._parse_hex_rgb(brand["background"])
    panel_rgb = brand_publisher._parse_hex_rgb(brand["panel"])
    assert bg_rgb is not None and panel_rgb is not None
    for token_name in AA_SEMANTIC_VARS:
        rgb = brand_publisher._parse_hex_rgb(css_vars[token_name])
        assert rgb is not None, f"{label}: invalid {token_name}"
        assert brand_publisher.contrast_ratio(rgb, bg_rgb) >= 4.5
        assert brand_publisher.contrast_ratio(rgb, panel_rgb) >= 4.5


def test_malformed_hex_inputs_in_brand_dict_never_crash() -> None:
    brand = _make_brand(
        primary="not-a-color",
        accent="",
        muted="#ZZZZZZ",
        background="invalid-bg",
        panel="invalid-panel",
        masthead_text="also-invalid",
    )
    css = brand_publisher.render_tenant_brand_css("malformed-palette", brand)
    css_vars = _extract_css_vars(css)
    for token_name in AA_SEMANTIC_VARS:
        rgb = brand_publisher._parse_hex_rgb(css_vars[token_name])
        assert rgb is not None
        assert brand_publisher.contrast_ratio(rgb, (15, 23, 42)) >= 4.5
        assert brand_publisher.contrast_ratio(rgb, (30, 41, 59)) >= 4.5


# ---------------------------------------------------------------------------
# 3. Zola templates & site.css a11y, focus-visible, skip link, and zero-JS
# ---------------------------------------------------------------------------


def test_base_and_page_templates_include_skip_link_main_target_and_aria_hidden_breadcrumb() -> None:
    base_html = BASE_HTML_PATH.read_text(encoding="utf-8")
    page_html = PAGE_HTML_PATH.read_text(encoding="utf-8")

    # Skip link must be the first focusable child of <body>, before <header>
    body_match = re.search(r"<body[^>]*>(.*?)</body>", base_html, re.DOTALL)
    assert body_match is not None
    body_inner = body_match.group(1)
    skip_link = '<a class="fd-skip-link" href="#main-content">Skip to main content</a>'
    assert skip_link in body_inner
    assert body_inner.index(skip_link) < body_inner.index("<header")

    # <main> must carry id="main-content" and tabindex="-1"
    main_match = re.search(r"<main\b([^>]*)>", base_html)
    assert main_match is not None
    main_attrs = main_match.group(1)
    assert 'id="main-content"' in main_attrs
    assert 'tabindex="-1"' in main_attrs

    # Decorative breadcrumb arrow must be wrapped in aria-hidden="true"
    assert '<span aria-hidden="true">&larr;</span>' in page_html

    # Strictly zero JS and zero parent-brand leaks
    for path, content in ((BASE_HTML_PATH, base_html), (PAGE_HTML_PATH, page_html)):
        lowered = content.lower()
        assert "<script" not in lowered, f"Forbidden <script> in {path}"
        assert "javascript:" not in lowered, f"Forbidden javascript: URI in {path}"
        assert not re.search(r"\bon[a-z]+\s*=", lowered), f"Forbidden inline event handler in {path}"
        assert not branding.contains_parent_brand(content), f"Parent brand leaked in {path}"


def test_site_css_binds_semantic_aa_tokens_skip_link_and_two_color_focus_visible() -> None:
    site_css = SITE_CSS_PATH.read_text(encoding="utf-8")

    # Semantic AA-safe tokens are bound for text, headings, badges, metadata, and links
    for expected_binding in (
        "var(--fd-brand-muted-text,",
        "var(--fd-brand-link-text,",
        "var(--fd-brand-accent-text,",
        "var(--fd-focus-ring,",
    ):
        assert expected_binding in site_css, f"Missing {expected_binding} in site.css"

    # Decorative borders and surfaces retain raw brand tokens
    assert "border: 1px solid var(--fd-brand-primary," in site_css
    assert "border-top: 3px solid var(--fd-brand-accent," in site_css
    assert "border-bottom: 2px solid var(--fd-brand-rule," in site_css

    # Skip link visually hidden + revealed on :focus and :focus-visible
    assert ".fd-skip-link {" in site_css
    assert ".fd-skip-link:focus," in site_css
    assert ".fd-skip-link:focus-visible {" in site_css

    # Shared two-color :focus-visible indicator for all interactive links
    for selector in (
        ".fd-brand-name:focus-visible",
        ".fd-card-title a:focus-visible",
        ".fd-breadcrumb a:focus-visible",
        ".fd-prose a:focus-visible",
        ".fd-skip-link:focus-visible",
    ):
        assert selector in site_css, f"Missing :focus-visible selector {selector}"

    focus_block = re.search(
        r"\.fd-brand-name:focus-visible[\s\S]*?\{([^}]*)\}",
        site_css,
    )
    assert focus_block is not None
    focus_rules = focus_block.group(1)
    assert "outline:" in focus_rules
    assert "var(--fd-focus-ring" in focus_rules
    assert "outline-offset:" in focus_rules
    assert "box-shadow:" in focus_rules

    # Zero JS and zero parent-brand leaks
    assert "<script" not in site_css.lower()
    assert "javascript:" not in site_css.lower()
    assert not branding.contains_parent_brand(site_css)


def test_stage_and_validate_compiled_site_passes_with_a11y_markup(tmp_path: Path) -> None:
    stage_dir = tmp_path / "stage"
    info = zola_runner.stage_zola_project(
        str(stage_dir),
        "FieldIT-WhiteLabel",
        white_label=True,
        site_title="Quarterly Network Audit",
        index_body="Deliverable summary with [reference link](https://example.com).",
    )
    assert info["white_label"] is True

    staged_brand_css = (stage_dir / "static" / "brand.css").read_text(encoding="utf-8")
    css_vars = _extract_css_vars(staged_brand_css)
    for token_name in AA_SEMANTIC_VARS:
        assert token_name in css_vars

    # Simulate compiled site output using the updated templates + CSS and verify validator passes
    out_dir = tmp_path / "public"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "brand.css").write_text(staged_brand_css, encoding="utf-8")
    (out_dir / "site.css").write_text(SITE_CSS_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    (out_dir / "index.html").write_text(
        "<!DOCTYPE html><html lang='en'><head>"
        "<link rel='stylesheet' href='brand.css' />"
        "<link rel='stylesheet' href='site.css' /></head>"
        "<body class='fd-zola-body'>"
        "<a class='fd-skip-link' href='#main-content'>Skip to main content</a>"
        "<header class='fd-masthead'><a class='fd-brand-name' href='/'>IT Field Services</a></header>"
        "<main id='main-content' tabindex='-1' class='fd-container fd-main'>"
        "<nav class='fd-breadcrumb'><a href='/'><span aria-hidden='true'>&larr;</span> Back</a></nav>"
        "<h1>Quarterly Network Audit</h1>"
        "</main></body></html>",
        encoding="utf-8",
    )

    violations = zola_runner.validate_compiled_site(str(out_dir), white_label=True)
    assert violations == []
