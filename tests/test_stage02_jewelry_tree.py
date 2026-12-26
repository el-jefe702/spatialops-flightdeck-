"""Unit tests for Stage 02 jewelry tree OpenSCAD and SVG generation helpers and routes."""
from __future__ import annotations

import io
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import branding  # noqa: E402
import db  # noqa: E402
from backend import routes_stage02  # noqa: E402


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

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()
    return data_dir


def test_build_jewelry_tree_scad_options_and_guards() -> None:
    scad = routes_stage02._build_jewelry_tree_scad(
        header_lines=["SLCreations — Test Jewelry Tree", "Matter: MAT-001"],
        stock_mm=4.5,
        total_height=275,
        base_diameter=148,
        branch_tiers=5,
        enable_secondary_forks=True,
        include_earring_holes=True,
        include_2d_base_cutout=True,
    )
    assert "// SLCreations — Test Jewelry Tree" in scad
    assert "// Matter: MAT-001" in scad
    assert "stock_thickness_mm = 4.5;" in scad
    assert "total_height_mm = 275;" in scad
    assert "base_diameter_mm = 148;" in scad
    assert "branch_tiers = 5;" in scad
    assert "enable_secondary_forks = true;" in scad
    assert "module ring_dish_base()" in scad
    assert "module trunk_half_2d(upper_slot = false)" in scad
    assert "max(1, branch_tiers - 1)" in scad
    assert "circle(d = earring_hole_d_mm);" in scad
    assert "translate([360, 0]) projection() ring_dish_base();" in scad

    minimal = routes_stage02._build_jewelry_tree_scad(
        header_lines=["Minimal"],
        branch_tiers=1,
        enable_secondary_forks=False,
        include_earring_holes=False,
        include_2d_base_cutout=False,
    )
    assert "branch_tiers = 1;" in minimal
    assert "enable_secondary_forks = false;" in minimal
    assert "circle(d = earring_hole_d_mm);" not in minimal
    assert "projection() ring_dish_base()" not in minimal


def test_build_tree_svg_paths_handles_single_tier_and_forks() -> None:
    single = routes_stage02._build_tree_svg_paths(
        branch_tiers=1,
        sub_forks=False,
        stroke_col="#D4AF37",
        slot_col="#F5F5F5",
        slot_y1=0,
        slot_y2=-115,
    )
    assert 'stroke-width="6.5"' in single
    assert 'stroke-width="3.6"' not in single
    assert '<line x1="0" y1="0" x2="0" y2="-115"' in single

    forked = routes_stage02._build_tree_svg_paths(
        branch_tiers=5,
        sub_forks=True,
        stroke_col="#D4AF37",
        slot_col="#F5F5F5",
        slot_y1=-115,
        slot_y2=-230,
    )
    assert 'stroke-width="3.6"' in forked
    assert 'stroke-width="3.2"' in forked
    assert '<line x1="0" y1="-115" x2="0" y2="-230"' in forked


def test_build_jewelry_tree_svg_escapes_and_renders_valid_xml() -> None:
    pal = routes_stage02._svg_brand_palette("SLCreations")
    svg = routes_stage02._build_jewelry_tree_svg(
        pal,
        aria_label='Walnut "Tree" <script>',
        header_text='SLCREATIONS // MAT-1 — <tag>&"quote"',
        branch_tiers=5,
        sub_forks=True,
        base_diameter=148,
        feedback_text='Make it taller & "wider" <img src=x>',
        height=350,
    )
    assert "<script>" not in svg
    assert "<img" not in svg
    assert "FEEDBACK:" in svg
    assert "PANEL A · LOWER SLOT" in svg
    assert "PANEL B · UPPER SLOT" in svg
    assert "BASE DISH · 148mm Ø" in svg
    root = ET.fromstring(svg)
    assert root.attrib["viewBox"] == "0 0 640 350"
    assert not any(el.tag.lower().endswith("script") for el in root.iter())


