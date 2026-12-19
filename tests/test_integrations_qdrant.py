import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import integrations as integ  # noqa: E402


def test_white_label_strips_pii_nda_and_denylist() -> None:
    raw = (
        "Client Acme Corp, NDA privileged agreement applies. "
        "Contact john@acme.com or 801-555-0199 at 123 Main St, Suite 4. "
        "See https://acme.example.com/spec, WO-20434486, "
        'engraving: "Acme Family Crest", kerf 0.15mm.'
    )
    cleaned = integ.white_label(raw, extra_terms=["Acme Corp", "acme_01"])

    assert "john@acme.com" not in cleaned
    assert "801-555-0199" not in cleaned
    assert "123 Main St" not in cleaned
    assert "acme.example.com" not in cleaned
    assert "WO-20434486" not in cleaned
    assert "Acme Family Crest" not in cleaned
    assert "Acme Corp" not in cleaned
    assert "kerf 0.15mm" in cleaned


def test_push_two_tier_isolated_firewall_skips_shared_collection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")

    puts: list[tuple[str, list[dict[str, Any]]]] = []

    def fake_qdrant_put(url: str, api_key: str, collection: str, points: list[dict[str, Any]]) -> dict[str, Any]:
        puts.append((collection, points))
        return {"status": "ok"}

    monkeypatch.setattr(integ, "_qdrant_put", fake_qdrant_put)
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.0] * 768, "ollama"))
    monkeypatch.setattr(
        integ,
        "embed_gemini_768",
        lambda text: ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )

    state: dict[str, Any] = {}
    docs = [{"id": "d1", "text": "Client Acme Corp, john@acme.com, NDA privileged, kerf 0.15mm."}]
    manifest = {
        "matter_slug": "acme_01",
        "entity": "slcreations",
        "client_name": "Acme Corp",
        "qdrant_firewall": "ISOLATED",
    }

    res = integ.push_two_tier(manifest, docs, state)

    assert res["shared_collection"] is None
    collections = [col for col, _ in puts]
    assert "client_acme_01_nomic_768d" in collections
    assert "flightdeck_slcreations_768d" in collections
    assert "drive_knowledge_768d" not in collections

    vault_pts = dict(puts)["client_acme_01_nomic_768d"]
    assert vault_pts[0]["payload"]["text"] == docs[0]["text"]
    assert vault_pts[0]["payload"]["embedding_model"] == "nomic-embed-text"
    assert len(vault_pts[0]["vector"]) == 768
    kb_pts = dict(puts)["flightdeck_slcreations_768d"]
    assert kb_pts[0]["payload"]["embedding_model"] == "models/gemini-embedding-001"


def test_push_two_tier_allowed_firewall_writes_sanitized_shared_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")

    puts: list[tuple[str, list[dict[str, Any]]]] = []

    def fake_qdrant_put(url: str, api_key: str, collection: str, points: list[dict[str, Any]]) -> dict[str, Any]:
        puts.append((collection, points))
        return {"status": "ok"}

    monkeypatch.setattr(integ, "_qdrant_put", fake_qdrant_put)
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.0] * 768, "ollama"))
    monkeypatch.setattr(
        integ,
        "embed_gemini_768",
        lambda text: ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )

    state: dict[str, Any] = {}
    raw_text = "Client Acme Corp, john@acme.com, 801-555-0199, NDA privileged, kerf 0.15mm."
    docs = [{"id": "d1", "text": raw_text}]
    manifest = {
        "matter_slug": "acme_01",
        "entity": "slcreations",
        "client_name": "Acme Corp",
        "qdrant_firewall": "ALLOWED",
    }

    res = integ.push_two_tier(manifest, docs, state)

    assert res["shared_collection"] == "drive_knowledge_768d"
    put_map = dict(puts)
    assert set(put_map.keys()) == {
        "client_acme_01_nomic_768d",
        "flightdeck_slcreations_768d",
        "drive_knowledge_768d",
    }

    assert put_map["client_acme_01_nomic_768d"][0]["payload"]["text"] == raw_text
    assert put_map["flightdeck_slcreations_768d"][0]["payload"]["embedding_model"] == "models/gemini-embedding-001"
    assert put_map["drive_knowledge_768d"][0]["payload"]["embedding_model"] == "models/gemini-embedding-001"
    for col in ("flightdeck_slcreations_768d", "drive_knowledge_768d"):
        shared_text = put_map[col][0]["payload"]["text"]
        assert "john@acme.com" not in shared_text
        assert "801-555-0199" not in shared_text
        assert "Acme Corp" not in shared_text
        assert "kerf 0.15mm" in shared_text


def test_cleanup_qdrant_stage_removes_pushed_and_keeps_failed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stage_root = tmp_path / "data" / "qdrant_stage"
    (stage_root / "acme_01").mkdir(parents=True)
    (stage_root / "acme_01" / "bundle.json").write_text("{}", encoding="utf-8")
    (stage_root / "failed_02").mkdir(parents=True)
    (stage_root / "failed_02" / "bundle.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")

    def fake_put(url: str, api_key: str, collection: str, points: list[dict[str, Any]]) -> dict[str, Any]:
        if collection.startswith("client_failed_02"):
            raise RuntimeError("offline")
        return {"status": "ok"}

    monkeypatch.setattr(integ, "_qdrant_put", fake_put)
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.0] * 768, "ollama"))
    monkeypatch.setattr(
        integ,
        "embed_gemini_768",
        lambda text: ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )
    integ.push_two_tier(
        {"matter_slug": "acme_01", "entity": "slcreations", "qdrant_firewall": "ISOLATED"},
        [{"id": "1", "text": "ok"}],
        {},
    )
    assert not (stage_root / "acme_01").exists()
    assert (stage_root / "failed_02").exists()
