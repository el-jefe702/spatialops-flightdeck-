"""Unit & DOM tests for Dark Engineering Minimalism visual tokens, purposeful micro-animations, and reduced-motion accessibility."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
POLISH_CSS = ASSETS_DIR / "flightdeck-polish.css"
INDEX_HTML = DASHBOARD_DIR / "index.html"
PIPELINE_HTML = DASHBOARD_DIR / "pipeline.html"
LEGACY_RAIL_DIR = DASHBOARD_DIR / "spatialops_flight_deck"
STAGE_HTML_FILES = sorted(DASHBOARD_DIR.glob("stage_*/code.html"))
CORE_JS = ASSETS_DIR / "flightdeck-core.js"
SHELL_JS = ASSETS_DIR / "flightdeck-shell.js"
ACTIONS_JS = ASSETS_DIR / "flightdeck-actions.js"


class _LaunchpadParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.kbds: list[str] = []
        self._in_kbd = False
        self._kbd_buf: list[str] = []
        self.classes: set[str] = set()
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if "class" in attr_map:
            self.classes.update(attr_map["class"].split())
        if "id" in attr_map:
            self.ids.add(attr_map["id"])
        if tag.lower() == "kbd":
            self._in_kbd = True
            self._kbd_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_kbd:
            self._kbd_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "kbd" and self._in_kbd:
            self.kbds.append("".join(self._kbd_buf).strip())
            self._in_kbd = False


def test_polish_css_defines_flat_precision_tokens_and_removes_neon_pulses() -> None:
    css = POLISH_CSS.read_text(encoding="utf-8")

    # Required flat precision surface, border, radius, and accent tokens (with --fd-brand-* overrides and dark palette fallbacks)
    for token in (
        "--fd-bg-canvas: var(--fd-brand-bg, #0B0A10);",
        "--fd-bg-panel: var(--fd-brand-panel, #0F172A);",
        "--fd-border-hairline: var(--fd-brand-border, #1E293B);",
        "--fd-accent-cyan: var(--fd-brand-primary, #00F2FF);",
        "--fd-accent-magenta: var(--fd-brand-accent, #D030F0);",
        "--fd-accent-ice: #7DD3FC;",
        "--fd-radius-panel: 8px;",
    ):
        assert token in css, f"Missing expected design token in flightdeck-polish.css: {token}"

    # Noisy infinite neon pulses/spins and drop-shadow glows must be removed
    for forbidden in (
        "fd-card-cyan-pulse",
        "fd-card-brake-pulse",
        "fd-compass-spin",
        "fd-hud-pulse",
        "fd-beacon-ping",
        "fd-flow-dash",
        "drop-shadow(",
        "radial-gradient(",
    ):
        assert forbidden not in css, f"Noisy/glow rule should be removed from flightdeck-polish.css: {forbidden}"

    # Flat surfaces must not carry heavy drop shadows
    assert "box-shadow: none;" in css
    assert "border-top: 2px solid var(--fd-accent-cyan);" in css
    assert "border-top: 2px solid var(--fd-accent-magenta);" in css
    assert "border-left: 2px solid var(--fd-accent-cyan);" in css


def test_polish_css_defines_purposeful_gpu_animations_and_micro_feedback() -> None:
    css = POLISH_CSS.read_text(encoding="utf-8")

    # Keyframes for staggered reveals, view transitions, toasts, popovers, drawers
    for kf in (
        "@keyframes fd-reveal-up",
        "@keyframes fd-view-enter",
        "@keyframes fd-toast-in",
        "@keyframes fd-popover-in",
        "@keyframes fd-drawer-in",
        "@keyframes fd-backdrop-in",
    ):
        assert kf in css, f"Missing purposeful keyframe {kf}"

    # Staggered delays (60ms Launchpad cards, 40ms Pipeline Rail cards)
    assert "calc(var(--fd-stagger-index, 0) * 60ms)" in css
    assert "calc(var(--fd-stagger-index, 0) * 40ms)" in css

    # Interactive micro-feedback: button press, arrow nudge, progress bar, stepper underline
    assert "transform: scale(0.985);" in css
    assert "transform: translateX(3px);" in css
    assert "--fd-duration-progress: 300ms;" in css
    assert "cubic-bezier(0.16, 1, 0.3, 1)" in css
    assert ".fd-step-pill::after" in css
    assert "transform: scaleX(1);" in css


def test_polish_css_enforces_prefers_reduced_motion_and_focus_visible() -> None:
    css = POLISH_CSS.read_text(encoding="utf-8")

    # High-visibility WCAG 2.2 AA focus-visible outline preserved
    assert "outline: 2px solid var(--fd-accent-cyan) !important;" in css

    # Strict prefers-reduced-motion block disabling animations & transforms
    rm_match = re.search(r"@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{(.+)\}\s*$", css, re.DOTALL)
    assert rm_match is not None, "Missing @media (prefers-reduced-motion: reduce) block"
    rm_block = rm_match.group(1)

    assert "animation: none !important;" in rm_block
    assert "transform: none !important;" in rm_block
    assert "transition-property: opacity !important;" in rm_block
    for cls in (".fd-reveal-hero", ".fd-reveal-card", ".fd-rail-card-reveal", ".fd-toast", ".fd-portfolio-drawer"):
        assert cls in rm_block, f"{cls} must be covered inside prefers-reduced-motion: reduce"


def test_launchpad_html_uses_flat_precision_tokens_and_keycap_hints() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    parser = _LaunchpadParser()
    parser.feed(html)

    # Noisy glows, scanline bar, and counter-rotating reticles removed
    for forbidden in (
        "fd-scanline-bar",
        "fd-reticle-outer",
        "fd-reticle-inner",
        "fd-landing-compass",
        "radial-gradient(",
        "drop-shadow-[",
    ):
        assert forbidden not in html, f"Legacy glow/noise class or style still present in index.html: {forbidden}"

    # Required flat precision classes & staggered reveal classes present
    for cls in (
        "schematic-grid",
        "fd-reveal-hero",
        "fd-panel",
        "fd-accent-top-cyan",
        "fd-accent-top-magenta",
        "fd-corner-ticks",
        "fd-corner-ticks-cyan",
        "fd-corner-ticks-magenta",
        "fd-reveal-card",
        "fd-input",
        "fd-btn-primary",
        "fd-btn-secondary",
        "fd-arrow-icon",
        "fd-kbd",
    ):
        assert cls in parser.classes, f"Expected class {cls} in index.html"

    # Footer keycap hints
    assert "[ALT+N]" in parser.kbds
    assert "Ctrl/Cmd+Enter" in parser.kbds


def test_rail_html_and_js_hooks_use_flat_toasts_stepper_and_staggered_reveals() -> None:
    index_html = INDEX_HTML.read_text(encoding="utf-8")
    assert "linear-gradient(180deg, #111C33" not in index_html
    pipeline_html = PIPELINE_HTML.read_text(encoding="utf-8")
    assert "linear-gradient(180deg, #111C33" not in pipeline_html
    assert "fd-rail-progress-bar" in pipeline_html
    assert "fd-progress-track" in pipeline_html
    assert "fd-progress-fill" in pipeline_html
    assert "fd-btn-primary" in pipeline_html
    assert "fd-btn-secondary" in pipeline_html

    core_js = CORE_JS.read_text(encoding="utf-8")
    assert "fd-toast" in core_js
    assert "fd-toast--leaving" in core_js
    assert "shadow-lg" not in core_js
    assert "shadow-2xl" not in core_js

    actions_js = ACTIONS_JS.read_text(encoding="utf-8")
    assert "shadow-2xl" not in actions_js

    shell_js = SHELL_JS.read_text(encoding="utf-8")
    assert "fd-rail-card-reveal" in shell_js
    assert "--fd-stagger-index" in shell_js
    assert "is-active" in shell_js
    assert "aria-current" in shell_js
    assert "fd-popover-panel" in shell_js
    assert "shadow-xl" not in shell_js


def test_legacy_dashboard_removed_and_all_stage_views_polished() -> None:
    # Legacy separate dashboard directory and page must be removed
    assert not LEGACY_RAIL_DIR.exists(), "Legacy spatialops_flight_deck directory must be removed"
    assert len(STAGE_HTML_FILES) == 7, f"Expected 7 active stage views, found {len(STAGE_HTML_FILES)}"

    # Dedicated Launchpad (index.html) and Pipeline Rail (pipeline.html) must each have unique DOM IDs
    index_html = INDEX_HTML.read_text(encoding="utf-8")
    ids = re.findall(r'(?<=\s)id="([^"]+)"', index_html)
    assert len(ids) == len(set(ids)), "Launchpad index.html must not contain duplicate DOM IDs"
    assert 'id="launchpad-deck"' in index_html
    assert 'id="pipeline-rail"' not in index_html

    pipeline_html = PIPELINE_HTML.read_text(encoding="utf-8")
    pipeline_ids = re.findall(r'(?<=\s)id="([^"]+)"', pipeline_html)
    assert len(pipeline_ids) == len(set(pipeline_ids)), "pipeline.html must not contain duplicate DOM IDs"
    assert 'id="pipeline-rail"' in pipeline_html

    # Zero stale references to /spatialops_flight_deck/code.html across dashboard assets & HTML
    checked_files = [
        INDEX_HTML,
        PIPELINE_HTML,
        *STAGE_HTML_FILES,
        DASHBOARD_DIR / "site.webmanifest",
        POLISH_CSS,
        *sorted(ASSETS_DIR.glob("flightdeck-*.js")),
    ]
    for path in checked_files:
        text = path.read_text(encoding="utf-8")
        assert "/spatialops_flight_deck/code.html" not in text, (
            f"Stale legacy dashboard reference found in {path.relative_to(REPO_ROOT)}"
        )

    # All 7 stage views inherit flat Dark Engineering Minimalism tokens (no inline gradient or neon skip glow)
    for stage_html in STAGE_HTML_FILES:
        rel = stage_html.relative_to(REPO_ROOT)
        text = stage_html.read_text(encoding="utf-8")
        assert "linear-gradient(180deg, #111C33" not in text, f"{rel} still contains legacy gradient override"
        assert "focus:shadow-[0_0_20px_rgba(0,242,255,0.55)]" not in text, f"{rel} still contains neon focus glow"
        assert "/pipeline.html" in text, f"{rel} must link back to dedicated /pipeline.html"

    # Shared polish CSS must not contain legacy onboarding gradient or low-contrast placeholder #64748B
    css = POLISH_CSS.read_text(encoding="utf-8")
    assert "rgba(17, 28, 51, 0.9)" not in css
    assert "box-shadow: 0 0 0 1px rgba(0, 242, 255, 0.35);" not in css
    assert "color: #64748B;" not in css
