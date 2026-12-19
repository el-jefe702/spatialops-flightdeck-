#!/usr/bin/env python3
"""
Local MCP stdio bridge for SpatialOps Flight Deck CAD worker.
Wraps backend/colab_cad_client.py (zero-config Colab GPU primary + 8.0s Ollama fallback).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp.server.fastmcp import FastMCP  # noqa: E402
from backend import colab_cad_client as cad_client  # noqa: E402

mcp = FastMCP("flightdeck-cad")


@mcp.tool()
def cad_health() -> Dict[str, Any]:
    """Return current Colab CAD endpoint configuration and Ollama fallback settings."""
    return {
        "colab_url_configured": bool(os.getenv("FLIGHTDECK_COLAB_URL", "").strip()),
        "colab_url": os.getenv("FLIGHTDECK_COLAB_URL", "").strip(),
        "ollama_url": os.getenv("OLLAMA_URL", os.getenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434")),
        "ollama_model": os.getenv("OLLAMA_FALLBACK_MODEL", os.getenv("OLLAMA_MODEL", "qwen2.5:3b-instruct")),
        "ollama_max_timeout": float(os.getenv("OLLAMA_MAX_TIMEOUT", "8.0")),
    }


@mcp.tool()
def set_colab_url(url: str) -> Dict[str, str]:
    """Update the in-process Colab tunnel URL after a runtime restart."""
    cleaned = str(url or "").strip().rstrip("/")
    os.environ["FLIGHTDECK_COLAB_URL"] = cleaned
    return {"status": "updated", "colab_url": cleaned}


@mcp.tool()
def cad_generate(
    prompt: str,
    model_alias: str = "cad-14b",
    max_tokens: int = 2048,
    temperature: float = 0.25,
    system_prompt: Optional[str] = None,
) -> Dict[str, str]:
    """Generate CAD code via Colab multi-model worker with automatic Ollama fallback."""
    kwargs: Dict[str, Any] = {
        "model_alias": model_alias,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if system_prompt:
        kwargs["system_prompt"] = system_prompt
    return cad_client.generate_cad(prompt, **kwargs)


if __name__ == "__main__":
    mcp.run(transport="stdio")
