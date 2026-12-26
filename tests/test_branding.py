import json
import sys
from pathlib import Path

import pytest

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
    root_arg = cmd[3]
    assert root_arg not in ("/", "\\")
    assert not branding._is_filesystem_root(root_arg)
    assert Path(root_arg).resolve() == REPO_ROOT.resolve()
    ts_idx = cmd.index("--creation-timestamp")
    assert cmd[ts_idx + 1] == "0"
    joined = " ".join(cmd)
    assert "brand_entity=defiant_fungi" in joined
    assert "brand_rule=#C99A3B" in joined
    assert "brand_font_heading=UnifrakturCook" in joined
    assert "brand_font_caption=Lora" in joined
    assert "/usr/share/nginx/html" not in joined
    assert "brand_logo=/stitch_spatialops_flightdeck_dashboard/assets/brand/defiant-fungi-logo.png" in joined
    assert branding.typst_template_import_path() == "/templates/brand_theme.typ"


def test_all_brand_json_files_match_canonical_schema_with_zero_dropped_keys() -> None:
    brands_dir = REPO_ROOT / "backend" / "brands"
    schema_path = brands_dir / "brand.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema["additionalProperties"] is False
    required_keys = set(schema["required"])
    assert required_keys == set(schema["properties"].keys())

    brand_files = sorted(
        p for p in brands_dir.glob("*.json") if p.name != "brand.schema.json"
    )
    assert [p.stem for p in brand_files] == [
        "defiant_fungi",
        "it_whitelabel",
        "slcreations",
        "spatialops",
    ]

    expected_input_names = {
        "brand_entity",
        "brand_name",
        "brand_tagline",
        "brand_issuer",
        "brand_logo",
        "brand_primary",
        "brand_bg",
        "brand_accent",
        "brand_panel",
        "brand_masthead_text",
        "brand_rule",
        "brand_muted",
        "brand_text",
        "brand_font_heading",
        "brand_font_body",
        "brand_font_mono",
        "brand_font_caption",
    }

    for brand_file in brand_files:
        raw = json.loads(brand_file.read_text(encoding="utf-8"))
        assert set(raw.keys()) == required_keys
        loaded = branding.load_brand(brand_file.stem)
        assert set(loaded.keys()) == set(raw.keys())

        args = branding.typst_brand_args(brand_file.stem)
        input_names = {
            args[i + 1].split("=", 1)[0]
            for i in range(0, len(args), 2)
            if args[i] == "--input"
        }
        assert input_names == expected_input_names


def test_load_brand_rejects_unknown_keys_via_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = json.loads(
        (REPO_ROOT / "backend" / "brands" / "spatialops.json").read_text(encoding="utf-8")
    )
    base["highlight"] = "#C99A3B"
    (tmp_path / "spatialops.json").write_text(json.dumps(base), encoding="utf-8")
    monkeypatch.setattr(branding, "_BRANDS_DIR", str(tmp_path))

    with pytest.raises(ValueError, match="Unknown brand config key"):
        branding.load_brand("spatialops")


def test_load_brand_rejects_missing_required_keys_via_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = json.loads(
        (REPO_ROOT / "backend" / "brands" / "spatialops.json").read_text(encoding="utf-8")
    )
    del base["font_caption"]
    (tmp_path / "spatialops.json").write_text(json.dumps(base), encoding="utf-8")
    monkeypatch.setattr(branding, "_BRANDS_DIR", str(tmp_path))

    with pytest.raises(ValueError, match="Missing required brand config key"):
        branding.load_brand("spatialops")


@pytest.mark.parametrize(
    "bad_hex",
    ["00F2FF", "#FFF", "#GGGGGG", "#00F2FF00", "#00F2FF\n", ""],
)
def test_load_brand_rejects_invalid_hex_color_via_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_hex: str
) -> None:
    base = json.loads(
        (REPO_ROOT / "backend" / "brands" / "spatialops.json").read_text(encoding="utf-8")
    )
    base["primary"] = bad_hex
    (tmp_path / "spatialops.json").write_text(json.dumps(base), encoding="utf-8")
    monkeypatch.setattr(branding, "_BRANDS_DIR", str(tmp_path))

    with pytest.raises(ValueError, match="Invalid value for brand config key 'primary'"):
        branding.load_brand("spatialops")


