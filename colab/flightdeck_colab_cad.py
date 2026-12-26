# @title SpatialOps FlightDeck — Multi-Model Abliterated CAD Server (Colab Include)
import datetime, gc, hashlib, json, os, re, socket, subprocess, tempfile, threading, time, urllib.error, urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_N8N_WEBHOOK_URL = "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url"

PINNED_PIP_PACKAGES = (
    "fastapi==0.168.5",
    "uvicorn==0.58.0",
    "pydantic==2.14.4",
    "huggingface_hub==2.8.0",
    "llama-cpp-python==0.3.38",
)
CLOUDFLARED_VERSION = "2026.12.2"
CLOUDFLARED_URL = f"https://github.com/cloudflare/cloudflared/releases/download/{CLOUDFLARED_VERSION}/cloudflared-linux-amd64"
CLOUDFLARED_SHA256 = "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2"


def _verify_file_sha256(file_path: Path, expected_sha256: str) -> None:
    """Verify a downloaded file's SHA-256 digest before granting execute permissions."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    expected = expected_sha256.lower()
    if actual != expected:
        raise RuntimeError(
            f"SHA-256 mismatch for {file_path}: expected {expected}, got {actual}"
        )


def _install_cloudflared(
    target_path: Path = Path("/usr/local/bin/cloudflared"),
    url: str = CLOUDFLARED_URL,
    expected_sha256: str = CLOUDFLARED_SHA256,
) -> None:
    """Download pinned cloudflared binary, verify its SHA-256 digest, then chmod +x and install."""
    tmp_path = target_path.with_name(f".{target_path.name}.tmp")
    try:
        subprocess.run(["wget", "-q", url, "-O", str(tmp_path)], check=True)
        subprocess.run(
            ["sha256sum", "-c", "-"],
            input=f"{expected_sha256}  {tmp_path}\n",
            text=True,
            check=True,
        )
        if tmp_path.exists():
            _verify_file_sha256(tmp_path, expected_sha256)
        subprocess.run(["chmod", "+x", str(tmp_path)], check=True)
        if tmp_path.exists():
            os.replace(tmp_path, target_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _colab_secret(name: str, default: str = "") -> str:
    """Read an optional Colab Secret, returning its default when it is not configured."""
    try:
        from google.colab import userdata
    except ImportError:
        return default
    try:
        value = userdata.get(name)
    except Exception as exc:
        if type(exc).__name__ == "SecretNotFoundError":
            return default
        raise
    return str(value).strip() if value else default


if os.getenv("FLIGHTDECK_SKIP_BOOTSTRAP") != "1":
    subprocess.run(["pip", "install", "-q", *PINNED_PIP_PACKAGES], check=True)
    if not Path("/usr/local/bin/cloudflared").exists():
        _install_cloudflared()

def _resolve_model_dir() -> Path:
    """Resolve model cache directory without failing on non-Colab systems where /content is not writable."""
    configured = os.environ.get("FLIGHTDECK_MODEL_DIR", "").strip()
    if configured:
        return Path(configured)
    try:
        from google.colab import drive
        drive.mount("/content/drive", force_remount=False)
        return Path("/content/drive/MyDrive/flightdeck_models")
    except Exception:
        content_root = Path("/content")
        if content_root.is_dir() and os.access(content_root, os.W_OK):
            return content_root / "flightdeck_models"
        return Path(tempfile.gettempdir()) / "flightdeck_models"


def _ensure_model_dir(path: Optional[Path] = None) -> Path:
    """Create the model directory on demand at runtime, falling back to a writable temp dir."""
    target = path or MODEL_DIR
    try:
        target.mkdir(parents=True, exist_ok=True)
        return target
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "flightdeck_models"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


MODEL_DIR = _resolve_model_dir()

from fastapi import Depends, FastAPI, Header, HTTPException
from huggingface_hub import hf_hub_download
from llama_cpp import Llama
from pydantic import BaseModel
import uvicorn

API_KEY = os.environ.get("FLIGHTDECK_COLAB_KEY", "").strip() or _colab_secret("FLIGHTDECK_COLAB_KEY")
HF_TOKEN = os.environ.get("HF_TOKEN") or _colab_secret("HF_TOKEN")
N8N_WEBHOOK_URL = (
    os.environ.get("FLIGHTDECK_N8N_WEBHOOK_URL", "").strip()
    or _colab_secret("FLIGHTDECK_N8N_WEBHOOK_URL", DEFAULT_N8N_WEBHOOK_URL)
)
N8N_WEBHOOK_TOKEN = (
    os.environ.get("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "").strip()
    or _colab_secret("FLIGHTDECK_N8N_WEBHOOK_TOKEN")
)

MODEL_REGISTRY: Dict[str, Dict[str, Any]] = {
    "cad-fast": {"repo_id": "richardyoung/Qwen2.5-7B-Instruct-abliterated-GGUF", "filename": "Qwen2.5-7B-Instruct-abliterated-Q4_K_M.gguf", "n_ctx": 8192, "temperature": 0.25},
    "cad-14b": {"repo_id": "richardyoung/qwen3-14b-abliterated-GGUF", "filename": "qwen3-14b-abliterated.Q4_K_M.gguf", "n_ctx": 8192, "temperature": 0.25},
    "cad-27b": {"repo_id": "huihui-ai/Huihui-Qwen3.8-27B-abliterated-GGUF", "filename": "Huihui-Qwen3.8-27B-abliterated.UD-Q4_K_XL.gguf", "n_ctx": 8192, "temperature": 0.2},
}
DEFAULT_MODEL = "cad-14b"

class ModelManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.active_name: Optional[str] = None
        self.llm: Optional[Llama] = None

    def get_model(self, alias: str):
        if alias not in MODEL_REGISTRY:
            raise HTTPException(status_code=404, detail=f"Unknown model alias '{alias}'")
        with self.lock:
            if self.active_name == alias and self.llm is not None:
                return self.llm, MODEL_REGISTRY[alias]
            if self.llm is not None:
                del self.llm; self.llm = None; self.active_name = None; gc.collect()
            spec = MODEL_REGISTRY[alias]
            model_dir = _ensure_model_dir(MODEL_DIR)
            model_path = hf_hub_download(repo_id=spec["repo_id"], filename=spec["filename"], local_dir=str(model_dir), token=HF_TOKEN)
            self.llm = Llama(model_path=model_path, n_gpu_layers=-1, n_ctx=spec["n_ctx"], flash_attn=True, verbose=False)
            self.active_name = alias
            return self.llm, spec

manager = ModelManager()
app = FastAPI(title="FlightDeck Multi-Model CAD Worker")

def verify_auth(authorization: Optional[str] = Header(default=None)):
    if not API_KEY:
        raise HTTPException(status_code=503, detail="FLIGHTDECK_COLAB_KEY is not configured")
    if not authorization or authorization != f"Bearer {API_KEY}":
        raise HTTPException(status_code=401, detail="Invalid or missing Bearer token")

class ChatMessage(BaseModel):
    role: str
    content: str

class ChatCompletionRequest(BaseModel):
    model: str = DEFAULT_MODEL
    messages: List[ChatMessage]
    temperature: Optional[float] = None
    max_tokens: int = 2048
    repeat_penalty: float = 1.1
    min_p: float = 0.05

@app.get("/health")
def health():
    return {"status": "ok", "auth_configured": bool(API_KEY), "active_model": manager.active_name, "available_models": list(MODEL_REGISTRY.keys())}

@app.get("/v1/models", dependencies=[Depends(verify_auth)])
def list_models():
    return {"object": "list", "data": [{"id": k, "object": "model", "owned_by": "flightdeck-colab"} for k in MODEL_REGISTRY]}

@app.post("/v1/chat/completions", dependencies=[Depends(verify_auth)])
def chat_completions(req: ChatCompletionRequest):
    llm, spec = manager.get_model(req.model)
    temp = req.temperature if req.temperature is not None else spec["temperature"]
    result = llm.create_chat_completion(messages=[m.model_dump() for m in req.messages], temperature=temp, max_tokens=req.max_tokens, repeat_penalty=req.repeat_penalty, min_p=req.min_p)
    result["model"] = req.model
    return result

def notify_n8n_webhook(public_url: str) -> None:
    webhook_url = os.environ.get("FLIGHTDECK_N8N_WEBHOOK_URL", "").strip() or N8N_WEBHOOK_URL
    webhook_token = os.environ.get("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "").strip() or N8N_WEBHOOK_TOKEN
    if not webhook_url:
        return
    payload = {"service": "flightdeck-cad", "url": public_url, "health_url": f"{public_url}/health", "models": list(MODEL_REGISTRY.keys()), "default_model": DEFAULT_MODEL, "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    headers = {"Content-Type": "application/json", "User-Agent": "flightdeck/1.0"}
    if webhook_token:
        headers["Authorization"] = f"Bearer {webhook_token}"
        headers["X-FlightDeck-Webhook-Token"] = webhook_token
    req = urllib.request.Request(webhook_url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                print(f"[FlightDeck-Colab] n8n webhook notified (HTTP {resp.status}).")
                return
        except urllib.error.HTTPError as exc:
            body = exc.read(4096).decode("utf-8", errors="replace")
            try:
                error_data = json.loads(body)
            except json.JSONDecodeError:
                error_data = {}
            cloudflare_code = error_data.get("error_code")
            cloudflare_name = error_data.get("error_name")
            detail = error_data.get("detail") or error_data.get("message")
            if cloudflare_code or cloudflare_name:
                print(
                    f"[FlightDeck-Colab] n8n webhook rejected by Cloudflare "
                    f"(HTTP {exc.code}, error {cloudflare_code or cloudflare_name}): "
                    f"{detail or 'request blocked by the site security policy'}. "
                    "Check Cloudflare security rules/browser-signature blocking for the webhook host."
                )
            else:
                hint = "Check the webhook URL and n8n header-auth credential."
                if exc.code == 403:
                    hint += " If Cloudflare returned this response, review its access/security rules."
                print(f"[FlightDeck-Colab] n8n webhook rejected (HTTP {exc.code}). {hint}")
            return
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"[FlightDeck-Colab] n8n webhook attempt {attempt}/3 failed: {exc}")
            if attempt < 3:
                time.sleep(2 * attempt)

def _find_available_port(host: str = "127.0.0.1", preferred_port: int = 8000) -> int:
    """Use the preferred worker port when free, otherwise ask the OS for an ephemeral port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((host, preferred_port))
            return preferred_port
        except OSError:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as fallback:
                fallback.bind((host, 0))
                return int(fallback.getsockname()[1])


