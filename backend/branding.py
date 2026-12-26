#!/usr/bin/env python3
"""
Per-avenue Typst branding loader for SpatialOps Flight Deck.
Maps entity keys and UI aliases (SpatialOps, SLCreations, Defiant Fungi, FieldIT,
FieldIT-WhiteLabel) to locked brand JSON specs and Typst CLI arguments.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

_LOGGER = logging.getLogger(__name__)
_EPOCH_ZERO_ISO = "1970-01-01T00:00:00Z"

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(_SCRIPT_DIR))
_BRANDS_DIR = os.path.join(_SCRIPT_DIR, "brands")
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


def load_brand(entity: str, white_label: bool = False) -> Dict[str, str]:
    key = resolve_entity_key(entity, white_label=white_label)
    path = os.path.join(_BRANDS_DIR, f"{key}.json")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    logo = _resolve_logo_path(data.get("logo_path", ""))
    return {
        "entity": key,
        "display_name": str(data.get("display_name", "SpatialOps, LLC")),
        "tagline": str(data.get("tagline", "")),
        "issuer_line": str(data.get("issuer_line", data.get("display_name", "SpatialOps, LLC"))),
        "logo_path": logo,
        "primary": str(data.get("primary", "#00F2FF")),
        "background": str(data.get("background", "#0B0A10")),
        "accent": str(data.get("accent", "#D030F0")),
        "panel": str(data.get("panel", "#0F172A")),
        "masthead_text": str(data.get("masthead_text", "#F8FAFC")),
        "rule": str(data.get("rule", data.get("primary", "#00F2FF"))),
        "muted": str(data.get("muted", "#94A3B8")),
        "text": str(data.get("text", "#0F172A")),
        "font_heading": str(data.get("font_heading", "Space Grotesk")),
        "font_body": str(data.get("font_body", "Inter")),
        "font_mono": str(data.get("font_mono", "JetBrains Mono")),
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
    ]


def resolve_build_timestamp(
    created_at: Optional[Any], override: Optional[Any] = None
) -> Tuple[str, int]:
    """Resolve a deterministic (ISO-8601 UTC string, Unix epoch seconds) build timestamp.

    Uses ``override`` when provided and non-empty, otherwise ``created_at``.
    Falls back to Unix epoch 0 (``1970-01-01T00:00:00Z``) with a logged warning
    only when the timestamp is missing or malformed.
    """
    raw: Any = override
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = created_at

    if raw is None or isinstance(raw, bool):
        _LOGGER.warning(
            "Missing or invalid matter creation timestamp (%r); falling back to epoch 0 (%s).",
            raw,
            _EPOCH_ZERO_ISO,
        )
        return _EPOCH_ZERO_ISO, 0

    try:
        if isinstance(raw, (int, float)):
            epoch = int(raw)
            iso_utc = dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            return iso_utc, epoch

        text = str(raw).strip()
        if not text:
            raise ValueError("empty timestamp")

        if text.isdigit():
            epoch = int(text)
            iso_utc = dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            return iso_utc, epoch

        normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        parsed = dt.datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        parsed_utc = parsed.astimezone(dt.timezone.utc)
        epoch = int(parsed_utc.timestamp())
        iso_utc = parsed_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        return iso_utc, epoch
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        _LOGGER.warning(
            "Malformed matter creation timestamp (%r: %s); falling back to epoch 0 (%s).",
            raw,
            exc,
            _EPOCH_ZERO_ISO,
        )
        return _EPOCH_ZERO_ISO, 0


def typst_compile_cmd(
    typ_path: str,
    pdf_path: str,
    entity: str,
    white_label: bool = False,
    creation_timestamp: int = 0,
) -> List[str]:
    """Build the full `typst compile` command with --root, --creation-timestamp, and brand --input flags."""
    return [
        "typst",
        "compile",
        "--root",
        _typst_root_dir(typ_path),
        "--creation-timestamp",
        str(int(creation_timestamp)),
        *typst_brand_args(entity, white_label=white_label),
        typ_path,
        pdf_path,
    ]