def test_brand_font_caption_forwarded_and_wired_in_theme() -> None:
    df_args = branding.typst_brand_args("Defiant Fungi")
    assert "brand_font_caption=Lora" in df_args

    for entity in ("SpatialOps", "SLCreations", "FieldIT"):
        args = branding.typst_brand_args(entity)
        assert "brand_font_caption=Inter" in args

    theme_src = (REPO_ROOT / "templates" / "brand_theme.typ").read_text(encoding="utf-8")
    assert 'sys.inputs.at("brand_font_caption"' in theme_src
    assert "#let caption_stack =" in theme_src
    assert "font: caption_stack" in theme_src


def test_stage02c_svg_preview_uses_brand_bg_not_hardcoded_obsidian() -> None:
    route_src = (REPO_ROOT / "backend" / "routes_stage02c_04.py").read_text(encoding="utf-8")
    assert "#0B0A10" not in route_src
    assert "fill: brand_bg" in route_src


def test_fieldit_docs_match_it_whitelabel_mapping() -> None:
    theming_doc = (REPO_ROOT / "docs" / "BRAND_THEMING_TYPST.md").read_text(encoding="utf-8")
    handoff_doc = (REPO_ROOT / "docs" / "SESSION_HANDOFF.md").read_text(encoding="utf-8")

    assert "`FieldIT` → `spatialops`" not in theming_doc
    assert "`FieldIT` / `FieldIT-WhiteLabel`" in theming_doc
    assert "it_whitelabel" in theming_doc

    assert "`FieldIT` defaults to `spatialops`" not in handoff_doc
    assert "`FieldIT` and `FieldIT-WhiteLabel`" in handoff_doc
    assert "it_whitelabel" in handoff_doc


def test_typst_compile_cmd_passes_explicit_creation_timestamp() -> None:
    cmd = branding.typst_compile_cmd(
        str(REPO_ROOT / "data" / "test.typ"),
        str(REPO_ROOT / "data" / "test.pdf"),
        "SpatialOps",
        creation_timestamp=1797379200,
    )
    ts_idx = cmd.index("--creation-timestamp")
    assert cmd[ts_idx + 1] == "1797379200"


def test_resolve_build_timestamp_iso_override_and_fallback(caplog) -> None:
    import logging

    # Standard ISO-8601 UTC string from matters.created_at
    iso_str, epoch = branding.resolve_build_timestamp("2026-12-16T00:00:00Z")
    assert iso_str == "2026-12-16T00:00:00Z"
    assert epoch == 1797379200

    # Explicit request override takes precedence over created_at
    iso_str, epoch = branding.resolve_build_timestamp(
        "2026-12-16T00:00:00Z", override="2026-01-02T03:04:05+00:00"
    )
    assert iso_str == "2026-01-02T03:04:05Z"
    assert epoch == 1767323045

    # Explicit integer epoch override (including 0) works cleanly
    iso_str, epoch = branding.resolve_build_timestamp("2026-12-16T00:00:00Z", override=0)
    assert iso_str == "1970-01-01T00:00:00Z"
    assert epoch == 0

    # Missing or malformed created_at falls back to epoch 0 with a warning
    with caplog.at_level(logging.WARNING, logger="backend.branding"):
        iso_missing, epoch_missing = branding.resolve_build_timestamp(None)
        iso_bad, epoch_bad = branding.resolve_build_timestamp("not-a-timestamp")
    assert (iso_missing, epoch_missing) == ("1970-01-01T00:00:00Z", 0)
    assert (iso_bad, epoch_bad) == ("1970-01-01T00:00:00Z", 0)
    assert len(caplog.records) >= 2


