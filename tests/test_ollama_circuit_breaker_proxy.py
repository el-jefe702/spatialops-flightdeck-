"""Tests for centralized Ollama circuit breaker, concurrency safety, CAD fallback, and proxy routes."""
from __future__ import annotations

import http.client
import io
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import app as flightdeck_app  # noqa: E402
from backend import colab_cad_client as cad_client  # noqa: E402
from backend import db as flightdeck_db  # noqa: E402
from backend import health_diagnostics  # noqa: E402
from backend import integrations as integ  # noqa: E402
from backend import ollama_helpers  # noqa: E402


class _FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers: dict[str, str] = {}

    def read(self, size: int = -1) -> bytes:
        return self._raw if size < 0 else self._raw[:size]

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

    seen_requests: list[dict[str, Any]] = []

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
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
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

        # Second call to /api/ollama/tags, /api/ollama/chat, and /api/ollama/embeddings fast-fail in <100ms with zero Ollama hits
        t0 = time.monotonic()
        st_t2, d_t2 = _req("GET", "/api/ollama/tags", headers=auth_hdr)
        st_c2, d_c2 = _req("POST", "/api/ollama/chat", {"prompt": "hi again"}, headers=auth_hdr)
        st_e1, d_e1 = _req("POST", "/api/ollama/embeddings", {"prompt": "doc 1"}, headers=auth_hdr)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert st_t2 == 503 and d_t2["error"] == "ollama_circuit_open" and d_t2["circuit_open"] is True
        assert st_c2 == 503 and d_c2["error"] == "ollama_circuit_open" and d_c2["circuit_open"] is True
        assert st_e1 == 503 and d_e1["error"] == "ollama_circuit_open" and d_e1["circuit_open"] is True
        assert d_e1["embedding"] == []
        assert elapsed_ms < 100.0
        assert down_calls["n"] == 1

        # Reset and verify embedding failure trips shared breaker with circuit_open=True and blocks chat/tags
        ollama_helpers.reset_ollama_circuit_breaker()
        down_calls["n"] = 0

        st_e2, d_e2 = _req("POST", "/api/ollama/embeddings", {"prompt": "doc 2"}, headers=auth_hdr)
        assert st_e2 == 503
        assert d_e2["circuit_open"] is True
        assert d_e2["error"] == "ollama_unavailable"
        assert d_e2["embedding"] == []
        assert down_calls["n"] == 1

        t1 = time.monotonic()
        st_e3, d_e3 = _req("POST", "/api/ollama/embeddings", {"prompt": "doc 3"}, headers=auth_hdr)
        st_c3, d_c3 = _req("POST", "/api/ollama/chat", {"prompt": "hi 3"}, headers=auth_hdr)
        embed_elapsed_ms = (time.monotonic() - t1) * 1000.0
        assert st_e3 == 503 and d_e3["circuit_open"] is True and d_e3["error"] == "ollama_circuit_open"
        assert d_e3["embedding"] == []
        assert st_c3 == 503 and d_c3["circuit_open"] is True and d_c3["error"] == "ollama_circuit_open"
        assert embed_elapsed_ms < 100.0
        assert down_calls["n"] == 1
    finally:
        server.shutdown()
        server.server_close()
        ollama_helpers.reset_ollama_circuit_breaker()
        integ.reset_embed_circuit_breaker()


