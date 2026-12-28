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

    def fail_gemini(text: str) -> tuple[list[float], str]:
        gemini_calls.append(text)
        raise AssertionError("embed_gemini_768 must not be called when qdrant_firewall != ALLOWED")

    monkeypatch.setattr(integ, "_qdrant_put", fake_qdrant_put)
    monkeypatch.setattr(integ, "embed_768", lambda text: ollama_calls.append(text) or ([0.0] * 768, "ollama"))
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

    assert res["status"] == "BLOCKED"
    assert res["mode"] == "blocked_client_isolated"
    assert res["vault_collection"] is None
    assert res["kb_collection"] is None
    assert res["shared_collection"] is None
    assert res["vault_chunks"] == 0
    assert res["kb_chunks"] == 0
    assert res["shared_chunks"] == 0
    assert res["pending_shared_chunks"] == 0
    assert puts == []
    assert gemini_calls == []
    assert ollama_calls == []
    assert not (tmp_path / "data" / "qdrant_stage" / "acme_01" / "shared_gemini_pending.json").exists()


@pytest.mark.parametrize("firewall_value", [None, "", "UNKNOWN"])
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
        "internal",
        mid,
        entity="SpatialOps",
        isolated=True,
        nickname="iso-reg",
        intake_summary="Client Acme Aerospace CONFIDENTIAL_CANARY_CLIENT_SPEC_991",
    )
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)

    gemini_calls: list[str] = []
    qdrant_puts: list[str] = []
    monkeypatch.setattr(integ, "embed_gemini_768", lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL))
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: qdrant_puts.append(c) or {"status": "ok"})
    monkeypatch.setattr(routes_stage02c_04.integrations, "sync_drive_catalog", lambda m, p: {"mode": "local_staged"})

    class _FakeHandler:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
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
        "internal",
        mid,
        entity="SpatialOps",
        isolated=False,
        nickname="allow-redact",
        intake_summary="Client Acme Aerospace project FalconX kerf 0.15mm",
    )
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)

    orig_update_state = db.update_state

    def fake_update_state(tenant_id: str, patch: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        st = orig_update_state(tenant_id, patch, **kwargs)
        st["client_name"] = "Acme Aerospace"
        st["client_denylist"] = ["FalconX"]
        return st

    captured: list[dict[str, Any]] = []

    def fake_push_two_tier(manifest: dict[str, Any], docs: list[Any], state: dict[str, Any]) -> dict[str, Any]:
        captured.append(manifest)
        return {"mode": "local_staged", "kb_chunks": 1, "pending_shared_chunks": 0, "embed_sources": []}

    monkeypatch.setattr(db, "update_state", fake_update_state)
    monkeypatch.setattr(routes_stage02c_04.integrations, "sync_drive_catalog", lambda m, p: {"mode": "local_staged"})
    monkeypatch.setattr(routes_stage02c_04.integrations, "push_qdrant_768d", lambda m, s=None: {"status": "ALLOWED_STAGED"})
    monkeypatch.setattr(routes_stage02c_04.integrations, "push_two_tier", fake_push_two_tier)

    class _FakeHandler:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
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
        {"matter_slug": "acme_01", "entity": "slcreations", "qdrant_firewall": "ALLOWED"},
        [{"id": "1", "text": "ok"}],
        {},
    )
    assert not (stage_root / "acme_01").exists()
    assert (stage_root / "failed_02").exists()


