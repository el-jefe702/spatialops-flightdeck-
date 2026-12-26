"""Regression tests for shared branding, TMA, auth, and Nginx parity across all 9 FlightDeck pages."""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
STAGE_HTML_FILES = sorted(DASHBOARD_DIR.glob("stage_*/code.html"))


def test_all_seven_stage_pages_wire_brand_css_hydration_slots_and_classification_id() -> None:
    assert len(STAGE_HTML_FILES) == 7

    for page in STAGE_HTML_FILES:
        rel = page.relative_to(REPO_ROOT)
        html = page.read_text(encoding="utf-8")

        assert 'href="/brand.css"' in html, f"{rel} missing /brand.css stylesheet"
        assert "/assets/flightdeck-branding.js" in html, f"{rel} missing flightdeck-branding.js script"
        assert 'data-brand-slot="topbar-emblem"' in html, f"{rel} missing topbar-emblem brand slot"
        assert 'data-brand-slot="topbar-title"' in html, f"{rel} missing topbar-title brand slot"
        assert 'data-brand-slot="topbar-subtitle"' in html, f"{rel} missing topbar-subtitle brand slot"
        assert 'id="classification-toggle"' in html, f"{rel} missing explicit id='classification-toggle'"
        assert "data-tma-primary-action=" in html, f"{rel} missing declarative data-tma-primary-action"


def test_branding_studio_html_loads_tma_brand_css_and_core_auth() -> None:
    html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    assert "viewport-fit=cover" in html
    assert 'href="/brand.css"' in html
    assert '<script src="/assets/vendor/telegram-web-app.js"></script>' in html
    assert '<script src="/assets/flightdeck-tma.js" defer></script>' in html
    assert '<script src="/assets/flightdeck-core.js' in html
    assert 'data-tma-primary-action="Save Brand Kit"' in html

    # flightdeck-core.js must load before flightdeck-branding-ui.js so apiFetch is defined
    assert html.index("/assets/flightdeck-core.js") < html.index("/assets/flightdeck-branding-ui.js")


def test_branding_ui_uses_api_fetch_for_all_tenant_and_branding_requests() -> None:
    js = (ASSETS_DIR / "flightdeck-branding-ui.js").read_text(encoding="utf-8")

    # Zero raw fetch() calls should remain in flightdeck-branding-ui.js
    raw_fetch_calls = re.findall(r"(?<![A-Za-z0-9_])fetch\s*\(", js)
    assert raw_fetch_calls == [], f"Found raw fetch() calls in flightdeck-branding-ui.js: {raw_fetch_calls}"

    # All 7 endpoints must go through apiFetch()
    for endpoint in (
        "apiFetch('/api/tenants/preview'",
        "apiFetch('/api/tenants/' + encodeURIComponent(payload.slug) + '/brand'",
        "apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/assets'",
        "apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/brand/export'",
        "apiFetch('/api/tenants')",
        "apiFetch('/api/tenants/' + encodeURIComponent(slug) + '/brand')",
        "apiFetch('/api/branding/presets')",
    ):
        assert endpoint in js, f"Missing apiFetch call for {endpoint}"


def test_brand_css_avoids_circular_var_references() -> None:
    brand_css = (DASHBOARD_DIR / "brand.css").read_text(encoding="utf-8")
    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")

    # brand.css must define concrete default hex values so flightdeck-polish.css can safely consume var(--fd-brand-*)
    assert "var(--fd-bg-canvas" not in brand_css
    assert "var(--fd-accent-cyan" not in brand_css
    assert "--fd-brand-bg: #0B0A10;" in brand_css
    assert "--fd-brand-primary: #00F2FF;" in brand_css

    # flightdeck-polish.css consumes --fd-brand-* tokens with default dark palette fallbacks
    for decl in (
        "--fd-bg-canvas: var(--fd-brand-bg, #0B0A10);",
        "--fd-bg-panel: var(--fd-brand-panel, #0F172A);",
        "--fd-border-hairline: var(--fd-brand-border, #1E293B);",
        "--fd-accent-cyan: var(--fd-brand-primary, #00F2FF);",
        "--fd-accent-magenta: var(--fd-brand-accent, #D030F0);",
        "--fd-text-primary: var(--fd-brand-masthead-text, var(--fd-brand-text, #F8FAFC));",
        "--fd-text-muted: var(--fd-brand-muted, #94A3B8);",
    ):
        assert decl in polish_css, f"Missing expected brand token binding in flightdeck-polish.css: {decl}"
