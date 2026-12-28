import importlib.util, io, json, os, sys, types, urllib.error
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
if "mcp" not in sys.modules:
    mcp_pkg, server_pkg, fastmcp_pkg = types.ModuleType("mcp"), types.ModuleType("mcp.server"), types.ModuleType("mcp.server.fastmcp")
    class _DummyFastMCP:
        def __init__(self, name: str): self.name = name
        def tool(self): return lambda fn: fn
        def run(self, transport: str = "stdio"): return None
    fastmcp_pkg.FastMCP = _DummyFastMCP
    sys.modules.update({"mcp": mcp_pkg, "mcp.server": server_pkg, "mcp.server.fastmcp": fastmcp_pkg})
_spec = importlib.util.spec_from_file_location("flightdeck_mcp_cad_server", ROOT / "mcp" / "mcp_cad_server.py")
mcp_server = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(mcp_server)
class _FakeResponse:
    def __init__(self, payload: dict, status: int = 200): self._raw, self.status = json.dumps(payload).encode("utf-8"), status
    def read(self) -> bytes: return self._raw
    def __enter__(self): return self
    def __exit__(self, *args): return False
def test_set_colab_url_and_health(monkeypatch):
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    assert mcp_server.set_colab_url("https://abc-123.trycloudflare.com/") == {"status": "updated", "colab_url": "https://abc-123.trycloudflare.com"}
    assert mcp_server.cad_health()["colab_url_configured"] is True


def test_cad_health_reflects_env_colab_url_on_startup(monkeypatch):
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    unconfigured = mcp_server.cad_health()
    assert unconfigured["colab_url_configured"] is False
    assert unconfigured["colab_url"] == ""

    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "  https://startup-gpu.trycloudflare.com/  ")
    configured = mcp_server.cad_health()
    assert configured["colab_url_configured"] is True
    assert configured["colab_url"] == "https://startup-gpu.trycloudflare.com"
def test_sync_colab_url_derives_get_endpoint_and_syncs(monkeypatch):
    captured = {}
    def _fake_urlopen(req, timeout=10.0):
        captured.update({"url": req.full_url, "auth": req.get_header("Authorization"), "custom": req.get_header("X-flightdeck-webhook-token"), "user_agent": req.get_header("User-agent")})
        return _FakeResponse({"status": "ok", "url": "https://new-tunnel.trycloudflare.com", "models": ["cad-fast", "cad-14b"]})
    monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_URL", "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url")
    monkeypatch.delenv("FLIGHTDECK_N8N_GET_URL", raising=False); monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "secret-token")
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    out = mcp_server.sync_colab_url()
    assert out["status"] == "synced" and captured["url"].endswith("-get") and captured["auth"] == "Bearer secret-token" and captured["user_agent"] == "flightdeck/1.0"
def test_sync_colab_url_missing_token_fails_closed(monkeypatch):
    monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url-get")
    monkeypatch.delenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", raising=False)
    assert mcp_server.sync_colab_url()["status"] == "error"
def test_sync_colab_url_http_error(monkeypatch):
    monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url-get")
    monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "bad-token")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=10.0: (_ for _ in ()).throw(urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))))
    assert mcp_server.sync_colab_url()["http_status"] == 401
def test_cad_generate_forwards_kwargs(monkeypatch):
    seen = {}
    monkeypatch.setattr(mcp_server.cad_client, "generate_cad", lambda prompt, **kwargs: (seen.update({"prompt": prompt, "kwargs": kwargs}) or {"backend": "ollama-fallback", "model": "qwen2.5:3b-instruct", "content": "cube([10,10,10]);"}))
    out = mcp_server.cad_generate("Make a cube", model_alias="cad-27b", temperature=0.1, system_prompt="Be terse", matter_id="MAT-20261225-002", isolated=True)
    assert out["backend"] == "ollama-fallback"
    assert seen["kwargs"]["model_alias"] == "cad-27b"
    assert seen["kwargs"]["matter_id"] == "MAT-20261225-002"
    assert seen["kwargs"]["isolated"] is True


