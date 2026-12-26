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


def test_push_two_tier_routes_it_whitelabel_and_stages_correct_entity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import json

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)
    monkeypatch.setattr(integ, "embed_768", lambda text: ([], "ollama_unavailable"))
    monkeypatch.setattr(integ, "embed_gemini_768", lambda text: ([], "gemini_key_unset"))

    for variant in ("FieldIT-WhiteLabel", "FieldIT WhiteLabel", "it_whitelabel"):
        res = integ.push_two_tier(
            {
                "matter_slug": "wl_rack_01",
                "entity": variant,
                "qdrant_firewall": "ALLOWED",
                "isolated": False,
            },
            [{"id": "d1", "text": "White-label FieldIT rack layout marker WL-KB-LEAK"}],
            {"isolated": False},
        )
        assert res["kb_collection"] == "flightdeck_it_whitelabel_768d"
        assert res["kb_collection"] != "flightdeck_spatialops_768d"
        assert res["shared_collection"] is None

        stage_dir = tmp_path / "data" / "qdrant_stage" / "wl_rack_01"
        bundle = json.loads((stage_dir / "two_tier_bundle.json").read_text(encoding="utf-8"))
        assert bundle["kb_collection"] == "flightdeck_it_whitelabel_768d"
        pending_shared = json.loads((stage_dir / "shared_gemini_pending.json").read_text(encoding="utf-8"))
        assert pending_shared
        assert all(item["entity"] == "it_whitelabel" for item in pending_shared)
        assert all(item["mirror_shared"] is False for item in pending_shared)
        pending_vault = json.loads((stage_dir / "vault_nomic_pending.json").read_text(encoding="utf-8"))
        assert pending_vault
        assert all(item["entity"] == "it_whitelabel" for item in pending_vault)


@pytest.mark.parametrize("bad_entity", ["UnknownEntity", "BogusCorp", ""])
def test_push_two_tier_rejects_unknown_entity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_entity: str,
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    res = integ.push_two_tier(
        {"matter_slug": "bad_01", "entity": bad_entity, "qdrant_firewall": "ALLOWED"},
        [{"id": "d1", "text": "Some technical notes"}],
        {"isolated": False},
    )
    assert res["status"] == "BLOCKED"
    assert res["mode"] == "blocked_unknown_entity"
    assert res["kb_collection"] is None
    assert res["shared_collection"] is None
    assert not (tmp_path / "data" / "qdrant_stage" / "bad_01").exists()


class _DummyRouteHandler:
    def __init__(self) -> None:
        self.status_code: int = 0
        self.json_body: dict[str, Any] = {}

    def _send_json(self, code: int, obj: dict[str, Any]) -> None:
        self.status_code = code
        self.json_body = obj

    def _generate_nickname(self, content: str) -> tuple[str, str]:
        return ("Test Nick", "test")


