#!/usr/bin/env python3
"""Deterministic OpenSCAD archetype selector & -D flag builder (zero external deps)."""
from __future__ import annotations

import os
from typing import Dict, List

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(_SCRIPT_DIR))
TEMPLATES_DIR = os.path.join(_PROJECT_ROOT, "cad", "templates")

ARCHETYPES: Dict[str, tuple[str, ...]] = {
    "angled_console": ("console", "soac", "trapezoid", "wedge", "sloped", "kiosk", "desk"),
    "l_bracket": ("bracket", "l-bracket", "mount", "flange", "clamp", "wall mount"),
    "bas_relief_frame": ("relief", "bas-relief", "frame", "bezel", "shadowbox", "border"),
    "vertical_stand": ("tree", "jewelry", "stand", "hub", "tower", "rack", "display"),
    "flat_panel": ("panel", "plate", "faceplate", "laser", "sign", "plaque", "cutout"),
    "enclosure_box": ("enclosure", "box", "case", "housing", "chassis"),
}


def select_template(brief: str) -> str:
    """Pick the closest parametric .scad archetype from project brief text."""
    text = str(brief or "").lower()
    for name, keywords in ARCHETYPES.items():
        if any(k in text for k in keywords):
            return name
    return "enclosure_box"


def render_template_scad(template: str, params: Dict[str, float] | None = None, header_comment: str = "") -> str:
    """Load an archetype .scad and prepend header + optional parameter overrides."""
    key = template if template in ARCHETYPES else "enclosure_box"
    path = os.path.join(TEMPLATES_DIR, f"{key}.scad")
    with open(path, "r", encoding="utf-8") as fh:
        src = fh.read()
    lines: List[str] = []
    if header_comment:
        lines.append(f"// {header_comment}")
    if params:
        for k, v in params.items():
            if k.startswith(("dim_", "tol_", "hole_", "mount_")) and isinstance(v, (int, float)):
                lines.append(f"{k} = {v};")
    if lines:
        return "\n".join(lines) + "\n\n" + src
    return src


def openscad_d_flags(params: Dict[str, float] | None = None) -> List[str]:
    """Build safe OpenSCAD `-D key=val` flags for headless validation/rendering."""
    flags: List[str] = []
    for k, v in (params or {}).items():
        if k.startswith(("dim_", "tol_", "hole_", "mount_")) and isinstance(v, (int, float)):
            flags.extend(["-D", f"{k}={v}"])
    return flags
