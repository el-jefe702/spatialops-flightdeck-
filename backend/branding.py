#!/usr/bin/env python3
"""
Per-avenue Typst branding loader for SpatialOps Flight Deck.
Maps entity keys and UI aliases (SpatialOps, SLCreations, Defiant Fungi, FieldIT,
FieldIT-WhiteLabel) to locked brand JSON specs and Typst CLI arguments.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(_SCRIPT_DIR))
_BRANDS_DIR = os.path.join(_SCRIPT_DIR, "brands")
_SCHEMA_PATH = os.path.join(_SCRIPT_DIR, "brands", "brand.schema.json")
_BRAND_SCHEMA_CACHE: Optional[Dict[str, Any]] = None
_ASSETS_BRAND_DIR = os.path.join(
    _PROJECT_ROOT, "stitch_spatialops_flightdeck_dashboard", "assets", "brand"
)
_TEMPLATES_DIR = os.path.join(_PROJECT_ROOT, "templates")

_ENTITY_ALIASES: Dict[str, str] = {
    "spatialops": "spatialops",
    "spatialops, llc": "spatialops",
    "fieldit": "it_whitelabel",
    "slcreations": "slcreations",
    "slcreations, llc": "slcreations",
    "defiant_fungi": "defiant_fungi",
    "defiant fungi": "defiant_fungi",
    "defiant-fungi": "defiant_fungi",
    "defiant fungi (dba)": "defiant_fungi",
    "it_whitelabel": "it_whitelabel",
    "fieldit-whitelabel": "it_whitelabel",
    "fieldit_whitelabel": "it_whitelabel",
    "fieldit (white-label)": "it_whitelabel",
    "whitelabel": "it_whitelabel",
    "white_label": "it_whitelabel",
}


def resolve_entity_key(entity: str, white_label: bool = False) -> str:
    """Normalize UI/API entity names to canonical brand config keys."""
    if white_label:
        return "it_whitelabel"
    raw = str(entity or "spatialops").strip().lower()
    return _ENTITY_ALIASES.get(raw, "spatialops")


def _to_typst_root_path(path: str) -> str:
    """Convert an absolute filesystem path into a Typst root-relative POSIX path."""
    if not path:
        return ""
    abs_path = os.path.abspath(path)
    _, tail = os.path.splitdrive(abs_path)
    return tail.replace("\\", "/") if tail.startswith(("\\", "/")) else "/" + tail.replace("\\", "/")


def _typst_root_dir(typ_path: str) -> str:
    """Return the Typst --root directory ('/' on POSIX, '<drive>\\' on Windows)."""
    if os.name == "nt":
        drive, _ = os.path.splitdrive(os.path.abspath(typ_path))
        if drive:
            return drive + os.sep
    return "/"


def _resolve_logo_path(configured_logo: str) -> str:
    """Resolve logo path in container or local repo checkout; return '' if absent."""
    logo = str(configured_logo or "").strip()
    if not logo:
        return ""
    if os.path.isfile(logo):
        return logo
    local_candidate = os.path.join(_ASSETS_BRAND_DIR, os.path.basename(logo))
    if os.path.isfile(local_candidate):
        return local_candidate
    return ""


def _load_brand_schema() -> Dict[str, Any]:
    """Load and cache the canonical brand JSON schema using Python stdlib only."""
    global _BRAND_SCHEMA_CACHE
    if _BRAND_SCHEMA_CACHE is None:
        with open(_SCHEMA_PATH, "r", encoding="utf-8") as fh:
            _BRAND_SCHEMA_CACHE = json.load(fh)
    return _BRAND_SCHEMA_CACHE


def validate_brand_config(data: Any, source: str = "<brand>") -> Dict[str, str]:
    """Validate a brand config dict against backend/brands/brand.schema.json."""
    if not isinstance(data, dict):
        raise ValueError(f"Brand config in {source} must be a JSON object")

    schema = _load_brand_schema()
    properties: Dict[str, Dict[str, Any]] = schema.get("properties", {})
    required = list(schema.get("required", []))
    allow_additional = schema.get("additionalProperties", True)

    if allow_additional is False:
        unknown = sorted(set(data.keys()) - set(properties.keys()))
        if unknown:
            raise ValueError(
                f"Unknown brand config key(s) in {source}: {', '.join(unknown)}"
            )

    missing = sorted(set(required) - set(data.keys()))
    if missing:
        raise ValueError(
            f"Missing required brand config key(s) in {source}: {', '.join(missing)}"
        )

    validated: Dict[str, str] = {}
    for key, spec in properties.items():
        if key not in data:
            continue
        val = data[key]
        if spec.get("type") == "string" and not isinstance(val, str):
            raise ValueError(
                f"Invalid type for brand config key '{key}' in {source}: expected string, got {type(val).__name__}"
            )
        min_length = spec.get("minLength")
        if min_length is not None and len(val.strip()) < int(min_length):
            raise ValueError(
                f"Brand config key '{key}' in {source} must be a non-empty string"
            )
        pattern = spec.get("pattern")
        if pattern is not None and re.fullmatch(pattern, val) is None:
            raise ValueError(
                f"Invalid value for brand config key '{key}' in {source}: {val!r} does not match {pattern}"
            )
        validated[key] = val

    return validated


def load_brand(entity: str, white_label: bool = False) -> Dict[str, str]:
    key = resolve_entity_key(entity, white_label=white_label)
    path = os.path.join(_BRANDS_DIR, f"{key}.json")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    validated = validate_brand_config(data, source=path)
    logo = _resolve_logo_path(validated["logo_path"])
    return {
        "entity": key,
        "display_name": validated["display_name"],
        "tagline": validated["tagline"],
        "issuer_line": validated["issuer_line"],
        "logo_path": logo,
        "primary": validated["primary"],
        "background": validated["background"],
        "accent": validated["accent"],
        "panel": validated["panel"],
        "masthead_text": validated["masthead_text"],
        "rule": validated["rule"],
        "muted": validated["muted"],
        "text": validated["text"],
        "font_heading": validated["font_heading"],
        "font_body": validated["font_body"],
        "font_mono": validated["font_mono"],
        "font_caption": validated["font_caption"],
    }


def typst_template_import_path() -> str:
    """Return the root-relative POSIX path to templates/brand_theme.typ for #import."""
    return _to_typst_root_path(os.path.join(_TEMPLATES_DIR, "brand_theme.typ"))