def _wait_for_worker_health(url: str, server_thread: threading.Thread, timeout: float = 30.0) -> bool:
    """Wait until the local worker responds before starting or publishing its tunnel."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and server_thread.is_alive():
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                data = json.loads(response.read().decode("utf-8"))
            if data.get("status") == "ok":
                return True
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            pass
        time.sleep(0.25)
    return False


if __name__ == "__main__":
    worker_host = "127.0.0.1"
    worker_port = _find_available_port(worker_host)
    server_thread = threading.Thread(
        target=lambda: uvicorn.run(app, host=worker_host, port=worker_port, log_level="warning"),
        daemon=True,
    )
    server_thread.start()
    local_health_url = f"http://{worker_host}:{worker_port}/health"
    if not _wait_for_worker_health(local_health_url, server_thread):
        raise RuntimeError(f"FlightDeck worker failed to become healthy at {local_health_url}; no tunnel was started.")
    print(f"[FlightDeck-Colab] Worker is healthy on port {worker_port}.")
    tunnel_proc = subprocess.Popen(["/usr/local/bin/cloudflared", "tunnel", "--url", f"http://{worker_host}:{worker_port}", "--no-autoupdate"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    public_url = None
    for _ in range(40):
        line = tunnel_proc.stdout.readline()
        if not line: break
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
        if m: public_url = m.group(0); break
    if public_url:
        print(f"\nFLIGHTDECK_COLAB_URL = {public_url}\nHealth check = {public_url}/health\n")
        threading.Thread(target=notify_n8n_webhook, args=(public_url,), daemon=True).start()
    try:
        while True: time.sleep(30)
    except KeyboardInterrupt:
        tunnel_proc.terminate()
