"""Tests for centralized Ollama circuit breaker, concurrency safety, CAD fallback, and proxy routes."""
from __future__ import annotations

import http.client
import json
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import app as flightdeck_app  # noqa: E402
from backend import colab_cad_client as cad_client  # noqa: E402
from backend import integrations as integ  # noqa: E402
from backend import ollama_helpers  # noqa: E402


class _FakeHTTPResponse:
    def __init__(self, payload: Dict[str, Any], status: int = 200) -> None:
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers: Dict[str, str] = {}

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *args: Any) -> bool:
        return False


def test_docker_compose_declares_ollama_circuit_cooldown() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "OLLAMA_CIRCUIT_COOLDOWN=${OLLAMA_CIRCUIT_COOLDOWN:-15.0}" in compose


def test_colab_cad_client_routes_through_ollama_chat_and_clamps_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:3b-instruct")
    monkeypatch.setenv("OLLAMA_MAX_TIMEOUT", "4.5")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    seen_requests: List[Dict[str, Any]] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        url = req.full_url
        seen_requests.append({"url": url, "timeout": timeout})
        if url.endswith("/api/tags"):
            return _FakeHTTPResponse({"models": [{"name": "qwen2.5:3b-instruct"}]})
        if url.endswith("/api/chat"):
            return _FakeHTTPResponse({"model": "qwen2.5:3b-instruct", "message": {"content": "cube([20, 20, 5]);"}})
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    out = cad_client.generate_cad("make a 20mm plate")
    assert out["backend"] == "ollama-fallback"
    assert out["model"] == "qwen2.5:3b-instruct"
    assert "cube" in out["content"]
    chat_reqs = [r for r in seen_requests if r["url"].endswith("/api/chat")]
    assert len(chat_reqs) == 1
    assert chat_reqs[0]["timeout"] <= 4.5
    ollama_helpers.reset_ollama_circuit_breaker()


def test_colab_cad_client_trips_and_fast_fails_within_100ms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    calls = {"n": 0}

    def fail_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        calls["n"] += 1
        raise TimeoutError("ollama offline")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)

    with pytest.raises(RuntimeError):
        cad_client.generate_cad("bracket 1")
    assert calls["n"] == 1
    assert ollama_helpers.is_ollama_circuit_open() is True

    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="circuit breaker open"):
        cad_client.generate_cad("bracket 2")
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert elapsed_ms < 100.0
    assert calls["n"] == 1
    ollama_helpers.reset_ollama_circuit_breaker()


def test_concurrent_ollama_breaker_and_tags_cache_thread_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        if req.full_url.endswith("/api/tags"):
            return _FakeHTTPResponse({"models": [{"name": "qwen2.5:3b-instruct"}]})
        raise TimeoutError("simulated chat stall")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    def worker(idx: int) -> Any:
        if idx % 3 == 0:
            return ollama_helpers.get_ollama_tags()
        if idx % 3 == 1:
            return ollama_helpers.ollama_chat([{"role": "user", "content": f"ping {idx}"}])
        return ollama_helpers.is_ollama_circuit_open()

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(worker, range(48)))

    assert len(results) == 48
    assert isinstance(ollama_helpers._BREAKER_STATE["tags_cache"], tuple)
    assert isinstance(ollama_helpers._BREAKER_STATE["trip_until"], float)
    ollama_helpers.reset_ollama_circuit_breaker()


def test_concurrent_embed_circuit_breaker_thread_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    def fail_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        time.sleep(0.002)
        raise TimeoutError("embed stalled")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)

    with ThreadPoolExecutor(max_workers=12) as pool:
        outcomes = list(pool.map(lambda i: integ.embed_768(f"chunk {i}"), range(36)))

    assert len(outcomes) == 36
    assert all(vec == [] for vec, _ in outcomes)
    assert any(src == "ollama_circuit_open" for _, src in outcomes)
    assert all(src in {"ollama_unavailable", "ollama_circuit_open"} for _, src in outcomes)
    integ.reset_embed_circuit_breaker()


