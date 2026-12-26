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


def test_dockerfile_and_release_workflow_ship_shared_security_headers_snippet() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY nginx-security-headers.conf /etc/nginx/snippets/security-headers.conf" in dockerfile

    release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "nginx-security-headers.conf" in release_yml


def test_nginx_conf_includes_shared_security_headers_in_server_and_every_location() -> None:
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")

    # Server block (outside location blocks) includes the shared snippet as fallback
    server_only = re.sub(r"location\s+[^{]+\{[^}]*\}", "", nginx, flags=re.DOTALL)
    assert INCLUDE_DIRECTIVE in server_only

    # Every location block includes the shared snippet so add_header Cache-Control cannot shadow it
    location_matches = re.findall(r"(location\s+[^{]+)\{([^}]*)\}", nginx, flags=re.DOTALL)
    assert len(location_matches) >= 8
    for loc_header, loc_body in location_matches:
        assert INCLUDE_DIRECTIVE in loc_body, f"{loc_header.strip()} is missing {INCLUDE_DIRECTIVE}"

    # Existing Cache-Control rules remain intact
    assert 'add_header Cache-Control "no-cache, no-store, must-revalidate";' in nginx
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