@pytest.mark.parametrize(
    "tripper",
    ["ollama_chat", "_ollama_generate", "get_ollama_tags", "embed_768", "embed_ollama_batch"],
)
def test_shared_ollama_breaker_across_all_callers(
    monkeypatch: pytest.MonkeyPatch,
    tripper: str,
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    calls = {"n": 0}

    def fail_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        calls["n"] += 1
        raise TimeoutError(f"{tripper} offline")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)

    try:
        if tripper == "ollama_chat":
            res = ollama_helpers.ollama_chat([{"role": "user", "content": "ping"}], resolve_model=False)
            assert res["ok"] is False and res["circuit_open"] is True
        elif tripper == "_ollama_generate":
            out_text, out_src = ollama_helpers._ollama_generate("ping")
            assert (out_text, out_src) == ("", "fallback")
        elif tripper == "get_ollama_tags":
            res = ollama_helpers.get_ollama_tags(force_refresh=True)
            assert res["ok"] is False and res["circuit_open"] is True
        elif tripper == "embed_768":
            vec, src = integ.embed_768("chunk")
            assert (vec, src) == ([], "ollama_unavailable")
        elif tripper == "embed_ollama_batch":
            batch_res = integ.embed_ollama_batch(["chunk 1", "chunk 2"])
            assert batch_res == [([], "ollama_unavailable"), ([], "ollama_unavailable")]

        assert calls["n"] == 1
        assert ollama_helpers.is_ollama_circuit_open() is True

        # Every other Ollama caller must fast-fail without hitting urlopen
        chat_res = ollama_helpers.ollama_chat([{"role": "user", "content": "follow-up"}], resolve_model=False)
        assert chat_res["error"] == "ollama_circuit_open" and chat_res["circuit_open"] is True
        assert ollama_helpers._ollama_generate("follow-up") == ("", "fallback")
        tags_res = ollama_helpers.get_ollama_tags(force_refresh=True)
        assert tags_res["error"] == "ollama_circuit_open" and tags_res["circuit_open"] is True
        assert integ.embed_768("follow-up") == ([], "ollama_circuit_open")
        assert integ.embed_ollama_batch(["a", "b"]) == [([], "ollama_circuit_open"), ([], "ollama_circuit_open")]
        assert calls["n"] == 1

        # reset_embed_circuit_breaker must reset the shared Ollama breaker too
        integ.reset_embed_circuit_breaker()
        assert ollama_helpers.is_ollama_circuit_open() is False
    finally:
        integ.reset_embed_circuit_breaker()


def test_half_open_single_flight_probe_recovery_and_reopen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    try:
        # --- Part 1: Single-flight half-open probe succeeds and closes breaker ---
        monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "0.05")
        ollama_helpers.trip_ollama_circuit_breaker(TimeoutError("initial outage"), source="test")
        assert ollama_helpers.is_ollama_circuit_open() is True
        time.sleep(0.08)

        probe_calls = {"n": 0}
        probe_lock = threading.Lock()
        barrier = threading.Barrier(16, timeout=5.0)

        def slow_healthy_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            with probe_lock:
                probe_calls["n"] += 1
            time.sleep(0.06)
            if req.full_url.endswith("/api/embeddings"):
                return _FakeHTTPResponse({"embedding": [0.5] * 768})
            return _FakeHTTPResponse({"model": "qwen2.5:3b-instruct", "message": {"content": "recovered"}})

        monkeypatch.setattr(urllib.request, "urlopen", slow_healthy_urlopen)

        def worker_recover(idx: int) -> str:
            barrier.wait()
            if idx % 2 == 0:
                res = ollama_helpers.ollama_chat([{"role": "user", "content": f"q {idx}"}], resolve_model=False)
                return "ok" if res.get("ok") else str(res.get("error"))
            _, src = integ.embed_768(f"chunk {idx}")
            return "ok" if src == "ollama" else src

        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(worker_recover, range(16)))

        assert probe_calls["n"] == 1
        assert outcomes.count("ok") == 1
        assert outcomes.count("ollama_circuit_open") == 15
        assert ollama_helpers.is_ollama_circuit_open() is False
        assert ollama_helpers._BREAKER_STATE["state"] == "closed"
        assert ollama_helpers._BREAKER_STATE["probe_in_flight"] is False

        # Subsequent requests resume normal execution
        vec, src = integ.embed_768("post-recovery")
        assert src == "ollama" and len(vec) == 768
        assert probe_calls["n"] == 2

        # --- Part 2: Single-flight half-open probe fails and re-opens breaker for full cooldown ---
        monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "0.05")
        ollama_helpers.trip_ollama_circuit_breaker(TimeoutError("second outage"), source="test")
        time.sleep(0.08)
        monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

        fail_probe_calls = {"n": 0}
        barrier2 = threading.Barrier(16, timeout=5.0)

        def slow_failing_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> Any:
            with probe_lock:
                fail_probe_calls["n"] += 1
            time.sleep(0.06)
            raise TimeoutError("still down")

        monkeypatch.setattr(urllib.request, "urlopen", slow_failing_urlopen)

        def worker_fail(idx: int) -> str:
            barrier2.wait()
            if idx % 2 == 0:
                res = ollama_helpers.ollama_chat([{"role": "user", "content": f"q {idx}"}], resolve_model=False)
                return str(res.get("error"))
            _, src = integ.embed_768(f"chunk {idx}")
            return src

        with ThreadPoolExecutor(max_workers=16) as pool:
            fail_outcomes = list(pool.map(worker_fail, range(16)))

        assert fail_probe_calls["n"] == 1
        assert fail_outcomes.count("ollama_circuit_open") == 15
        assert ollama_helpers.is_ollama_circuit_open() is True
        assert ollama_helpers._BREAKER_STATE["state"] == "open"
        assert ollama_helpers._BREAKER_STATE["probe_in_flight"] is False
        assert float(ollama_helpers._BREAKER_STATE["trip_until"]) > time.monotonic() + 5.0
    finally:
        integ.reset_embed_circuit_breaker()


