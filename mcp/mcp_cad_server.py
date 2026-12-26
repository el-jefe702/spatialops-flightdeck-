import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional
from mcp.server.fastmcp import FastMCP

PROJECT_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def _load_project_env(env_file: Path = PROJECT_ENV_FILE) -> None:
    """Load simple KEY=VALUE settings without replacing the parent process environment."""
    try:
        lines = env_file.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        key, separator, value = stripped.partition("=")
        key = key.strip()
        if not separator or not key or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ[key] = value


_load_project_env()

import backend.colab_cad_client as cad_client

mcp = FastMCP("flightdeck-cad")


def _resolve_n8n_get_url() -> str:
    explicit = os.getenv("FLIGHTDECK_N8N_GET_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    post_url = os.getenv("FLIGHTDECK_N8N_WEBHOOK_URL", "").strip().rstrip("/")
    if not post_url:
        n8n_base_url = os.getenv("N8N_URL", "").strip().rstrip("/")
        if n8n_base_url:
            post_url = f"{n8n_base_url}/webhook/flightdeck-colab-url"
    if not post_url:
        return ""
    if post_url.endswith("/flightdeck-colab-url"):
        return f"{post_url}-get"
    return post_url


@mcp.tool()
def cad_health() -> dict:
    """Return current Colab CAD endpoint configuration and Ollama fallback settings."""
    return {
        "colab_url_configured": bool(getattr(cad_client, "COLAB_URL", "")),
        "colab_url": getattr(cad_client, "COLAB_URL", ""),
        "n8n_get_url_configured": bool(_resolve_n8n_get_url()),
        "ollama_url": getattr(cad_client, "OLLAMA_URL", os.getenv("OLLAMA_URL", "")),
        "ollama_model": getattr(cad_client, "OLLAMA_MODEL", os.getenv("OLLAMA_MODEL", "")),
        "ollama_max_timeout": getattr(cad_client, "OLLAMA_MAX_TIMEOUT", 8.0),
    }


@mcp.tool()
def set_colab_url(url: str) -> dict:
    """Update the in-process Colab tunnel URL after a runtime restart."""
    try:
        cleaned = cad_client.validate_colab_url(url)
    except ValueError as exc:
        return {"status": "error", "error": cad_client.sanitize_error_text(exc)}
    cad_client.COLAB_URL = cleaned
    os.environ["FLIGHTDECK_COLAB_URL"] = cleaned
    return {"status": "updated", "colab_url": cleaned}


def _url_origin(url: str) -> tuple[str, str, Optional[int]]:
    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    port = parsed.port
    if port is None:
        if scheme == "https":
            port = 443
        elif scheme == "http":
            port = 80
    return (scheme, hostname, port)


@mcp.tool()
def sync_colab_url(
    get_url: Optional[str] = None,
    token: Optional[str] = None,
    timeout: float = 10.0,
) -> dict:
    """Fetch the latest stored Colab trycloudflare.com URL from n8n and sync in-process."""
    configured_endpoint = _resolve_n8n_get_url()
    override_url = (get_url or "").strip().rstrip("/")
    endpoint = override_url or configured_endpoint
    auth_token = (token if token is not None else os.getenv("FLIGHTDECK_N8N_WEBHOOK_TOKEN", "")).strip()

    if not endpoint:
        return {"status": "error", "error": "FLIGHTDECK_N8N_GET_URL or FLIGHTDECK_N8N_WEBHOOK_URL is not set"}
    if not auth_token:
        return {"status": "error", "error": "FLIGHTDECK_N8N_WEBHOOK_TOKEN is not set"}

    try:
        validated_endpoint = cad_client.validate_n8n_url(endpoint)
    except ValueError as exc:
        return {
            "status": "error",
            "error": f"Invalid n8n endpoint URL: {cad_client.sanitize_error_text(exc, secrets=[auth_token])}",
        }

    if override_url and configured_endpoint:
        try:
            configured_origin = _url_origin(configured_endpoint)
            override_origin = _url_origin(validated_endpoint)
        except ValueError:
            return {
                "status": "error",
                "error": "Configured n8n endpoint URL is malformed",
            }
        if override_origin != configured_origin:
            return {
                "status": "error",
                "error": "n8n get_url origin does not match configured n8n endpoint",
            }

    req = urllib.request.Request(
        validated_endpoint,
        headers={
            "Authorization": f"Bearer {auth_token}",
            "X-FlightDeck-Webhook-Token": auth_token,
            "Accept": "application/json",
            "User-Agent": "flightdeck/1.0",
        },
        method="GET",
    )

    try:
        with cad_client.open_no_redirects(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            data = json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        return {"status": "error", "http_status": exc.code, "error": f"n8n GET failed: HTTP {exc.code}"}
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        safe_err = cad_client.sanitize_error_text(exc, secrets=[auth_token])
        return {"status": "error", "error": f"n8n GET failed: {safe_err}"}

    if not isinstance(data, dict):
        return {"status": "error", "error": "n8n response was not a JSON object"}

    remote_url = str(data.get("url", "")).strip().rstrip("/")
    try:
        validated_remote_url = cad_client.validate_colab_url(remote_url)
    except ValueError as exc:
        return {
            "status": "error",
            "error": f"n8n response missing valid Colab URL: {cad_client.sanitize_error_text(exc, secrets=[auth_token])}",
        }

    updated = set_colab_url(validated_remote_url)
    if updated.get("status") != "updated":
        return updated

    raw_health_url = str(data.get("health_url") or "").strip().rstrip("/")
    health_url = f"{updated['colab_url']}/health"
    if raw_health_url:
        try:
            validated_health = cad_client.validate_colab_url(raw_health_url)
            health_url = validated_health
        except ValueError:
            health_url = f"{updated['colab_url']}/health"

    return {
        "status": "synced",
        "colab_url": updated["colab_url"],
        "health_url": health_url,
        "models": data.get("models", []),
        "updated_at": data.get("updated_at"),
    }


@mcp.tool()
def cad_generate(
    prompt: str,
    model_alias: str = "cad-14b",
    max_tokens: int = 2048,
    temperature: float = 0.25,
    system_prompt: Optional[str] = None,
) -> dict:
    """Generate CAD code via Colab multi-model worker with automatic Ollama fallback."""
    kwargs = {
        "model_alias": model_alias,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if system_prompt:
        kwargs["system_prompt"] = system_prompt
    return cad_client.generate_cad(prompt, **kwargs)


if __name__ == "__main__":
    mcp.run(transport="stdio")
