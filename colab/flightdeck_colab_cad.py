# @title SpatialOps FlightDeck -- Multi-Model Abliterated CAD Server (Colab Include)
import gc
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# 1. Install dependencies (safe to re-run)
subprocess.run(
    [
        "pip", "install", "-q", "--upgrade",
        "fastapi", "uvicorn", "pydantic", "huggingface_hub", "llama-cpp-python",
    ],
    check=True,
)

# Install cloudflared binary for zero-config HTTPS tunnel
if not Path("/usr/local/bin/cloudflared").exists():
    subprocess.run(
        [
            "wget", "-q",
            "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
            "-O", "/usr/local/bin/cloudflared",
        ],
        check=True,
    )
    subprocess.run(["chmod", "+x", "/usr/local/bin/cloudflared"], check=True)

# 2. Mount Google Drive so GGUFs survive Colab disconnects
try:
    from google.colab import drive
    drive.mount("/content/drive", force_remount=False)
    MODEL_DIR = Path("/content/drive/MyDrive/flightdeck_models")
except Exception:
    MODEL_DIR = Path("/content/flightdeck_models")
MODEL_DIR.mkdir(parents=True, exist_ok=True)

from fastapi import Depends, FastAPI, Header, HTTPException  # noqa: E402
from huggingface_hub import hf_hub_download  # noqa: E402
from llama_cpp import Llama  # noqa: E402
from pydantic import BaseModel  # noqa: E402
import uvicorn  # noqa: E402

# 3. Configuration & Model Registry
API_KEY = os.environ.get("FLIGHTDECK_COLAB_KEY", "")
HF_TOKEN = os.environ.get("HF_TOKEN")  # Optional: set in Colab Secrets

MODEL_REGISTRY: Dict[str, Dict[str, Any]] = {
    "cad-fast": {
        "repo_id": "richardyoung/Qwen2.5-7B-Instruct-abliterated-GGUF",
        "filename": "Qwen2.5-7B-Instruct-abliterated-Q4_K_M.gguf",
        "n_ctx": 8192,
        "temperature": 0.25,
    },
    "cad-14b": {
        "repo_id": "richardyoung/qwen3-14b-abliterated-GGUF",
        "filename": "qwen3-14b-abliterated.Q4_K_M.gguf",
        "n_ctx": 8192,
        "temperature": 0.25,
    },
    "cad-27b": {
        "repo_id": "huihui-ai/Huihui-Qwen3.8-27B-abliterated-GGUF",
        "filename": "Huihui-Qwen3.8-27B-abliterated.UD-Q4_K_XL.gguf",
        "n_ctx": 8192,
        "temperature": 0.2,
    },
}

DEFAULT_MODEL = "cad-14b"


class ModelManager:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active_name: Optional[str] = None
        self.llm: Optional[Llama] = None

    def get_model(self, alias: str) -> tuple[Llama, Dict[str, Any]]:
        if alias not in MODEL_REGISTRY:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown model alias '{alias}'. Available: {list(MODEL_REGISTRY.keys())}",
            )
        with self.lock:
            if self.active_name == alias and self.llm is not None:
                return self.llm, MODEL_REGISTRY[alias]
            if self.llm is not None:
                del self.llm
                self.llm = None
                self.active_name = None
                gc.collect()
            spec = MODEL_REGISTRY[alias]
            print(f"[FlightDeck-Colab] Loading '{alias}' -> {spec['repo_id']} / {spec['filename']}")
            model_path = hf_hub_download(
                repo_id=spec["repo_id"],
                filename=spec["filename"],
                local_dir=str(MODEL_DIR),
                token=HF_TOKEN,
            )
            self.llm = Llama(
                model_path=model_path,
                n_gpu_layers=-1,
                n_ctx=spec["n_ctx"],
                flash_attn=True,
                verbose=False,
            )
            self.active_name = alias
            print(f"[FlightDeck-Colab] '{alias}' ready in VRAM.")
            return self.llm, spec


manager = ModelManager()
app = FastAPI(title="FlightDeck Multi-Model CAD Worker")


def verify_auth(authorization: Optional[str] = Header(default=None)) -> None:
    if not API_KEY:
        raise HTTPException(status_code=503, detail="FLIGHTDECK_COLAB_KEY not set on Colab worker")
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
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "active_model": manager.active_name,
        "available_models": list(MODEL_REGISTRY.keys()),
    }


@app.get("/v1/models", dependencies=[Depends(verify_auth)])
def list_models() -> Dict[str, Any]:
    return {
        "object": "list",
        "data": [{"id": k, "object": "model", "owned_by": "flightdeck-colab"} for k in MODEL_REGISTRY],
    }


@app.post("/v1/chat/completions", dependencies=[Depends(verify_auth)])
def chat_completions(req: ChatCompletionRequest) -> Dict[str, Any]:
    llm, spec = manager.get_model(req.model)
    temp = req.temperature if req.temperature is not None else spec["temperature"]
    result = llm.create_chat_completion(
        messages=[m.model_dump() for m in req.messages],
        temperature=temp,
        max_tokens=req.max_tokens,
        repeat_penalty=req.repeat_penalty,
        min_p=req.min_p,
    )
    result["model"] = req.model
    return result


def run_server() -> None:
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    threading.Thread(target=run_server, daemon=True).start()
    time.sleep(2)
    tunnel_proc = subprocess.Popen(
        ["/usr/local/bin/cloudflared", "tunnel", "--url", "http://127.0.0.1:8000", "--no-autoupdate"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    public_url = None
    for _ in range(40):
        line = tunnel_proc.stdout.readline() if tunnel_proc.stdout else ""
        if not line:
            break
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
        if m:
            public_url = m.group(0)
            break
    if public_url:
        print(f"\nFLIGHTDECK_COLAB_URL = {public_url}")
        print(f"Health check         = {public_url}/health\n")
    else:
        print("Tunnel URL not detected yet. Check cloudflared output.")
    try:
        while True:
            time.sleep(30)
    except KeyboardInterrupt:
        tunnel_proc.terminate()
        print("Tunnel stopped.")