def test_push_two_tier_blocks_it_whitelabel_variants_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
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
        assert res["status"] == "BLOCKED"
        assert res["mode"] == "blocked_client_isolated"
        assert res["kb_collection"] is None
        assert res["kb_collection"] != "flightdeck_spatialops_768d"
        assert res["shared_collection"] is None
        assert not (tmp_path / "data" / "qdrant_stage" / "wl_rack_01").exists()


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
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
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
    ids = [m["matter_id"] for m in backend_db.list_matters("internal", archived="all")]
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

    backend_db.create_matter("internal", "MAT-20261226-002", entity="SLCreations", isolated=True)
    backend_db.update_state(
        "internal",
        {"matter_id": "MAT-20261226-002", "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
    )
    backend_db.create_matter("internal", "MAT-20261226-003", entity="FieldIT WhiteLabel", isolated=True)
    backend_db.update_state(
        "internal",
        {"matter_id": "MAT-20261226-003", "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
    )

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
    def _fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
        pdf_out = Path(cmd[-1])
        pdf_out.write_bytes(b"%PDF-1.4\n%mock\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    h_wl = _DummyRouteHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_wl,
        "/api/stage03m2/invoice",
        {"matter_id": "MAT-20261226-003"},
    )
    assert h_wl.status_code == 200
    assert h_wl.json_body["brand"] == "it_whitelabel"
    inv_typ = (tmp_path / "tenants" / "internal" / "INV-MAT-20261226-003_v1.1.typ").read_text(encoding="utf-8")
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
        "internal",
        "MAT-20261226-001",
        entity="FieldIT-WhiteLabel",
        isolated=False,
        intake_summary="White-label FieldIT rack layout marker WL-KB-LEAK",
    )
    backend_db.update_state("internal",
        {"matter_id": "MAT-20261226-001", "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
    )

    h = _DummyRouteHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage04/commit",
        {"matter_id": "MAT-20261226-001"},
    )
    assert h.status_code == 200
    two_tier = h.json_body["qdrant_two_tier"]
    assert two_tier["status"] == "BLOCKED"
    assert two_tier["mode"] == "blocked_client_isolated"
    assert two_tier["kb_collection"] is None
    assert two_tier["kb_collection"] != "flightdeck_spatialops_768d"
    assert not (tmp_path / "qdrant_stage" / "mat_20261226_001").exists()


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
            self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload

    # Case 1: non-isolated FieldIT / FieldIT-WhiteLabel matter must be blocked fail-closed
    for entity in ("FieldIT", "FieldIT-WhiteLabel"):
        mid = f"MAT-20261225-{101 if entity == 'FieldIT' else 102}"
        db.create_matter("internal", mid, entity=entity, isolated=False, intake_summary="White-label field rack notes")
        db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)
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
    db.create_matter("internal", mid_opt, entity="SpatialOps", isolated=False, intake_summary="Opt-out indexing matter")
    db.update_state("internal", {"matter_id": mid_opt, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)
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
        "internal",
        mid,
        entity="SpatialOps",
        isolated=False,
        intake_summary="Helios Robotics commissioned Project Orion bracket with kerf 0.15mm.",
    )
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)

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
            self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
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


def test_fieldit_push_two_tier_writes_tenant_vault_and_creates_payload_indexes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import io
    import json
    import urllib.request

    integ.reset_qdrant_collection_cache()
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "tenant-secret-key")

    http_calls: list[tuple[str, str, dict[str, str], dict[str, Any]]] = []
    gemini_calls: list[str] = []

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

    def fake_urlopen(req: urllib.request.Request, timeout: float = 6) -> _FakeResp:
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        hdrs = {k.lower(): v for k, v in req.header_items()}
        http_calls.append((req.get_method(), req.full_url, hdrs, body))
        return _FakeResp(b'{"status":"ok"}')

    def fail_gemini(text: str) -> tuple[list[float], str]:
        gemini_calls.append(text)
        raise AssertionError("Gemini must never be called for FieldIT/it_whitelabel")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.25] * 768, "ollama"))
    monkeypatch.setattr(integ, "embed_gemini_768", fail_gemini)

    manifest = {
        "entity": "FieldIT",
        "tenant_id": "Acme_IT",
        "matter_id": "MAT-20261226-301",
        "matter_slug": "rack_upgrade_01",
        "isolated": True,
        "classification": "CLIENT-ISOLATED",
        "qdrant_firewall": "BLOCKED",
    }
    res = integ.push_two_tier(
        manifest,
        [{"id": "doc_rack", "text": "Tenant Acme MDF switch rack elevation and fiber patch map."}],
        {"isolated": True},
    )

    assert res["mode"] == "qdrant_pushed"
    assert res["vault_collection"] == "tenant_acme_it_768d"
    assert res["kb_collection"] is None
    assert res["shared_collection"] is None
    assert res["vault_chunks"] == 1
    assert res["kb_chunks"] == 0
    assert res["shared_chunks"] == 0
    assert res["embed_sources"] == ["ollama"]
    assert gemini_calls == []

    # Verify collection creation, keyword payload indexes on tenant_id & matter_id, and points upsert
    urls = [u for _, u, _, _ in http_calls]
    assert "http://127.0.0.1:6333/collections/tenant_acme_it_768d" in urls
    assert all("drive_knowledge_768d" not in u and "flightdeck_" not in u for u in urls)

    index_calls = [body for _, u, _, body in http_calls if u.endswith("/collections/tenant_acme_it_768d/index?wait=true")]
    assert {"field_name": "tenant_id", "field_schema": "keyword"} in index_calls
    assert {"field_name": "matter_id", "field_schema": "keyword"} in index_calls

    point_calls = [
        (hdrs, body)
        for _, u, hdrs, body in http_calls
        if u.endswith("/collections/tenant_acme_it_768d/points?wait=true")
    ]
    assert len(point_calls) == 1
    hdrs, body = point_calls[0]
    assert hdrs.get("api-key") == "tenant-secret-key"
    assert len(body["points"]) == 1
    pt = body["points"][0]
    assert len(pt["vector"]) == 768
    assert pt["payload"]["tenant_id"] == "acme_it"
    assert pt["payload"]["matter_id"] == "MAT-20261226-301"
    assert pt["payload"]["entity"] == "it_whitelabel"
    assert pt["payload"]["embedding_model"] == "nomic-embed-text"

    # push_qdrant_768d remains permanently blocked for FieldIT even with tenant_id + ALLOWED
    res_shared = integ.push_qdrant_768d(
        {
            **manifest,
            "qdrant_firewall": "ALLOWED",
            "classification": "INTERNAL",
            "isolated": False,
            "drive_path": "/INTERNAL/MAT-20261226-301/",
            "committed_at": "2026-12-26T00:00:00Z",
        },
        {"isolated": False},
    )
    assert res_shared["status"] == "BLOCKED"
    assert res_shared["indexed"] == 0


