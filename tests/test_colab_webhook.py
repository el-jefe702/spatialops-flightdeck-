import importlib.util, json, sys, types, urllib.error
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
COLAB_SCRIPT = ROOT / "colab" / "flightdeck_colab_cad.py"
def _load_colab_module_with_stubs(monkeypatch, env_vars: dict):
    fake_fastapi = types.ModuleType("fastapi")
    class _FakeApp:
        def __init__(self, *a, **kw): pass
        def get(self, *a, **kw): return lambda fn: fn
        def post(self, *a, **kw): return lambda fn: fn
    class _FakeHTTPException(Exception):
        def __init__(self, status_code: int, detail: str): self.status_code, self.detail = status_code, detail
    fake_fastapi.FastAPI, fake_fastapi.Depends, fake_fastapi.Header, fake_fastapi.HTTPException = _FakeApp, (lambda dep: dep), (lambda default=None: default), _FakeHTTPException
    fake_hf, fake_llama, fake_pydantic, fake_uvicorn = types.ModuleType("huggingface_hub"), types.ModuleType("llama_cpp"), types.ModuleType("pydantic"), types.ModuleType("uvicorn")
    fake_hf.hf_hub_download, fake_llama.Llama, fake_pydantic.BaseModel, fake_uvicorn.run = (lambda *a, **kw: ""), object, object, (lambda *a, **kw: None)
    monkeypatch.setitem(sys.modules, "fastapi", fake_fastapi)
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)
    monkeypatch.setitem(sys.modules, "llama_cpp", fake_llama)
    monkeypatch.setitem(sys.modules, "pydantic", fake_pydantic)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setattr("subprocess.run", lambda *a, **kw: types.SimpleNamespace(returncode=0))
    for k, v in env_vars.items():
        if v is None: monkeypatch.delenv(k, raising=False)
        else: monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location("flightdeck_colab_cad_test", COLAB_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
class _DummyResp:
    def __init__(self, status: int = 200): self.status = status
    def __enter__(self): return self
    def __exit__(self, *a): return False
def test_notify_n8n_webhook_headers_and_payload(monkeypatch):
    mod = _load_colab_module_with_stubs(monkeypatch, {"FLIGHTDECK_N8N_WEBHOOK_URL": "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": "tok-123"})
    calls = []
    def _fake_urlopen(req, timeout=10):
        calls.append({"url": req.full_url, "auth": req.get_header("Authorization"), "user_agent": req.get_header("User-agent"), "body": json.loads(req.data.decode("utf-8"))})
        return _DummyResp(status=200)
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    mod.notify_n8n_webhook("https://demo-tunnel.trycloudflare.com")
    assert len(calls) == 1 and calls[0]["auth"] == "Bearer tok-123" and calls[0]["user_agent"] == "flightdeck/1.0" and calls[0]["body"]["service"] == "flightdeck-cad"
def test_notify_n8n_webhook_retries_on_failure(monkeypatch):
    mod = _load_colab_module_with_stubs(monkeypatch, {"FLIGHTDECK_N8N_WEBHOOK_URL": "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": "tok-123"})
    attempts, sleeps = {"count": 0}, []
    def _flaky_urlopen(req, timeout=10):
        attempts["count"] += 1
        if attempts["count"] < 3: raise urllib.error.URLError("temporary outage")
        return _DummyResp(status=200)
    monkeypatch.setattr(urllib.request, "urlopen", _flaky_urlopen)
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))
    mod.notify_n8n_webhook("https://retry-tunnel.trycloudflare.com")
    assert attempts["count"] == 3 and sleeps == [2, 4]
def test_notify_n8n_webhook_does_not_retry_http_403(monkeypatch, capsys):
    mod = _load_colab_module_with_stubs(monkeypatch, {"FLIGHTDECK_N8N_WEBHOOK_URL": "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": "tok-123"})
    attempts = {"count": 0}
    def _forbidden(req, timeout=10):
        attempts["count"] += 1
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, __import__("io").BytesIO(b'{"error_code":1010,"error_name":"browser_signature_banned","detail":"blocked"}'))
    monkeypatch.setattr(urllib.request, "urlopen", _forbidden)
    mod.notify_n8n_webhook("https://blocked-tunnel.trycloudflare.com")
    assert attempts["count"] == 1
    assert "1010" in capsys.readouterr().out

def test_worker_uses_fallback_port_when_preferred_port_is_busy(monkeypatch):
    import socket
    mod = _load_colab_module_with_stubs(monkeypatch, {"FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""})
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        busy_port = occupied.getsockname()[1]
        selected_port = mod._find_available_port(preferred_port=busy_port)
        assert selected_port != busy_port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as verification:
            verification.bind(("127.0.0.1", selected_port))

def test_worker_health_gate_waits_for_healthy_response(monkeypatch):
    mod = _load_colab_module_with_stubs(monkeypatch, {"FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""})
    class _HealthResponse(_DummyResp):
        def read(self): return b'{"status":"ok"}'
    class _AliveThread:
        @staticmethod
        def is_alive(): return True
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=2: _HealthResponse(status=200))
    assert mod._wait_for_worker_health("http://127.0.0.1:8000/health", _AliveThread(), timeout=0.1)

def test_notify_n8n_webhook_uses_default_url_when_unset(monkeypatch):
    mod = _load_colab_module_with_stubs(monkeypatch, {"FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""})
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=10: (calls.append(req.full_url) or _DummyResp(status=200)))
    mod.notify_n8n_webhook("https://fallback-tunnel.trycloudflare.com")
    assert calls == [mod.DEFAULT_N8N_WEBHOOK_URL]

def test_colab_secret_not_found_returns_default(monkeypatch):
    mod = _load_colab_module_with_stubs(monkeypatch, {"FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""})
    google_pkg, colab_pkg = types.ModuleType("google"), types.ModuleType("google.colab")
    class SecretNotFoundError(Exception): pass
    class _UserData:
        @staticmethod
        def get(name): raise SecretNotFoundError(name)
    colab_pkg.userdata = _UserData
    monkeypatch.setitem(sys.modules, "google", google_pkg)
    monkeypatch.setitem(sys.modules, "google.colab", colab_pkg)
    assert mod._colab_secret("MISSING_SECRET", "fallback") == "fallback"

