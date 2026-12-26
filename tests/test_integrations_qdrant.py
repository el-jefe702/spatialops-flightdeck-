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


def test_push_two_tier_isolated_firewall_blocks_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")

    puts: list[tuple[str, list[dict[str, Any]]]] = []
    gemini_calls: list[str] = []
    ollama_calls: list[str] = []

    def fake_qdrant_put(url: str, api_key: str, collection: str, points: list[dict[str, Any]]) -> dict[str, Any]:
        puts.append((collection, points))
        return {"status": "ok"}

    monkeypatch.setattr(integ, "_qdrant_put", fake_qdrant_put)
    monkeypatch.setattr(integ, "embed_768", lambda text: ollama_calls.append(text) or ([0.0] * 768, "ollama"))
    monkeypatch.setattr(
        integ,
        "embed_gemini_768",
        lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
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

    assert res["status"] == "BLOCKED"
    assert res["mode"] == "blocked_client_isolated"
    assert res["vault_collection"] is None
    assert res["kb_collection"] is None
    assert res["shared_collection"] is None
    assert res["vault_chunks"] == 0
    assert res["kb_chunks"] == 0
    assert res["shared_chunks"] == 0
    assert puts == []
    assert gemini_calls == []
    assert ollama_calls == []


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
        {"matter_slug": "acme_01", "entity": "slcreations", "qdrant_firewall": "ALLOWED"},
        [{"id": "1", "text": "ok"}],
        {},
    )
    assert not (stage_root / "acme_01").exists()
    assert (stage_root / "failed_02").exists()


@pytest.mark.parametrize(
    ("manifest_override", "state_override"),
    [
        ({"entity": "FieldIT"}, {}),
        ({"entity": "FieldIT-WhiteLabel"}, {}),
        ({"entity": "  fieldit-whitelabel  "}, {}),
        ({}, {"entity": "FieldIT"}),
        ({"qdrant_768d_indexing": False}, {}),
        ({}, {"qdrant_768d_indexing": False}),
        ({"qdrant_firewall": "ISOLATED"}, {}),
        ({"qdrant_firewall": "  isolated  "}, {}),
        ({"qdrant_firewall": "BLOCKED"}, {}),
        ({"qdrant_firewall": " blocked "}, {}),
        ({"classification": "CLIENT-ISOLATED"}, {}),
        ({"classification": "  client-isolated  "}, {}),
        ({"isolated": True}, {}),
        ({}, {"isolated": True}),
    ],
)
def test_unified_guard_blocks_push_qdrant_768d_and_push_two_tier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    manifest_override: dict[str, Any],
    state_override: dict[str, Any],
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")

    gemini_calls: list[str] = []
    ollama_calls: list[str] = []
    qdrant_puts: list[str] = []

    monkeypatch.setattr(
        integ,
        "embed_gemini_768",
        lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )
    monkeypatch.setattr(
        integ,
        "embed_768",
        lambda text: ollama_calls.append(text) or ([0.0] * 768, "ollama"),
    )
    monkeypatch.setattr(
        integ,
        "_qdrant_put",
        lambda u, k, c, p: qdrant_puts.append(c) or {"status": "ok"},
    )

    manifest: dict[str, Any] = {
        "matter_id": "MAT-20261225-099",
        "matter_slug": "mat_099",
        "entity": "SpatialOps",
        "drive_path": "/INTERNAL/MAT-20261225-099/",
        "classification": "INTERNAL",
        "qdrant_firewall": "ALLOWED",
        "qdrant_768d_indexing": True,
        "committed_at": "2026-12-25T00:00:00Z",
    }
    manifest.update(manifest_override)

    res_768 = integ.push_qdrant_768d(manifest, state_override or None)
    assert res_768["status"] == "BLOCKED"
    assert res_768["indexed"] == 0

    res_two_tier = integ.push_two_tier(
        manifest,
        [{"id": "d1", "text": "Confidential rack diagram"}],
        state_override,
    )
    assert res_two_tier["status"] == "BLOCKED"
    assert res_two_tier["mode"] == "blocked_client_isolated"
    assert res_two_tier["vault_chunks"] == 0
    assert res_two_tier["kb_chunks"] == 0
    assert res_two_tier["shared_chunks"] == 0
    assert gemini_calls == []
    assert ollama_calls == []
    assert qdrant_puts == []


def test_push_qdrant_768d_backward_compatible_without_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QDRANT_URL", "")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")

    allowed_manifest = {
        "matter_id": "MAT-20261225-100",
        "entity": "SpatialOps",
        "drive_path": "/INTERNAL/MAT-20261225-100/",
        "classification": "INTERNAL",
        "qdrant_firewall": "  allowed  ",
        "committed_at": "2026-12-25T00:00:00Z",
    }
    res = integ.push_qdrant_768d(allowed_manifest)
    assert res["status"] == "ALLOWED_STAGED"