@pytest.mark.parametrize(
    ("tenant_id", "matter_id"),
    [
        (None, "MAT-20261226-302"),
        ("", "MAT-20261226-302"),
        ("../escape", "MAT-20261226-302"),
        ("acme/evil", "MAT-20261226-302"),
        ("acme_it", None),
        ("acme_it", ""),
        ("acme_it", "../bad"),
    ],
)
def test_fieldit_push_two_tier_missing_or_invalid_identifiers_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tenant_id: str | None,
    matter_id: str | None,
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "tenant-secret-key")

    puts: list[str] = []
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: puts.append(c) or {"status": "ok"})
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.1] * 768, "ollama"))

    manifest: dict[str, Any] = {
        "entity": "it_whitelabel",
        "matter_slug": "missing_id_case",
        "qdrant_firewall": "ALLOWED",
    }
    if tenant_id is not None:
        manifest["tenant_id"] = tenant_id
    if matter_id is not None:
        manifest["matter_id"] = matter_id

    res = integ.push_two_tier(manifest, [{"id": "d1", "text": "Rack diagram"}], {})
    assert res["status"] == "BLOCKED"
    assert res["mode"] == "blocked_client_isolated"
    assert res["vault_collection"] is None
    assert res["vault_chunks"] == 0
    assert puts == []
    assert not (tmp_path / "data" / "qdrant_stage").exists()


def test_fieldit_local_staging_partitions_by_tenant_and_cleans_only_target_tenant(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "tenant-secret-key")

    # 1) Offline Ollama: stages two_tier_bundle.json + vault_nomic_pending.json under data/qdrant_stage/<tenant_id>/<slug>/
    monkeypatch.setattr(integ, "embed_768", lambda text: ([], "ollama_unavailable"))
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: {"status": "ok"})

    res_a = integ.push_two_tier(
        {
            "entity": "FieldIT",
            "tenant_id": "tenant_alpha",
            "matter_id": "MAT-20261226-401",
            "matter_slug": "site_a",
        },
        [{"id": "d1", "text": "Alpha MDF cabinet"}],
        {},
    )
    assert res_a["pending_vault_chunks"] == 1
    alpha_dir = tmp_path / "data" / "qdrant_stage" / "tenant_alpha" / "site_a"
    assert (alpha_dir / "two_tier_bundle.json").is_file()
    assert (alpha_dir / "vault_nomic_pending.json").is_file()

    # Pre-seed another tenant's staging directory with the same slug
    beta_dir = tmp_path / "data" / "qdrant_stage" / "tenant_beta" / "site_a"
    beta_dir.mkdir(parents=True)
    (beta_dir / "vault_nomic_pending.json").write_text("[]", encoding="utf-8")

    # 2) Online Ollama push for tenant_alpha cleans up ONLY tenant_alpha/site_a, leaving tenant_beta/site_a intact
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.2] * 768, "ollama"))
    res_a2 = integ.push_two_tier(
        {
            "entity": "FieldIT",
            "tenant_id": "tenant_alpha",
            "matter_id": "MAT-20261226-401",
            "matter_slug": "site_a",
        },
        [{"id": "d1", "text": "Alpha MDF cabinet"}],
        {},
    )
    assert res_a2["mode"] == "qdrant_pushed"
    assert not alpha_dir.exists()
    assert (beta_dir / "vault_nomic_pending.json").is_file()