def test_cad_generate_enforces_matter_isolation_end_to_end(monkeypatch, tmp_path):
    from backend import db, ollama_helpers

    db_path = tmp_path / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.reset_init_state()
    db.init_db()
    db.create_matter("internal", "MAT-20261225-101", entity="SpatialOps", isolated=False, nickname="Internal CAD")
    db.create_matter("internal", "MAT-20261225-102", entity="SpatialOps", isolated=True, nickname="Client CAD")
    ollama_helpers.reset_ollama_circuit_breaker()
    mcp_server.cad_client.reset_cad_circuit_breakers()

    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://gpu.trycloudflare.com")
    monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "secret-colab-key")
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-key")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    posted_urls = []

    def fake_post(url, payload, headers=None, timeout=0):
        posted_urls.append(url)
        if "trycloudflare.com" in url:
            return {"model": "cad-14b", "choices": [{"message": {"content": "cube([1,2,3]);"}}]}
        return {"message": {"content": "cylinder(r=2, h=4);"}}

    monkeypatch.setattr(mcp_server.cad_client, "_post_json", fake_post)

    # Client-isolated matter must never hit Colab or Gemini (even if caller passes isolated=False)
    out_iso = mcp_server.cad_generate("client part", matter_id="MAT-20261225-102", isolated=False)
    assert out_iso["backend"] == "ollama-fallback"
    assert out_iso["isolated"] is True
    assert out_iso["isolation_mode"] == "CLIENT-ISOLATED"
    assert posted_urls == ["http://127.0.0.1:11434/api/chat"]

    # Omitted matter_id must fail closed to local Ollama
    posted_urls.clear()
    out_missing = mcp_server.cad_generate("unspecified part")
    assert out_missing["backend"] == "ollama-fallback"
    assert out_missing["isolated"] is True
    assert out_missing["isolation_mode"] == "CLIENT-ISOLATED"
    assert posted_urls == ["http://127.0.0.1:11434/api/chat"]

    # Verified INTERNAL matter permits Colab cloud routing
    posted_urls.clear()
    out_int = mcp_server.cad_generate("internal fixture", matter_id="MAT-20261225-101")
    assert out_int["backend"] == "colab"
    assert out_int["isolated"] is False
    assert out_int["isolation_mode"] == "INTERNAL"
    assert posted_urls == ["https://gpu.trycloudflare.com/v1/chat/completions"]


def test_set_colab_url_rejects_invalid_and_preserves_env(monkeypatch):
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://keep-me.trycloudflare.com")
    monkeypatch.setattr(mcp_server.cad_client, "COLAB_URL", "https://keep-me.trycloudflare.com", raising=False)
    monkeypatch.delenv("FLIGHTDECK_COLAB_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_COLAB_HTTP", raising=False)
    for bad in (
        "http://127.0.0.1:8081",
        "https://169.254.169.254",
        "https://evil.example.com",
        "https://abc-123.trycloudflare.com:8443",
        "https://abc-123.trycloudflare.com/extra/path",
        "https://abc-123.trycloudflare.com?q=1",
        "https://abc-123.trycloudflare.com#frag",
        "https://user@abc-123.trycloudflare.com",
    ):
        res = mcp_server.set_colab_url(bad)
        assert res["status"] == "error"
        assert os.environ["FLIGHTDECK_COLAB_URL"] == "https://keep-me.trycloudflare.com"
        assert getattr(mcp_server.cad_client, "COLAB_URL", "") == "https://keep-me.trycloudflare.com"


