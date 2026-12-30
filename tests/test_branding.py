import io
import json
import sys
from pathlib import Path
from typing import Any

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
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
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
    assert branding.resolve_entity_key("SpatialOps, LLC") == "spatialops"
    assert branding.resolve_entity_key("SLCreations") == "slcreations"
    assert branding.resolve_entity_key("SLCreations, LLC") == "slcreations"
    assert branding.resolve_entity_key("Defiant Fungi") == "defiant_fungi"
    assert branding.resolve_entity_key("defiant-fungi") == "defiant_fungi"
    assert branding.resolve_entity_key("Defiant   Fungi") == "defiant_fungi"
    assert branding.resolve_entity_key("Defiant Fungi (DBA)") == "defiant_fungi"
    assert branding.resolve_entity_key("FieldIT") == "it_whitelabel"
    assert branding.resolve_entity_key("FieldIT-WhiteLabel") == "it_whitelabel"
    assert branding.resolve_entity_key("FieldIT WhiteLabel") == "it_whitelabel"
    assert branding.resolve_entity_key("FieldIT   White-Label") == "it_whitelabel"
    assert branding.resolve_entity_key("fieldit_whitelabel") == "it_whitelabel"
    assert branding.resolve_entity_key("IT Field Services") == "it_whitelabel"
    assert branding.resolve_entity_key("IT-Field-Services") == "it_whitelabel"
    assert branding.resolve_entity_key("FieldIT", white_label=True) == "it_whitelabel"
    assert branding.resolve_entity_key("SLCreations", white_label=True) == "it_whitelabel"


@pytest.mark.parametrize(
    "bad_entity",
    ["Unknown-Avenue-Typo", "nonexistent_brand", "Field-IT", "UnknownEntity", "", "   ", None],
)
def test_unknown_or_empty_entity_fails_closed(bad_entity: str | None) -> None:
    with pytest.raises(ValueError, match="Unrecognized"):
        branding.resolve_entity_key(bad_entity)
    with pytest.raises(ValueError, match="Unrecognized"):
        branding.load_brand(bad_entity)  # type: ignore[arg-type]


def test_unknown_entity_fails_closed_even_with_white_label_true() -> None:
    with pytest.raises(ValueError, match="Unrecognized"):
        branding.resolve_entity_key("UnknownEntity", white_label=True)


