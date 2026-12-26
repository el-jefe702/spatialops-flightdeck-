import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from backend import app as flightdeck_app  # noqa: E402
from backend import integrations as integ  # noqa: E402
from backend import ollama_helpers  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402


def test_allowed_push_blocks_non_gemini_from_shared_collection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    puts: list[str] = []
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: puts.append(c) or {"status": "ok"})
    monkeypatch.setattr(integ, "embed_768", lambda text: ([], "ollama_unavailable"))

    res = integ.push_two_tier(
        {"matter_slug": "guard_01", "entity": "spatialops", "qdrant_firewall": "ALLOWED"},
        [{"id": "d1", "text": "kerf 0.12mm plywood"}],
        {},
    )

    assert "drive_knowledge_768d" not in puts
    assert "flightdeck_spatialops_768d" not in puts
    assert "client_guard_01_nomic_768d" not in puts
    assert res["shared_collection"] is None
    assert res["pending_vault_chunks"] == 1
    assert res["pending_shared_chunks"] == 1
    assert "models/gemini-embedding-001" in res["shared_vector_guard"]
    pending = tmp_path / "data" / "qdrant_stage" / "guard_01" / "shared_gemini_pending.json"
    pending_vault = tmp_path / "data" / "qdrant_stage" / "guard_01" / "vault_nomic_pending.json"
    assert pending.is_file()
    assert pending_vault.is_file()
    assert len(json.loads(pending.read_text(encoding="utf-8"))) == 1
    assert len(json.loads(pending_vault.read_text(encoding="utf-8"))) == 1


def test_push_qdrant_768d_never_writes_fake_vector_or_blank_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)
    manifest = {
        "matter_id": "MAT-TEST-1",
        "drive_path": "/INTERNAL/MAT-TEST-1/",
        "classification": "INTERNAL",
        "committed_at": "2026-12-19T00:00:00Z",
        "qdrant_firewall": "ALLOWED",
    }
    res_blank = integ.push_qdrant_768d(manifest)
    assert res_blank["status"] == "FAIL_BLANK_QDRANT_KEY"

    monkeypatch.setenv("QDRANT_API_KEY", "test-key")
    monkeypatch.setattr(integ, "embed_gemini_768", lambda text: ([], "gemini_key_unset"))
    res_guard = integ.push_qdrant_768d(manifest)
    assert res_guard["status"] == "STAGED_VECTOR_SPACE_GUARD"
    assert res_guard["indexed"] == 0


def test_push_two_tier_fails_fast_on_blank_qdrant_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_ENABLE_PUSH", "1")
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.0] * 768, "ollama"))

    with pytest.raises(ValueError, match="QDRANT_API_KEY is blank"):
        integ.push_two_tier(
            {"matter_slug": "blank_01", "entity": "spatialops", "qdrant_firewall": "ISOLATED"},
            [{"id": "d1", "text": "hello"}],
            {},
        )