def test_empty_and_invalid_env_vars_never_raise_value_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_TAGS_TIMEOUT", "")
    monkeypatch.setenv("OLLAMA_EMBED_TIMEOUT", "abc")
    monkeypatch.setenv("OLLAMA_MAX_TIMEOUT", "")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "")
    monkeypatch.setenv("OLLAMA_CAD_TIMEOUT", "")

    assert ollama_helpers.parse_positive_float_env("OLLAMA_TAGS_TIMEOUT", 1.5) == 1.5
    assert ollama_helpers.parse_positive_float_env("OLLAMA_EMBED_TIMEOUT", 3.5) == 3.5
    monkeypatch.setenv("OLLAMA_TEST_NAN", "nan")
    monkeypatch.setenv("OLLAMA_TEST_INF", "inf")
    monkeypatch.setenv("OLLAMA_TEST_NEG", "-2.5")
    monkeypatch.setenv("OLLAMA_TEST_ZERO", "0")
    monkeypatch.setenv("OLLAMA_TEST_WS", "  4.25  ")
    assert ollama_helpers.parse_positive_float_env("OLLAMA_TEST_NAN", 8.0) == 8.0
    assert ollama_helpers.parse_positive_float_env("OLLAMA_TEST_INF", 8.0) == 8.0
    assert ollama_helpers.parse_positive_float_env("OLLAMA_TEST_NEG", 8.0) == 8.0
    assert ollama_helpers.parse_positive_float_env("OLLAMA_TEST_ZERO", 8.0) == 8.0
    assert ollama_helpers.parse_positive_float_env("OLLAMA_TEST_WS", 8.0) == 4.25

    seen_timeouts: dict[str, float] = {}

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        seen_timeouts[req.full_url.rsplit("/", 1)[-1]] = timeout
        if req.full_url.endswith("/api/tags"):
            return _FakeHTTPResponse({"models": [{"name": "qwen2.5:3b-instruct"}]})
        if req.full_url.endswith("/api/chat"):
            return _FakeHTTPResponse({"model": "qwen2.5:3b-instruct", "message": {"content": "cube([10,10,10]);"}})
        if req.full_url.endswith("/api/generate"):
            return _FakeHTTPResponse({"response": "ok"})
        if req.full_url.endswith("/api/embeddings"):
            return _FakeHTTPResponse({"embedding": [0.1] * 768})
        if req.full_url.endswith("/api/embed"):
            return _FakeHTTPResponse({"embeddings": [[0.1] * 768]})
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    try:
        assert ollama_helpers.get_ollama_tags(force_refresh=True)["ok"] is True
        assert seen_timeouts["tags"] == 1.5
        assert integ.embed_768("hello")[1] == "ollama"
        assert seen_timeouts["embeddings"] == 3.5
        assert integ.embed_ollama_batch(["hello"])[0][1] == "ollama"
        assert seen_timeouts["embed"] == 3.5
        assert ollama_helpers._ollama_generate("hello")[1] == "ollama"
        assert seen_timeouts["generate"] == 8.0
        cad_out = cad_client.generate_cad("make a cube")
        assert cad_out["backend"] == "ollama-fallback"
        assert seen_timeouts["chat"] == 8.0
    finally:
        integ.reset_embed_circuit_breaker()


