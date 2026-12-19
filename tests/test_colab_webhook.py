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
        calls.append({"url": req.full_url, "auth": req.get_header("Authorization"), "body": json.loads(req.data.decode("utf-8"))})
        return _DummyResp(status=200)
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    mod.notify_n8n_webhook("https://demo-tunnel.trycloudflare.com")
    assert len(calls) == 1 and calls[0]["auth"] == "Bearer tok-123" and calls[0]["body"]["service"] == "flightdeck-cad"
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
def test_notify_n8n_webhook_skips_when_unset(monkeypatch):
    mod = _load_colab_module_with_stubs(monkeypatch, {"FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""})
    called = {"count": 0}
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=10: (called.__setitem__("count", called["count"] + 1) or _DummyResp(status=200)))
    mod.notify_n8n_webhook("https://skip-tunnel.trycloudflare.com")
    assert called["count"] == 0

