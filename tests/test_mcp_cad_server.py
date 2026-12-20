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
    out = mcp_server.cad_generate("Make a cube", model_alias="cad-27b", temperature=0.1, system_prompt="Be terse")
    assert out["backend"] == "ollama-fallback" and seen["kwargs"]["model_alias"] == "cad-27b"