def test_matter_creation_and_state_reject_unknown_entity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    backend_dir = str(REPO_ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    import db as backend_db  # noqa: E402
    import routes_stage01  # noqa: E402

    monkeypatch.setattr(backend_db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(backend_db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    backend_db.reset_init_state()
    backend_db.init_db()

    # Unknown entity rejected on POST /api/matters and never persisted
    h_bad = _DummyRouteHandler()
    routes_stage01.handle_post_stage01(
        h_bad,
        "/api/matters",
        {"matter_id": "MAT-20261226-901", "entity": "UnknownEntity", "isolated": True},
    )
    assert h_bad.status_code == 400
    assert h_bad.json_body["error"] == "invalid_entity"
    ids = [m["matter_id"] for m in backend_db.list_matters(archived="all")]
    assert "MAT-20261226-901" not in ids

    # Normalized variant "FieldIT WhiteLabel" is accepted
    h_ok = _DummyRouteHandler()
    routes_stage01.handle_post_stage01(
        h_ok,
        "/api/matters",
        {"matter_id": "MAT-20261226-902", "entity": "FieldIT WhiteLabel", "isolated": True},
    )
    assert h_ok.status_code == 201
    assert h_ok.json_body["matter_id"] == "MAT-20261226-902"

    # Unknown entity rejected on POST /api/state
    h_state_bad = _DummyRouteHandler()
    routes_stage01.handle_post_stage01(
        h_state_bad,
        "/api/state",
        {"matter_id": "MAT-20261226-902", "entity": "UnknownEntity"},
    )
    assert h_state_bad.status_code == 400
    assert h_state_bad.json_body["error"] == "invalid_entity"


def test_stage02c_and_stage03m2_reject_cross_entity_brand_override_and_isolate_whitelabel(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import subprocess

    backend_dir = str(REPO_ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    import db as backend_db  # noqa: E402
    import routes_stage02c_04  # noqa: E402

    monkeypatch.setattr(backend_db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(backend_db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    backend_db.reset_init_state()
    backend_db.init_db()

    backend_db.create_matter("MAT-20261226-002", entity="SLCreations", isolated=True)
    backend_db.create_matter("MAT-20261226-003", entity="FieldIT WhiteLabel", isolated=True)

    # 1) SLCreations invoice rejects cross-entity brand_override="spatialops" and writes no .typ file
    h_inv_bad = _DummyRouteHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_inv_bad,
        "/api/stage03m2/invoice",
        {"matter_id": "MAT-20261226-002", "brand_override": "spatialops"},
    )
    assert h_inv_bad.status_code == 403
    assert h_inv_bad.json_body["error"] == "cross_entity_brand_override_forbidden"
    assert not (tmp_path / "INV-MAT-20261226-002_v1.1.typ").exists()

    # 2) SLCreations compile rejects cross-entity brand_override="spatialops" and writes no .typ file
    h_cmp_bad = _DummyRouteHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_cmp_bad,
        "/api/stage02c/compile",
        {"matter_id": "MAT-20261226-002", "brand_override": "spatialops"},
    )
    assert h_cmp_bad.status_code == 403
    assert h_cmp_bad.json_body["error"] == "cross_entity_brand_override_forbidden"
    assert not (tmp_path / "MAT-20261226-002_Deliverable_v1.1.typ").exists()

    # 3) Unknown brand_override fails closed with 400
    h_inv_unknown = _DummyRouteHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_inv_unknown,
        "/api/stage03m2/invoice",
        {"matter_id": "MAT-20261226-002", "brand_override": "UnknownBrand"},
    )
    assert h_inv_unknown.status_code == 400
    assert h_inv_unknown.json_body["error"] == "invalid_brand_override"

    # 4) "FieldIT WhiteLabel" invoice resolves to it_whitelabel and never emits SpatialOps, LLC
    def _fake_check_call(cmd: list[str], *args: Any, **kwargs: Any) -> int:
        pdf_out = Path(cmd[-1])
        pdf_out.write_bytes(b"%PDF-1.4\n%mock\n")
        return 0

    monkeypatch.setattr(subprocess, "check_call", _fake_check_call)
    h_wl = _DummyRouteHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_wl,
        "/api/stage03m2/invoice",
        {"matter_id": "MAT-20261226-003"},
    )
    assert h_wl.status_code == 200
    assert h_wl.json_body["brand"] == "it_whitelabel"
    inv_typ = (tmp_path / "INV-MAT-20261226-003_v1.1.typ").read_text(encoding="utf-8")
    inv_body = "\n".join(line for line in inv_typ.splitlines() if not line.startswith("#import "))
    assert "SpatialOps, LLC" not in inv_typ
    assert 'callout_box("ISSUED BY", "SpatialOps, LLC' not in inv_typ
    assert "spatialops" not in inv_body.lower()
    assert "spatialops" not in h_wl.json_body["draft"]["subject"].lower()
    assert "spatialops" not in h_wl.json_body["draft"]["body"].lower()

    # 5) Explicit white_label=True downgrade on SLCreations is allowed without brand_override
    h_wl_down = _DummyRouteHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_wl_down,
        "/api/stage03m2/invoice",
        {"matter_id": "MAT-20261226-002", "white_label": True},
    )
    assert h_wl_down.status_code == 200
    assert h_wl_down.json_body["brand"] == "it_whitelabel"


def test_stage04_commit_fieldit_whitelabel_never_routes_to_spatialops(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import json

    backend_dir = str(REPO_ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    import db as backend_db  # noqa: E402
    import integrations as backend_integ  # noqa: E402
    import routes_stage02c_04  # noqa: E402

    monkeypatch.setattr(backend_db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(backend_db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)
    monkeypatch.setattr(backend_integ, "embed_768", lambda text: ([], "ollama_unavailable"))
    monkeypatch.setattr(backend_integ, "embed_gemini_768", lambda text: ([], "gemini_key_unset"))
    backend_db.reset_init_state()
    backend_db.init_db()

    backend_db.create_matter(
        "MAT-20261226-001",
        entity="FieldIT-WhiteLabel",
        isolated=False,
        intake_summary="White-label FieldIT rack layout marker WL-KB-LEAK",
    )

    h = _DummyRouteHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage04/commit",
        {"matter_id": "MAT-20261226-001"},
    )
    assert h.status_code == 200
    two_tier = h.json_body["qdrant_two_tier"]
    assert two_tier["kb_collection"] == "flightdeck_it_whitelabel_768d"
    assert two_tier["kb_collection"] != "flightdeck_spatialops_768d"

    stage_dir = tmp_path / "qdrant_stage" / "mat_20261226_001"
    for staged_file in stage_dir.glob("*.json"):
        raw = staged_file.read_text(encoding="utf-8")
        assert '"entity": "spatialops"' not in raw
        assert "flightdeck_spatialops_768d" not in raw
    bundle = json.loads((stage_dir / "two_tier_bundle.json").read_text(encoding="utf-8"))
    assert bundle["kb_collection"] == "flightdeck_it_whitelabel_768d"
