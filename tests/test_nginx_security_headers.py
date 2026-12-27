"""Regression tests for shared Nginx security headers snippet and RSI hardening helper."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import recursive_self_improve as rsi  # noqa: E402

INCLUDE_DIRECTIVE = "include /etc/nginx/snippets/security-headers.conf;"
HTML_INCLUDE_DIRECTIVE = "include /etc/nginx/snippets/security-headers-html.conf;"
HTML_LOCATION_KEYS = {"= /", "= /tma", r"~* \.(?:html)$", "/"}


def test_shared_security_headers_snippet_defines_all_headers_with_always() -> None:
    snippet_path = REPO_ROOT / "nginx-security-headers.conf"
    assert snippet_path.is_file(), "nginx-security-headers.conf must exist at repo root"
    text = snippet_path.read_text(encoding="utf-8")

    assert 'add_header X-Content-Type-Options "nosniff" always;' in text
    assert 'add_header Referrer-Policy "strict-origin-when-cross-origin" always;' in text
    assert 'add_header X-Frame-Options "SAMEORIGIN" always;' in text
    csp_match = re.search(r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', text)
    assert csp_match is not None, "Shared snippet must define Content-Security-Policy with always"
    csp = csp_match.group(1)
    assert "default-src 'self'" in csp
    assert "style-src 'self' 'unsafe-inline'" in csp
    assert "frame-ancestors 'self'" in csp
    assert "object-src 'none'" in csp

    html_snippet_path = REPO_ROOT / "nginx-security-headers-html.conf"
    assert html_snippet_path.is_file(), "nginx-security-headers-html.conf must exist at repo root"
    html_text = html_snippet_path.read_text(encoding="utf-8")
    assert 'add_header X-Content-Type-Options "nosniff" always;' in html_text
    assert 'add_header Referrer-Policy "strict-origin-when-cross-origin" always;' in html_text
    assert "X-Frame-Options" not in html_text
    html_csp_match = re.search(r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', html_text)
    assert html_csp_match is not None, "HTML shared snippet must define Content-Security-Policy with always"
    html_csp = html_csp_match.group(1)
    assert "frame-ancestors 'self' https://web.telegram.org https://*.web.telegram.org https://t.me https://webk.telegram.org https://webz.telegram.org tg:" in html_csp
    assert "object-src 'none'" in html_csp


def test_dockerfile_and_release_workflow_ship_shared_security_headers_snippet() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY nginx-security-headers.conf /etc/nginx/snippets/security-headers.conf" in dockerfile
    assert "COPY nginx-security-headers-html.conf /etc/nginx/snippets/security-headers-html.conf" in dockerfile

    release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "nginx-security-headers.conf" in release_yml
    assert "nginx-security-headers-html.conf" in release_yml


def _extract_server_blocks(nginx_text: str) -> list[str]:
    blocks: list[str] = []
    idx = 0
    while True:
        start = nginx_text.find("server {", idx)
        if start == -1:
            break
        depth = 0
        for pos in range(start, len(nginx_text)):
            ch = nginx_text[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(nginx_text[start : pos + 1])
                    idx = pos + 1
                    break
        else:
            raise AssertionError("Unclosed server {} block in nginx.conf")
    return blocks


def test_nginx_conf_includes_shared_security_headers_in_server_and_every_location() -> None:
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    server_blocks = _extract_server_blocks(nginx)
    assert server_blocks, "Expected at least one server {} block in nginx.conf"

    primary_server = server_blocks[0]
    # Primary server block (outside location blocks) includes the HTML shared snippet as fallback
    primary_server_only = re.sub(r"location\s+[^{]+\{[^}]*\}", "", primary_server, flags=re.DOTALL)
    assert HTML_INCLUDE_DIRECTIVE in primary_server_only

    # Every location block in the primary server includes the appropriate shared snippet so add_header Cache-Control cannot shadow it
    primary_locations = re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", primary_server, flags=re.DOTALL)
    assert len(primary_locations) >= 8
    for raw_loc, loc_body in primary_locations:
        loc = " ".join(raw_loc.split())
        expected_include = HTML_INCLUDE_DIRECTIVE if loc in HTML_LOCATION_KEYS else INCLUDE_DIRECTIVE
        assert expected_include in loc_body, f"primary location {loc} is missing {expected_include}"

    # Additional server blocks (e.g. *.fieldit.app tenant portal) allow Telegram framing on HTML routes and keep strict headers on non-HTML routes
    tenant_html_locations = {"= /", "= /index.html", "= /tma", "= /portal/code.html", r"~* \.(?:html)$", "/"}
    for extra_server in server_blocks[1:]:
        extra_server_only = re.sub(r"location\s+[^{]+\{[^}]*\}", "", extra_server, flags=re.DOTALL)
        assert HTML_INCLUDE_DIRECTIVE in extra_server_only
        assert "if (!-f /usr/share/nginx/tenants/$tenant_slug/brand.css)" in extra_server_only
        extra_locations = re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", extra_server, flags=re.DOTALL)
        loc_map = {" ".join(raw_loc.split()): loc_body for raw_loc, loc_body in extra_locations}
        for loc, loc_body in loc_map.items():
            expected_include = HTML_INCLUDE_DIRECTIVE if loc in tenant_html_locations else INCLUDE_DIRECTIVE
            assert expected_include in loc_body, f"tenant location {loc} is missing {expected_include}"
        assert "/api/" in loc_map
        assert "proxy_set_header X-Telegram-Init-Data $http_x_telegram_init_data;" in loc_map["/api/"]

    # Existing Cache-Control rules remain intact (HTML & /sw.js use ETag no-cache for SW precaching; /api/ keeps no-store)
    assert 'add_header Cache-Control "no-store";' in nginx
    assert 'add_header Cache-Control "public, max-age=31536000, immutable";' in nginx
    assert 'add_header Cache-Control "public, max-age=86400";' in nginx
    assert 'add_header Cache-Control "no-cache";' in nginx


def test_rsi_detects_shadowed_location_headers_and_injects_shared_include(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 1. Current repo config passes evaluate_fitness and mutation_harden_nginx_delivery is idempotent
    fitness_ok = rsi.evaluate_fitness()
    assert fitness_ok["breakdown"]["delivery_hardening"] == 15.0
    assert not any(f["id"] == "NGINX_SEC_HEADERS" for f in fitness_ok["findings"])
    changed, msg = rsi.mutation_harden_nginx_delivery()
    assert changed is False
    assert msg == ""

    # 2. Legacy nginx.conf with server-only headers shadowed by location add_header Cache-Control
    legacy_nginx = tmp_path / "nginx.conf"
    legacy_snippet = tmp_path / "nginx-security-headers.conf"
    legacy_nginx.write_text(
        """server {
    listen 8080;
    absolute_redirect off;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "strict-origin-when-cross-origin" always;
    add_header X-Frame-Options "SAMEORIGIN" always;

    gzip on;

    location = / {
        add_header Cache-Control "no-cache, no-store, must-revalidate";
        try_files /index.html =404;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:8081/api/;
        add_header Cache-Control "no-store";
    }
}
""",
        encoding="utf-8",
    )

    monkeypatch.setattr(rsi, "NGINX_CONF", str(legacy_nginx))
    monkeypatch.setenv("FLIGHTDECK_NGINX_SECURITY_HEADERS", str(legacy_snippet))

    # Before mutation: evaluate_fitness detects shadowed location security headers
    before = rsi.evaluate_fitness()
    assert before["breakdown"]["delivery_hardening"] == 10.0
    assert any(f["id"] == "NGINX_SEC_HEADERS" for f in before["findings"])

    # Mutation creates the shared snippet and injects the include into server and all locations
    did_change, summary = rsi.mutation_harden_nginx_delivery()
    assert did_change is True
    assert "shared HTTP security headers include" in summary
    assert legacy_snippet.is_file()

    updated = legacy_nginx.read_text(encoding="utf-8")
    assert updated.count(INCLUDE_DIRECTIVE) == 3  # server + 2 location blocks

    # After mutation: evaluate_fitness scores 15.0/15.0 and a second run is idempotent
    after = rsi.evaluate_fitness()
    assert after["breakdown"]["delivery_hardening"] == 15.0
    assert not any(f["id"] == "NGINX_SEC_HEADERS" for f in after["findings"])

    did_change_again, _ = rsi.mutation_harden_nginx_delivery()
    assert did_change_again is False