def typst_asset_path(abs_path: str) -> str:
    """Return a root-relative POSIX path suitable for Typst image() when using --root."""
    if not abs_path or not os.path.isfile(abs_path):
        return ""
    return _to_typst_root_path(abs_path)


def typst_brand_args(entity: str, white_label: bool = False) -> List[str]:
    """Return `--input` CLI flags to pass to `typst compile`."""
    brand = load_brand(entity, white_label=white_label)
    logo_input = typst_asset_path(brand["logo_path"]) if brand["logo_path"] else ""
    return [
        "--input", f"brand_entity={brand['entity']}",
        "--input", f"brand_name={brand['display_name']}",
        "--input", f"brand_tagline={brand['tagline']}",
        "--input", f"brand_issuer={brand['issuer_line']}",
        "--input", f"brand_primary={brand['primary']}",
        "--input", f"brand_bg={brand['background']}",
        "--input", f"brand_accent={brand['accent']}",
        "--input", f"brand_panel={brand['panel']}",
        "--input", f"brand_masthead_text={brand['masthead_text']}",
        "--input", f"brand_rule={brand['rule']}",
        "--input", f"brand_muted={brand['muted']}",
        "--input", f"brand_text={brand['text']}",
        "--input", f"brand_logo={logo_input}",
        "--input", f"brand_font_heading={brand['font_heading']}",
        "--input", f"brand_font_body={brand['font_body']}",
        "--input", f"brand_font_mono={brand['font_mono']}",
        "--input", f"brand_font_caption={brand['font_caption']}",
    ]


def typst_compile_cmd(
    typ_path: str, pdf_path: str, entity: str, white_label: bool = False
) -> List[str]:
    """Build the full `typst compile` command with --root and brand --input flags."""
    return [
        "typst",
        "compile",
        "--root",
        _typst_root_dir(typ_path),
        *typst_brand_args(entity, white_label=white_label),
        typ_path,
        pdf_path,
    ]
