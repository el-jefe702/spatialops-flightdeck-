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


def test_import_does_not_create_content_model_dir_or_mount_drive(monkeypatch):
    mkdir_calls = []
    mount_calls = []
    orig_mkdir = Path.mkdir

    def _spy_mkdir(self, *args, **kwargs):
        mkdir_calls.append(self)
        return orig_mkdir(self, *args, **kwargs)

    google_pkg, colab_pkg, drive_mod = (
        types.ModuleType("google"),
        types.ModuleType("google.colab"),
        types.ModuleType("google.colab.drive"),
    )
    drive_mod.mount = lambda target, force_remount=False: mount_calls.append((target, force_remount))
    colab_pkg.drive = drive_mod
    monkeypatch.setitem(sys.modules, "google", google_pkg)
    monkeypatch.setitem(sys.modules, "google.colab", colab_pkg)
    monkeypatch.setitem(sys.modules, "google.colab.drive", drive_mod)
    monkeypatch.setattr(Path, "mkdir", _spy_mkdir)

    mod = _load_colab_module_with_stubs(
        monkeypatch,
        {"FLIGHTDECK_MODEL_DIR": None, "FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""},
    )

    assert mkdir_calls == []
    assert mount_calls == []
    assert mod.MODEL_DIR == Path("/content/drive/MyDrive/flightdeck_models")
    assert not Path("/content/flightdeck_models").exists()


def test_flightdeck_model_dir_override_created_lazily_in_get_model(monkeypatch, tmp_path):
    target_dir = tmp_path / "custom_models"
    mod = _load_colab_module_with_stubs(
        monkeypatch,
        {"FLIGHTDECK_MODEL_DIR": str(target_dir), "FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""},
    )

    assert mod.MODEL_DIR == target_dir
    assert not target_dir.exists()

    download_calls = []

    def _fake_download(**kwargs):
        # Directory must already exist when hf_hub_download runs
        assert Path(kwargs["local_dir"]).is_dir()
        download_calls.append(kwargs)
        return str(Path(kwargs["local_dir"]) / kwargs["filename"])

    monkeypatch.setattr(mod, "hf_hub_download", _fake_download)
    monkeypatch.setattr(mod, "Llama", lambda **kwargs: {"loaded_from": kwargs["model_path"]})

    llm, spec = mod.ModelManager().get_model("cad-fast")

    assert target_dir.is_dir()
    assert len(download_calls) == 1
    assert download_calls[0]["local_dir"] == str(target_dir)
    assert llm["loaded_from"] == str(target_dir / spec["filename"])


def test_blank_flightdeck_model_dir_falls_back_to_writable_temp_dir(monkeypatch, tmp_path):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    monkeypatch.setitem(sys.modules, "google", None)
    monkeypatch.setitem(sys.modules, "google.colab", None)

    mod = _load_colab_module_with_stubs(
        monkeypatch,
        {"FLIGHTDECK_MODEL_DIR": "   ", "FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""},
    )

    expected = tmp_path / "flightdeck_models"
    assert mod.MODEL_DIR == expected
    assert not expected.exists()

    ensured = mod._ensure_model_dir()
    assert ensured == expected
    assert expected.is_dir()


def test_readonly_target_falls_back_to_writable_temp_dir(monkeypatch, tmp_path):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    mod = _load_colab_module_with_stubs(
        monkeypatch,
        {"FLIGHTDECK_MODEL_DIR": None, "FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""},
    )

    readonly_path = Path("/content/flightdeck_models")
    orig_mkdir = Path.mkdir

    def _deny_content_mkdir(self, *args, **kwargs):
        if str(self).startswith("/content"):
            raise PermissionError(13, "Permission denied", str(self))
        return orig_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _deny_content_mkdir)

    ensured = mod._ensure_model_dir(readonly_path)
    assert ensured == tmp_path / "flightdeck_models"
    assert ensured.is_dir()


def test_colab_drive_mounted_lazily_in_get_model(monkeypatch, tmp_path):
    mount_calls = []
    google_pkg, colab_pkg, drive_mod = (
        types.ModuleType("google"),
        types.ModuleType("google.colab"),
        types.ModuleType("google.colab.drive"),
    )
    drive_mod.mount = lambda target, force_remount=False: mount_calls.append((target, force_remount))
    colab_pkg.drive = drive_mod
    monkeypatch.setitem(sys.modules, "google", google_pkg)
    monkeypatch.setitem(sys.modules, "google.colab", colab_pkg)
    monkeypatch.setitem(sys.modules, "google.colab.drive", drive_mod)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    mod = _load_colab_module_with_stubs(
        monkeypatch,
        {"FLIGHTDECK_MODEL_DIR": None, "FLIGHTDECK_N8N_WEBHOOK_URL": "", "FLIGHTDECK_N8N_WEBHOOK_TOKEN": ""},
    )
    assert mount_calls == []

    monkeypatch.setattr(mod, "hf_hub_download", lambda **kwargs: str(Path(kwargs["local_dir"]) / kwargs["filename"]))
    monkeypatch.setattr(mod, "Llama", lambda **kwargs: {"loaded_from": kwargs["model_path"]})

    mod.ModelManager().get_model("cad-fast")
    assert mount_calls == [("/content/drive", False)]


