#!/usr/bin/env python3
"""Manifest-gated OpenSCAD archetype router (zero silent fallback, strict schema validation)."""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(_SCRIPT_DIR))
TEMPLATES_DIR = os.path.join(_PROJECT_ROOT, "cad", "templates")
REGISTRY_PATH = os.path.join(TEMPLATES_DIR, "registry.json")

ARCHETYPES: Dict[str, tuple[str, ...]] = {
    "angled_console": ("console", "soac", "trapezoid", "wedge", "sloped", "kiosk", "desk"),
    "l_bracket": ("bracket", "l-bracket", "mount", "flange", "clamp", "wall mount"),
    "bas_relief_frame": ("relief", "bas-relief", "frame", "bezel", "shadowbox", "border"),
    "vertical_stand": ("tree", "jewelry", "stand", "hub", "tower", "rack", "display"),
    "flat_panel": ("panel", "plate", "faceplate", "laser", "sign", "plaque", "cutout"),
    "enclosure_box": ("enclosure", "box", "case", "housing", "chassis"),
}


def load_registry() -> Dict[str, Any]:
    with open(REGISTRY_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def load_schema(archetype_id: str) -> Dict[str, Any]:
    reg = load_registry()["archetypes"]
    if archetype_id not in reg:
        raise ValueError(f"Unknown cad_archetype '{archetype_id}'")
    schema_path = os.path.join(TEMPLATES_DIR, reg[archetype_id]["schema"])
    with open(schema_path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def list_archetypes_for_entity(entity: str) -> List[str]:
    ent = str(entity or "").strip().lower()
    reg = load_registry()["archetypes"]
    return [aid for aid, meta in reg.items() if ent in meta.get("entity_tags", [])]


def select_template(brief: str, entity: Optional[str] = None) -> Optional[str]:
    """Pick the closest entity-allowed parametric .scad archetype from project brief text.
    Returns None if no keyword matches (no silent fallback to enclosure_box).
    """
    text = str(brief or "").lower()
    allowed = set(list_archetypes_for_entity(entity)) if entity else None
    for name, keywords in ARCHETYPES.items():
        if allowed is not None and name not in allowed:
            continue
        if any(k in text for k in keywords):
            return name
    return None


def parse_scad_archetype(scad_text: str, max_chars: int = 16384) -> Optional[str]:
    """Extract normalized archetype ID from a `// Archetype: <id>` header line."""
    header_region = str(scad_text or "")[:max_chars]
    match = re.search(
        r"^\s*//\s*Archetype:\s*([A-Za-z0-9_.-]+)",
        header_region,
        flags=re.MULTILINE | re.IGNORECASE,
    )
    if not match:
        return None
    return match.group(1).strip().lower()


def validate_and_resolve(
    archetype_id: str,
    entity: str,
    params: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Strict 3-step router gate:
    1) Require explicit archetype_id (no silent fallback to enclosure_box).
    2) Match entity_tags against active brand avenue.
    3) Reject unknown keys or out-of-bounds parameter values against schema.json.
    """
    aid = str(archetype_id or "").strip()
    if not aid:
        raise ValueError("Missing explicit cad_archetype lock (use 'none' for doc/laser-only runs)")
    if aid == "none":
        return {"id": "none", "entity": entity, "params": {}, "template_path": ""}

    schema = load_schema(aid)
    ent = str(entity or "").strip().lower()
    allowed_entities = [e.lower() for e in schema.get("entity_tags", [])]
    if ent not in allowed_entities:
        raise ValueError(
            f"Archetype '{aid}' not allowed for entity '{entity}' (allowed: {allowed_entities})"
        )

    bounds = schema.get("bounds", {})
    clean_params: Dict[str, float] = {}
    for k, v in (params or {}).items():
        if k not in bounds:
            raise ValueError(f"Unknown parameter '{k}' for archetype '{aid}'")
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"Parameter '{k}' must be numeric, got {type(v).__name__}")
        lo, hi = bounds[k]
        if v < lo or v > hi:
            raise ValueError(f"Parameter '{k}={v}' out of bounds [{lo}, {hi}] for '{aid}'")
        clean_params[k] = float(v)

    reg = load_registry()["archetypes"]
    return {
        "id": aid,
        "entity": ent,
        "params": clean_params,
        "template_path": os.path.join(TEMPLATES_DIR, reg[aid]["template"]),
        "output_types": schema.get("output_types", []),
    }


def render_sandboxed_scad(
    archetype_id: str,
    entity: str,
    params: Dict[str, Any] | None,
    job_dir: str,
    header_comment: str = "",
) -> str:
    """Validate strictly and write a sandboxed per-job .scad file with zero cross-run leakage."""
    resolved = validate_and_resolve(archetype_id, entity, params)
    if resolved["id"] == "none":
        raise ValueError("Cannot render OpenSCAD for cad_archetype='none'")
    with open(resolved["template_path"], "r", encoding="utf-8") as fh:
        src = fh.read()
    lines: List[str] = []
    if header_comment:
        lines.append(f"// {header_comment}")
    for k, v in resolved["params"].items():
        lines.append(f"{k} = {v};")
    os.makedirs(job_dir, exist_ok=True)
    out_path = os.path.join(job_dir, f"{resolved['id']}.scad")
    with open(out_path, "w", encoding="utf-8") as out:
        out.write(("\n".join(lines) + "\n\n" + src) if lines else src)
    return out_path


def openscad_d_flags(params: Dict[str, float] | None = None) -> List[str]:
    """Build safe OpenSCAD `-D key=val` flags for headless validation/rendering."""
    flags: List[str] = []
    for k, v in (params or {}).items():
        if k.startswith(("dim_", "tol_", "hole_", "mount_")) and isinstance(v, (int, float)):
            flags.extend(["-D", f"{k}={v}"])
    return flags