def test_query_tenant_qdrant_enforces_auth_filters_and_cross_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import json
    import urllib.request

    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "qdrant-secret-xyz")

    captured_requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    # Simulated multi-tenant Qdrant store
    store: dict[str, list[dict[str, Any]]] = {
        "tenant_alpha_768d": [
            {"id": "p1", "score": 0.99, "payload": {"tenant_id": "alpha", "matter_id": "MAT-20261226-501", "text": "Alpha M1 secret"}},
            {"id": "p2", "score": 0.98, "payload": {"tenant_id": "alpha", "matter_id": "MAT-20261226-502", "text": "Alpha M2 secret"}},
            {"id": "p_leak", "score": 0.97, "payload": {"tenant_id": "beta", "matter_id": "MAT-20261226-501", "text": "Beta leaked point"}},
        ],
        "tenant_beta_768d": [
            {"id": "p3", "score": 0.99, "payload": {"tenant_id": "beta", "matter_id": "MAT-20261226-501", "text": "Beta M1 secret"}},
        ],
    }

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

    def fake_urlopen(req: urllib.request.Request, timeout: float = 6) -> _FakeResp:
        body = json.loads(req.data.decode("utf-8"))
        hdrs = {k.lower(): v for k, v in req.header_items()}
        captured_requests.append((req.full_url, hdrs, body))
        col = req.full_url.split("/collections/")[1].split("/points/search")[0]
        # Return all points in collection matching filter.must PLUS simulate a misbehaving server leak to test defense-in-depth
        must = body.get("filter", {}).get("must", [])
        matched = []
        for pt in store.get(col, []):
            if all(pt["payload"].get(c["key"]) == c["match"]["value"] for c in must):
                matched.append(pt)
        # Inject cross-tenant/cross-matter points to verify defense-in-depth post-filter strips them
        matched.append(store["tenant_alpha_768d"][1])
        matched.append(store["tenant_alpha_768d"][2])
        return _FakeResp(json.dumps({"result": matched}).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    # 1) Reject missing/invalid tenant_id, matter_id, or QDRANT_API_KEY with ZERO HTTP calls
    for bad_kwargs in (
        {"tenant_id": "", "matter_id": "MAT-20261226-501", "query_vector": [0.1] * 768},
        {"tenant_id": "../bad", "matter_id": "MAT-20261226-501", "query_vector": [0.1] * 768},
        {"tenant_id": "alpha", "matter_id": "", "query_vector": [0.1] * 768},
        {"tenant_id": "alpha", "matter_id": "MAT-20261226-501", "query_vector": [0.1] * 768, "api_key": ""},
    ):
        with pytest.raises(ValueError):
            integ.query_tenant_qdrant(**bad_kwargs)
    assert captured_requests == []

    # 2) Valid scoped query targets tenant_alpha_768d, sends api-key, injects filter.must, and returns zero foreign points
    res = integ.query_tenant_qdrant(
        tenant_id="Alpha",
        matter_id="MAT-20261226-501",
        query_vector=[0.1] * 768,
        limit=5,
    )
    assert res["status"] == "OK"
    assert res["collection"] == "tenant_alpha_768d"
    assert len(captured_requests) == 1
    url, hdrs, body = captured_requests[0]
    assert url == "http://127.0.0.1:6333/collections/tenant_alpha_768d/points/search"
    assert hdrs.get("api-key") == "qdrant-secret-xyz"
    assert {"key": "tenant_id", "match": {"value": "alpha"}} in body["filter"]["must"]
    assert {"key": "matter_id", "match": {"value": "MAT-20261226-501"}} in body["filter"]["must"]
    assert len(res["points"]) == 1
    assert res["points"][0]["id"] == "p1"
    assert res["points"][0]["payload"]["tenant_id"] == "alpha"
    assert res["points"][0]["payload"]["matter_id"] == "MAT-20261226-501"


def test_stage04_commit_fieldit_with_tenant_id_writes_tenant_vault_and_blocks_shared(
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

    mid = "MAT-20261226-601"
    db.create_matter("acme_field", mid, entity="FieldIT", isolated=True, intake_summary="Tenant rack wiring schedule")
    db.update_state("acme_field", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)

    puts: list[tuple[str, list[dict[str, Any]]]] = []
    gemini_calls: list[str] = []
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "_qdrant_put",
        lambda u, k, c, p: puts.append((c, p)) or {"status": "ok"},
    )
    monkeypatch.setattr(routes_stage02c_04.integrations, "embed_768", lambda text: ([0.3] * 768, "ollama"))
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "embed_gemini_768",
        lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )

    h = _DummyRouteHandler()
    h.headers["X-Tenant-Id"] = "acme_field"
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage04/commit",
        {"matter_id": mid, "tenant_id": "acme_field"},
    )
    assert h.status_code == 200
    assert h.json_body["manifest"]["qdrant_firewall"] == "BLOCKED"
    assert h.json_body["qdrant"]["status"] == "BLOCKED"
    assert h.json_body["qdrant_two_tier"]["mode"] == "qdrant_pushed"
    assert h.json_body["qdrant_two_tier"]["vault_collection"] == "tenant_acme_field_768d"
    assert h.json_body["qdrant_two_tier"]["kb_collection"] is None
    assert h.json_body["qdrant_two_tier"]["shared_collection"] is None
    assert gemini_calls == []
    assert [col for col, _ in puts] == ["tenant_acme_field_768d"]
    assert puts[0][1][0]["payload"]["tenant_id"] == "acme_field"
    assert puts[0][1][0]["payload"]["matter_id"] == mid