def test_all_six_ollama_call_sites_honor_base_url_and_clamp_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:19999/api/generate")
    monkeypatch.setenv("OLLAMA_MAX_TIMEOUT", "2.0")
    monkeypatch.setenv("OLLAMA_TAGS_TIMEOUT", "12.0")
    monkeypatch.setenv("OLLAMA_EMBED_TIMEOUT", "12.0")

    recorded: list[dict[str, Any]] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        recorded.append({"url": req.full_url, "timeout": timeout})
        if req.full_url.endswith("/api/tags"):
            return _FakeHTTPResponse({"models": [{"name": "qwen2.5:3b-instruct"}]})
        if req.full_url.endswith("/api/chat"):
            return _FakeHTTPResponse({"model": "qwen2.5:3b-instruct", "message": {"content": "ok"}})
        if req.full_url.endswith("/api/generate"):
            return _FakeHTTPResponse({"response": "ok"})
        if req.full_url.endswith("/api/embeddings"):
            return _FakeHTTPResponse({"embedding": [0.2] * 768})
        if req.full_url.endswith("/api/embed"):
            return _FakeHTTPResponse({"embeddings": [[0.2] * 768]})
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    try:
        # 1. _resolve_ollama_model
        assert ollama_helpers._resolve_ollama_model("", "qwen2.5:3b-instruct") == "qwen2.5:3b-instruct"
        # 2. get_ollama_tags
        assert ollama_helpers.get_ollama_tags(force_refresh=True)["ok"] is True
        # 3. ollama_chat
        assert ollama_helpers.ollama_chat([{"role": "user", "content": "hi"}], timeout=15.0, resolve_model=False)["ok"] is True
        # 4. _ollama_generate
        assert ollama_helpers._ollama_generate("hi", timeout=22)[1] == "ollama"
        # 5. embed_768
        assert integ.embed_768("doc")[1] == "ollama"
        # 6. embed_ollama_batch
        assert integ.embed_ollama_batch(["doc"])[0][1] == "ollama"

        assert len(recorded) == 6
        for entry in recorded:
            assert entry["url"].startswith("http://127.0.0.1:19999/api/"), entry
            assert entry["timeout"] == 2.0, entry

        # Verify 0.5-second floor when OLLAMA_MAX_TIMEOUT is below 0.5s
        recorded.clear()
        monkeypatch.setenv("OLLAMA_MAX_TIMEOUT", "0.1")
        monkeypatch.setenv("OLLAMA_TAGS_TIMEOUT", "0.1")
        monkeypatch.setenv("OLLAMA_EMBED_TIMEOUT", "0.1")
        ollama_helpers.reset_ollama_circuit_breaker()

        assert ollama_helpers.get_ollama_tags(force_refresh=True)["ok"] is True
        assert ollama_helpers.ollama_chat([{"role": "user", "content": "hi"}], timeout=0.1, resolve_model=False)["ok"] is True
        assert ollama_helpers._ollama_generate("hi", timeout=0.1)[1] == "ollama"
        assert integ.embed_768("doc")[1] == "ollama"
        assert integ.embed_ollama_batch(["doc"])[0][1] == "ollama"
        assert all(entry["timeout"] == 0.5 for entry in recorded)
    finally:
        integ.reset_embed_circuit_breaker()