def test_ollama_proxy_endpoints_auth_and_circuit_breaker_e2e(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from http.server import ThreadingHTTPServer

    ollama_helpers.reset_ollama_circuit_breaker()
    integ.reset_embed_circuit_breaker()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "proxy-test-token-726")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _req(
        method: str,
        path: str,
        body: Dict[str, Any] | None = None,
        headers: Dict[str, str] | None = None,
    ) -> tuple[int, Dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            hdrs = dict(headers or {})
            raw = None
            if body is not None:
                raw = json.dumps(body).encode("utf-8")
                hdrs["Content-Type"] = "application/json"
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            return resp.status, data
        finally:
            conn.close()

    auth_hdr = {"X-FlightDeck-Token": "proxy-test-token-726"}

    try:
        # 1. Unauthenticated requests must be rejected with 401 or 403
        assert _req("GET", "/api/ollama/tags")[0] in (401, 403)
        assert _req("POST", "/api/ollama/embeddings", {"prompt": "hello"})[0] in (401, 403)
        assert _req("POST", "/api/ollama/chat", {"prompt": "hello"})[0] in (401, 403)

        # 2. Authenticated requests succeed when local Ollama is healthy
        def healthy_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            if req.full_url.endswith("/api/tags"):
                return _FakeHTTPResponse({"models": [{"name": "qwen2.5:3b-instruct"}]})
            if req.full_url.endswith("/api/embeddings"):
                return _FakeHTTPResponse({"embedding": [0.25] * 768})
            if req.full_url.endswith("/api/chat"):
                return _FakeHTTPResponse({"model": "qwen2.5:3b-instruct", "message": {"content": "TL;DR: Ready."}})
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        monkeypatch.setattr(urllib.request, "urlopen", healthy_urlopen)

        st_tags, tags_data = _req("GET", "/api/ollama/tags", headers=auth_hdr)
        assert st_tags == 200
        assert tags_data["ok"] is True
        assert tags_data["models"] == [{"name": "qwen2.5:3b-instruct"}]

        st_emb, emb_data = _req("POST", "/api/ollama/embeddings", {"prompt": "catalog doc"}, headers=auth_hdr)
        assert st_emb == 200
        assert emb_data["ok"] is True
        assert len(emb_data["embedding"]) == 768

        st_chat, chat_data = _req("POST", "/api/ollama/chat", {"prompt": "status check"}, headers=auth_hdr)
        assert st_chat == 200
        assert chat_data["ok"] is True
        assert chat_data["output"] == "TL;DR: Ready."

        # 3. Simulated Ollama downtime trips circuit breakers and fast-fails (<100ms) on 2nd request
        ollama_helpers.reset_ollama_circuit_breaker()
        integ.reset_embed_circuit_breaker()
        down_calls = {"n": 0}

        def offline_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> Any:
            down_calls["n"] += 1
            raise TimeoutError("ollama server stopped")

        monkeypatch.setattr(urllib.request, "urlopen", offline_urlopen)

        # First chat call trips shared generation/tags breaker
        st_c1, d_c1 = _req("POST", "/api/ollama/chat", {"prompt": "hi"}, headers=auth_hdr)
        assert st_c1 == 503
        assert d_c1["degraded"] is True
        assert d_c1["circuit_open"] is True
        assert down_calls["n"] == 1

        # Second call to /api/ollama/tags and /api/ollama/chat fast-fail in <100ms with zero Ollama hits
        t0 = time.monotonic()
        st_t2, d_t2 = _req("GET", "/api/ollama/tags", headers=auth_hdr)
        st_c2, d_c2 = _req("POST", "/api/ollama/chat", {"prompt": "hi again"}, headers=auth_hdr)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert st_t2 == 503 and d_t2["error"] == "ollama_circuit_open"
        assert st_c2 == 503 and d_c2["error"] == "ollama_circuit_open"
        assert elapsed_ms < 100.0
        assert down_calls["n"] == 1

        # First embedding call trips embed breaker; second fast-fails in <100ms with empty vector (no dummy fallback)
        st_e1, d_e1 = _req("POST", "/api/ollama/embeddings", {"prompt": "doc 1"}, headers=auth_hdr)
        assert st_e1 == 503
        assert d_e1["embedding"] == []
        assert down_calls["n"] == 2

        t1 = time.monotonic()
        st_e2, d_e2 = _req("POST", "/api/ollama/embeddings", {"prompt": "doc 2"}, headers=auth_hdr)
        embed_elapsed_ms = (time.monotonic() - t1) * 1000.0
        assert st_e2 == 503
        assert d_e2["circuit_open"] is True
        assert d_e2["error"] == "ollama_circuit_open"
        assert d_e2["embedding"] == []
        assert embed_elapsed_ms < 100.0
        assert down_calls["n"] == 2
    finally:
        server.shutdown()
        server.server_close()
        ollama_helpers.reset_ollama_circuit_breaker()
        integ.reset_embed_circuit_breaker()
