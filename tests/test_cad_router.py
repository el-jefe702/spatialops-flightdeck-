import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import cad_router  # noqa: E402


def test_registry_and_per_archetype_folders_exist() -> None:
    templates_dir = REPO_ROOT / "cad" / "templates"
    assert sorted(p.name for p in templates_dir.glob("*.scad")) == []
    reg = cad_router.load_registry()["archetypes"]
    for name in cad_router.ARCHETYPES:
        assert name in reg
        folder = templates_dir / name
        assert (folder / "template.scad").is_file()
        assert (folder / "schema.json").is_file()


def test_entity_filtering_prevents_cross_brand_bleed() -> None:
    assert "bas_relief_frame" in cad_router.list_archetypes_for_entity("slcreations")
    assert "bas_relief_frame" not in cad_router.list_archetypes_for_entity("spatialops")
    assert "angled_console" in cad_router.list_archetypes_for_entity("spatialops")
    assert "angled_console" not in cad_router.list_archetypes_for_entity("slcreations")
    assert "l_bracket" in cad_router.list_archetypes_for_entity("defiant_fungi")


def test_validate_and_resolve_enforces_strict_gate() -> None:
    with pytest.raises(ValueError, match="Missing explicit cad_archetype"):
        cad_router.validate_and_resolve("", "spatialops", {})

    with pytest.raises(ValueError, match="not allowed for entity"):
        cad_router.validate_and_resolve("bas_relief_frame", "spatialops", {})

    with pytest.raises(ValueError, match="Unknown parameter"):
        cad_router.validate_and_resolve("angled_console", "spatialops", {"evil_key": 1})

    with pytest.raises(ValueError, match="out of bounds"):
        cad_router.validate_and_resolve("angled_console", "spatialops", {"dim_width": 9999})

    none_res = cad_router.validate_and_resolve("none", "spatialops", {})
    assert none_res["id"] == "none"


def test_render_sandboxed_scad_writes_isolated_job_file(tmp_path: Path) -> None:
    out = cad_router.render_sandboxed_scad(
        "angled_console",
        "spatialops",
        {"dim_width": 210, "tol_fit": 0.2},
        str(tmp_path / "job_01"),
        "SOAC test",
    )
    txt = Path(out).read_text(encoding="utf-8")
    assert "// SOAC test" in txt
    assert "dim_width = 210.0;" in txt
    assert "tol_fit = 0.2;" in txt
    assert cad_router.parse_scad_archetype(txt) == "angled_console"


def test_select_template_has_no_silent_enclosure_fallback_and_filters_entity() -> None:
    assert cad_router.select_template("custom balsa mustang aircraft") is None
    assert cad_router.select_template("sloped telemetry console", entity="spatialops") == "angled_console"
    assert cad_router.select_template("sloped telemetry console", entity="slcreations") is None
    assert cad_router.select_template("walnut jewelry tree stand", entity="slcreations") == "vertical_stand"
    assert cad_router.select_template("walnut jewelry tree stand", entity="it_whitelabel") is None


def test_parse_scad_archetype_handles_prepended_comments_and_params() -> None:
    scad = (
        "// Revision: v1.2 (from v1.1)\n"
        "// Feedback: thicker walls\n"
        + "".join(f"param_{i} = {i}.0;\n" for i in range(40))
        + "\n// Archetype: enclosure_box | Z-up | zero external deps\n"
        + "cube([10, 10, 10]);\n"
    )
    assert cad_router.parse_scad_archetype(scad) == "enclosure_box"
    assert cad_router.parse_scad_archetype("// no archetype header\ncube([1,1,1]);\n") is None