def test_isolation_normalizer_handles_variants_and_avoids_false_positives() -> None:
    assert integ._normalize_isolation_token("CLIENT_ISOLATED") == "CLIENT_ISOLATED"
    assert integ._normalize_isolation_token("CLIENT-ISOLATED") == "CLIENT_ISOLATED"
    assert integ._normalize_isolation_token("[CLIENT-ISOLATED]") == "CLIENT_ISOLATED"
    assert integ._normalize_isolation_token("  [ client - isolated ]  ") == "CLIENT_ISOLATED"
    assert integ._normalize_isolation_token("  client   isolated ") == "CLIENT_ISOLATED"
    assert integ._normalize_isolation_token(" [isolated] ") == "ISOLATED"
    assert integ._normalize_isolation_token(None) == ""
    assert integ._normalize_isolation_token(False) == ""

    assert integ.is_client_isolated_payload(None) is False
    assert integ.is_client_isolated_payload({}) is False
    assert (
        integ.is_client_isolated_payload(
            {
                "classification": "INTERNAL",
                "isolation": "STANDARD",
                "firewall_class": "ALLOWED",
                "isolation_tier": "SHARED",
                "isolated": False,
                "client_isolated": "false",
            }
        )
        is False
    )


@pytest.mark.parametrize(
    "isolation_fields",
    [
        {"classification": "CLIENT_ISOLATED"},
        {"classification": "CLIENT-ISOLATED"},
        {"classification": "[CLIENT-ISOLATED]"},
        {"classification": "  [ client _ isolated ]  "},
        {"classification": "  client-isolated  "},
        {"classification": "client isolated"},
        {"classification": "isolated"},
        {"classification": "[ISOLATED]"},
        {"isolation": "CLIENT_ISOLATED"},
        {"isolation": "[CLIENT-ISOLATED]"},
        {"firewall_class": "CLIENT_ISOLATED"},
        {"firewall_class": "  [client-isolated]  "},
        {"isolation_tier": "ISOLATED"},
        {"isolation_tier": "  client - isolated  "},
        {"client_isolated": True},
    ],
)
def test_centralized_isolation_blocks_all_four_egress_guards_with_zero_network_calls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    isolation_fields: dict[str, Any],
) -> None:
    import urllib.request

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GMAIL_ACCESS_TOKEN", "live-gmail-token")
    monkeypatch.setenv("GDRIVE_ACCESS_TOKEN", "live-gdrive-token")
    monkeypatch.setenv("GEMINI_API_KEY", "live-gemini-key")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "live-qdrant-key")
    monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", "https://n8n.defiantfungi.com/webhook/push")
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "live-webhook-token")

    network_calls: list[str] = []

    def fail_urlopen(req: Any, *args: Any, **kwargs: Any) -> Any:
        url = getattr(req, "full_url", str(req))
        network_calls.append(url)
        raise AssertionError(f"Unexpected outbound HTTP call for isolated payload: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)

    pdf_path = tmp_path / "INV-MAT-20261226-701_v1.0.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    manifest_path = tmp_path / "MAT-20261226-701_catalog_manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")

    # 1) create_gmail_draft
    draft_payload: dict[str, Any] = {
        "subject": "Invoice MAT-20261226-701",
        "body": "Confidential client invoice",
        "to": "client@example.com",
        "entity": "SpatialOps",
        "isolated": False,
    }
    draft_payload.update(isolation_fields)
    gmail_res = integ.create_gmail_draft(draft_payload, str(pdf_path), isolated=False)
    assert gmail_res["mode"] == "blocked_client_isolated"
    assert gmail_res["status"] == "BLOCKED"

    # 2) sync_drive_catalog
    drive_manifest: dict[str, Any] = {
        "matter_id": "MAT-20261226-701",
        "entity": "SpatialOps",
        "qdrant_firewall": "ALLOWED",
        "isolated": False,
    }
    drive_manifest.update(isolation_fields)
    drive_res = integ.sync_drive_catalog(drive_manifest, str(manifest_path), isolated=False)
    assert drive_res["mode"] == "blocked_client_isolated"
    assert drive_res["status"] == "BLOCKED"

    # 3) push_qdrant_768d (both manifest-side and state-side isolation)
    qdrant_manifest: dict[str, Any] = {
        "matter_id": "MAT-20261226-701",
        "matter_slug": "mat_701",
        "entity": "SpatialOps",
        "drive_path": "/INTERNAL/MAT-20261226-701/",
        "classification": "INTERNAL",
        "qdrant_firewall": "ALLOWED",
        "qdrant_768d_indexing": True,
        "isolated": False,
        "committed_at": "2026-12-26T00:00:00Z",
    }
    qdrant_manifest_isolated = dict(qdrant_manifest)
    qdrant_manifest_isolated.update(isolation_fields)

    res_768_manifest = integ.push_qdrant_768d(qdrant_manifest_isolated, {"isolated": False})
    assert res_768_manifest["status"] == "BLOCKED"
    assert res_768_manifest["indexed"] == 0

    res_768_state = integ.push_qdrant_768d(qdrant_manifest, {"isolated": False, **isolation_fields})
    assert res_768_state["status"] == "BLOCKED"
    assert res_768_state["indexed"] == 0

    # 4) push_two_tier (both manifest-side and state-side isolation)
    docs = [{"id": "d1", "text": "Confidential NDA engineering drawing"}]
    res_two_tier_manifest = integ.push_two_tier(qdrant_manifest_isolated, docs, {"isolated": False})
    assert res_two_tier_manifest["mode"] == "blocked_client_isolated"
    assert res_two_tier_manifest["status"] == "BLOCKED"
    assert res_two_tier_manifest["vault_chunks"] == 0
    assert res_two_tier_manifest["kb_chunks"] == 0
    assert res_two_tier_manifest["shared_chunks"] == 0

    res_two_tier_state = integ.push_two_tier(qdrant_manifest, docs, {"isolated": False, **isolation_fields})
    assert res_two_tier_state["mode"] == "blocked_client_isolated"
    assert res_two_tier_state["status"] == "BLOCKED"
    assert res_two_tier_state["vault_chunks"] == 0
    assert res_two_tier_state["kb_chunks"] == 0
    assert res_two_tier_state["shared_chunks"] == 0

    assert network_calls == []


def test_fieldit_tier1_local_routing_preserved_with_underscore_client_isolated(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")

    puts: list[tuple[str, list[dict[str, Any]]]] = []
    gemini_calls: list[str] = []

    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: puts.append((c, p)) or {"status": "ok"})
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.25] * 768, "ollama"))
    monkeypatch.setattr(
        integ,
        "embed_gemini_768",
        lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )

    res = integ.push_two_tier(
        {
            "entity": "it_whitelabel",
            "tenant_id": "acme_field",
            "matter_id": "MAT-20261226-702",
            "matter_slug": "mat_702",
            "classification": "CLIENT_ISOLATED",
            "isolation": "CLIENT_ISOLATED",
            "isolated": False,
            "qdrant_768d_indexing": True,
        },
        [{"id": "d1", "text": "FieldIT local rack notes"}],
        {},
    )

    assert res["mode"] == "qdrant_pushed"
    assert res["vault_collection"] == "tenant_acme_field_768d"
    assert res["kb_collection"] is None
    assert res["shared_collection"] is None
    assert gemini_calls == []
    assert [col for col, _ in puts] == ["tenant_acme_field_768d"]
