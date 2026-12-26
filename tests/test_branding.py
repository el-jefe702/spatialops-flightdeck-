import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import branding  # noqa: E402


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
    assert branding.resolve_entity_key("FieldIT", white_label=True) == "it_whitelabel"
    assert branding.resolve_entity_key("nonexistent_brand") == "spatialops"


def test_unknown_entity_falls_back_to_spatialops() -> None:
    cfg = branding.load_brand("nonexistent_brand")
    assert cfg["entity"] == "spatialops"
    assert cfg["display_name"] == "SpatialOps, LLC"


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
    ts_idx = cmd.index("--creation-timestamp")
    assert cmd[ts_idx + 1] == "0"
    joined = " ".join(cmd)
    assert "brand_entity=defiant_fungi" in joined
    assert "brand_rule=#C99A3B" in joined
    assert "brand_font_heading=UnifrakturCook" in joined


def test_typst_compile_cmd_always_sets_epoch_zero_creation_timestamp() -> None:
    for entity in ("SpatialOps", "SLCreations", "Defiant Fungi", "FieldIT", "FieldIT-WhiteLabel"):
        cmd = branding.typst_compile_cmd(
            str(REPO_ROOT / "data" / "doc.typ"),
            str(REPO_ROOT / "data" / "doc.pdf"),
            entity,
            white_label=(entity == "FieldIT-WhiteLabel"),
        )
        assert "--creation-timestamp" in cmd
        ts_idx = cmd.index("--creation-timestamp")
        assert cmd[ts_idx + 1] == "0"