@pytest.mark.parametrize("bad_vec", [[], [0.1] * 512])
def test_non_768d_vectors_trip_shared_breaker(
    monkeypatch: pytest.MonkeyPatch,
    bad_vec: list[float],
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    calls = {"n": 0}

    def bad_vec_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        calls["n"] += 1
        if req.full_url.endswith("/api/embed"):
            return _FakeHTTPResponse({"embeddings": [bad_vec]})
        return _FakeHTTPResponse({"embedding": bad_vec})

    monkeypatch.setattr(urllib.request, "urlopen", bad_vec_urlopen)

    try:
        # /api/embeddings via handle_ollama_embeddings
        status, body = flightdeck_app.handle_ollama_embeddings({"prompt": "test"})
        assert status == 503
        assert body["circuit_open"] is True
        assert body["error"] == "ollama_unavailable"
        assert body["embedding"] == []
        assert ollama_helpers.is_ollama_circuit_open() is True
        assert calls["n"] == 1

        # Subsequent call fast-fails without hitting urlopen
        status2, body2 = flightdeck_app.handle_ollama_embeddings({"prompt": "test 2"})
        assert status2 == 503
        assert body2["circuit_open"] is True
        assert body2["error"] == "ollama_circuit_open"
        assert calls["n"] == 1

        # /api/embed via embed_ollama_batch
        integ.reset_embed_circuit_breaker()
        calls["n"] = 0
        batch_out = integ.embed_ollama_batch(["chunk 1"])
        assert batch_out == [([], "ollama_unavailable")]
        assert ollama_helpers.is_ollama_circuit_open() is True
        assert calls["n"] == 1
        assert integ.embed_ollama_batch(["chunk 2"]) == [([], "ollama_circuit_open")]
        assert calls["n"] == 1
    finally:
        integ.reset_embed_circuit_breaker()


def test_embed_ollama_batch_404_fallback_in_half_open_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "0.05")

    ollama_helpers.trip_ollama_circuit_breaker(TimeoutError("brief outage"), source="test")
    time.sleep(0.08)

    seen_urls: list[str] = []

    def legacy_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        seen_urls.append(req.full_url)
        if req.full_url.endswith("/api/embed"):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", hdrs=None, fp=io.BytesIO(b""))
        return _FakeHTTPResponse({"embedding": [0.4] * 768})

    monkeypatch.setattr(urllib.request, "urlopen", legacy_urlopen)

    try:
        out = integ.embed_ollama_batch(["a", "b"])
        assert len(out) == 2
        assert all(src == "ollama" and len(vec) == 768 for vec, src in out)
        assert ollama_helpers.is_ollama_circuit_open() is False
        assert ollama_helpers._BREAKER_STATE["state"] == "closed"
        assert ollama_helpers._BREAKER_STATE["probe_in_flight"] is False
        assert seen_urls[0].endswith("/api/embed")
        assert seen_urls[1].endswith("/api/embeddings")
        assert seen_urls[2].endswith("/api/embeddings")
    finally:
        integ.reset_embed_circuit_breaker()


