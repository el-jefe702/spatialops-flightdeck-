"""Regression tests for shared Nginx security headers snippet and RSI hardening helper."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import recursive_self_improve as rsi  # noqa: E402

INCLUDE_DIRECTIVE = "include /etc/nginx/snippets/security-headers.conf;"
HTML_INCLUDE_DIRECTIVE = "include /etc/nginx/snippets/security-headers-html.conf;"
PROXY_HEADERS_INCLUDE_DIRECTIVE = "include /etc/nginx/snippets/proxy-api-headers.conf;"
HTML_LOCATION_KEYS = {"= /", "= /tma", r"~* \.(?:html)$", "/"}


def _expand_proxy_headers_snippet(nginx_text: str) -> str:
    proxy_snippet = (REPO_ROOT / "nginx-proxy-headers.conf").read_text(encoding="utf-8")
    return nginx_text.replace(PROXY_HEADERS_INCLUDE_DIRECTIVE, proxy_snippet)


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
    assert "default-src 'self'" in html_csp
    assert "frame-src 'self' blob:" in html_csp
    assert "frame-ancestors 'self' https://web.telegram.org https://*.web.telegram.org https://t.me https://webk.telegram.org https://webz.telegram.org tg:" in html_csp
    assert "object-src 'none'" in html_csp


def test_dockerfile_and_release_workflow_ship_shared_security_headers_snippet() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY nginx-security-headers.conf /etc/nginx/snippets/security-headers.conf" in dockerfile
    assert "COPY nginx-security-headers-html.conf /etc/nginx/snippets/security-headers-html.conf" in dockerfile
    assert "COPY nginx-proxy-headers.conf /etc/nginx/snippets/proxy-api-headers.conf" in dockerfile

    release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "nginx-security-headers.conf" in release_yml
    assert "nginx-security-headers-html.conf" in release_yml
    assert "nginx-proxy-headers.conf" in release_yml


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


def _extract_location_blocks(server_block: str) -> list[tuple[str, str]]:
    """Extract (normalized_location, full_body) pairs using brace-balanced scanning."""
    locations: list[tuple[str, str]] = []
    idx = 0
    pattern = re.compile(r"location\s+([^{]+?)\s*\{")
    while True:
        match = pattern.search(server_block, idx)
        if not match:
            break
        loc = " ".join(match.group(1).split())
        brace_start = match.end() - 1
        depth = 0
        for pos in range(brace_start, len(server_block)):
            ch = server_block[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    locations.append((loc, server_block[brace_start + 1 : pos]))
                    idx = pos + 1
                    break
        else:
            raise AssertionError(f"Unclosed location {loc!r} block in nginx.conf")
    return locations


def _strip_location_blocks(server_block: str) -> str:
    """Return server block text with all brace-balanced location {} blocks removed."""
    out: list[str] = []
    idx = 0
    pattern = re.compile(r"location\s+[^{]+?\{")
    while True:
        match = pattern.search(server_block, idx)
        if not match:
            out.append(server_block[idx:])
            break
        out.append(server_block[idx : match.start()])
        brace_start = match.end() - 1
        depth = 0
        for pos in range(brace_start, len(server_block)):
            ch = server_block[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    idx = pos + 1
                    break
        else:
            raise AssertionError("Unclosed location {} block in nginx.conf")
    return "".join(out)


def test_nginx_conf_includes_shared_security_headers_in_server_and_every_location() -> None:
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    server_blocks = _extract_server_blocks(nginx)
    assert server_blocks, "Expected at least one server {} block in nginx.conf"

    primary_server = server_blocks[0]
    # Primary server block (outside location blocks) includes the HTML shared snippet as fallback
    primary_server_only = _strip_location_blocks(primary_server)
    assert HTML_INCLUDE_DIRECTIVE in primary_server_only

    # Every location block in the primary server includes the appropriate shared snippet so add_header Cache-Control cannot shadow it
    primary_locations = _extract_location_blocks(primary_server)
    assert len(primary_locations) >= 8
    for loc, loc_body in primary_locations:
        expected_include = HTML_INCLUDE_DIRECTIVE if loc in HTML_LOCATION_KEYS else INCLUDE_DIRECTIVE
        assert expected_include in loc_body, f"primary location {loc} is missing {expected_include}"

    # Additional server blocks (e.g. *.fieldit.app tenant portal) allow Telegram framing on HTML routes and keep strict headers on non-HTML routes
    brand_css_guard = "if (!-f /usr/share/nginx/tenants/$tenant_slug/brand.css)"
    tenant_html_locations = {"= /", "= /index.html", "= /tma", "= /portal/code.html", "= /site", "^~ /site/", r"~* \.(?:html)$", "/"}
    bootstrap_exempt_locations = {"/api/", "= /healthz"}
    for extra_server in server_blocks[1:]:
        extra_server_only = _strip_location_blocks(extra_server)
        assert HTML_INCLUDE_DIRECTIVE in extra_server_only
        # Server-wide brand.css guard must NOT block /api/ or /healthz bootstrap before first brand publish
        assert brand_css_guard not in extra_server_only
        loc_map = dict(_extract_location_blocks(extra_server))
        for loc, loc_body in loc_map.items():
            expected_include = HTML_INCLUDE_DIRECTIVE if loc in tenant_html_locations else INCLUDE_DIRECTIVE
            assert expected_include in loc_body, f"tenant location {loc} is missing {expected_include}"
            if loc in bootstrap_exempt_locations:
                assert brand_css_guard not in loc_body, f"tenant location {loc} must stay reachable before brand.css publish"
            elif "return 404;" not in loc_body or brand_css_guard in loc_body:
                assert brand_css_guard in loc_body and "return 404;" in loc_body, (
                    f"tenant static/HTML location {loc} must fail closed with HTTP 404 when brand.css is missing"
                )
        assert "/api/" in loc_map
        assert "= /healthz" in loc_map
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


REQUIRED_STRIPPED_PROXY_HEADERS = (
    "Cf-Access-Authenticated-User-Email",
    "X-Forwarded-User",
    "X-Auth-Request-User",
    "X-Auth-Request-Email",
    "X-Tenant-Id",
    "X-FlightDeck-Tenant-Id",
    "X-FlightDeck-Tenant",
    "X-User-Role",
)


def _extract_proxy_set_headers(loc_body: str) -> dict[str, str]:
    """Return {header_name_lower: raw_value} for every proxy_set_header directive in a location block."""
    directives: dict[str, str] = {}
    for match in re.finditer(r"proxy_set_header\s+([^\s;]+)\s+([^;]+);", loc_body):
        directives[match.group(1).strip().lower()] = match.group(2).strip()
    return directives


def _apply_nginx_stripping(client_headers: dict[str, str], loc_body: str) -> dict[str, str]:
    """Apply nginx proxy_set_header directives (notably empty-string stripping) to client headers."""
    directives = _extract_proxy_set_headers(loc_body)
    forwarded: dict[str, str] = {}
    for k, v in client_headers.items():
        lk = k.lower()
        if lk in directives:
            val = directives[lk]
            if val in ('""', "''"):
                continue
            forwarded[k] = val
        else:
            forwarded[k] = v
    return forwarded


def _make_fake_jwt(payload: dict[str, object]) -> str:
    import base64
    import json

    def _b64u(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    header_b64 = _b64u(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
    payload_b64 = _b64u(json.dumps(payload).encode("utf-8"))
    return f"{header_b64}.{payload_b64}.sig"


def test_every_nginx_proxy_pass_location_strips_all_tenant_and_identity_headers() -> None:
    proxy_snippet_path = REPO_ROOT / "nginx-proxy-headers.conf"
    assert proxy_snippet_path.is_file(), "nginx-proxy-headers.conf must exist at repo root"
    proxy_snippet_directives = _extract_proxy_set_headers(proxy_snippet_path.read_text(encoding="utf-8"))

    nginx_raw = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    raw_server_blocks = _extract_server_blocks(nginx_raw)
    assert len(raw_server_blocks) >= 2, "Expected default and wildcard server {} blocks in nginx.conf"

    proxy_locations_found = 0
    for idx, server_block in enumerate(raw_server_blocks):
        is_default_server = idx == 0
        locations = re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", server_block, flags=re.DOTALL)
        for raw_loc, raw_loc_body in locations:
            if "proxy_pass" not in raw_loc_body:
                continue
            proxy_locations_found += 1
            loc = " ".join(raw_loc.split())
            assert PROXY_HEADERS_INCLUDE_DIRECTIVE in raw_loc_body, (
                f"server[{idx}] location {loc!r} must include {PROXY_HEADERS_INCLUDE_DIRECTIVE}"
            )
            raw_directives = _extract_proxy_set_headers(raw_loc_body)
            for shared_hdr in proxy_snippet_directives:
                assert shared_hdr not in raw_directives, (
                    f"server[{idx}] location {loc!r} must not duplicate shared proxy header {shared_hdr!r} inline"
                )
            loc_body = _expand_proxy_headers_snippet(raw_loc_body)
            directives = _extract_proxy_set_headers(loc_body)
            for hdr in REQUIRED_STRIPPED_PROXY_HEADERS:
                assert directives.get(hdr.lower()) == '""', (
                    f"server[{idx}] location {loc!r} must clear {hdr} with proxy_set_header {hdr} \"\";"
                )
            if loc == "= /site.webmanifest":
                assert "authorization" not in directives, (
                    "/site.webmanifest must not forward Authorization"
                )
                assert "x-telegram-init-data" not in directives, (
                    "/site.webmanifest must not forward X-Telegram-Init-Data"
                )
            if is_default_server:
                assert directives.get("x-tenant-slug") == '""', (
                    f"default server location {loc!r} must clear X-Tenant-Slug"
                )
            else:
                assert directives.get("x-tenant-slug") == "$tenant_slug", (
                    f"wildcard server location {loc!r} must preserve proxy_set_header X-Tenant-Slug $tenant_slug;"
                )

    assert proxy_locations_found >= 3, f"Expected at least 3 proxy_pass locations, found {proxy_locations_found}"


def test_resolve_request_tenant_id_prefers_jwt_tenant_claim_over_client_headers() -> None:
    from backend import app as backend_app
    from backend import db

    jwt_top = _make_fake_jwt({"sub": "user-1", "tenant_id": "jwt-tenant"})
    headers = {
        "Cf-Access-Jwt-Assertion": jwt_top,
        "X-Tenant-Id": "spoofed-header-tenant",
        "X-FlightDeck-Tenant-Id": "spoofed-fd-tenant",
    }

    # Unscoped / None principal must ignore unverified Cf-Access-Jwt-Assertion and fall back to headers
    ok, tid, err = backend_app.resolve_request_tenant_id(headers, principal=None)
    assert ok is True
    assert tid == "spoofed-header-tenant"
    assert err == {}

    # Verified cf_access_jwt admin principal with JWT tenant claim still resolves JWT claim first
    admin_principal = backend_app.AuthPrincipal(
        user_id="admin-1",
        tenant_id="spatialops-internal",
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=db.ALL_AVENUES,
        auth_method="cf_access_jwt",
    )
    ok_admin, tid_admin, err_admin = backend_app.resolve_request_tenant_id(headers, principal=admin_principal)
    assert ok_admin is True
    assert tid_admin == "jwt-tenant"
    assert err_admin == {}

    # Custom claim tenant_id also takes precedence for verified cf_access_jwt principals
    jwt_custom = _make_fake_jwt({"sub": "user-2", "custom": {"tenant_id": "custom-jwt-tenant"}})
    ok_custom, tid_custom, err_custom = backend_app.resolve_request_tenant_id(
        {
            "Cf-Access-Jwt-Assertion": jwt_custom,
            "X-FlightDeck-Tenant-Id": "spoofed-fd-tenant",
        },
        principal=admin_principal,
    )
    assert ok_custom is True
    assert tid_custom == "custom-jwt-tenant"
    assert err_custom == {}

    # Direct/internal caller without JWT tenant claim falls back to headers
    ok_hdr, tid_hdr, err_hdr = backend_app.resolve_request_tenant_id(
        {"X-FlightDeck-Tenant-Id": "internal-caller-tenant"},
        principal=None,
    )
    assert ok_hdr is True
    assert tid_hdr == "internal-caller-tenant"
    assert err_hdr == {}


def test_nginx_stripping_blocks_tenant_spoofing_on_brand_manifest_and_tenant_resolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from backend import app as backend_app
    from backend import branding, db, routes_get

    db_path = tmp_path / "flightdeck.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setenv("FLIGHTDECK_DEFAULT_TENANT", "default")
    db.init_db()
    victim_brand = dict(branding.load_static_brand_defaults("it_whitelabel"))
    victim_brand["display_name"] = "Victim Tenant Brand"
    victim_brand["tagline"] = "Private Portal"
    db.upsert_tenant_brand("victim-tenant", victim_brand)

    nginx = _expand_proxy_headers_snippet((REPO_ROOT / "nginx.conf").read_text(encoding="utf-8"))
    server_blocks = _extract_server_blocks(nginx)
    default_locs = {
        " ".join(raw_loc.split()): body
        for raw_loc, body in re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", server_blocks[0], flags=re.DOTALL)
    }
    wildcard_locs = {
        " ".join(raw_loc.split()): body
        for raw_loc, body in re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", server_blocks[1], flags=re.DOTALL)
    }

    import io
    import json

    admin_principal = backend_app.AuthPrincipal(
        user_id="admin-1",
        tenant_id="spatialops-internal",
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=db.ALL_AVENUES,
        auth_method="loopback",
    )

    class _DummyHandler:
        def __init__(self, path: str, headers: dict[str, str]) -> None:
            self.path = path
            self.headers = headers
            self.principal = admin_principal
            self.status_code = 0
            self.json_body: dict[str, object] = {}
            self.wfile = io.BytesIO()

        def _send_json(self, code: int, payload: dict[str, object], **_kwargs: object) -> None:
            self.status_code = code
            self.json_body = payload

        def send_response(self, code: int) -> None:
            self.status_code = code

        def send_header(self, _k: str, _v: str) -> None:
            pass

        def end_headers(self) -> None:
            pass

    # 1. X-FlightDeck-Tenant on GET /api/tenant/brand (default & wildcard /api/)
    for loc_body in (default_locs["/api/"], wildcard_locs["/api/"]):
        stripped = _apply_nginx_stripping({"X-FlightDeck-Tenant": "victim-tenant"}, loc_body)
        h_brand = _DummyHandler("/api/tenant/brand", stripped)
        routes_get.handle_get(h_brand)
        assert h_brand.status_code == 200
        assert h_brand.json_body.get("tenant_id") == "default"
        assert h_brand.json_body.get("tenant_id") != "victim-tenant"

    # 2. X-FlightDeck-Tenant-Id on resolve_request_tenant_id (default & wildcard /api/)
    for loc_body in (default_locs["/api/"], wildcard_locs["/api/"]):
        stripped = _apply_nginx_stripping({"X-FlightDeck-Tenant-Id": "victim-tenant"}, loc_body)
        ok, tid, _err = backend_app.resolve_request_tenant_id(stripped, principal=admin_principal)
        assert ok is True
        assert tid == db.DEFAULT_TENANT_ID
        assert tid != "victim-tenant"

    # 3. X-Tenant-Id / X-Tenant-Slug / X-FlightDeck-Tenant on /site.webmanifest -> /api/tenant/manifest
    manifest_stripped = _apply_nginx_stripping(
        {
            "X-Tenant-Id": "victim-tenant",
            "X-Tenant-Slug": "victim-tenant",
            "X-FlightDeck-Tenant": "victim-tenant",
            "X-FlightDeck-Tenant-Id": "victim-tenant",
        },
        default_locs["= /site.webmanifest"],
    )
    h_manifest = _DummyHandler("/api/tenant/manifest", manifest_stripped)
    routes_get.handle_get(h_manifest)
    assert h_manifest.status_code == 200
    manifest_data = json.loads(h_manifest.wfile.getvalue().decode("utf-8"))
    assert "Victim Tenant Brand" not in str(manifest_data.get("name", ""))