def test_ollama_embed_circuit_breaker_skips_repeat_timeouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integ.reset_embed_circuit_breaker()
    calls = {"n": 0}

    def fail_urlopen(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        raise TimeoutError("ollama stalled")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    v1, s1 = integ.embed_768("first chunk")
    v2, s2 = integ.embed_768("second chunk")
    v3, s3 = integ.embed_768("third chunk")

    assert (v1, v2, v3) == ([], [], [])
    assert s1 == "ollama_unavailable"
    assert (s2, s3) == ("ollama_circuit_open", "ollama_circuit_open")
    assert calls["n"] == 1
    integ.reset_embed_circuit_breaker()


def test_ollama_generate_circuit_breaker_trips_on_tags_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    calls = {"n": 0}

    def fail_urlopen(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        raise TimeoutError("ollama stalled")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    r1 = ollama_helpers._ollama_generate("prompt 1")
    r2 = ollama_helpers._ollama_generate("prompt 2")
    assert r1 == ("", "fallback")
    assert r2 == ("", "fallback")
    assert calls["n"] == 1
    ollama_helpers.reset_ollama_circuit_breaker()


def test_api_token_auth_guard_is_fail_closed_and_ignores_cf_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.util
    import subprocess

    spec = importlib.util.spec_from_file_location("flightdeck_mcp_server", REPO_ROOT / "mcp" / "server.py")
    assert spec is not None and spec.loader is not None
    mcp_server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_server)

    # Case 1: FLIGHTDECK_API_TOKEN configured -> only matching token succeeds
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "marker-api-token-value")
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")

    # /api/health remains unauthenticated for Docker healthchecks
    assert flightdeck_app.check_request_auth({}, "/api/health") == (True, 200, {})
    assert flightdeck_app.check_request_auth({}, "/api/health?probe=1") == (True, 200, {})

    # Missing credentials -> 401 UNAUTHORIZED
    ok, code, err = flightdeck_app.check_request_auth({}, "/api/matters")
    assert (ok, code, err["error"]) == (False, 401, "UNAUTHORIZED")

    # Forged Cloudflare Access headers must NEVER bypass token auth
    ok_jwt, code_jwt, err_jwt = flightdeck_app.check_request_auth(
        {"Cf-Ray": "marker-value", "Cf-Access-Jwt-Assertion": "marker-value"},
        "/api/matters",
    )
    assert (ok_jwt, code_jwt, err_jwt["error"]) == (False, 401, "UNAUTHORIZED")

    ok_email, code_email, err_email = flightdeck_app.check_request_auth(
        {"Cf-Ray": "marker-value", "Cf-Access-Authenticated-User-Email": "marker-value"},
        "/api/matters",
    )
    assert (ok_email, code_email, err_email["error"]) == (False, 401, "UNAUTHORIZED")

    ok_ip, code_ip, err_ip = flightdeck_app.check_request_auth(
        {"Cf-Connecting-Ip": "1.2.3.4", "Cf-Access-Jwt-Assertion": "eyJhbGciOiJSUzI1NiJ9.test.sig"},
        "/api/stage04/commit",
    )
    assert (ok_ip, code_ip, err_ip["error"]) == (False, 401, "UNAUTHORIZED")

    # Wrong token -> 401 UNAUTHORIZED
    ok_wrong, code_wrong, err_wrong = flightdeck_app.check_request_auth(
        {"X-FlightDeck-Token": "wrong-token"}, "/api/matters"
    )
    assert (ok_wrong, code_wrong, err_wrong["error"]) == (False, 401, "UNAUTHORIZED")

    # Valid X-FlightDeck-Token and Authorization: Bearer succeed
    assert flightdeck_app.check_request_auth(
        {"X-FlightDeck-Token": "marker-api-token-value"}, "/api/matters"
    ) == (True, 200, {})
    assert flightdeck_app.check_request_auth(
        {"Authorization": "Bearer marker-api-token-value"}, "/api/matters"
    ) == (True, 200, {})

    # Case 2: FLIGHTDECK_API_TOKEN unset or blank -> fail closed with 401 UNAUTHORIZED
    for blank_val in (None, "", "   "):
        if blank_val is None:
            monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
        else:
            monkeypatch.setenv("FLIGHTDECK_API_TOKEN", blank_val)
        assert flightdeck_app.check_request_auth({}, "/api/health") == (True, 200, {})
        ok_unset, code_unset, err_unset = flightdeck_app.check_request_auth({}, "/api/matters")
        assert (ok_unset, code_unset, err_unset["error"]) == (False, 401, "UNAUTHORIZED")
        ok_cf_unset, code_cf_unset, err_cf_unset = flightdeck_app.check_request_auth(
            {"Cf-Ray": "marker-value", "Cf-Access-Jwt-Assertion": "marker-value"},
            "/api/events",
        )
        assert (ok_cf_unset, code_cf_unset, err_cf_unset["error"]) == (False, 401, "UNAUTHORIZED")

    # scripts/entrypoint.sh fails fast when FLIGHTDECK_API_TOKEN is blank
    env_missing_tok = {"PATH": "/usr/bin:/bin", "QDRANT_API_KEY": "test-qdrant-key"}
    res = subprocess.run(
        ["/bin/sh", str(REPO_ROOT / "scripts" / "entrypoint.sh")],
        env=env_missing_tok,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0
    assert "FLIGHTDECK_API_TOKEN is blank" in res.stderr

    # mcp/server.py attaches X-FlightDeck-Token when FLIGHTDECK_API_TOKEN is configured
    captured_headers: dict[str, str] = {}

    class _FakeResp:
        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return b'{"matters": []}'

    def _fake_urlopen(req: urllib.request.Request, timeout: int = 15) -> _FakeResp:
        captured_headers.update(dict(req.header_items()))
        return _FakeResp()

    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "mcp-secret-token")
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    out = mcp_server._http("GET", "/api/matters")
    assert out == {"matters": []}
    assert captured_headers.get("X-flightdeck-token") == "mcp-secret-token"


