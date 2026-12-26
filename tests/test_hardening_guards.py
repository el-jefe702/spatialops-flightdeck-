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


def test_cf_tunnel_auth_guard_protects_api_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    monkeypatch.delenv("CF_ACCESS_JWKS_URL", raising=False)
    flightdeck_app.reset_cf_jwks_cache()

    assert flightdeck_app.check_request_auth({"Cf-Ray": "abc"}, "/api/health")[0] is True
    ok, code, err = flightdeck_app.check_request_auth({"Cf-Ray": "abc"}, "/api/events")
    assert (ok, code, err["error"]) == (False, 403, "CF_ACCESS_REQUIRED")
    ok2, code2, _ = flightdeck_app.check_request_auth({"Cf-Ray": "abc"}, "/api/stage04/commit")
    assert (ok2, code2) == (False, 403)
    # Unverified/forged JWT header must be rejected
    ok_fake, code_fake, err_fake = flightdeck_app.check_request_auth(
        {"Cf-Ray": "abc", "Cf-Access-Jwt-Assertion": "eyJhbGciOiJSUzI1NiJ9.test.sig"},
        "/api/events",
    )
    assert (ok_fake, code_fake, err_fake["error"]) == (False, 403, "CF_ACCESS_INVALID_JWT")
    # Omitting Cf-Ray must NOT bypass auth when REQUIRE_CF_ACCESS_JWT=true
    ok_no_ray, code_no_ray, err_no_ray = flightdeck_app.check_request_auth({}, "/api/events")
    assert (ok_no_ray, code_no_ray, err_no_ray["error"]) == (False, 403, "CF_ACCESS_REQUIRED")
    # Explicit local/test opt-out allows unauthenticated local requests
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    assert flightdeck_app.check_request_auth({}, "/api/events")[0] is True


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