def test_to_typst_root_path_rejects_paths_outside_root(tmp_path: Path) -> None:
    scoped_root = tmp_path / "project"
    scoped_root.mkdir()
    inside = scoped_root / "templates" / "brand_theme.typ"
    inside.parent.mkdir(parents=True)
    inside.write_text("// theme\n", encoding="utf-8")

    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n", encoding="utf-8")

    assert branding._to_typst_root_path(str(inside), root=str(scoped_root)) == "/templates/brand_theme.typ"

    with pytest.raises(ValueError, match="outside scoped Typst root"):
        branding._to_typst_root_path(str(outside), root=str(scoped_root))

    with pytest.raises(ValueError, match="outside scoped Typst root"):
        branding._to_typst_root_path(str(scoped_root / ".." / "secret.txt"), root=str(scoped_root))

    with pytest.raises(ValueError, match="outside scoped Typst root"):
        branding._to_typst_root_path("/etc/passwd", root=str(scoped_root))

    escape_link = scoped_root / "templates" / "escape.typ"
    escape_link.symlink_to(outside)
    with pytest.raises(ValueError, match="outside scoped Typst root"):
        branding._to_typst_root_path(str(escape_link), root=str(scoped_root))


def test_typst_root_dir_rejects_filesystem_root_and_external_typ_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="filesystem root"):
        branding._typst_root_dir(root_override="/")

    outside_typ = tmp_path / "outside.typ"
    outside_typ.write_text("= Outside\n", encoding="utf-8")
    with pytest.raises(ValueError, match="outside scoped Typst root"):
        branding._typst_root_dir(str(outside_typ))


def test_resolve_logo_path_stays_within_project_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside_logo = tmp_path / "outside-logo.png"
    outside_logo.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert branding._resolve_logo_path(str(outside_logo)) == ""

    fake_root = tmp_path / "app"
    colocated_logo = fake_root / "templates" / "assets" / "brand" / "spatialops-compass-emblem.png"
    colocated_logo.parent.mkdir(parents=True)
    colocated_logo.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(branding, "_PROJECT_ROOT", str(fake_root))

    resolved = branding._resolve_logo_path("templates/assets/brand/spatialops-compass-emblem.png")
    assert Path(resolved).resolve() == colocated_logo.resolve()


def test_prepare_typst_compile_stages_external_data_dir_without_root_slash(tmp_path: Path) -> None:
    ext_data = tmp_path / "external_data"
    ext_data.mkdir()
    typ_file = ext_data / "MAT-20261226-001_Deliverable_v1.1.typ"
    pdf_file = ext_data / "MAT-20261226-001_Deliverable_v1.1.pdf"
    svg_file = ext_data / "MAT-20261226-001_LaserLayout_v1.1.svg"
    typ_file.write_text('#import "/templates/brand_theme.typ": *\n= Test\n', encoding="utf-8")
    svg_file.write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>\n", encoding="utf-8")

    with branding.prepare_typst_compile(
        str(typ_file),
        str(pdf_file),
        "SpatialOps",
        creation_timestamp=1797379200,
        assets={"/assets/MAT-20261226-001_LaserLayout_v1.1.svg": str(svg_file)},
    ) as cmd:
        assert cmd[:3] == ["typst", "compile", "--root"]
        stage_root = Path(cmd[3])
        assert str(stage_root) not in ("/", "\\")
        assert not branding._is_filesystem_root(str(stage_root))
        assert stage_root.is_dir()
        assert (stage_root / "templates" / "brand_theme.typ").is_file()
        assert (stage_root / "templates" / "assets" / "brand" / "spatialops-compass-emblem.png").is_file()
        assert (stage_root / "assets" / "MAT-20261226-001_LaserLayout_v1.1.svg").is_file()
        assert (stage_root / typ_file.name).is_file()
        assert "brand_logo=/templates/assets/brand/spatialops-compass-emblem.png" in cmd
        assert Path(cmd[-2]).resolve() == (stage_root / typ_file.name).resolve()
        assert Path(cmd[-1]).resolve() == pdf_file.resolve()

    # Ephemeral staging directory is cleaned up after compile exits
    assert not stage_root.exists()


def test_dockerfile_and_brand_configs_colocate_logos_under_project_root() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY stitch_spatialops_flightdeck_dashboard/assets/brand/ /app/templates/assets/brand/" in dockerfile

    for stem in ("spatialops", "slcreations", "defiant_fungi"):
        raw = json.loads((REPO_ROOT / "backend" / "brands" / f"{stem}.json").read_text(encoding="utf-8"))
        assert raw["logo_path"].startswith("templates/assets/brand/")
        assert "/usr/share/nginx/html" not in raw["logo_path"]

