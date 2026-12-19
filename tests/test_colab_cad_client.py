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