def test_http_matters_auth_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import http.client
    import threading
    from http.server import ThreadingHTTPServer

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(flightdeck_app.db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(flightdeck_app.db, "DB_PATH", str(data_dir / "flightdeck.db"))
    flightdeck_app.db.init_db()

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _get(path: str, headers: dict[str, str] | None = None) -> int:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            resp.read()
            return resp.status
        finally:
            conn.close()

    try:
        # /api/health remains unauthenticated even when FLIGHTDECK_API_TOKEN is unset
        monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
        assert _get("/api/health") == 200

        # Case 2: FLIGHTDECK_API_TOKEN unset -> fail closed with 401
        assert _get("/api/matters") == 401

        # Case 1: FLIGHTDECK_API_TOKEN set, spoofed Cloudflare headers -> 401
        monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "verify-configured-token-value")
        assert _get("/api/matters") == 401
        assert (
            _get(
                "/api/matters",
                {"Cf-Ray": "verify-test-ray", "Cf-Access-Authenticated-User-Email": "test@example.invalid"},
            )
            == 401
        )
        assert (
            _get(
                "/api/matters",
                {"Cf-Ray": "verify-test-ray", "Cf-Access-Jwt-Assertion": "not-a-valid-jwt"},
            )
            == 401
        )

        # Valid X-FlightDeck-Token and Bearer token -> 200 OK
        assert _get("/api/matters", {"X-FlightDeck-Token": "verify-configured-token-value"}) == 200
        assert _get("/api/matters", {"Authorization": "Bearer verify-configured-token-value"}) == 200
    finally:
        server.shutdown()
        server.server_close()


def test_nginx_strips_untrusted_cf_headers_on_api_proxy() -> None:
    import re

    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    assert "geo $cf_tunnel_trusted" in nginx
    assert "map $cf_tunnel_trusted $proxy_cf_access_jwt" in nginx
    assert "map $cf_tunnel_trusted $proxy_cf_ray" in nginx
    assert "map $cf_tunnel_trusted $proxy_cf_connecting_ip" in nginx

    api_match = re.search(r"location\s+/api/\s*\{([^}]*)\}", nginx, re.DOTALL)
    assert api_match is not None
    api_block = api_match.group(1)
    assert "proxy_set_header Cf-Ray $proxy_cf_ray;" in api_block
    assert "proxy_set_header Cf-Connecting-Ip $proxy_cf_connecting_ip;" in api_block
    assert "proxy_set_header Cf-Access-Jwt-Assertion $proxy_cf_access_jwt;" in api_block
    assert 'proxy_set_header Cf-Access-Authenticated-User-Email "";' in api_block


def test_rsi_audit_only_does_not_mutate_and_splits_counters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(tmp_path / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(tmp_path / "pipeline_state.json"))
    mutated = {"called": False}

    def boom() -> tuple[bool, str]:
        mutated["called"] = True
        return True, "should not run"

    monkeypatch.setattr(rsi, "MUTATION_PIPELINE", [("MUT-TEST", boom)])
    entry = rsi.run_single_generation(allow_mutations=False)

    assert mutated["called"] is False
    assert entry["mode"] == "audit_only"
    assert entry["audit_cycle"] == 1
    assert entry["generation"] == 0
    assert entry["applied_mutations"] == []


