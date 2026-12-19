import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import cad_router  # noqa: E402


def test_all_six_archetype_templates_exist() -> None:
    for name in cad_router.ARCHETYPES:
        p = REPO_ROOT / "cad" / "templates" / f"{name}.scad"
        assert p.is_file(), f"missing {p}"
        txt = p.read_text(encoding="utf-8")
        assert "dim_" in txt
        assert "tol_fit" in txt


def test_select_template_matches_brief_keywords() -> None:
    assert cad_router.select_template("SOAC angled console") == "angled_console"
    assert cad_router.select_template("wall mount L-bracket") == "l_bracket"
    assert cad_router.select_template("laser cut front panel") == "flat_panel"
    assert cad_router.select_template("walnut jewelry tree stand") == "vertical_stand"
    assert cad_router.select_template("bas-relief plaque frame") == "bas_relief_frame"
    assert cad_router.select_template("aluminum electronics box") == "enclosure_box"


def test_render_template_and_d_flags() -> None:
    src = cad_router.render_template_scad("angled_console", {"dim_width": 210, "ignored": 99}, "test")
    assert "// test" in src
    assert "dim_width = 210;" in src
    assert "ignored" not in src
    assert cad_router.openscad_d_flags({"dim_width": 210, "bad": 1}) == ["-D", "dim_width=210"]
