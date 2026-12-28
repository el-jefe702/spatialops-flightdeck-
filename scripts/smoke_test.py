#!/usr/bin/env python3
"""
SpatialOps Flight Deck — End-to-End Smoke Test Suite
Checks:
  1. Container / HTTP health endpoint (/healthz) and root redirect (/)
  2. All 8 FlightDeck HTML pages return 200 OK
  3. Favicon (/favicon.svg & /favicon.ico), split dashboard JS modules (/assets/flightdeck-{core,shell,stages,stage02,actions}.js),
     precompiled Tailwind CSS (/assets/vendor/tailwind.min.css), and fonts.css + every referenced .woff2 file return 200 OK
  4. fonts.css is pure CSS (no embedded <!DOCTYPE html> / HTTP 400 error pages) and declares all 4 required font families:
     Space Grotesk, Inter, JetBrains Mono, and Material Symbols Outlined, with valid WOFF2 magic bytes ('wOF2')
  5. Zero external CDN/font dependencies in HTML and every internal href/src resolves to HTTP 200 OK
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

def _read_dotenv_value(key: str) -> str:
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if not os.path.exists(env_path):
        return ""
    with open(env_path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def _resolve_base_url() -> str:
    if os.environ.get("FLIGHTDECK_URL"):
        return os.environ["FLIGHTDECK_URL"].rstrip("/")
    port = os.environ.get("FLIGHTDECK_PORT") or _read_dotenv_value("FLIGHTDECK_PORT")
    return f"http://127.0.0.1:{port or '8726'}"


def _resolve_api_token() -> str:
    return (os.environ.get("FLIGHTDECK_API_TOKEN") or _read_dotenv_value("FLIGHTDECK_API_TOKEN")).strip()


def _resolve_tenant_id() -> str:
    return (os.environ.get("FLIGHTDECK_TENANT_ID") or _read_dotenv_value("FLIGHTDECK_TENANT_ID") or "internal").strip()


BASE_URL = _resolve_base_url()
API_TOKEN = _resolve_api_token()
TENANT_ID = _resolve_tenant_id()

PAGES = [
    "/",
    "/stage_00_intake_router_canonical_json/code.html",
    "/stage_01_build_solution_planner_01b/code.html",
    "/stage_02_build_doc_executor_02b/code.html",
    "/stage_02c_pre_compile_qa_colab_status/code.html",
    "/stage_03_rev_invoicer_mode_1_mode_2/code.html",
    "/stage_04_drive_catalog_architect/code.html",
    "/stage_05_self_improvement_architect/code.html",
]

REQUIRED_ASSETS = [
    "/healthz",
    "/favicon.svg",
    "/favicon.ico",
    "/assets/fonts/fonts.css",
    "/assets/vendor/tailwind.min.css",
    "/assets/flightdeck-core.js",
    "/assets/flightdeck-shell.js",
    "/assets/flightdeck-stages.js",
    "/assets/flightdeck-stage02.js",
    "/assets/flightdeck-actions.js",
]

REQUIRED_FONT_FAMILIES = [
    "Space Grotesk",
    "Inter",
    "JetBrains Mono",
    "Material Symbols Outlined",
]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _with_tenant_query(path: str) -> str:
    parts = urllib.parse.urlsplit(path)
    if not parts.path.startswith("/api/") or not TENANT_ID:
        return path
    qs = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    if "tenant_id" in qs:
        return path
    query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query_pairs.append(("tenant_id", TENANT_ID))
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query_pairs), parts.fragment)
    )


def _api_headers(path: str, extra: dict | None = None) -> dict:
    headers = dict(extra or {})
    if urllib.parse.urlsplit(path).path.startswith("/api/"):
        if API_TOKEN:
            headers.setdefault("X-FlightDeck-Token", API_TOKEN)
        if TENANT_ID:
            headers.setdefault("X-Tenant-Id", TENANT_ID)
    return headers


def _warn_empty_token_auth_failure(path: str, status_code: int) -> None:
    if (
        not API_TOKEN
        and status_code in (401, 403)
        and urllib.parse.urlsplit(path).path.startswith("/api/")
    ):
        print(
            f"[smoke-test] AUTH DIAGNOSTIC: {path} returned HTTP {status_code} while "
            "FLIGHTDECK_API_TOKEN is empty. Set FLIGHTDECK_API_TOKEN in the environment "
            "or .env so smoke_test.py sends X-FlightDeck-Token under Zero Trust "
            "(REQUIRE_CF_ACCESS_JWT=true).",
            file=sys.stderr,
            flush=True,
        )


def fetch(path: str, follow_redirects: bool = True):
    target_path = _with_tenant_query(path)
    url = f"{BASE_URL}{target_path}"
    req = urllib.request.Request(url, headers=_api_headers(target_path))
    opener = urllib.request.build_opener() if follow_redirects else urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        _warn_empty_token_auth_failure(target_path, e.code)
        return e.code, b"", dict(e.headers)
    except Exception as e:
        print(f"[smoke-test] Fetch failed for {target_path}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        return 0, str(e).encode(), {}


def post_json(path: str, payload: dict, timeout: int = 30, extra_headers: dict | None = None) -> dict:
    target_path = _with_tenant_query(path)
    headers = _api_headers(target_path, {"Content-Type": "application/json", **(extra_headers or {})})
    req = urllib.request.Request(
        f"{BASE_URL}{target_path}",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        _warn_empty_token_auth_failure(target_path, e.code)
        raise


def main() -> int:
    failures = []
    checks = 0

    def record(ok: bool, label: str, detail: str = ""):
        nonlocal checks
        checks += 1
        status_str = "PASS" if ok else "FAIL"
        suffix = f" ({detail})" if detail else ""
        print(f"[{status_str}] {label}{suffix}")
        if not ok:
            failures.append(f"{label}{suffix}")

    # 1. Root consolidated FlightDeck page & legacy route removal check
    code, body, _ = fetch("/", follow_redirects=False)
    record(
        code == 200 and b"SpatialOps" in body and b"pipeline-rail" in body,
        "GET / serves consolidated SpatialOps FlightDeck landing + pipeline page",
        f"status={code}, bytes={len(body)}",
    )
    leg_code, _, _ = fetch("/spatialops_flight_deck/code.html", follow_redirects=False)
    record(
        leg_code == 404,
        "GET /spatialops_flight_deck/code.html returns 404 (legacy dashboard removed)",
        f"status={leg_code}",
    )

    # 2. Required static assets & healthz
    fonts_css_text = ""
    for asset in REQUIRED_ASSETS:
        code, body, _ = fetch(asset)
        ok = code == 200 and len(body) > 0
        if asset == "/healthz":
            ok = ok and b'"status":"ok"' in body
        if asset == "/assets/fonts/fonts.css" and ok:
            fonts_css_text = body.decode("utf-8", errors="replace")
        record(ok, f"GET {asset}", f"status={code}, bytes={len(body)}")

    # 3. Validate fonts.css syntax purity & required @font-face families
    has_html_pollution = "<!DOCTYPE" in fonts_css_text or "<html" in fonts_css_text.lower()
    record(not has_html_pollution, "fonts.css is pure CSS (no embedded HTML error responses)")
    for fam in REQUIRED_FONT_FAMILIES:
        record(f"font-family: '{fam}'" in fonts_css_text, f"fonts.css defines @font-face '{fam}'")
    record(".material-symbols-outlined" in fonts_css_text, "fonts.css defines .material-symbols-outlined rule")

    # 4. Every font binary referenced inside fonts.css has valid WOFF2 header ('wOF2')
    font_urls = sorted(set(re.findall(r"url\((/assets/fonts/[^)]+)\)", fonts_css_text)))
    record(len(font_urls) >= 8, "fonts.css declares >= 8 local font binaries", f"found={len(font_urls)}")
    for furl in font_urls:
        code, body, _ = fetch(furl)
        valid_woff2 = code == 200 and len(body) > 1000 and body[:4] == b"wOF2"
        record(valid_woff2, f"GET {furl} (WOFF2 magic verified)", f"status={code}, bytes={len(body)}")

    # 5. Every page + link & offline-dependency audit
    checked_targets = set()
    for page in PAGES:
        code, body, _ = fetch(page)
        html = body.decode("utf-8", errors="replace")
        record(code == 200 and len(body) > 5000, f"GET {page}", f"status={code}, bytes={len(body)}")
        if code != 200:
            continue

        record("/assets/flightdeck-core.js" in html, f"{page} loads flightdeck shell JS")
        record("/assets/vendor/tailwind.min.css" in html, f"{page} loads local tailwind.min.css")
        record("/assets/fonts/fonts.css" in html, f"{page} loads local fonts.css")

        ext_hits = re.findall(r"https?://(?:cdn\.tailwindcss\.com|fonts\.googleapis\.com|fonts\.gstatic\.com)[^\s\"'<>]*", html)
        record(len(ext_hits) == 0, f"{page} has zero external CDN/font URLs", f"external={ext_hits}" if ext_hits else "offline-ready")

        refs = re.findall(r'(?:href|src)=["\']([^"\']+)["\']', html)
        for ref in refs:
            if ref.startswith(("#", "data:", "mailto:", "javascript:")):
                continue
            parsed = urllib.parse.urlsplit(ref)
            if parsed.scheme in ("http", "https"):
                record(False, f"{page} unexpected external link", ref)
                continue
            resolved = urllib.parse.urljoin(page, parsed.path)
            if resolved not in checked_targets:
                checked_targets.add(resolved)
                t_code, t_body, _ = fetch(resolved)
                record(t_code == 200 and len(t_body) > 0, f"Link target {resolved} (from {page})", f"status={t_code}")

    # 6. Brand assets, Live Telemetry API, ESP32-P4 HUD, Ollama Nickname, Webhook Idempotency & RSI checks
    for brand_asset in ("/assets/brand/spatialops-compass-icon.png", "/assets/brand/spatialops-flightdeck-wordmark.png"):
        b_code, b_body, _ = fetch(brand_asset)
        record(b_code == 200 and b_body[:4] == b"\x89PNG", f"GET {brand_asset} (PNG magic verified)", f"status={b_code}, bytes={len(b_body)}")

    for api_path in ("/api/health", "/api/state", "/api/matters", "/api/esp32/hud", "/api/rsi/status"):
        a_code, a_body, _ = fetch(api_path)
        record(a_code == 200 and len(a_body) > 10, f"GET {api_path}", f"status={a_code}, bytes={len(a_body)}")

    # Create a disposable smoke matter so mutating checks never touch live matters
    smoke_mid = f"MAT-20991231-{(os.getpid() % 900) + 100:03d}"
    created_smoke_matter = False
    try:
        try:
            created = post_json(
                "/api/matters",
                {
                    "matter_id": smoke_mid,
                    "entity": "SpatialOps",
                    "isolated": True,
                    "selectedStage": "00",
                    "nickname": "Smoke Test Probe",
                    "intake_summary": "Disposable automated smoke test matter",
                },
                timeout=15,
            )
            smoke_mid = str(created.get("matter_id") or smoke_mid)
            created_smoke_matter = True
            record(True, "POST /api/matters creates disposable smoke test matter", f"matter_id={smoke_mid}")
        except Exception as e:
            record(False, "POST /api/matters creates disposable smoke test matter", str(e))

        # Test POST /api/matter/nickname with SQLite persistence
        try:
            nj = post_json(
                "/api/matter/nickname",
                {
                    "matter_id": smoke_mid,
                    "content": "CNC 6061 aluminum enclosure for ESP32-P4 MIPI-DSI telemetry node",
                },
                timeout=25,
            )
            nick_ok = bool(nj.get("nickname")) and nj.get("state", {}).get("nickname") == nj.get("nickname")
            record(nick_ok, "POST /api/matter/nickname generates & persists callsign to SQLite", f"nickname='{nj.get('nickname')}', source={nj.get('source')}")
        except Exception as e:
            record(False, "POST /api/matter/nickname generates & persists callsign to SQLite", str(e))

        # Test webhook replay idempotency (POST twice with same Idempotency-Key -> accepted then deduplicated)
        try:
            idem_key = "smoke-idem-check-v1"
            webhook_headers = {
                "Idempotency-Key": idem_key,
                "User-Agent": "SpatialOpsFlightDeck-SmokeTest/1.1 (curl/8.5)",
            }
            j1 = post_json("/api/webhook/intake", {"source": "smoke_test", "probe": True}, timeout=5, extra_headers=webhook_headers)
            j2 = post_json("/api/webhook/intake", {"source": "smoke_test", "probe": True}, timeout=5, extra_headers=webhook_headers)
            idem_ok = j1.get("status") in ("accepted", "deduplicated") and j2.get("status") == "deduplicated"
            record(idem_ok, "POST /api/webhook/intake enforces SHA-256 replay idempotency", f"run1={j1.get('status')}, run2={j2.get('status')}")
        except Exception as e:
            record(False, "POST /api/webhook/intake enforces SHA-256 replay idempotency", str(e))

        # 7. Stage 01 -> 02 -> 02c -> 05 Deliverable Production Workbench end-to-end checks
        test_mid = smoke_mid
        try:
            dj = post_json("/api/stage01/discover", {"matter_id": test_mid})
            d_ok = len(dj.get("questions") or []) >= 3 and bool((dj.get("voice_prompt") or "").strip())
            record(d_ok, "POST /api/stage01/discover returns >=3 questions & voice_prompt", f"count={len(dj.get('questions') or [])}, source={dj.get('source')}")
        except Exception as e:
            record(False, "POST /api/stage01/discover returns >=3 questions & voice_prompt", str(e))

        try:
            aj = post_json("/api/stage03m1/approve", {"matter_id": test_mid})
            a_ok = aj.get("status") == "APPROVED" or aj.get("status") == "ok"
            record(a_ok, "POST /api/stage03m1/approve clears commercial quote brake", f"status={aj.get('status')}")
        except Exception as e:
            record(False, "POST /api/stage03m1/approve clears commercial quote brake", str(e))

        try:
            gj = post_json("/api/stage02/generate", {"matter_id": test_mid, "kind": "all"})
            gen_names = gj.get("generated") or []
            has_all = (
                any(n.endswith(".md") for n in gen_names)
                and any(n.endswith(".csv") for n in gen_names)
                and any(n.endswith(".scad") for n in gen_names)
                and any(n.endswith(".svg") for n in gen_names)
            )
            record(has_all, "POST /api/stage02/generate creates .md, .csv, .scad & .svg files", f"generated={gen_names}")
        except Exception as e:
            record(False, "POST /api/stage02/generate creates .md, .csv, .scad & .svg files", str(e))

        try:
            sj = post_json("/api/stage02/save", {"matter_id": test_mid, "name": "smoke_note.md", "content": "# Smoke Note\nVerified workbench edit.\n"})
            fc, fb, _ = fetch(f"/api/stage02/files?matter_id={test_mid}")
            flist = json.loads(fb.decode("utf-8")).get("files") if fc == 200 else []
            record(sj.get("saved") == "smoke_note.md" and len(flist) >= 4, "POST /api/stage02/save & GET /api/stage02/files persist workspace files", f"saved={sj.get('saved')}, total_files={len(flist)}")
        except Exception as e:
            record(False, "POST /api/stage02/save & GET /api/stage02/files persist workspace files", str(e))

        try:
            cj = post_json("/api/stage02c/compile", {"matter_id": test_mid}, timeout=25)
            pdf_url = cj.get("pdf_url") or ""
            pc, pb, _ = fetch(pdf_url) if pdf_url else (0, b"", {})
            c_ok = cj.get("status") == "PASS" and int(cj.get("pdf_bytes") or 0) > 500 and pc == 200 and pb[:4] == b"%PDF"
            record(c_ok, "POST /api/stage02c/compile builds real Deliverable PDF (%PDF magic)", f"file={cj.get('pdf_file')}, bytes={cj.get('pdf_bytes')}, http={pc}")
        except Exception as e:
            record(False, "POST /api/stage02c/compile builds real Deliverable PDF (%PDF magic)", str(e))

        try:
            import io as _io
            import zipfile as _zipfile
            zc, zb, _ = fetch(f"/api/stage05/bundle?matter_id={test_mid}")
            z_ok = zc == 200 and zb[:4] == b"PK\x03\x04"
            names = []
            if z_ok:
                with _zipfile.ZipFile(_io.BytesIO(zb), "r") as zf:
                    names = zf.namelist()
                z_ok = (
                    any(n.endswith(".md") for n in names)
                    and any(n.endswith(".csv") for n in names)
                    and any(n.endswith(".scad") for n in names)
                    and any(n.endswith(".pdf") for n in names)
                )
            record(z_ok, "GET /api/stage05/bundle zips .md, .csv, .scad & .pdf deliverables", f"http={zc}, entries={len(names)}")
        except Exception as e:
            record(False, "GET /api/stage05/bundle zips .md, .csv, .scad & .pdf deliverables", str(e))
    finally:
        if created_smoke_matter:
            try:
                rj = post_json("/api/matter/remove", {"matter_id": smoke_mid}, timeout=15)
                record(rj.get("status") == "removed", "POST /api/matter/remove cleans up disposable smoke test matter", f"matter_id={smoke_mid}")
            except Exception as e:
                record(False, "POST /api/matter/remove cleans up disposable smoke test matter", str(e))

    print("-" * 64)
    if failures:
        print(f"SMOKE TEST FAILED: {len(failures)} / {checks} checks failed.")
        return 1
    print(f"SMOKE TEST PASSED: all {checks} checks succeeded against {BASE_URL}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
