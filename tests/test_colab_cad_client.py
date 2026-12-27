import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import colab_cad_client as client  # noqa: E402
from backend import db  # noqa: E402
from backend import ollama_helpers  # noqa: E402


def _seed_test_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db_path = tmp_path / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.reset_init_state()
    db.init_db()
    db.create_matter("internal", "MAT-20261225-001", entity="SpatialOps", isolated=False, nickname="Internal R&D")
    db.create_matter("internal", "MAT-20261225-002", entity="SpatialOps", isolated=True, nickname="Confidential Client")
    ollama_helpers.reset_ollama_circuit_breaker()
    client.reset_cad_circuit_breakers()
    return db_path


def test_generate_cad_uses_colab_primary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _seed_test_db(monkeypatch, tmp_path)
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://example.trycloudflare.com")
    monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "test-secret")

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        assert url.endswith("/v1/chat/completions")
        assert payload["model"] == "cad-14b"
        assert headers["Authorization"] == "Bearer test-secret"
        return {"model": "cad-14b", "choices": [{"message": {"content": "cube([10,10,10]);"}}]}

    monkeypatch.setattr(client, "_post_json", fake_post)
    out = client.generate_cad("test box", matter_id="MAT-20261225-001")
    assert out["backend"] == "colab"
    assert out["isolated"] is False
    assert out["isolation_mode"] == "INTERNAL"
    assert out["matter_id"] == "MAT-20261225-001"
    assert "cube" in out["content"]


def test_generate_cad_falls_back_to_ollama_when_colab_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _seed_test_db(monkeypatch, tmp_path)
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://down.trycloudflare.com")
    monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "test-secret")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        if "trycloudflare.com" in url:
            raise TimeoutError("colab asleep")
        assert url == "http://127.0.0.1:11434/api/chat"
        assert timeout <= 8.0
        return {"message": {"content": "cylinder(r=5, h=10);"}}

    monkeypatch.setattr(client, "_post_json", fake_post)
    try:
        out = client.generate_cad("test cylinder", matter_id="MAT-20261225-001")
        assert out["backend"] == "ollama-fallback"
        assert out["isolated"] is False
        assert out["isolation_mode"] == "INTERNAL"
        assert "cylinder" in out["content"]
    finally:
        client.reset_cad_circuit_breakers()


def test_generate_cad_uses_gemini_when_colab_unset(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _seed_test_db(monkeypatch, tmp_path)
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        assert "generativelanguage.googleapis.com" in url
        assert headers["x-goog-api-key"] == "fake-gemini-key"
        return {"candidates": [{"content": {"parts": [{"text": "difference() { cube(10); }"}]}}]}

    monkeypatch.setattr(client, "_post_json", fake_post)
    out = client.generate_cad("test bracket", matter_id="MAT-20261225-001")
    assert out["backend"] == "gemini"
    assert out["isolated"] is False
    assert out["isolation_mode"] == "INTERNAL"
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
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _seed_test_db(monkeypatch, tmp_path)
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
        out = client.generate_cad("inert test prompt", matter_id="MAT-20261225-001")
        assert out["backend"] == "ollama-fallback"
        assert posted == ["http://127.0.0.1:11434/api/chat"]


def test_db_get_matter_exact_lookup_no_fallback_and_no_implicit_create(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    missing_db = tmp_path / "does_not_exist.db"
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(missing_db))
    db.reset_init_state()

    assert db.get_matter("MAT-20261225-001") is None
    assert not missing_db.exists()

    _seed_test_db(monkeypatch, tmp_path)
    internal = db.get_matter("MAT-20261225-001")
    isolated = db.get_matter("MAT-20261225-002")
    assert internal is not None and internal["isolated"] is False
    assert isolated is not None and isolated["isolated"] is True
    assert db.get_matter("MAT-UNKNOWN-999") is None
    assert db.get_matter("") is None
    assert db.get_matter(None) is None


@pytest.mark.parametrize(
    ("matter_id", "isolated_flag"),
    [
        ("MAT-20261225-002", None),       # DB CLIENT-ISOLATED
        ("MAT-20261225-002", False),      # Caller isolated=False cannot override DB isolated=True
        ("MAT-20261225-001", True),       # Caller isolated=True forces isolation on INTERNAL matter
        (None, None),                     # Omitted matter_id fails closed
        (None, False),                    # Omitted matter_id + isolated=False still fails closed
        ("MAT-UNKNOWN-999", None),        # Unknown matter_id fails closed
        ("MAT-UNKNOWN-999", False),       # Unknown matter_id + isolated=False still fails closed
    ],
)
def test_generate_cad_blocks_cloud_egress_for_isolated_unknown_and_omitted_matters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    matter_id: Any,
    isolated_flag: Any,
) -> None:
    _seed_test_db(monkeypatch, tmp_path)
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://gpu.trycloudflare.com")
    monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "colab-secret")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-secret")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    posted_urls: list[str] = []

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        posted_urls.append(url)
        assert "trycloudflare.com" not in url
        assert "generativelanguage.googleapis.com" not in url
        assert url == "http://127.0.0.1:11434/api/chat"
        return {"message": {"content": "cube([20,20,20]);"}}

    monkeypatch.setattr(client, "_post_json", fake_post)
    out = client.generate_cad("confidential housing", matter_id=matter_id, isolated=isolated_flag)
    assert out["backend"] == "ollama-fallback"
    assert out["isolated"] is True
    assert out["isolation_mode"] == "CLIENT-ISOLATED"
    assert posted_urls == ["http://127.0.0.1:11434/api/chat"]