def test_probe_ollama_trips_shared_breaker_and_respects_half_open_single_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    calls = {"n": 0}

    def refuse_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        calls["n"] += 1
        raise ConnectionRefusedError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", refuse_urlopen)

    try:
        # 1. Connection refused trips shared Ollama breaker
        res1 = health_diagnostics._probe_ollama()
        assert res1["status"] == "offline"
        assert calls["n"] == 1
        assert ollama_helpers.is_ollama_circuit_open() is True

        # 2. Subsequent probe during cooldown returns degraded immediately without hitting network
        res2 = health_diagnostics._probe_ollama()
        assert res2["status"] == "degraded"
        assert res2["error"] == "Circuit breaker open"
        assert calls["n"] == 1

        # 3. 5xx response also trips the shared breaker
        ollama_helpers.reset_ollama_circuit_breaker()
        calls["n"] = 0

        def http_503_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> Any:
            calls["n"] += 1
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", hdrs=None, fp=io.BytesIO(b""))

        monkeypatch.setattr(urllib.request, "urlopen", http_503_urlopen)
        res_503 = health_diagnostics._probe_ollama()
        assert res_503["status"] == "degraded"
        assert calls["n"] == 1
        assert ollama_helpers.is_ollama_circuit_open() is True

        # 4. After cooldown, concurrent _probe_ollama calls share the half-open single-flight gate
        ollama_helpers.reset_ollama_circuit_breaker()
        monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "0.05")
        ollama_helpers.trip_ollama_circuit_breaker(ConnectionRefusedError("down"), source="test")
        time.sleep(0.08)

        probe_hits = {"n": 0}
        probe_lock = threading.Lock()
        barrier = threading.Barrier(8, timeout=5.0)

        def slow_ok_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            with probe_lock:
                probe_hits["n"] += 1
            time.sleep(0.06)
            return _FakeHTTPResponse({"models": [{"name": "qwen2.5:3b-instruct"}]})

        monkeypatch.setattr(urllib.request, "urlopen", slow_ok_urlopen)

        def _worker(_idx: int) -> dict[str, Any]:
            barrier.wait()
            return health_diagnostics._probe_ollama()

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(_worker, range(8)))

        assert probe_hits["n"] == 1
        assert sum(1 for o in outcomes if o["status"] == "ok") == 1
        assert sum(1 for o in outcomes if o["error"] == "Circuit breaker open") == 7
        assert ollama_helpers.is_ollama_circuit_open() is False
        assert ollama_helpers._BREAKER_STATE["state"] == "closed"
        assert ollama_helpers._BREAKER_STATE["probe_in_flight"] is False
    finally:
        ollama_helpers.reset_ollama_circuit_breaker()


@pytest.mark.parametrize("bad_val", ["", "   ", "not-a-number", "nan", "inf", "-5", "0"])
def test_health_and_cad_timeout_env_vars_fallback_without_value_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_val: str,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    cad_client.reset_cad_circuit_breakers()
    monkeypatch.setenv("FLIGHTDECK_HEALTH_PROBE_TIMEOUT", bad_val)
    monkeypatch.setenv("FLIGHTDECK_HEALTH_PROBE_TTL", bad_val)
    monkeypatch.setenv("COLAB_CAD_TIMEOUT", bad_val)
    monkeypatch.setenv("GEMINI_CAD_TIMEOUT", bad_val)

    assert health_diagnostics._probe_timeout() == 0.8
    assert health_diagnostics._probe_ttl() == 10.0
    assert cad_client._clamp_cad_timeout("COLAB_CAD_TIMEOUT", cad_client._COLAB_CAD_DEFAULT_TIMEOUT) == 15.0
    assert cad_client._clamp_cad_timeout("GEMINI_CAD_TIMEOUT", cad_client._GEMINI_CAD_DEFAULT_TIMEOUT) == 15.0

    # Verify generate_cad parses malformed COLAB_CAD_TIMEOUT and GEMINI_CAD_TIMEOUT cleanly
    db_path = tmp_path / "flightdeck.db"
    monkeypatch.setattr(flightdeck_db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(flightdeck_db, "DB_PATH", str(db_path))
    flightdeck_db.reset_init_state()
    flightdeck_db.init_db()
    flightdeck_db.create_matter("internal", "MAT-20261227-001", entity="SpatialOps", isolated=False, nickname="Internal")

    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://gpu.trycloudflare.com")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")

    seen_timeouts: list[tuple[str, float]] = []

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0.0) -> dict[str, Any]:
        seen_timeouts.append((url, timeout))
        if "trycloudflare.com" in url:
            raise TimeoutError("colab offline")
        return {"candidates": [{"content": {"parts": [{"text": "cube(10);"}]}}]}

    monkeypatch.setattr(cad_client, "_post_json", fake_post)
    try:
        out = cad_client.generate_cad("make a cube", matter_id="MAT-20261227-001")
        assert out["backend"] == "gemini"
        assert len(seen_timeouts) == 2
        assert seen_timeouts[0][1] == pytest.approx(15.0, abs=1.0)
        assert 0.5 <= seen_timeouts[0][1] <= 15.0
        assert 0.5 <= seen_timeouts[1][1] <= seen_timeouts[0][1]
    finally:
        cad_client.reset_cad_circuit_breakers()
        ollama_helpers.reset_ollama_circuit_breaker()


