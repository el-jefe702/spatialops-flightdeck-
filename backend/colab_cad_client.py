#!/usr/bin/env python3
"""CAD generation client: Gemini primary -> optional Colab GPU override -> local Ollama fallback."""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Dict, List, Optional

try:
    from backend import ollama_helpers
except ImportError:
    import ollama_helpers  # type: ignore[no-redef]

CAD_SYSTEM_PROMPT = (
    "You are a precision CAD engineer specializing in parametric OpenSCAD (.scad) "
    "and FreeCAD Python macros. Output valid, manifold code with named top-level "
    "parameters (dim_*, tol_fit), Z-up origin, explicit clearances, and zero placeholder comments."
)


def _post_json(
    url: str,
    payload: Dict[str, Any],
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def generate_cad(
    prompt: str,
    model_alias: str = "cad-14b",
    system_prompt: str = CAD_SYSTEM_PROMPT,
    max_tokens: int = 2048,
    temperature: float = 0.25,
) -> Dict[str, str]:
    colab_url = os.getenv("FLIGHTDECK_COLAB_URL", "").strip().rstrip("/")
    colab_key = os.getenv("FLIGHTDECK_COLAB_KEY", "").strip()
    gemini_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    gemini_model = os.getenv("GEMINI_CAD_MODEL", "gemini-2.5-flash").strip()
    ollama_base = os.getenv("OLLAMA_URL", os.getenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434")).strip().rstrip("/")
    if ollama_base.endswith("/api/generate"):
        ollama_base = ollama_base[: -len("/api/generate")]
    fallback_model = os.getenv("OLLAMA_FALLBACK_MODEL", os.getenv("OLLAMA_MODEL", "qwen2.5:3b-instruct")).strip()
    ollama_timeout = float(os.getenv("OLLAMA_MAX_TIMEOUT", "8.0"))

    messages: List[Dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt},
    ]

    # 1. Optional Colab Multi-Model GPU Worker (only when explicitly configured)
    if colab_url:
        try:
            headers = {"Authorization": f"Bearer {colab_key}"} if colab_key else {}
            resp = _post_json(
                f"{colab_url}/v1/chat/completions",
                payload={
                    "model": model_alias,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                    "repeat_penalty": 1.1,
                    "min_p": 0.05,
                },
                headers=headers,
                timeout=float(os.getenv("COLAB_CAD_TIMEOUT", "180.0")),
            )
            return {
                "backend": "colab",
                "model": str(resp.get("model") or model_alias),
                "content": str(resp["choices"][0]["message"]["content"]),
            }
        except Exception as exc:
            print(f"[FlightDeck-CAD] Colab unreachable ({exc}); trying Gemini/Ollama.", flush=True)

    # 2. Primary cloud path: Gemini API (zero tunnels, zero VRAM limits)
    if gemini_key:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model}:generateContent"
            resp = _post_json(
                url,
                payload={
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": temperature,
                        "maxOutputTokens": max_tokens,
                    },
                },
                headers={"x-goog-api-key": gemini_key},
                timeout=float(os.getenv("GEMINI_CAD_TIMEOUT", "30.0")),
            )
            text = resp["candidates"][0]["content"]["parts"][0]["text"]
            return {
                "backend": "gemini",
                "model": gemini_model,
                "content": str(text),
            }
        except Exception as exc:
            print(f"[FlightDeck-CAD] Gemini unavailable ({exc}); falling back to local Ollama.", flush=True)

    # 3. Fallback: Local Ollama qwen2.5:3b-instruct (strict timeout + shared 15s circuit breaker)
    if ollama_helpers.is_ollama_circuit_open():
        raise RuntimeError("Ollama circuit breaker open (cooldown active); skipping local fallback request.")

    try:
        resp = _post_json(
            f"{ollama_base}/api/chat",
            payload={
                "model": fallback_model,
                "messages": messages,
                "stream": False,
                "options": {"temperature": temperature, "num_predict": max_tokens},
            },
            timeout=ollama_helpers._clamp_timeout(ollama_timeout),
        )
    except Exception as exc:
        ollama_helpers.trip_ollama_circuit_breaker(exc, source="colab_cad_client ollama")
        raise
    return {
        "backend": "ollama-fallback",
        "model": fallback_model,
        "content": str(resp["message"]["content"]),
    }


if __name__ == "__main__":
    out = generate_cad(
        "Create a parametric OpenSCAD NEMA 17 L-bracket with 4mm walls and M3 mounting slots.",
        model_alias="cad-14b",
    )
    print(f"[{out['backend']} | {out['model']}]\n{out['content']}")