def test_stage04_commit_blocks_whitelabel_and_opt_out_indexing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    backend_dir = str(REPO_ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    import db
    import routes_stage02c_04

    db.reset_init_state()
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")
    db.init_db()

    gemini_calls: list[str] = []
    qdrant_puts: list[str] = []
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "embed_gemini_768",
        lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "_qdrant_put",
        lambda u, k, c, p: qdrant_puts.append(c) or {"status": "ok"},
    )
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "sync_drive_catalog",
        lambda manifest, path: {"mode": "local_staged"},
    )

    class _DummyHandler:
        def __init__(self) -> None:
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload

    # Case 1: non-isolated FieldIT / FieldIT-WhiteLabel matter must be blocked fail-closed
    for entity in ("FieldIT", "FieldIT-WhiteLabel"):
        mid = f"MAT-20261225-{101 if entity == 'FieldIT' else 102}"
        db.create_matter(mid, entity=entity, isolated=False, intake_summary="White-label field rack notes")
        db.update_state({"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}})
        h = _DummyHandler()
        routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": mid})
        assert h.status_code == 200
        assert h.payload["manifest"]["entity"] == "it_whitelabel"
        assert h.payload["manifest"]["qdrant_firewall"] == "BLOCKED"
        assert h.payload["manifest"]["qdrant_chunks_indexed"] == 0
        assert h.payload["qdrant"]["status"] == "BLOCKED"
        assert h.payload["qdrant_two_tier"]["status"] == "BLOCKED"

    # Case 2: non-isolated SpatialOps matter with qdrant_768d_indexing=False must be blocked fail-closed
    mid_opt = "MAT-20261225-103"
    db.create_matter(mid_opt, entity="SpatialOps", isolated=False, intake_summary="Opt-out indexing matter")
    db.update_state({"matter_id": mid_opt, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}})
    h_opt = _DummyHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_opt,
        "/api/stage04/commit",
        {"matter_id": mid_opt, "qdrant_768d_indexing": False},
    )
    assert h_opt.status_code == 200
    assert h_opt.payload["manifest"]["qdrant_768d_indexing"] is False
    assert h_opt.payload["manifest"]["qdrant_firewall"] == "BLOCKED"
    assert h_opt.payload["manifest"]["qdrant_chunks_indexed"] == 0
    assert h_opt.payload["qdrant"]["status"] == "BLOCKED"
    assert h_opt.payload["qdrant_two_tier"]["status"] == "BLOCKED"
    assert gemini_calls == []
    assert qdrant_puts == []


def test_stage04_commit_propagates_client_name_and_denylist_to_push_two_tier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    backend_dir = str(REPO_ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    import db
    import routes_stage02c_04

    db.reset_init_state()
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")
    db.init_db()

    mid = "MAT-20261225-104"
    db.create_matter(
        mid,
        entity="SpatialOps",
        isolated=False,
        intake_summary="Helios Robotics commissioned Project Orion bracket with kerf 0.15mm.",
    )
    db.update_state({"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}})

    puts: list[tuple[str, list[dict[str, Any]]]] = []
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "_qdrant_put",
        lambda u, k, c, p: puts.append((c, p)) or {"status": "ok"},
    )
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "embed_768",
        lambda text: ([0.0] * 768, "ollama"),
    )
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "embed_gemini_768",
        lambda text: ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "sync_drive_catalog",
        lambda manifest, path: {"mode": "local_staged"},
    )
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "push_qdrant_768d",
        lambda manifest, state=None: {"status": "INDEXED"},
    )

    class _DummyHandler:
        def __init__(self) -> None:
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload

    h = _DummyHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage04/commit",
        {
            "matter_id": mid,
            "client_name": "Helios Robotics",
            "client_denylist": ["Project Orion"],
        },
    )
    assert h.status_code == 200
    put_map = dict(puts)
    for col in ("flightdeck_spatialops_768d", "drive_knowledge_768d"):
        shared_text = put_map[col][0]["payload"]["text"]
        assert "Helios Robotics" not in shared_text
        assert "Project Orion" not in shared_text
        assert "kerf 0.15mm" in shared_text

    # Non-list client_denylist should default safely to empty list without error
    puts.clear()
    h2 = _DummyHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h2,
        "/api/stage04/commit",
        {
            "matter_id": mid,
            "client_name": "Helios Robotics",
            "client_denylist": "not-a-list",
        },
    )
    assert h2.status_code == 200
    put_map2 = dict(puts)
    assert "Helios Robotics" not in put_map2["drive_knowledge_768d"][0]["payload"]["text"]