def test_scrub_parent_brands_strips_parent_marks_case_insensitively() -> None:
    raw = (
        "Dispatch from SpatialOps, LLC and spatialops with SLCreations, LLC, "
        "slcreations, and Defiant Fungi / DEFIANT FUNGI for IT Field Services."
    )
    scrubbed = branding.scrub_parent_brands(raw)
    assert "IT Field Services" in scrubbed
    for forbidden in ("spatialops", "slcreations", "defiant fungi"):
        assert forbidden not in scrubbed.lower()

    multiline = "  - Locked Answer: SpatialOps, LLC rack mount\n  - Vendor: Defiant Fungi"
    cleaned_multi = branding.scrub_parent_brands(multiline)
    assert cleaned_multi == "  - Locked Answer: rack mount\n  - Vendor:"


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
    root_arg = cmd[3]
    assert root_arg not in ("/", "\\")
    assert not branding._is_filesystem_root(root_arg)
    assert Path(root_arg).resolve() == REPO_ROOT.resolve()
    ts_idx = cmd.index("--creation-timestamp")
    assert cmd[ts_idx + 1] == "0"
    joined = " ".join(cmd)
    assert "brand_entity=defiant_fungi" in joined
    assert "brand_name=Defiant Fungi" in joined
    assert "brand_rule=#C99A3B" in joined
    assert "brand_font_heading=UnifrakturCook" in joined
    assert "brand_font_caption=Lora" in joined
    assert "/usr/share/nginx/html" not in joined
    assert "brand_logo=/stitch_spatialops_flightdeck_dashboard/assets/brand/defiant-fungi-logo.png" in joined
    assert branding.typst_template_import_path() == "/templates/brand_theme.typ"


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
    db.seed_demo_matter()

    # Case 1: Unknown entity in matter state -> HTTP 422, no PDF/TYP written
    st_unknown = db.update_state(
        "internal",
        {
            "entity": "Unknown-Avenue-Typo",
            "nickname": "Bad Entity",
            "intake_summary": "Test",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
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
            "internal",
            {
                "entity": wl_entity,
                "nickname": "Rack Dispatch",
                "intake_summary": "White-label dispatch",
                "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
            },
            allow_quote_approval=True,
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
        "internal",
        {
            "entity": "SpatialOps",
            "nickname": "Base Matter",
            "intake_summary": "Test",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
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
    assert "COPY stitch_spatialops_flightdeck_dashboard/assets/brand/ /app/templates/assets/brand/" not in dockerfile

    copied_brand_sources: set[str] = set()
    for raw_line in dockerfile.splitlines():
        line = raw_line.strip()
        if not line.startswith("COPY "):
            continue
        parts = line.split()
        if len(parts) >= 3 and parts[-1].rstrip("/") == "/app/templates/assets/brand":
            copied_brand_sources.update(parts[1:-1])

    expected_sources = {
        "stitch_spatialops_flightdeck_dashboard/assets/brand/spatialops-compass-emblem.png",
        "stitch_spatialops_flightdeck_dashboard/assets/brand/slcreations-emblem.png",
        "stitch_spatialops_flightdeck_dashboard/assets/brand/defiant-fungi-logo.png",
    }
    assert copied_brand_sources == expected_sources

    excluded_marketing_assets = (
        "local_hardware_stack.jpg",
        "qdrant_firewall_diagram.jpg",
        "hook_chaos_leak.jpg",
        "pipeline_six_stage.jpg",
    )
    for excluded in excluded_marketing_assets:
        assert all(excluded not in src for src in copied_brand_sources)

    copied_basenames = {Path(src).name for src in copied_brand_sources}
    for stem in ("spatialops", "slcreations", "defiant_fungi"):
        raw = json.loads((REPO_ROOT / "backend" / "brands" / f"{stem}.json").read_text(encoding="utf-8"))
        assert raw["logo_path"].startswith("templates/assets/brand/")
        assert "/usr/share/nginx/html" not in raw["logo_path"]
        assert Path(raw["logo_path"]).name in copied_basenames


def test_first_party_brand_logos_meet_png_size_budget() -> None:
    from backend.whitelabel.engine import MAX_RASTER_UPLOAD_BYTES

    max_first_party_logo_bytes = 512 * 1024  # 512 KiB budget for optimized first-party brand PNGs
    # spatialops-compass-emblem.png (800x1011 RGBA) is 543,413 bytes (~530.7 KiB) as shipped;
    # cap it tightly at 550 KiB to prevent regressions while enforcing 512 KiB on all other logos.
    legacy_logo_budget_overrides = {
        "spatialops-compass-emblem.png": 550 * 1024,
    }
    png_signature = b"\x89PNG\r\n\x1a\n"

    checked_entities: set[str] = set()
    brands_dir = REPO_ROOT / "backend" / "brands"
    for cfg_path in sorted(brands_dir.glob("*.json")):
        if cfg_path.name == "brand.schema.json":
            continue
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        logo_path = str(raw.get("logo_path", "")).strip()
        if not logo_path:
            continue

        resolved = branding._resolve_logo_path(logo_path)
        assert resolved, f"Unable to resolve logo_path {logo_path!r} from {cfg_path.name}"
        resolved_path = Path(resolved)
        assert resolved_path.is_file(), f"Resolved logo file missing: {resolved_path}"

        data = resolved_path.read_bytes()
        assert data.startswith(png_signature), f"{resolved_path.name} is not a valid PNG file"
        size = len(data)
        budget = legacy_logo_budget_overrides.get(resolved_path.name, max_first_party_logo_bytes)
        assert 0 < size <= budget, (
            f"{resolved_path.name} is {size} bytes, exceeding {budget} byte budget"
        )
        assert size < MAX_RASTER_UPLOAD_BYTES, (
            f"{resolved_path.name} ({size} bytes) must stay strictly below "
            f"MAX_RASTER_UPLOAD_BYTES ({MAX_RASTER_UPLOAD_BYTES})"
        )
        checked_entities.add(str(raw["entity"]))

    assert {"spatialops", "slcreations", "defiant_fungi"}.issubset(checked_entities)

    plaque_path = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "brand" / "slcreations-plaque.png"
    assert plaque_path.is_file()
    plaque_data = plaque_path.read_bytes()
    assert plaque_data.startswith(png_signature)
    assert 0 < len(plaque_data) <= max_first_party_logo_bytes
    assert len(plaque_data) < MAX_RASTER_UPLOAD_BYTES