def test_nginx_static_asset_caching_and_js_gzip() -> None:
    import re

    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")

    # 1. text/javascript included alongside application/javascript in gzip_types
    gzip_match = re.search(r"gzip_types\s+([^;]+);", nginx)
    assert gzip_match is not None
    gzip_types = gzip_match.group(1).split()
    assert "application/javascript" in gzip_types
    assert "text/javascript" in gzip_types
    assert "text/css" in gzip_types

    # 2. Immutable 1-year caching for hashed WOFF2 fonts with all 4 security headers
    woff2_match = re.search(
        r"location\s+~\*\s+\^/assets/fonts/\.\*\\\.woff2\$\s*\{([^}]*)\}",
        nginx,
        re.DOTALL,
    )
    assert woff2_match is not None, "Missing immutable location block for /assets/fonts/*.woff2"
    woff2_block = woff2_match.group(1)
    assert 'Cache-Control "public, max-age=31536000, immutable"' in woff2_block
    for hdr in ("X-Content-Type-Options", "Referrer-Policy", "X-Frame-Options", "Content-Security-Policy"):
        assert hdr in woff2_block

    # 3. Bounded 24h caching for /assets/ with all 4 security headers (no longer no-cache)
    assets_match = re.search(r"location\s+/assets/\s*\{([^}]*)\}", nginx, re.DOTALL)
    assert assets_match is not None
    assets_block = assets_match.group(1)
    assert 'Cache-Control "public, max-age=86400"' in assets_block
    assert 'Cache-Control "no-cache"' not in assets_block
    for hdr in ("X-Content-Type-Options", "Referrer-Policy", "X-Frame-Options", "Content-Security-Policy"):
        assert hdr in assets_block

    # 4. HTML routes keep no-store revalidation
    html_match = re.search(r"location\s+~\*\s+\\\.\(\?:html\)\$\s*\{([^}]*)\}", nginx, re.DOTALL)
    assert html_match is not None
    assert "no-store" in html_match.group(1)

    # 5. RSI fitness evaluation maintains full delivery_hardening & offline_sovereignty scores
    fitness = rsi.evaluate_fitness()
    assert fitness["breakdown"]["delivery_hardening"] == 15.0
    assert fitness["breakdown"]["offline_sovereignty"] == 20.0
    ok, _ = rsi.verify_invariants()
    assert ok is True


def test_precompiled_tailwind_css_replaces_runtime_compiler() -> None:
    dash = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
    tw_css = dash / "assets" / "vendor" / "tailwind.min.css"
    tw_js = dash / "assets" / "vendor" / "tailwindcss.js"

    assert tw_css.is_file(), "Precompiled tailwind.min.css must exist"
    assert not tw_js.exists(), "Runtime tailwindcss.js compiler must be removed"
    size = tw_css.stat().st_size
    assert 5_000 < size < 100_000, f"Unexpected tailwind.min.css size: {size}"

    css_text = tw_css.read_text(encoding="utf-8")
    for selector in (
        ".bg-surface",
        ".text-on-surface",
        ".bg-primary-container",
        ".px-md",
        ".text-mono-sm",
        ".duration-state-change",
        "min(20rem,calc(100vw - 2rem))",
        ".sr-only",
        ".focus\\:not-sr-only",
    ):
        assert selector in css_text, f"Missing expected utility {selector!r} in tailwind.min.css"

    all_html = [dash / "index.html", *sorted(dash.glob("*/code.html"))]
    assert len(all_html) == 9
    for page in all_html:
        html = page.read_text(encoding="utf-8")
        assert "/assets/vendor/tailwind.min.css" in html, f"{page.name} missing tailwind.min.css link"
        assert "tailwindcss.js" not in html, f"{page.name} still references tailwindcss.js"
        assert "cdn.tailwindcss.com" not in html, f"{page.name} references external Tailwind CDN"
        assert 'id="tailwind-config"' not in html, f"{page.name} still embeds inline tailwind-config"

    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "AS tailwind-builder" in dockerfile
    assert "TAILWIND_VERSION=" in dockerfile
    assert "TAILWIND_SHA256=" in dockerfile
    assert "COPY --from=tailwind-builder /build/tailwind.min.css /usr/share/nginx/html/assets/vendor/tailwind.min.css" in dockerfile


