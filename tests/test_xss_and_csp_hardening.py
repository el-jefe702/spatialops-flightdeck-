"""Regression tests for stored-XSS innerHTML removal, escapeHtml hardening, and CSP headers."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"


def _extract_function_body(source: str, func_name: str) -> str:
    match = re.search(rf"function\s+{re.escape(func_name)}\s*\([^)]*\)\s*\{{", source)
    assert match is not None, f"Function {func_name!r} not found"
    start = match.start()
    depth = 0
    for idx in range(match.end() - 1, len(source)):
        ch = source[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : idx + 1]
    raise AssertionError(f"Unbalanced braces while parsing {func_name!r}")


def test_render_rsi_uses_dom_nodes_and_text_content() -> None:
    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    body = _extract_function_body(stages_js, "renderRSI")

    assert "grid.innerHTML" not in body
    assert "document.createElement('div')" in body
    assert "document.createElement('span')" in body
    assert "keySpan.textContent" in body
    assert "valSpan.textContent" in body
    assert "grid.appendChild(card)" in body


def test_escape_html_escapes_all_five_html_special_chars() -> None:
    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    body = _extract_function_body(stages_js, "escapeHtml")

    assert ".replace(/&/g, '&amp;')" in body
    assert ".replace(/</g, '&lt;')" in body
    assert ".replace(/>/g, '&gt;')" in body
    assert ".replace(/\"/g, '&quot;')" in body
    assert ".replace(/'/g, '&#39;')" in body

    node_bin = shutil.which("node")
    if node_bin:
        script = (
            body
            + "\nconst out = escapeHtml(\"a&b<c>d\\\"e'f\");\n"
            + "if (out !== 'a&amp;b&lt;c&gt;d&quot;e&#39;f') { console.error(out); process.exit(1); }\n"
        )
        res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"escapeHtml JS check failed: {res.stderr or res.stdout}"


def test_wire_matter_switcher_and_stage00_badge_use_text_content() -> None:
    actions_js = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    switcher_body = _extract_function_body(actions_js, "wireMatterSwitcher")
    assert "row.innerHTML" not in switcher_body
    assert "titleEl.textContent" in switcher_body
    assert "subEl.textContent" in switcher_body
    assert "badgeEl.textContent" in switcher_body

    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    stage00_body = _extract_function_body(shell_js, "mountStage00LiveIntake")
    assert "s.nickname" not in stage00_body.split("nickBadge.textContent")[0]
    assert "nickBadge.textContent" in stage00_body


def test_nginx_csp_headers_enforced_on_html_locations() -> None:
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    html_csp_lines = re.findall(
        r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', nginx
    )
    assert len(html_csp_lines) >= 4
    html_policies = [p for p in html_csp_lines if "base-uri 'self'" in p]
    assert len(html_policies) >= 4, "Expected server, /, *.html, and fallback / CSP policies"
    for policy in html_policies:
        assert "default-src 'self'" in policy
        assert "object-src 'none'" in policy
        assert "base-uri 'self'" in policy