def test_generate_cad_fails_closed_on_missing_db_or_lookup_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://gpu.trycloudflare.com")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-secret")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    posted_urls: list[str] = []

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        posted_urls.append(url)
        return {"message": {"content": "sphere(r=4);"}}

    monkeypatch.setattr(client, "_post_json", fake_post)

    # 1. Missing DB file
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "missing.db"))
    out = client.generate_cad("secret part", matter_id="MAT-20261225-001", isolated=False)
    assert out["backend"] == "ollama-fallback"
    assert out["isolated"] is True
    assert out["isolation_mode"] == "CLIENT-ISOLATED"
    assert posted_urls == ["http://127.0.0.1:11434/api/chat"]

    # 2. DB lookup raises an exception
    posted_urls.clear()
    monkeypatch.setattr(
        db,
        "get_matter",
        lambda mid: (_ for _ in ()).throw(RuntimeError("sqlite locked")),
    )
    out2 = client.generate_cad("secret part 2", matter_id="MAT-20261225-001", isolated=False)
    assert out2["backend"] == "ollama-fallback"
    assert out2["isolated"] is True
    assert out2["isolation_mode"] == "CLIENT-ISOLATED"
    assert posted_urls == ["http://127.0.0.1:11434/api/chat"]


def test_generate_cad_clamps_ollama_timeout_and_trips_circuit_breaker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _seed_test_db(monkeypatch, tmp_path)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_MAX_TIMEOUT", "4.5")
    monkeypatch.setenv("OLLAMA_CAD_TIMEOUT", "60.0")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    seen_timeouts: list[float] = []

    def fail_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        seen_timeouts.append(timeout)
        raise TimeoutError("local ollama stalled")

    monkeypatch.setattr(client, "_post_json", fail_post)

    with pytest.raises(RuntimeError, match="Ollama fallback failed: local ollama stalled"):
        client.generate_cad("confidential bracket", matter_id="MAT-20261225-002")

    assert seen_timeouts == [4.5]
    assert ollama_helpers.is_ollama_circuit_open() is True

    # Second call during 15s cooldown fast-fails without calling _post_json
    with pytest.raises(RuntimeError, match="circuit breaker open"):
        client.generate_cad("confidential bracket 2", matter_id="MAT-20261225-002")

    assert len(seen_timeouts) == 1
    ollama_helpers.reset_ollama_circuit_breaker()