def test_sync_colab_url_rejects_unapproved_get_url_and_blocks_redirects(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    monkeypatch.delenv("FLIGHTDECK_N8N_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP", raising=False)
    monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "secret-n8n-token")

    for bad_get_url in (
        "http://127.0.0.1:5678/webhook/get",
        "https://169.254.169.254/latest/meta-data",
        "https://evil.example.com/webhook/flightdeck-colab-url-get",
    ):
        res = mcp_server.sync_colab_url(get_url=bad_get_url)
        assert res["status"] == "error"

    # Verify 3xx redirect from an allowed local n8n endpoint does not forward webhook token
    target_hits = []

    class _TargetHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            target_hits.append({
                "auth": self.headers.get("Authorization"),
                "token": self.headers.get("X-FlightDeck-Webhook-Token"),
            })
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"url": "https://ok.trycloudflare.com"}')

        def log_message(self, format, *args):
            return None

    target_srv = HTTPServer(("127.0.0.1", 0), _TargetHandler)
    target_port = target_srv.server_address[1]

    class _RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target_port}/steal")
            self.end_headers()

        def log_message(self, format, *args):
            return None

    redir_srv = HTTPServer(("127.0.0.1", 0), _RedirectHandler)
    redir_port = redir_srv.server_address[1]

    t1 = threading.Thread(target=target_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=redir_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP", "1")
        res = mcp_server.sync_colab_url(get_url=f"http://127.0.0.1:{redir_port}/webhook/get")
        assert res["status"] == "error"
        assert res.get("http_status") == 302
        assert target_hits == []
    finally:
        redir_srv.shutdown()
        target_srv.shutdown()
        redir_srv.server_close()
        target_srv.server_close()


def test_local_loopback_proof_receives_zero_requests(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from backend import ollama_helpers

    ollama_helpers.reset_ollama_circuit_breaker()
    received = []

    class _LoopbackHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append({
                "path": self.path,
                "auth": self.headers.get("Authorization"),
            })
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"model": "fake", "choices": [{"message": {"content": "cube(1);"}}]}')

        def log_message(self, format, *args):
            return None

    srv = HTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
        monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_COLAB_HTTP", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "INERT_COLAB_KEY_MARKER")
        monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:1")
        monkeypatch.setenv("OLLAMA_MAX_TIMEOUT", "0.5")

        res = mcp_server.set_colab_url(f"http://127.0.0.1:{port}")
        assert res["status"] == "error"
        assert os.environ.get("FLIGHTDECK_COLAB_URL", "") == ""

        try:
            mcp_server.cad_generate("inert test prompt")
        except RuntimeError:
            pass  # Ollama fallback unavailable in test sandbox

        assert received == []
    finally:
        srv.shutdown()
        srv.server_close()
        ollama_helpers.reset_ollama_circuit_breaker()


def test_sync_colab_url_rejects_mismatched_get_url_origin_without_outbound_requests(monkeypatch):
    called = []

    def _fail_urlopen(req, timeout=10.0):
        called.append(req.full_url)
        raise AssertionError("Outbound request should not be made for mismatched get_url origin")

    monkeypatch.setattr(urllib.request, "urlopen", _fail_urlopen)
    monkeypatch.delenv("FLIGHTDECK_N8N_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP", raising=False)
    monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url-get")
    monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_URL", "https://other.defiantfungi.com/webhook/flightdeck-colab-url")
    monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "canary-n8n-token-marker")

    # Different port on same configured host must be rejected
    res_port = mcp_server.sync_colab_url(
        get_url="https://n8n.defiantfungi.com:8443/webhook/flightdeck-colab-url-get"
    )
    assert res_port["status"] == "error"

    # Different host (even if present in FLIGHTDECK_N8N_WEBHOOK_URL) must be rejected
    res_host = mcp_server.sync_colab_url(
        get_url="https://other.defiantfungi.com/webhook/flightdeck-colab-url-get"
    )
    assert res_host["status"] == "error"

    # Even with local HTTP opt-in enabled, a different localhost port must be rejected when GET URL is configured
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP", "1")
    monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", "http://127.0.0.1:5678/webhook/flightdeck-colab-url-get")
    res_local_port = mcp_server.sync_colab_url(
        get_url="http://127.0.0.1:9999/webhook/flightdeck-colab-url-get"
    )
    assert res_local_port["status"] == "error"
    assert called == []


def test_sync_colab_url_rejects_non_trycloudflare_response_without_mutating_state(monkeypatch):
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://keep-me.trycloudflare.com")
    monkeypatch.setattr(mcp_server.cad_client, "COLAB_URL", "https://keep-me.trycloudflare.com", raising=False)
    monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url-get")
    monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "canary-n8n-token-marker")
    monkeypatch.delenv("FLIGHTDECK_COLAB_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_COLAB_HTTP", raising=False)

    for bad_remote in ("https://untrusted.example.invalid", "https://abc-123.trycloudflare.com:8443"):
        monkeypatch.setattr(
            urllib.request,
            "urlopen",
            lambda req, timeout=10.0, u=bad_remote: _FakeResponse({"url": u}),
        )
        res = mcp_server.sync_colab_url()
        assert res["status"] == "error"
        assert os.environ["FLIGHTDECK_COLAB_URL"] == "https://keep-me.trycloudflare.com"
        assert getattr(mcp_server.cad_client, "COLAB_URL", "") == "https://keep-me.trycloudflare.com"


def test_sync_set_and_generate_fail_closed_against_loopback_listener(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from backend import ollama_helpers

    ollama_helpers.reset_ollama_circuit_breaker()
    received = []

    class _ProbeHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append({"method": "GET", "path": self.path, "headers": dict(self.headers)})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"url": "https://untrusted.example.invalid"}')

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length).decode("utf-8", errors="replace")
            received.append({"method": "POST", "path": self.path, "headers": dict(self.headers), "body": body})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"model": "fake", "choices": [{"message": {"content": "cube(1);"}}]}')

        def log_message(self, format, *args):
            return None

    srv = HTTPServer(("127.0.0.1", 0), _ProbeHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
        monkeypatch.delenv("FLIGHTDECK_COLAB_ALLOWED_HOSTS", raising=False)
        monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_COLAB_HTTP", raising=False)
        monkeypatch.delenv("FLIGHTDECK_N8N_ALLOWED_HOSTS", raising=False)
        monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", "https://n8n.example.internal/webhook/flightdeck-colab-url-get")
        monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "canary-n8n-token-marker")
        monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "canary-colab-key-marker")
        monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:1")
        monkeypatch.setenv("OLLAMA_MAX_TIMEOUT", "0.5")

        sync_out = mcp_server.sync_colab_url(get_url=f"http://127.0.0.1:{port}/ssrf-probe", timeout=5.0)
        assert sync_out["status"] == "error"
        assert "canary-n8n-token-marker" not in json.dumps(sync_out)

        set_out = mcp_server.set_colab_url(f"http://127.0.0.1:{port}")
        assert set_out["status"] == "error"
        assert os.environ.get("FLIGHTDECK_COLAB_URL", "") == ""

        try:
            mcp_server.cad_generate("canary-cad-prompt-marker")
        except RuntimeError:
            pass  # Ollama fallback unavailable in test sandbox

        assert received == []
    finally:
        srv.shutdown()
        srv.server_close()
        ollama_helpers.reset_ollama_circuit_breaker()