def test_stage02_generate_and_revise_jewelry_tree_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    state = db.update_state(
        "internal",
        {
            "entity": "SLCreations",
            "nickname": "Walnut Jewelry Tree",
            "intake_summary": "Laser-cut walnut jewelry tree stand with ring dish",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    mid = state["matter_id"]

    # 1. Initial generation
    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "cad"})
    assert h_gen.status_code == 200
    assert h_gen.json_body["cad_archetype"] == "vertical_stand"
    svg_files = [f for f in h_gen.json_body["generated"] if f.endswith(".svg")]
    assert len(svg_files) == 1
    gen_svg = (data_dir / "tenants" / "internal" / mid / svg_files[0]).read_text(encoding="utf-8")
    slc_brand = branding.load_brand("SLCreations")
    assert slc_brand["background"] in gen_svg
    assert slc_brand["display_name"].upper() in gen_svg
    assert "PANEL A · LOWER SLOT" in gen_svg
    assert "PANEL B · UPPER SLOT" in gen_svg
    assert "BASE DISH · 130mm Ø" in gen_svg
    assert 'viewBox="0 0 640 340"' in gen_svg
    ET.fromstring(gen_svg)

    # 2. Revision with feedback keywords (branchier, taller, wider, thicker)
    h_rev = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(
        h_rev,
        "/api/stage02/revise",
        {
            "matter_id": mid,
            "feedback": "Make the tree branchier with secondary forks, taller crown, wider base, and thicker stock",
        },
    )
    assert h_rev.status_code == 200
    assert h_rev.json_body["preserved_geometry"] is False
    assert h_rev.json_body["params"] == {
        "branch_tiers": 5,
        "secondary_forks": True,
        "total_height_mm": 275,
        "base_diameter_mm": 148,
        "stock_thickness_mm": 4.5,
    }
    rev_scad_name = [f for f in h_rev.json_body["generated"] if f.endswith(".scad")][0]
    rev_svg_name = [f for f in h_rev.json_body["generated"] if f.endswith(".svg")][0]
    rev_scad = (data_dir / "tenants" / "internal" / mid / rev_scad_name).read_text(encoding="utf-8")
    rev_svg = (data_dir / "tenants" / "internal" / mid / rev_svg_name).read_text(encoding="utf-8")

    assert "module ring_dish_base()" in rev_scad
    assert "module trunk_half_2d(upper_slot = false)" in rev_scad
    assert "branch_tiers = 5;" in rev_scad
    assert "enable_secondary_forks = true;" in rev_scad
    assert "total_height_mm = 275;" in rev_scad
    assert "base_diameter_mm = 148;" in rev_scad
    assert "stock_thickness_mm = 4.5;" in rev_scad

    assert 'viewBox="0 0 640 350"' in rev_svg
    assert "5 TIERS + FORKS" in rev_svg
    assert "BASE DISH · 148mm Ø" in rev_svg
    assert slc_brand["display_name"].upper() in rev_svg
    ET.fromstring(rev_svg)

    # 3. Subsequent revision with neutral feedback keeps baseline dimensions
    h_rev2 = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(
        h_rev2,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": "Polish the finish notes & verify kerf"},
    )
    assert h_rev2.status_code == 200
    assert h_rev2.json_body["params"] == {
        "branch_tiers": 3,
        "secondary_forks": False,
        "total_height_mm": 240,
        "base_diameter_mm": 130,
        "stock_thickness_mm": 3.175,
    }
    rev2_svg_name = [f for f in h_rev2.json_body["generated"] if f.endswith(".svg")][0]
    rev2_svg = (data_dir / "tenants" / "internal" / mid / rev2_svg_name).read_text(encoding="utf-8")
    assert "3 TIERS)" in rev2_svg
    assert "+ FORKS" not in rev2_svg
    assert "BASE DISH · 130mm Ø" in rev2_svg
    assert "Polish the finish notes &amp; verify kerf" in rev2_svg
    ET.fromstring(rev2_svg)
