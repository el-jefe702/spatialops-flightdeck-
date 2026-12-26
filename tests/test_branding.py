import io
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import db  # noqa: E402
from backend import branding  # noqa: E402
from backend import integrations as integ  # noqa: E402
from backend import routes_stage02  # noqa: E402
from backend import routes_stage02c_04  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.status_code: int = 0
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload


def test_all_brand_configs_load_with_contrast_tokens() -> None:
    for entity in ("spatialops", "slcreations", "defiant_fungi", "it_whitelabel"):
        cfg = branding.load_brand(entity)
        assert cfg["entity"] == entity
        assert cfg["primary"].startswith("#")
        assert cfg["background"].startswith("#")
        assert cfg["masthead_text"].startswith("#")
        assert cfg["rule"].startswith("#")
        assert cfg["masthead_text"].lower() != cfg["background"].lower()
        assert cfg["font_heading"]
        assert cfg["font_body"]
        assert cfg["font_mono"]
        assert cfg["issuer_line"]


def test_entity_alias_and_white_label_resolution() -> None:
    assert branding.resolve_entity_key("SpatialOps") == "spatialops"
    assert branding.resolve_entity_key("SLCreations") == "slcreations"
    assert branding.resolve_entity_key("Defiant Fungi") == "defiant_fungi"
    assert branding.resolve_entity_key("Defiant Fungi (DBA)") == "defiant_fungi"
    assert branding.resolve_entity_key("FieldIT") == "it_whitelabel"
    assert branding.resolve_entity_key("FieldIT-WhiteLabel") == "it_whitelabel"
    assert branding.resolve_entity_key("IT Field Services") == "it_whitelabel"
    assert branding.resolve_entity_key("IT-Field-Services") == "it_whitelabel"
    assert branding.resolve_entity_key("FieldIT", white_label=True) == "it_whitelabel"


def test_unknown_entity_fails_closed() -> None:
    for bad in ("Unknown-Avenue-Typo", "nonexistent_brand", "", "   "):
        with pytest.raises(ValueError):
            branding.resolve_entity_key(bad)
        with pytest.raises(ValueError):
            branding.load_brand(bad)


def test_resolve_matter_brand_enforces_white_label_lock() -> None:
    for wl_alias in ("FieldIT", "FieldIT-WhiteLabel", "IT Field Services"):
        brand, locked = branding.resolve_matter_brand(wl_alias)
        assert brand["entity"] == "it_whitelabel"
        assert brand["display_name"] == "IT Field Services"
        assert locked is True

        # Compatible white-label override is allowed
        brand2, locked2 = branding.resolve_matter_brand(wl_alias, brand_override="IT Field Services")
        assert brand2["entity"] == "it_whitelabel"
        assert locked2 is True

        # Conflicting parent-brand override must fail closed
        for bad_override in ("SpatialOps", "SLCreations", "Defiant Fungi", "Unknown-Avenue-Typo"):
            with pytest.raises(ValueError):
                branding.resolve_matter_brand(wl_alias, brand_override=bad_override)


def test_it_whitelabel_emits_no_spatialops_marks() -> None:
    cfg = branding.load_brand("FieldIT-WhiteLabel")
    assert cfg["entity"] == "it_whitelabel"
    assert cfg["logo_path"] == ""
    assert "spatialops" not in cfg["display_name"].lower()
    assert "spatialops" not in cfg["issuer_line"].lower()
    assert "spatialops" not in cfg["tagline"].lower()

    args = branding.typst_brand_args("FieldIT", white_label=True)
    joined = " ".join(args)
    assert "brand_logo=" in joined
    assert "spatialops" not in joined.lower()
    assert "SpatialOps" not in joined


def test_typst_compile_cmd_includes_root_and_brand_inputs() -> None:
    cmd = branding.typst_compile_cmd(
        str(REPO_ROOT / "data" / "test.typ"),
        str(REPO_ROOT / "data" / "test.pdf"),
        "Defiant Fungi",
    )
    assert cmd[:3] == ["typst", "compile", "--root"]
    joined = " ".join(cmd)
    assert "brand_entity=defiant_fungi" in joined
    assert "brand_name=Defiant Fungi" in joined
    assert "brand_rule=#C99A3B" in joined
    assert "brand_font_heading=UnifrakturCook" in joined