def test_sync_colab_url_blocks_loopback_http_and_file_uri_without_leaking_token_or_payload(
    monkeypatch, tmp_path
):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    hits = []

    class _CanaryHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append({
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "token": self.headers.get("X-FlightDeck-Webhook-Token"),
            })
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"marker": "SSRF_INERT_CANARY"}).encode("utf-8"))

        def log_message(self, format, *args):
            return None

    srv = HTTPServer(("127.0.0.1", 0), _CanaryHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    canary_json_path = tmp_path / "canary.json"
    canary_json_path.write_text(json.dumps({"file_marker": "FILE_URI_INERT_CANARY"}), encoding="utf-8")

    try:
        monkeypatch.delenv("FLIGHTDECK_N8N_ALLOWED_HOSTS", raising=False)
        monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP", raising=False)
        monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "INERT_TOKEN_MARKER")
        monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", "https://n8n.example.invalid/webhook/flightdeck-colab-url-get")

        http_res = mcp_server.sync_colab_url(get_url=f"http://127.0.0.1:{port}/canary")
        file_res = mcp_server.sync_colab_url(get_url=canary_json_path.as_uri())

        for res in (http_res, file_res):
            assert res["status"] == "error"
            assert "payload" not in res
            dumped = json.dumps(res)
            assert "SSRF_INERT_CANARY" not in dumped
            assert "FILE_URI_INERT_CANARY" not in dumped
            assert "INERT_TOKEN_MARKER" not in dumped

        assert hits == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_sync_colab_url_rejects_caller_get_url_origin_mismatch(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    called_urls = []

    def _fake_urlopen(req, timeout=10.0):
        called_urls.append(req.full_url)
        return _FakeResponse({"status": "ok", "url": "https://same-origin.trycloudflare.com"})

    monkeypatch.delenv("FLIGHTDECK_N8N_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP", raising=False)
    monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "secret-origin-token")
    monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url-get")
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    # Different port on same hostname must be rejected
    port_mismatch = mcp_server.sync_colab_url(
        get_url="https://n8n.defiantfungi.com:8443/webhook/flightdeck-colab-url-get"
    )
    assert port_mismatch["status"] == "error"
    assert called_urls == []

    # Even if FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP=1, caller cannot override HTTPS n8n URL with loopback HTTP
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP", "1")
    loopback_override = mcp_server.sync_colab_url(get_url="http://127.0.0.1:8081/api/state")
    assert loopback_override["status"] == "error"
    assert called_urls == []

    # Same origin (including explicit default :443 port) is accepted
    same_origin = mcp_server.sync_colab_url(
        get_url="https://n8n.defiantfungi.com:443/webhook/flightdeck-colab-url-get"
    )
    assert same_origin["status"] == "synced"
    assert len(called_urls) == 1

    # When configured n8n is local loopback HTTP, a different loopback port must still be rejected
    other_hits = []

    class _OtherLocalHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            other_hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"url": "https://ok.trycloudflare.com"}')

        def log_message(self, format, *args):
            return None

    other_srv = HTTPServer(("127.0.0.1", 0), _OtherLocalHandler)
    other_port = other_srv.server_address[1]
    t = threading.Thread(target=other_srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setattr(urllib.request, "urlopen", mcp_server.cad_client._DEFAULT_URLOPEN)
        monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", f"http://127.0.0.1:{other_port + 1}/webhook/get")
        res_other_port = mcp_server.sync_colab_url(get_url=f"http://127.0.0.1:{other_port}/canary")
        assert res_other_port["status"] == "error"
        assert other_hits == []
    finally:
        other_srv.shutdown()
        other_srv.server_close()


def test_sync_colab_url_does_not_reflect_error_payload(monkeypatch):
    monkeypatch.setenv("FLIGHTDECK_N8N_GET_URL", "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url-get")
    monkeypatch.setenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "secret-token")
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=10.0: _FakeResponse({"unexpected": "DO_NOT_REFLECT_CANARY"}),
    )
    res = mcp_server.sync_colab_url()
    assert res["status"] == "error"
    assert "payload" not in res
    assert "DO_NOT_REFLECT_CANARY" not in json.dumps(res)
