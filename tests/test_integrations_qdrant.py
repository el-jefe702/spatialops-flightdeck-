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
    gemini_calls: list[str] = []

    def fake_qdrant_put(url: str, api_key: str, collection: str, points: list[dict[str, Any]]) -> dict[str, Any]:
        puts.append((collection, points))
        return {"status": "ok"}

    def fail_gemini(text: str) -> tuple[list[float], str]:
        gemini_calls.append(text)
        raise AssertionError("embed_gemini_768 must not be called when qdrant_firewall != ALLOWED")

    monkeypatch.setattr(integ, "_qdrant_put", fake_qdrant_put)
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.0] * 768, "ollama"))
    monkeypatch.setattr(integ, "embed_gemini_768", fail_gemini)

    state: dict[str, Any] = {}
    docs = [{"id": "d1", "text": "Client Acme Corp, john@acme.com, NDA privileged, kerf 0.15mm."}]
    manifest = {
        "matter_slug": "acme_01",
        "entity": "slcreations",
        "client_name": "Acme Corp",
        "qdrant_firewall": "ISOLATED",
    }

    res = integ.push_two_tier(manifest, docs, state)

    assert gemini_calls == []
    assert res["kb_collection"] is None
    assert res["shared_collection"] is None
    assert res["kb_chunks"] == 0
    assert res["shared_chunks"] == 0
    assert res["pending_shared_chunks"] == 0
    assert not any(src.startswith("gemini") for src in res["embed_sources"])
    collections = [col for col, _ in puts]
    assert collections == ["client_acme_01_nomic_768d"]
    assert "flightdeck_slcreations_768d" not in collections
    assert "drive_knowledge_768d" not in collections
    assert not (tmp_path / "data" / "qdrant_stage" / "acme_01" / "shared_gemini_pending.json").exists()

    vault_pts = dict(puts)["client_acme_01_nomic_768d"]
    assert vault_pts[0]["payload"]["text"] == docs[0]["text"]
    assert vault_pts[0]["payload"]["embedding_model"] == "nomic-embed-text"
    assert len(vault_pts[0]["vector"]) == 768


@pytest.mark.parametrize("firewall_value", [None, "", "ISOLATED", "UNKNOWN"])
def test_push_two_tier_non_allowed_firewall_fails_closed_and_retains_tier1_pending(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    firewall_value: Any,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)

    gemini_calls: list[str] = []

    def fail_gemini(text: str) -> tuple[list[float], str]:
        gemini_calls.append(text)
        raise AssertionError("embed_gemini_768 must not be called when qdrant_firewall != ALLOWED")

    monkeypatch.setattr(integ, "embed_768", lambda text: ([], "ollama_unavailable"))
    monkeypatch.setattr(integ, "embed_gemini_768", fail_gemini)

    manifest: dict[str, Any] = {
        "matter_slug": "fail_closed_01",
        "entity": "spatialops",
    }
    if firewall_value is not None:
        manifest["qdrant_firewall"] = firewall_value

    res = integ.push_two_tier(
        manifest,
        [{"id": "d1", "text": "Client proprietary spec"}],
        {},
    )

    assert gemini_calls == []
    assert res["kb_collection"] is None
    assert res["shared_collection"] is None
    assert res["kb_chunks"] == 0
    assert res["shared_chunks"] == 0
    assert res["pending_shared_chunks"] == 0
    assert res["pending_vault_chunks"] == 1
    assert res["embed_sources"] == ["ollama_unavailable"]
    stage_dir = tmp_path / "data" / "qdrant_stage" / "fail_closed_01"
    assert (stage_dir / "vault_nomic_pending.json").is_file()
    assert not (stage_dir / "shared_gemini_pending.json").exists()


def test_stage04_commit_isolated_matter_keeps_pending_shared_zero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if str(REPO_ROOT / "backend") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "backend"))
    import db
    import routes_stage02c_04

    data_dir = tmp_path / "data"
    db.reset_init_state()
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    db.init_db()

    mid = "MAT-20261225-081"
    db.create_matter(
        mid,
        entity="SpatialOps",
        isolated=True,
        nickname="iso-reg",
        intake_summary="Client Acme Aerospace CONFIDENTIAL_CANARY_CLIENT_SPEC_991",
    )

    gemini_calls: list[str] = []
    qdrant_puts: list[str] = []
    monkeypatch.setattr(integ, "embed_gemini_768", lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL))
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: qdrant_puts.append(c) or {"status": "ok"})
    monkeypatch.setattr(routes_stage02c_04.integrations, "sync_drive_catalog", lambda m, p: {"mode": "local_staged"})

    class _FakeHandler:
        def __init__(self) -> None:
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": mid})

    assert h.status_code == 200, f"Unexpected response: {h.payload}"
    two_tier = h.payload["qdrant_two_tier"]
    assert two_tier["kb_chunks"] == 0
    assert two_tier["pending_shared_chunks"] == 0
    assert not any(src.startswith("gemini") for src in two_tier["embed_sources"])
    assert gemini_calls == []
    assert qdrant_puts == []
    assert not (data_dir / "qdrant_stage" / "mat_20261225_081" / "shared_gemini_pending.json").exists()


def test_stage04_commit_allowed_matter_forwards_client_name_and_denylist(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if str(REPO_ROOT / "backend") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "backend"))
    import db
    import routes_stage02c_04

    data_dir = tmp_path / "data"
    db.reset_init_state()
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()

    mid = "MAT-20261225-082"
    db.create_matter(
        mid,
        entity="SpatialOps",
        isolated=False,
        nickname="allow-redact",
        intake_summary="Client Acme Aerospace project FalconX kerf 0.15mm",
    )

    orig_update_state = db.update_state

    def fake_update_state(patch: dict[str, Any]) -> dict[str, Any]:
        st = orig_update_state(patch)
        st["client_name"] = "Acme Aerospace"
        st["client_denylist"] = ["FalconX"]
        return st

    captured: list[dict[str, Any]] = []

    def fake_push_two_tier(manifest: dict[str, Any], docs: list[Any], state: dict[str, Any]) -> dict[str, Any]:
        captured.append(manifest)
        return {"mode": "local_staged", "kb_chunks": 1, "pending_shared_chunks": 0, "embed_sources": []}

    monkeypatch.setattr(db, "update_state", fake_update_state)
    monkeypatch.setattr(routes_stage02c_04.integrations, "sync_drive_catalog", lambda m, p: {"mode": "local_staged"})
    monkeypatch.setattr(routes_stage02c_04.integrations, "push_qdrant_768d", lambda m: {"status": "ALLOWED_STAGED"})
    monkeypatch.setattr(routes_stage02c_04.integrations, "push_two_tier", fake_push_two_tier)

    class _FakeHandler:
        def __init__(self) -> None:
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": mid})

    assert h.status_code == 200, f"Unexpected response: {h.payload}"
    assert len(captured) == 1
    assert captured[0]["client_name"] == "Acme Aerospace"
    assert captured[0]["client_denylist"] == ["FalconX"]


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