def test_brand_theme_issuer_pill_uses_canonical_brand_name() -> None:
    theme_src = (REPO_ROOT / "templates" / "brand_theme.typ").read_text(encoding="utf-8")
    assert 'meta_pill("ISSUER", brand_name)' in theme_src
    assert 'upper(brand_entity.replace("_", "-"))' not in theme_src


@pytest.mark.parametrize("route", ["/api/stage02c/compile", "/api/stage03m2/invoice"])
def test_compile_and_invoice_reject_unknown_entity_and_whitelabel_override_422(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, route: str
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()

    # Case 1: Unknown entity in matter state -> HTTP 422, no PDF/TYP written
    st_unknown = db.update_state(
        {"entity": "Unknown-Avenue-Typo", "nickname": "Bad Entity", "intake_summary": "Test"}
    )
    h1 = _DummyHandler(route)
    routes_stage02c_04.handle_post_stage02c_04(h1, route, {"matter_id": st_unknown["matter_id"]})
    assert h1.status_code == 422
    assert h1.json_body["error"] == "invalid_brand"
    assert list(tmp_path.glob("*.pdf")) == []
    assert list(tmp_path.glob("*.typ")) == []

    # Case 2: FieldIT / FieldIT-WhiteLabel / IT Field Services with brand_override=SpatialOps -> HTTP 422, no PDF/TYP
    for wl_entity in ("FieldIT", "FieldIT-WhiteLabel", "IT Field Services"):
        st_wl = db.update_state(
            {"entity": wl_entity, "nickname": "Rack Dispatch", "intake_summary": "White-label dispatch"}
        )
        h2 = _DummyHandler(route)
        routes_stage02c_04.handle_post_stage02c_04(
            h2,
            route,
            {"matter_id": st_wl["matter_id"], "brand_override": "SpatialOps"},
        )
        assert h2.status_code == 422
        assert h2.json_body["error"] == "invalid_brand"
        assert list(tmp_path.glob("*.pdf")) == []
        assert list(tmp_path.glob("*.typ")) == []

    # Case 3: Passing entity="FieldIT" and brand_override="SpatialOps" in request body -> HTTP 422
    st_sp = db.update_state(
        {"entity": "SpatialOps", "nickname": "Base Matter", "intake_summary": "Test"}
    )
    h3 = _DummyHandler(route)
    routes_stage02c_04.handle_post_stage02c_04(
        h3,
        route,
        {"matter_id": st_sp["matter_id"], "entity": "FieldIT", "brand_override": "SpatialOps"},
    )
    assert h3.status_code == 422
    assert h3.json_body["error"] == "invalid_brand"
    assert list(tmp_path.glob("*.pdf")) == []


def test_callers_handle_unknown_entity_without_spatialops_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # _svg_brand_palette must not fall back to SpatialOps on unknown entity
    pal = routes_stage02._svg_brand_palette("Unknown-Avenue-Typo")
    assert "SPATIALOPS" not in pal["label"]
    assert pal["label"] == "IT FIELD SERVICES"

    # push_two_tier must fail closed and make zero Qdrant/Gemini calls on unknown entity
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")
    qdrant_puts = []
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: qdrant_puts.append(c) or {"status": "ok"})
    res = integ.push_two_tier(
        {"matter_slug": "bad_01", "entity": "Unknown-Avenue-Typo", "qdrant_firewall": "ALLOWED"},
        [{"id": "d1", "text": "Sensitive white-label text"}],
        {"isolated": False},
    )
    assert res["status"] == "BLOCKED"
    assert res["mode"] == "blocked_unknown_entity"
    assert res["kb_collection"] is None
    assert res["shared_collection"] is None
    assert qdrant_puts == []
