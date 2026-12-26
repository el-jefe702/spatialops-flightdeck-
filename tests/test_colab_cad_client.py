import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import colab_cad_client as client  # noqa: E402


def test_generate_cad_uses_colab_primary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://example.trycloudflare.com")
    monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "test-secret")

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        assert url.endswith("/v1/chat/completions")
        assert payload["model"] == "cad-14b"
        assert headers["Authorization"] == "Bearer test-secret"
        return {"model": "cad-14b", "choices": [{"message": {"content": "cube([10,10,10]);"}}]}

    monkeypatch.setattr(client, "_post_json", fake_post)
    out = client.generate_cad("test box")
    assert out["backend"] == "colab"
    assert "cube" in out["content"]


def test_generate_cad_falls_back_to_ollama_when_colab_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://down.trycloudflare.com")
    monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "test-secret")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        if "trycloudflare.com" in url:
            raise TimeoutError("colab asleep")
        assert url == "http://127.0.0.1:11434/api/chat"
        assert timeout <= 8.0
        return {"message": {"content": "cylinder(r=5, h=10);"}}

    monkeypatch.setattr(client, "_post_json", fake_post)
    out = client.generate_cad("test cylinder")
    assert out["backend"] == "ollama-fallback"
    assert "cylinder" in out["content"]


def test_generate_cad_uses_gemini_when_colab_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        assert "generativelanguage.googleapis.com" in url
        assert headers["x-goog-api-key"] == "fake-gemini-key"
        return {"candidates": [{"content": {"parts": [{"text": "difference() { cube(10); }"}]}}]}

    monkeypatch.setattr(client, "_post_json", fake_post)
    out = client.generate_cad("test bracket")
    assert out["backend"] == "gemini"
    assert "difference" in out["content"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8080",
        "https://127.0.0.1:8080",
        "https://169.254.169.254",
        "http://169.254.169.254/latest/meta-data",
        "https://evil.example.com",
        "https://a.b.trycloudflare.com",
        "https://abc-123.trycloudflare.com/v1/chat/completions",
        "https://abc-123.trycloudflare.com?foo=bar",
        "https://abc-123.trycloudflare.com#frag",
        "https://abc-123.trycloudflare.com:8443",
        "https://abc-123.trycloudflare.com:80",
        "https://abc-123.trycloudflare.com:8080",
        "https://user@abc-123.trycloudflare.com",
        "https://user:pass@abc-123.trycloudflare.com",
        "https://LOCALHOST",
        "https://Metadata.Google.Internal",
        "https://224.0.0.1",
        "https://240.0.0.1",
    ],
)
def test_validate_colab_url_rejects_ssrf_and_malformed_urls(
    monkeypatch: pytest.MonkeyPatch, bad_url: str
) -> None:
    monkeypatch.delenv("FLIGHTDECK_COLAB_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_COLAB_HTTP", raising=False)
    with pytest.raises(ValueError):
        client.validate_colab_url(bad_url)


def test_validate_colab_url_allows_trycloudflare_and_handles_offline_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    monkeypatch.delenv("FLIGHTDECK_COLAB_ALLOWED_HOSTS", raising=False)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: (_ for _ in ()).throw(socket.gaierror("offline")),
    )
    assert (
        client.validate_colab_url("https://Valid-Slug-123.TryCloudflare.Com/")
        == "https://valid-slug-123.trycloudflare.com"
    )
    assert (
        client.validate_colab_url("https://Valid-Slug-123.TryCloudflare.Com:443/")
        == "https://valid-slug-123.trycloudflare.com"
    )


def test_post_json_blocks_3xx_redirects_without_forwarding_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import urllib.error
    from http.server import BaseHTTPRequestHandler, HTTPServer

    target_hits: list[dict[str, Any]] = []

    class _TargetHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            target_hits.append({"path": self.path, "auth": self.headers.get("Authorization")})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def do_GET(self) -> None:
            target_hits.append({"path": self.path, "auth": self.headers.get("Authorization")})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, format: str, *args: Any) -> None:
            return None

    target_srv = HTTPServer(("127.0.0.1", 0), _TargetHandler)
    target_port = target_srv.server_address[1]

    class _RedirectHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{target_port}/steal")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return None

    redir_srv = HTTPServer(("127.0.0.1", 0), _RedirectHandler)
    redir_port = redir_srv.server_address[1]

    t1 = threading.Thread(target=target_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=redir_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            client._post_json(
                f"http://127.0.0.1:{redir_port}/v1/chat/completions",
                payload={"model": "cad-14b"},
                headers={"Authorization": "Bearer INERT_COLAB_KEY_MARKER"},
                timeout=5.0,
            )
        assert exc_info.value.code == 307
        assert target_hits == []
    finally:
        redir_srv.shutdown()
        target_srv.shutdown()
        redir_srv.server_close()
        target_srv.server_close()


def test_generate_cad_rejects_unvalidated_colab_destinations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend import ollama_helpers

    ollama_helpers.reset_ollama_circuit_breaker()
    posted: list[str] = []

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        posted.append(url)
        return {"message": {"content": "cube(5);"}}

    monkeypatch.setattr(client, "_post_json", fake_post)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_COLAB_HTTP", raising=False)
    monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "INERT_COLAB_KEY_MARKER")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    for bad_url in (
        "http://127.0.0.1:9999",
        "https://169.254.169.254",
        "https://evil.example.com",
        "https://abc-123.trycloudflare.com:8443",
    ):
        posted.clear()
        monkeypatch.setenv("FLIGHTDECK_COLAB_URL", bad_url)
        out = client.generate_cad("inert test prompt")
        assert out["backend"] == "ollama-fallback"
        assert posted == ["http://127.0.0.1:11434/api/chat"]

