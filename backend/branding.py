#!/usr/bin/env python3
"""
Per-avenue Typst branding loader for SpatialOps Flight Deck.
Maps entity keys (spatialops, slcreations, defiant_fungi) to brand JSON specs.
"""
from __future__ import annotations

import json
import os
from typing import Dict, List

_BRANDS_DIR = os.path.join(os.path.dirname(__file__), "brands")
_VALID_ENTITIES = {"spatialops", "slcreations", "defiant_fungi"}


def load_brand(entity: str) -> Dict[str, str]:
    key = str(entity or "spatialops").strip().lower()
    if key not in _VALID_ENTITIES:
        key = "spatialops"
    path = os.path.join(_BRANDS_DIR, f"{key}.json")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    logo = str(data.get("logo_path", ""))
    if logo and not os.path.exists(logo):
        logo = ""
    return {
        "entity": key,
        "display_name": str(data.get("display_name", "SpatialOps, LLC")),
        "logo_path": logo,
        "primary": str(data.get("primary", "#00F2FF")),
        "background": str(data.get("background", "#0B0A10")),
        "accent": str(data.get("accent", "#1E293B")),
        "text": str(data.get("text", "#0F172A")),
    }


def typst_brand_args(entity: str) -> List[str]:
    """Return `--input` CLI flags to pass to `typst compile`."""
    brand = load_brand(entity)
    return [
        "--input", f"brand_name={brand['display_name']}",
        "--input", f"brand_primary={brand['primary']}",
        "--input", f"brand_bg={brand['background']}",
        "--input", f"brand_accent={brand['accent']}",
        "--input", f"brand_logo={brand['logo_path']}",
    ]
