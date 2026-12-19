import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

pytest.importorskip("mcp.server.fastmcp")

_SPEC = importlib.util.spec_from_file_location(
    "flightdeck_mcp_cad_server",
    REPO_ROOT / "mcp" / "mcp_cad_server.py",
)
assert _SPEC and _SPEC.loader
srv = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(srv)


def test_set_colab_url_normalizes_and_syncs_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    res = srv.set_colab_url("  https://demo.trycloudflare.com/  ")
    assert res == {"status": "updated", "colab_url": "https://demo.trycloudflare.com"}
    health = srv.cad_health()
    assert health["colab_url_configured"] is True
    assert health["colab_url"] == "https://demo.trycloudflare.com"


def test_cad_generate_forwards_to_client(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_gen(prompt: str, **kwargs: Any) -> dict[str, str]:
        captured["prompt"] = prompt
        captured.update(kwargs)
        return {"backend": "colab", "model": kwargs["model_alias"], "content": "cube(1);"}

    monkeypatch.setattr(srv.cad_client, "generate_cad", fake_gen)
    out = srv.cad_generate("nema 17 bracket", model_alias="cad-14b", max_tokens=512, temperature=0.1)
    assert out["backend"] == "colab"
    assert captured["prompt"] == "nema 17 bracket"
    assert captured["model_alias"] == "cad-14b"
    assert captured["max_tokens"] == 512
    assert captured["temperature"] == 0.1