def test_stage02_svg_sandbox_headers_and_xml_escaping(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import io
    import urllib.parse
    import xml.etree.ElementTree as ET

    if str(REPO_ROOT / "backend") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "backend"))

    import db  # noqa: E402
    from backend import routes_get, routes_stage02  # noqa: E402

    class _DummyHandler:
        def __init__(self, path: str = "") -> None:
            self.path = path
            self.headers: dict[str, str] = {}
            self.status_code: int = 0
            self.headers_out: dict[str, str] = {}
            self.json_body: Any = None
            self.wfile = io.BytesIO()

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.json_body = payload

        def send_response(self, code: int) -> None:
            self.status_code = code

        def send_header(self, k: str, v: str) -> None:
            self.headers_out[k] = v

        def end_headers(self) -> None:
            pass

        def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
            return "", "fallback"

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()

    # _svg_esc edge cases (None, 0, special XML chars)
    assert routes_stage02._svg_esc(None) == ""
    assert routes_stage02._svg_esc(0) == "0"
    assert routes_stage02._svg_esc('a&b<c>"d"') == "a&amp;b&lt;c&gt;&quot;d&quot;"

    inert_nick = 'Plate & Co</text><g id="inert-gen-marker" data-test="unescaped"/><text>'
    mid = "MAT-20261225-101"
    db.create_matter(mid, entity="SLCreations", nickname=inert_nick, isolated=True)

    # 1. Uploaded SVG via POST /api/stage02/save -> sandboxed CSP + nosniff on GET /api/stage02/file
    uploaded_svg = '<svg xmlns="http://www.w3.org/2000/svg"><g id="inert-upload-marker"/></svg>'
    h_save = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h_save,
        "/api/stage02/save",
        {"matter_id": mid, "name": "inert_marker.svg", "content": uploaded_svg},
    )
    assert h_save.status_code == 200

    h_get_up = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name=inert_marker.svg")
    routes_get.handle_get(h_get_up, send_body=True)
    assert h_get_up.status_code == 200
    assert h_get_up.headers_out.get("Content-Type") == "image/svg+xml"
    assert h_get_up.headers_out.get("Content-Disposition") == 'inline; filename="inert_marker.svg"'
    csp_up = h_get_up.headers_out.get("Content-Security-Policy", "")
    xcto_up = h_get_up.headers_out.get("X-Content-Type-Options", "")
    assert "sandbox" in csp_up.lower()
    assert "default-src 'none'" in csp_up
    assert "style-src 'unsafe-inline'" in csp_up
    assert "nosniff" in xcto_up.lower()

    # Verify ?raw=1 and ?download=1 remain functional
    h_raw = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name=inert_marker.svg&raw=1")
    routes_get.handle_get(h_raw, send_body=True)
    assert h_raw.status_code == 200
    assert h_raw.json_body["content"] == uploaded_svg

    h_dl = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name=inert_marker.svg&download=1")
    routes_get.handle_get(h_dl, send_body=True)
    assert h_dl.status_code == 200
    assert h_dl.headers_out.get("Content-Disposition") == 'attachment; filename="inert_marker.svg"'
    assert "nosniff" in h_dl.headers_out.get("X-Content-Type-Options", "").lower()

    # 2. Generated SVG via POST /api/stage02/generate (non-tree CAD)
    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        h_gen,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "cad"},
    )
    assert h_gen.status_code == 200
    gen_svgs = [f for f in h_gen.json_body["generated"] if f.endswith(".svg")]
    assert len(gen_svgs) == 1

    h_get_gen = _DummyHandler(
        f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote(gen_svgs[0])}"
    )
    routes_get.handle_get(h_get_gen, send_body=True)
    assert h_get_gen.status_code == 200
    assert "sandbox" in h_get_gen.headers_out.get("Content-Security-Policy", "").lower()
    assert "nosniff" in h_get_gen.headers_out.get("X-Content-Type-Options", "").lower()
    gen_body = h_get_gen.wfile.getvalue().decode("utf-8")
    assert '<g id="inert-gen-marker" data-test="unescaped"/>' not in gen_body
    for escaped_tok in ("&amp;", "&lt;", "&gt;", "&quot;"):
        assert escaped_tok in gen_body
    ET.fromstring(gen_body)

    # 3. Revised SVG via POST /api/stage02/revise (non-tree CAD) with XML markers in nickname & feedback
    inert_feedback = 'Make wider & taller</text><g id="inert-rev-marker" data-test="bad"/><text>'
    h_rev = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(
        h_rev,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": inert_feedback},
    )
    assert h_rev.status_code == 200
    rev_svgs = [f for f in h_rev.json_body["generated"] if f.endswith(".svg")]
    assert len(rev_svgs) == 1

    h_get_rev = _DummyHandler(
        f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote(rev_svgs[0])}"
    )
    routes_get.handle_get(h_get_rev, send_body=True)
    assert h_get_rev.status_code == 200
    assert "sandbox" in h_get_rev.headers_out.get("Content-Security-Policy", "").lower()
    assert "nosniff" in h_get_rev.headers_out.get("X-Content-Type-Options", "").lower()
    rev_body = h_get_rev.wfile.getvalue().decode("utf-8")
    assert '<g id="inert-gen-marker" data-test="unescaped"/>' not in rev_body
    assert '<g id="inert-rev-marker" data-test="bad"/>' not in rev_body
    for escaped_tok in ("&amp;", "&lt;", "&gt;", "&quot;"):
        assert escaped_tok in rev_body
    ET.fromstring(rev_body)

    # 4. Tree archetype generate & revise paths also escape XML markers cleanly
    mid_tree = "MAT-20261225-102"
    tree_nick = 'Jewelry Tree & Stand</text><g id="inert-tree-marker" data-test="x"/><text>'
    db.create_matter(mid_tree, entity="SLCreations", nickname=tree_nick, isolated=True)

    h_gen_tree = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        h_gen_tree,
        "/api/stage02/generate",
        {"matter_id": mid_tree, "kind": "cad", "cad_archetype": "vertical_stand"},
    )
    assert h_gen_tree.status_code == 200
    tree_svg = next(f for f in h_gen_tree.json_body["generated"] if f.endswith(".svg"))
    h_get_tree = _DummyHandler(
        f"/api/stage02/file?matter_id={mid_tree}&name={urllib.parse.quote(tree_svg)}"
    )
    routes_get.handle_get(h_get_tree, send_body=True)
    assert h_get_tree.status_code == 200
    tree_body = h_get_tree.wfile.getvalue().decode("utf-8")
    assert '<g id="inert-tree-marker" data-test="x"/>' not in tree_body
    ET.fromstring(tree_body)

    h_rev_tree = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(
        h_rev_tree,
        "/api/stage02/revise",
        {"matter_id": mid_tree, "feedback": 'More branches & "hooks" <tag>'},
    )
    assert h_rev_tree.status_code == 200
    tree_rev_svg = next(f for f in h_rev_tree.json_body["generated"] if f.endswith(".svg"))
    h_get_tree_rev = _DummyHandler(
        f"/api/stage02/file?matter_id={mid_tree}&name={urllib.parse.quote(tree_rev_svg)}"
    )
    routes_get.handle_get(h_get_tree_rev, send_body=True)
    assert h_get_tree_rev.status_code == 200
    tree_rev_body = h_get_tree_rev.wfile.getvalue().decode("utf-8")
    assert '<g id="inert-tree-marker" data-test="x"/>' not in tree_rev_body
    assert "<tag>" not in tree_rev_body
    assert "&lt;tag&gt;" in tree_rev_body
    assert "&quot;hooks&quot;" in tree_rev_body
    assert "&amp;" in tree_rev_body
    ET.fromstring(tree_rev_body)