def test_ollama_hard_15s_cap_and_dual_step_monotonic_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_MAX_TIMEOUT", "120.0")
    monkeypatch.setenv("OLLAMA_TAGS_TIMEOUT", "45.0")
    monkeypatch.setenv("OLLAMA_EMBED_TIMEOUT", "45.0")

    try:
        # 1. Hard 15.0s ceiling even when OLLAMA_MAX_TIMEOUT > 15.0
        assert ollama_helpers._clamp_timeout(60.0) == 15.0
        assert ollama_helpers._clamp_timeout(15.0) == 15.0
        assert ollama_helpers._clamp_timeout(10.0) == 10.0

        # 2. Dual-step /api/tags + /api/chat reduces second request timeout by elapsed time
        chat_timeouts: dict[str, float] = {}

        def slow_tags_then_chat(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            if req.full_url.endswith("/api/tags"):
                chat_timeouts["tags"] = timeout
                time.sleep(0.15)
                return _FakeHTTPResponse({"models": [{"name": "qwen2.5:3b-instruct"}]})
            if req.full_url.endswith("/api/chat"):
                chat_timeouts["chat"] = timeout
                return _FakeHTTPResponse({"model": "qwen2.5:3b-instruct", "message": {"content": "done"}})
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        monkeypatch.setattr(urllib.request, "urlopen", slow_tags_then_chat)
        res = ollama_helpers.ollama_chat([{"role": "user", "content": "hi"}], timeout=25.0)
        assert res["ok"] is True
        assert chat_timeouts["tags"] <= 15.0
        assert chat_timeouts["chat"] < 15.0 - 0.10

        # 3. Dual-step /api/tags + /api/generate reduces second request timeout by elapsed time
        ollama_helpers.reset_ollama_circuit_breaker()
        gen_timeouts: dict[str, float] = {}

        def slow_tags_then_gen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            if req.full_url.endswith("/api/tags"):
                gen_timeouts["tags"] = timeout
                time.sleep(0.15)
                return _FakeHTTPResponse({"models": [{"name": "qwen2.5:3b-instruct"}]})
            if req.full_url.endswith("/api/generate"):
                gen_timeouts["generate"] = timeout
                return _FakeHTTPResponse({"response": "ok"})
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        monkeypatch.setattr(urllib.request, "urlopen", slow_tags_then_gen)
        raw, src = ollama_helpers._ollama_generate("hi", timeout=25)
        assert raw == "ok" and src == "ollama"
        assert gen_timeouts["tags"] <= 15.0
        assert gen_timeouts["generate"] < 15.0 - 0.10
    finally:
        ollama_helpers.reset_ollama_circuit_breaker()


@pytest.mark.parametrize("status_code", [404, 405])
def test_embed_ollama_batch_legacy_fallback_enforces_total_budget(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_EMBED_TIMEOUT", "3.5")
    monkeypatch.setenv("OLLAMA_EMBED_BATCH_TIMEOUT", "0.25")

    embed_calls = {"n": 0}

    def slow_legacy_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        if req.full_url.endswith("/api/embed"):
            raise urllib.error.HTTPError(req.full_url, status_code, "Not Supported", hdrs=None, fp=io.BytesIO(b""))
        embed_calls["n"] += 1
        time.sleep(0.08)
        return _FakeHTTPResponse({"embedding": [0.3] * 768})

    monkeypatch.setattr(urllib.request, "urlopen", slow_legacy_urlopen)

    try:
        chunks = [f"chunk {i}" for i in range(20)]
        t0 = time.monotonic()
        out = integ.embed_ollama_batch(chunks)
        elapsed = time.monotonic() - t0

        assert len(out) == 20
        assert elapsed < 1.0
        embedded = [item for item in out if item[1] == "ollama" and len(item[0]) == 768]
        timed_out = [item for item in out if item == ([], "ollama_timeout")]
        assert 1 <= len(embedded) < 20
        assert len(embedded) + len(timed_out) == 20
        assert embed_calls["n"] == len(embedded)
    finally:
        integ.reset_embed_circuit_breaker()


def test_colab_and_gemini_cad_timeouts_clamped_and_cooldown_fast_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    cad_client.reset_cad_circuit_breakers()

    db_path = tmp_path / "flightdeck.db"
    monkeypatch.setattr(flightdeck_db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(flightdeck_db, "DB_PATH", str(db_path))
    flightdeck_db.reset_init_state()
    flightdeck_db.init_db()
    flightdeck_db.create_matter("internal", "MAT-20261227-002", entity="SpatialOps", isolated=False, nickname="Internal")

    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://gpu.trycloudflare.com")
    monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "colab-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("COLAB_CAD_TIMEOUT", "180.0")
    monkeypatch.setenv("GEMINI_CAD_TIMEOUT", "60.0")
    monkeypatch.setenv("COLAB_CAD_CIRCUIT_COOLDOWN", "15.0")
    monkeypatch.setenv("GEMINI_CAD_CIRCUIT_COOLDOWN", "15.0")

    calls: list[tuple[str, float]] = []

    def fail_cloud_then_ollama(
        url: str,
        payload: dict[str, Any],
        headers: Any = None,
        timeout: float = 0.0,
    ) -> dict[str, Any]:
        calls.append((url, timeout))
        if "trycloudflare.com" in url:
            raise TimeoutError("colab hung")
        if "generativelanguage.googleapis.com" in url:
            raise TimeoutError("gemini hung")
        return {"model": "qwen2.5:3b-instruct", "message": {"content": "cube([12,12,12]);"}}

    monkeypatch.setattr(cad_client, "_post_json", fail_cloud_then_ollama)

    try:
        # First call attempts Colab (clamped <= 15s), fails -> attempts Gemini (clamped <= 15s), fails -> Ollama succeeds
        out1 = cad_client.generate_cad("bracket 1", matter_id="MAT-20261227-002")
        assert out1["backend"] == "ollama-fallback"
        assert len(calls) == 3
        assert "trycloudflare.com" in calls[0][0] and calls[0][1] <= 15.0
        assert "generativelanguage.googleapis.com" in calls[1][0] and calls[1][1] <= 15.0
        assert calls[2][0].endswith("/api/chat")

        # Second call within cooldown skips Colab and Gemini immediately and goes straight to Ollama
        calls.clear()
        out2 = cad_client.generate_cad("bracket 2", matter_id="MAT-20261227-002")
        assert out2["backend"] == "ollama-fallback"
        assert len(calls) == 1
        assert calls[0][0].endswith("/api/chat")
    finally:
        cad_client.reset_cad_circuit_breakers()
        ollama_helpers.reset_ollama_circuit_breaker()