def test_material_symbols_woff2_subsetted_and_font_display_swap() -> None:
    import re
    import subset_material_symbols as sms

    dash = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
    fonts_css = (dash / "assets" / "fonts" / "fonts.css").read_text(encoding="utf-8")
    ms_block = re.search(
        r"@font-face\s*\{[^}]*font-family:\s*'Material Symbols Outlined'[^}]*\}",
        fonts_css,
        re.DOTALL,
    )
    assert ms_block is not None
    assert "font-display: swap;" in ms_block.group(0)
    assert "font-display: block;" not in ms_block.group(0)

    font_path = dash / "assets" / "fonts" / "font_fd19e771c0.woff2"
    raw = font_path.read_bytes()
    assert raw[:4] == b"wOF2"
    assert 1_000 < len(raw) < 100_000, f"Expected subsetted WOFF2 < 100 KB, got {len(raw)} bytes"

    icons = sms.collect_used_icons(dash)
    assert len(icons) >= 40
    try:
        import fontTools  # noqa: F401
    except ImportError:
        return
    ok, missing = sms.verify_ligatures_in_font(font_path, icons)
    assert ok, f"Subsetted Material Symbols WOFF2 missing ligatures: {missing}"


def test_split_dashboard_modules_replace_flightdeck_nav_stub(tmp_path: Path) -> None:
    import re
    import subprocess
    import smoke_test

    expected_modules = (
        "flightdeck-core.js",
        "flightdeck-shell.js",
        "flightdeck-stages.js",
        "flightdeck-stage02.js",
        "flightdeck-actions.js",
    )

    # 1. Dead stub file is deleted
    assets_dir = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
    assert not (assets_dir / "flightdeck-nav.js").exists()

    # 2. audit_inner_quality reports metrics for all 5 active modules and omits flightdeck-nav.js
    iq = rsi.audit_inner_quality()
    audited_files = {entry["file"]: entry for entry in iq["files"]}
    assert "stitch_spatialops_flightdeck_dashboard/assets/flightdeck-nav.js" not in audited_files
    for mod in expected_modules:
        rel = f"stitch_spatialops_flightdeck_dashboard/assets/{mod}"
        assert rel in audited_files, f"audit_inner_quality missing {rel}"
        assert audited_files[rel]["lines"] > 10

    # 3. smoke_test.REQUIRED_ASSETS lists all 5 active modules and omits flightdeck-nav.js
    assert "/assets/flightdeck-nav.js" not in smoke_test.REQUIRED_ASSETS
    for mod in expected_modules:
        assert f"/assets/{mod}" in smoke_test.REQUIRED_ASSETS

    # 4. self_repair.sh HTML repair snippet strips stale flightdeck-nav.js, injects all 5 modules in order, and is idempotent
    self_repair_text = (REPO_ROOT / "scripts" / "self_repair.sh").read_text(encoding="utf-8")
    m = re.search(r"REPAIRED_HTML=\$\(DASHBOARD_DIR=\"\$\{DASHBOARD_DIR\}\" python3 - <<'PY'\n(.*?)\nPY\n\)", self_repair_text, re.DOTALL)
    assert m is not None, "Could not locate HTML repair python block in scripts/self_repair.sh"
    repair_script = m.group(1)

    stage_dir = tmp_path / "spatialops_flight_deck"
    stage_dir.mkdir()
    sample_html = stage_dir / "code.html"
    sample_html.write_text(
        '<!doctype html><html><head><link rel="icon" type="image/svg+xml" href="/favicon.svg">'
        '<link href="/assets/fonts/fonts.css?v=2" rel="stylesheet"></head><body>\n'
        '  <script src="/assets/flightdeck-nav.js?v=2"></script>\n'
        '</body></html>\n',
        encoding="utf-8",
    )

    env = {"DASHBOARD_DIR": str(tmp_path)}
    first_run = subprocess.run([sys.executable, "-c", repair_script], env=env, capture_output=True, text=True, check=True)
    assert first_run.stdout.strip() == "1"

    repaired = sample_html.read_text(encoding="utf-8")
    assert "flightdeck-nav.js" not in repaired
    positions = [repaired.index(f'<script src="/assets/{mod}?v=2"></script>') for mod in expected_modules]
    assert positions == sorted(positions), "Split modules must preserve canonical load order"

    second_run = subprocess.run([sys.executable, "-c", repair_script], env=env, capture_output=True, text=True, check=True)
    assert second_run.stdout.strip() == "0"
    assert sample_html.read_text(encoding="utf-8") == repaired


