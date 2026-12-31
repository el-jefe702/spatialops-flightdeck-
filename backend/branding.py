#!/usr/bin/env python3
"""
Per-avenue Typst branding loader for SpatialOps Flight Deck.
Maps entity keys and UI aliases (SpatialOps, SLCreations, Defiant Fungi, FieldIT,
FieldIT-WhiteLabel) to locked brand JSON specs and Typst CLI arguments.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import html
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from typing import Any
from collections.abc import Iterator

try:
    import db as _db
    import doc_helpers as _doc_helpers
    import font_manifest as _font_manifest
    import svg_sanitizer as _svg_sanitizer
    import template_catalog as _template_catalog
except ImportError:
    from backend import db as _db  # type: ignore[no-redef]
    from backend import doc_helpers as _doc_helpers  # type: ignore[no-redef]
    from backend import font_manifest as _font_manifest  # type: ignore[no-redef]
    from backend import svg_sanitizer as _svg_sanitizer  # type: ignore[no-redef]
    from backend import template_catalog as _template_catalog  # type: ignore[no-redef]

_LOGGER = logging.getLogger(__name__)
_EPOCH_ZERO_ISO = "1970-01-01T00:00:00Z"

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(_SCRIPT_DIR))
_BRANDS_DIR = os.path.join(_SCRIPT_DIR, "brands")
_SCHEMA_PATH = os.path.join(_SCRIPT_DIR, "brands", "brand.schema.json")
_BRAND_SCHEMA_CACHE: dict[str, Any] | None = None
_ASSETS_BRAND_DIR = os.path.join(
    _PROJECT_ROOT, "stitch_spatialops_flightdeck_dashboard", "assets", "brand"
)
_TEMPLATES_DIR = os.path.join(_PROJECT_ROOT, "templates")
_TEMPLATES_BRAND_DIR = os.path.join(_TEMPLATES_DIR, "assets", "brand")

_ENTITY_ALIASES: dict[str, str] = {
    "spatialops": "spatialops",
    "spatialops, llc": "spatialops",
    "fieldit": "it_whitelabel",
    "slcreations": "slcreations",
    "slcreations, llc": "slcreations",
    "defiant fungi": "defiant_fungi",
    "defiant fungi (dba)": "defiant_fungi",
    "it whitelabel": "it_whitelabel",
    "it white label": "it_whitelabel",
    "it field services": "it_whitelabel",
    "fieldit whitelabel": "it_whitelabel",
    "fieldit white label": "it_whitelabel",
    "fieldit (white label)": "it_whitelabel",
    "fieldit (whitelabel)": "it_whitelabel",
    "whitelabel": "it_whitelabel",
    "white label": "it_whitelabel",
}

_ENTITY_SEP_RE = re.compile(r"[-_\s]+")

_PARENT_BRAND_RE = re.compile(
    r"SpatialOps(?:\s*,?\s*LLC)?|SLCreations(?:\s*,?\s*LLC)?|Defiant[\s_-]*Fungi|Flight\s*Deck|FieldIT",
    re.IGNORECASE,
)

_BRAND_SCHEMA_KEYS = (
    "entity",
    "display_name",
    "tagline",
    "issuer_line",
    "logo_path",
    "primary",
    "background",
    "accent",
    "panel",
    "masthead_text",
    "rule",
    "muted",
    "text",
    "font_heading",
    "font_body",
    "font_mono",
    "font_caption",
)


def contains_parent_brand(text: Any) -> bool:
    """Return True if text contains any parent or sibling brand name."""
    raw = str(text or "")
    return bool(raw and _PARENT_BRAND_RE.search(raw))


class BrandSvgValidationError(ValueError):
    """Base error raised when a brand SVG fails validation or sanitization."""


class ParentBrandInSvgError(BrandSvgValidationError):
    """Raised when a brand SVG contains parent or sibling brand marks."""


class UnsafeSvgContentError(BrandSvgValidationError):
    """Raised when a brand SVG is malformed, unsafe, or has no renderable elements."""


def validate_and_sanitize_brand_svg(raw_svg: str) -> str:
    """Validate and sanitize brand SVG XML, rejecting parent-brand leaks and empty/unsafe SVGs."""
    if not isinstance(raw_svg, str):
        raise UnsafeSvgContentError("SVG content must be a UTF-8 string")
    if contains_parent_brand(raw_svg):
        raise ParentBrandInSvgError(
            "Parent or sibling brand marks are forbidden in brand SVG assets."
        )
    try:
        clean_svg = _svg_sanitizer.sanitize_svg(raw_svg)
    except ValueError as exc:
        raise UnsafeSvgContentError(str(exc)) from exc
    try:
        clean_root = ET.fromstring(clean_svg)
    except ET.ParseError as exc:
        raise UnsafeSvgContentError(f"Malformed SVG XML: {exc}") from exc
    if len(clean_root) == 0 and not (clean_root.text or "").strip():
        raise UnsafeSvgContentError("SVG contains no safe renderable elements")
    if contains_parent_brand(clean_svg):
        raise ParentBrandInSvgError(
            "Parent or sibling brand marks are forbidden in brand SVG assets."
        )
    return clean_svg


def get_tenant_assets_dir() -> str:
    """Return the tenant-isolated logo asset root outside _PROJECT_ROOT."""
    env_dir = os.environ.get("FLIGHTDECK_TENANT_ASSETS_DIR", "").strip()
    if env_dir:
        return os.path.abspath(env_dir)
    return os.path.abspath(os.path.join(tempfile.gettempdir(), "flightdeck_tenant_assets"))


def _get_db_module() -> Any:
    """Resolve the active db module consistently across backend.db and db import styles."""
    mod = sys.modules.get("db") or sys.modules.get("backend.db")
    if mod is not None:
        return mod
    try:
        import db as _db_mod
        return _db_mod
    except ImportError:
        from backend import db as _db_mod
        return _db_mod


def resolve_entity_key(entity: str | None, white_label: bool = False) -> str:
    """Normalize UI/API entity names to canonical brand config keys (fail-closed)."""
    if entity is None or not str(entity).strip():
        if white_label:
            return "it_whitelabel"
        raise ValueError(f"Unrecognized or empty entity: {entity!r}")
    normalized = _ENTITY_SEP_RE.sub(" ", str(entity).strip().lower())
    resolved = _ENTITY_ALIASES.get(normalized)
    if resolved is None:
        raise ValueError(f"Unrecognized entity: {entity!r}")
    if white_label:
        return "it_whitelabel"
    return resolved


def scrub_parent_brands(text: Any) -> str:
    """Deterministically strip parent/sibling brand marks for white-label outputs."""
    raw = str(text or "")
    if not raw:
        return ""
    cleaned = _PARENT_BRAND_RE.sub("", raw)
    cleaned = re.sub(r"(?<=\S)[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"(?m)[ \t]+$", "", cleaned)
    if not raw.startswith((" ", "\t", "\n")):
        cleaned = cleaned.lstrip(" \t")
    return cleaned


def _legacy_tenant_logos_dir() -> str:
    """Return the legacy flat tenant_logos directory (read-only fallback for existing files)."""
    override = os.environ.get("FLIGHTDECK_TENANT_LOGOS_DIR", "").strip()
    if override:
        return os.path.abspath(override)
    db_mod = _get_db_module()
    return os.path.abspath(os.path.join(db_mod.DATA_DIR, "tenant_logos"))


def _tenant_logos_dir(tenant_id: str | None = None) -> str:
    """Return the tenant-partitioned uploaded logo directory under data/tenants/<tenant_id>/logos/."""
    db_mod = _get_db_module()
    tenants_root = os.path.abspath(os.path.join(db_mod.DATA_DIR, "tenants"))
    if tenant_id is not None and str(tenant_id).strip():
        tid = db_mod.validate_tenant_id(str(tenant_id).strip())
        logos_dir = os.path.abspath(os.path.join(tenants_root, tid, "logos"))
        if not _is_within_dir(logos_dir, tenants_root):
            raise ValueError(f"Tenant logos directory escapes tenant root for {tid!r}")
        return logos_dir
    override = os.environ.get("FLIGHTDECK_TENANT_LOGOS_DIR", "").strip()
    if override:
        return os.path.abspath(override)
    return tenants_root


def assert_no_parent_brand_marks(
    data: dict[str, Any],
    source: str = "<tenant>",
    *,
    resolved_logo_path: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    project_root: str | None = None,
) -> None:
    """Reject any SpatialOps, SLCreations, or Defiant Fungi marks in white-label tenant tokens."""
    for field in ("display_name", "tagline", "issuer_line"):
        val = str(data.get(field) or "")
        if val and _PARENT_BRAND_RE.search(val):
            raise ValueError(
                f"Tenant brand field '{field}' in {source} contains forbidden parent brand mark"
            )
    logo_val = str(data.get("logo_path") or "")
    if not logo_val:
        return
    if resolved_logo_path and os.path.isabs(logo_val):
        eff_project_root = os.path.abspath(project_root or _PROJECT_ROOT)
        rel_logo = _strip_confined_logo_root(
            logo_val,
            project_root=eff_project_root,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
        )
        logo_basename = os.path.basename(logo_val)
        if (
            _is_parent_logo_path(
                logo_val,
                project_root=eff_project_root,
                tenant_id=tenant_id,
                tenant_slug=tenant_slug,
            )
            or _PARENT_BRAND_RE.search(rel_logo)
            or _PARENT_BRAND_RE.search(logo_basename)
        ):
            raise ValueError(
                f"Tenant brand field 'logo_path' in {source} contains forbidden parent brand mark"
            )
    elif _PARENT_BRAND_RE.search(logo_val):
        raise ValueError(
            f"Tenant brand field 'logo_path' in {source} contains forbidden parent brand mark"
        )


def validate_tenant_logo_path(
    tenant_slug: str,
    logo_path: Any,
    source: str = "<tenant>",
) -> str:
    """Validate that a tenant logo_path stays strictly within the caller's tenant directory."""
    if logo_path is None or logo_path == "":
        return ""
    if not isinstance(logo_path, str):
        raise ValueError(
            f"Invalid type for tenant logo_path in {source}: expected string, got {type(logo_path).__name__}"
        )
    if "\x00" in logo_path:
        raise ValueError(f"Tenant logo_path in {source} must not contain null bytes")
    if "\\" in logo_path:
        raise ValueError(f"Tenant logo_path in {source} must not contain backslashes")
    raw = logo_path.strip()
    if not raw:
        return ""
    if any(ord(ch) < 32 for ch in raw):
        raise ValueError(f"Tenant logo_path in {source} must not contain control characters")
    if os.path.isabs(raw) or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(
            f"Tenant logo_path in {source} must be a relative path within tenant '{tenant_slug}'"
        )
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(
            f"Tenant logo_path in {source} contains forbidden path traversal or empty segment"
        )
    if len(parts) == 1:
        return raw
    if len(parts) == 2:
        prefix, _filename = parts
        if prefix != tenant_slug:
            raise ValueError(
                f"Tenant logo_path in {source} references foreign tenant '{prefix}' (expected '{tenant_slug}')"
            )
        return raw
    raise ValueError(
        f"Tenant logo_path in {source} must be '<filename>' or '{tenant_slug}/<filename>'"
    )


def validate_tenant_brand_config(
    subdomain_slug: str,
    data: Any,
    source: str = "<tenant>",
    *,
    validate_slug: bool = True,
) -> dict[str, str]:
    """Validate a tenant brand record against brand.schema.json and white-label isolation rules."""
    db_mod = _get_db_module()
    slug = (
        db_mod.validate_tenant_slug(subdomain_slug)
        if validate_slug
        else db_mod.validate_tenant_id(subdomain_slug)
    )
    if not isinstance(data, dict):
        raise ValueError(f"Tenant brand config in {source} must be a JSON object")
    schema_keys = set(_load_brand_schema().get("properties", {}).keys())
    candidate = {
        k: v
        for k, v in data.items()
        if k not in (
            "subdomain_slug",
            "tenant_id",
            "logo_mime",
            "studio_kit_json",
            "website_enabled",
            "site_title",
            "site_description",
            "base_url",
            "index_body",
            "site_enabled",
            "site_config",
            "site_config_json",
            "created_at",
            "updated_at",
        )
    }
    unknown = sorted(set(candidate.keys()) - schema_keys)
    if unknown:
        raise ValueError(
            f"Unknown brand config key(s) in {source}: {', '.join(unknown)}"
        )
    validated = validate_brand_config(candidate, source=source)
    if validated["entity"] != "it_whitelabel":
        raise ValueError(
            f"Tenant brand '{slug}' must use entity 'it_whitelabel', got {validated['entity']!r}"
        )
    assert_no_parent_brand_marks(validated, source=source)
    validated["logo_path"] = validate_tenant_logo_path(
        slug, validated.get("logo_path", ""), source=source
    )
    return validated


def resolve_matter_brand(
    entity: str,
    brand_override: str | None = None,
    white_label: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
) -> tuple[dict[str, str], bool]:
    """Resolve a matter's brand config and enforce white-label isolation.

    Resolves the matter's base entity first (failing closed on unknown entities)
    and locks white_label=True whenever that base entity resolves to it_whitelabel
    or a tenant_slug is present. Raises ValueError if brand_override is unrecognized
    or conflicts with the white-label lock.
    """
    clean_slug = str(tenant_slug or "").strip().lower() or None
    base_key = resolve_entity_key(entity, white_label=False)
    locked_white_label = bool(white_label) or (base_key == "it_whitelabel") or (clean_slug is not None)

    override_raw = str(brand_override).strip() if brand_override is not None else ""
    if override_raw:
        override_key = resolve_entity_key(override_raw, white_label=False)
        if locked_white_label and override_key != "it_whitelabel":
            raise ValueError(
                f"Brand override {brand_override!r} conflicts with white-label lock for entity {entity!r}"
            )
        effective_key = override_key
    else:
        effective_key = "it_whitelabel" if locked_white_label else base_key

    effective_white_label = locked_white_label or (effective_key == "it_whitelabel")
    return (
        load_brand(
            effective_key,
            white_label=effective_white_label,
            tenant_id=tenant_id,
            tenant_slug=clean_slug,
        ),
        effective_white_label,
    )


def _is_filesystem_root(path: str) -> bool:
    """Return True if path is '/' (POSIX) or a bare drive/UNC root (Windows)."""
    norm = os.path.abspath(path)
    if norm in ("/", "\\"):
        return True
    drive, tail = os.path.splitdrive(norm)
    if drive and tail in ("", "/", "\\"):
        return True
    return os.path.dirname(norm) == norm


def _is_within_dir(path: str, root: str) -> bool:
    """Return True if path resolves inside root (following symlinks)."""
    if not path or not root:
        return False
    real_root = os.path.realpath(os.path.abspath(root))
    real_path = os.path.realpath(os.path.abspath(path))
    try:
        return os.path.commonpath([real_root, real_path]) == real_root
    except ValueError:
        return False


def is_within_typst_root(path: str, root: str | None = None) -> bool:
    """Return True if path is contained inside the scoped Typst root."""
    scoped_root = _typst_root_dir(root_override=root)
    return _is_within_dir(path, scoped_root)


def _to_typst_root_path(path: str, root: str | None = None) -> str:
    """Convert a filesystem path inside the scoped Typst root into a root-relative POSIX path."""
    if not path:
        return ""
    scoped_root = _typst_root_dir(root_override=root)
    real_root = os.path.realpath(scoped_root)
    real_path = os.path.realpath(os.path.abspath(path))
    try:
        common = os.path.commonpath([real_root, real_path])
    except ValueError as exc:
        raise ValueError(
            f"Path {path!r} is outside scoped Typst root {scoped_root!r}"
        ) from exc
    if common != real_root:
        raise ValueError(
            f"Path {path!r} is outside scoped Typst root {scoped_root!r}"
        )
    rel = os.path.relpath(real_path, real_root).replace("\\", "/")
    if rel == "." or rel.startswith(".."):
        raise ValueError(
            f"Path {path!r} is not a file inside scoped Typst root {scoped_root!r}"
        )
    return "/" + rel.lstrip("/")


def _typst_root_dir(typ_path: str = "", root_override: str | None = None) -> str:
    """Return the scoped Typst --root directory (never '/' or a bare drive root)."""
    candidate = os.path.abspath(root_override or _PROJECT_ROOT)
    if _is_filesystem_root(candidate):
        raise ValueError(
            f"Refusing to use filesystem root {candidate!r} as Typst --root"
        )
    if typ_path and not _is_within_dir(typ_path, candidate):
        raise ValueError(
            f"Typst source path {typ_path!r} is outside scoped Typst root {candidate!r}"
        )
    return candidate


def _has_symlink_component(path: str, base_dir: str) -> bool:
    """Return True if path or any intermediate component at or below base_dir is a symlink."""
    if not path or not base_dir:
        return True
    abs_base = os.path.abspath(base_dir)
    abs_path = os.path.abspath(path)
    try:
        rel = os.path.relpath(abs_path, abs_base)
    except ValueError:
        return True
    if rel == ".." or rel.startswith(".." + os.sep):
        return True
    cur = abs_base
    for part in rel.replace("\\", "/").split("/"):
        if not part or part == ".":
            continue
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            return True
    return False


def _resolve_confined_logo_in_dir(logo: str, target_dir: str, tenant_key: str) -> str:
    """Resolve a logo strictly inside target_dir, rejecting foreign prefixes, traversal, and symlinks."""
    if (
        not logo
        or not target_dir
        or "\x00" in logo
        or "\\" in logo
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in logo)
    ):
        return ""
    if ".." in logo.split("/"):
        return ""

    candidates: list[str] = []
    if os.path.isabs(logo):
        candidates.append(logo)
    else:
        if logo.startswith("/") or re.match(r"^[A-Za-z]:", logo):
            return ""
        parts = logo.split("/")
        if any(p in ("", ".", "..") for p in parts):
            return ""
        if len(parts) == 1:
            candidates.append(os.path.join(target_dir, parts[0]))
        elif len(parts) == 2 and parts[0] == tenant_key:
            candidates.append(os.path.join(target_dir, parts[1]))
        else:
            # Foreign directory prefix or nested path — never fall back to basename.
            return ""

    for cand in candidates:
        if os.path.islink(cand) or _has_symlink_component(cand, target_dir):
            continue
        if os.path.isfile(cand) and _is_within_dir(cand, target_dir):
            return os.path.realpath(cand)
    return ""


def _resolve_confined_tenant_logo(logo: str, store_root: str, tenant_key: str) -> str:
    """Resolve a logo strictly inside <store_root>/<tenant_key>, rejecting foreign prefixes, traversal, and symlinks."""
    if not logo or "\x00" in logo or any(ord(ch) < 32 for ch in logo):
        return ""
    tenant_dir = os.path.abspath(os.path.join(store_root, tenant_key))
    if not _is_within_dir(tenant_dir, store_root):
        return ""
    return _resolve_confined_logo_in_dir(logo, tenant_dir, tenant_key)


def resolve_tenant_logo_path(configured_logo: str, tenant_id: str | None = None) -> str:
    """Resolve a tenant-uploaded logo strictly inside the tenant's isolated asset/logo directory."""
    logo = str(configured_logo or "").strip()
    if not logo:
        return ""
    db_mod = _get_db_module()
    tid = db_mod.resolve_brand_tenant_id(tenant_id)
    # 1. Primary tenant-partitioned logo store: data/tenants/<tenant_id>/logos/
    try:
        partitioned_dir = _tenant_logos_dir(tid)
    except ValueError:
        partitioned_dir = ""
    if partitioned_dir:
        resolved = _resolve_confined_logo_in_dir(logo, partitioned_dir, tid)
        if resolved:
            return resolved
    # 2. External tenant assets directory (e.g. FLIGHTDECK_TENANT_ASSETS_DIR/<tenant_id>/)
    assets_root = get_tenant_assets_dir()
    resolved = _resolve_confined_tenant_logo(logo, assets_root, tid)
    if resolved:
        return resolved
    # 3. Legacy read fallback: data/tenant_logos/<tenant_id>/
    legacy_store = _legacy_tenant_logos_dir()
    return _resolve_confined_tenant_logo(logo, legacy_store, tid)


def _resolve_logo_path(
    configured_logo: str,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
) -> str:
    """Resolve logo path inside tenant-partitioned logo store, legacy fallback, asset store, or _PROJECT_ROOT."""
    logo = str(configured_logo or "").strip()
    if not logo:
        return ""
    if tenant_slug:
        db_mod = _get_db_module()
        slug = db_mod.validate_tenant_slug(tenant_slug)
        partition_key = str(tenant_id or slug).strip() or slug
        # 1. Primary tenant-partitioned path: data/tenants/<tenant_id>/logos/
        try:
            partitioned_dir = _tenant_logos_dir(partition_key)
        except ValueError:
            partitioned_dir = ""
        if partitioned_dir:
            resolved = _resolve_confined_logo_in_dir(logo, partitioned_dir, slug)
            if not resolved and partition_key != slug:
                resolved = _resolve_confined_logo_in_dir(logo, partitioned_dir, partition_key)
            if resolved:
                return resolved
        # 2. Legacy read fallback: data/tenant_logos/<slug>/
        legacy_store = _legacy_tenant_logos_dir()
        resolved = _resolve_confined_tenant_logo(logo, legacy_store, slug)
        if resolved:
            return resolved
        # 3. External tenant assets fallback
        tenant_resolved = resolve_tenant_logo_path(logo, tenant_id=partition_key)
        if not tenant_resolved and partition_key != slug:
            tenant_resolved = resolve_tenant_logo_path(logo, tenant_id=slug)
        if tenant_resolved:
            return tenant_resolved
        # 4. White-label assets directory: data/tenants/<slug>/assets/
        tenants_root = os.path.abspath(os.path.join(db_mod.DATA_DIR, "tenants"))
        wl_assets_dir = os.path.abspath(os.path.join(tenants_root, slug, "assets"))
        if _is_within_dir(wl_assets_dir, tenants_root):
            wl_resolved = _resolve_confined_logo_in_dir(logo, wl_assets_dir, slug)
            if wl_resolved:
                return wl_resolved
        return ""
    if tenant_id is not None:
        tenant_resolved = resolve_tenant_logo_path(logo, tenant_id=tenant_id)
        if tenant_resolved:
            return tenant_resolved
        db_mod = _get_db_module()
        tid = db_mod.resolve_brand_tenant_id(tenant_id)
        try:
            validated_logo = validate_tenant_logo_path(tid, logo, source=f"tenant:{tid}")
        except ValueError:
            return ""
        if not validated_logo:
            return ""
        filename = validated_logo.rsplit("/", 1)[-1]
        wl_assets_dir = os.path.abspath(os.path.join(db_mod.DATA_DIR, "tenants", tid, "assets"))
        wl_cand = os.path.join(wl_assets_dir, filename)
        if not os.path.islink(wl_cand) and os.path.isfile(wl_cand) and _is_within_dir(wl_cand, wl_assets_dir):
            return os.path.realpath(wl_cand)
        return ""
    root = os.path.abspath(_PROJECT_ROOT)
    templates_brand_dir = os.path.join(root, "templates", "assets", "brand")
    assets_brand_dir = os.path.join(
        root, "stitch_spatialops_flightdeck_dashboard", "assets", "brand"
    )
    candidates = []
    if os.path.isabs(logo):
        candidates.append(logo)
    else:
        candidates.append(os.path.join(root, logo))
    basename = os.path.basename(logo)
    if basename:
        candidates.append(os.path.join(templates_brand_dir, basename))
        candidates.append(os.path.join(assets_brand_dir, basename))
    for cand in candidates:
        if os.path.isfile(cand) and _is_within_dir(cand, root):
            return os.path.realpath(cand)
    return ""


def _load_brand_schema() -> dict[str, Any]:
    """Load and cache the canonical brand JSON schema using Python stdlib only."""
    global _BRAND_SCHEMA_CACHE
    if _BRAND_SCHEMA_CACHE is None:
        with open(_SCHEMA_PATH, "r", encoding="utf-8") as fh:
            _BRAND_SCHEMA_CACHE = json.load(fh)
    return _BRAND_SCHEMA_CACHE


_FONT_SCHEMA_KEYS: frozenset[str] = frozenset(
    {"font_heading", "font_body", "font_mono", "font_caption"}
)


def validate_brand_config(data: Any, source: str = "<brand>") -> dict[str, str]:
    """Validate a brand config dict against backend/brands/brand.schema.json."""
    if not isinstance(data, dict):
        raise ValueError(f"Brand config in {source} must be a JSON object")

    schema = _load_brand_schema()
    properties: dict[str, dict[str, Any]] = schema.get("properties", {})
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

    validated: dict[str, str] = {}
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
        if key in _FONT_SCHEMA_KEYS and val not in _font_manifest.SAFE_FONT_NAMES:
            allowed = ", ".join(sorted(_font_manifest.SAFE_FONT_NAMES))
            raise ValueError(
                f"Unsupported font for brand config key '{key}' in {source}: "
                f"{val!r} is not in bundled font allowlist ({allowed})"
            )
        allowed_enum = spec.get("enum")
        if allowed_enum is not None and val not in allowed_enum:
            raise ValueError(
                f"Invalid value for brand config key '{key}' in {source}: "
                f"{val!r} is not one of {allowed_enum!r}"
            )
        validated[key] = val

    return validated


def load_static_brand_defaults(entity: str = "it_whitelabel") -> dict[str, str]:
    """Load and validate a static brand JSON file from backend/brands/ without DB lookup."""
    key = resolve_entity_key(entity, white_label=False)
    path = os.path.join(_BRANDS_DIR, f"{key}.json")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return validate_brand_config(data, source=path)


def load_brand(
    entity: str,
    white_label: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
) -> dict[str, str]:
    clean_slug = str(tenant_slug or "").strip().lower()
    if clean_slug:
        db_mod = _get_db_module()
        slug = db_mod.validate_tenant_slug(clean_slug)
        row = db_mod.get_tenant_brand(slug)
        if row is None:
            raise LookupError(f"Unknown tenant brand: {slug!r}")
        validated = validate_tenant_brand_config(slug, row, source=f"tenant_brands:{slug}")
        logo = _resolve_logo_path(validated["logo_path"], tenant_slug=slug)
        return {
            "entity": "it_whitelabel",
            "tenant_slug": slug,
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
    key = resolve_entity_key(entity, white_label=white_label)
    if key == "it_whitelabel":
        db_mod = _get_db_module()
        eff_tid = db_mod.resolve_brand_tenant_id(tenant_id)
        try:
            from request_helpers import extract_canonical_tenant_slug
        except ImportError:
            from backend.request_helpers import extract_canonical_tenant_slug  # type: ignore[no-redef]
        canonical_slug = extract_canonical_tenant_slug(eff_tid)
        row = db_mod.get_tenant_brand(eff_tid)
        if row is None and canonical_slug is not None:
            row = db_mod.get_tenant_brand(canonical_slug)
        if row is not None:
            row_slug = str(row.get("subdomain_slug") or "").strip().lower()
            resolved_slug: str | None = None
            for cand in (row_slug, canonical_slug):
                if cand:
                    try:
                        resolved_slug = db_mod.validate_tenant_slug(cand)
                        break
                    except ValueError:
                        continue
            val_target = resolved_slug or eff_tid
            validated = validate_tenant_brand_config(
                val_target,
                row,
                source=f"tenant_brands:{val_target}",
                validate_slug=resolved_slug is not None,
            )
            logo = _resolve_logo_path(
                validated["logo_path"],
                tenant_id=eff_tid,
                tenant_slug=resolved_slug,
            )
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


resolve_brand = load_brand


def typst_template_import_path(root: str | None = None) -> str:
    """Return the root-relative POSIX path to templates/brand_theme.typ for #import."""
    scoped_root = _typst_root_dir(root_override=root)
    return _to_typst_root_path(
        os.path.join(scoped_root, "templates", "brand_theme.typ"),
        root=scoped_root,
    )


def typst_asset_path(abs_path: str, root: str | None = None) -> str:
    """Return a root-relative POSIX path suitable for Typst image() when using --root."""
    if not abs_path or not os.path.isfile(abs_path):
        return ""
    return _to_typst_root_path(abs_path, root=root)


def typst_brand_args(
    entity: str,
    white_label: bool = False,
    root: str | None = None,
    logo_path_override: str | None = None,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    brand_config: dict[str, str] | None = None,
) -> list[str]:
    """Return `--input` CLI flags to pass to `typst compile`."""
    brand = (
        brand_config
        if brand_config is not None
        else load_brand(
            entity,
            white_label=white_label,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
        )
    )
    effective_logo = brand.get("logo_path", "") if logo_path_override is None else logo_path_override
    if (white_label or brand.get("entity") == "it_whitelabel") and effective_logo:
        if _is_parent_logo_path(
            effective_logo,
            project_root=_typst_root_dir(),
            root=root,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
        ):
            effective_logo = ""
    logo_input = typst_asset_path(effective_logo, root=root) if effective_logo else ""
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


def resolve_build_timestamp(
    created_at: Any | None, override: Any | None = None
) -> tuple[str, int]:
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
            iso_utc = dt.datetime.fromtimestamp(epoch, tz=dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            return iso_utc, epoch

        text = str(raw).strip()
        if not text:
            raise ValueError("empty timestamp")

        if text.isdigit():
            epoch = int(text)
            iso_utc = dt.datetime.fromtimestamp(epoch, tz=dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            return iso_utc, epoch

        normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        parsed = dt.datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        parsed_utc = parsed.astimezone(dt.UTC)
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
    root: str | None = None,
    logo_path_override: str | None = None,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    extra_inputs: dict[str, str] | None = None,
    font_paths: list[str] | None = None,
    brand_config: dict[str, str] | None = None,
) -> list[str]:
    """Build the full `typst compile` command with --root, --creation-timestamp, and brand --input flags."""
    scoped_root = _typst_root_dir(typ_path, root_override=root)
    font_args: list[str] = []
    for fp in (font_paths or []):
        if fp and os.path.isdir(fp):
            font_args.extend(["--font-path", fp])
    extra_args: list[str] = []
    if extra_inputs:
        for key in sorted(extra_inputs.keys()):
            val = extra_inputs[key]
            if val is not None:
                extra_args.extend(["--input", f"{key}={val}"])
    return [
        "typst",
        "compile",
        "--root",
        scoped_root,
        "--creation-timestamp",
        str(int(creation_timestamp)),
        *font_args,
        *typst_brand_args(
            entity,
            white_label=white_label,
            root=scoped_root,
            logo_path_override=logo_path_override,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            brand_config=brand_config,
        ),
        *extra_args,
        typ_path,
        pdf_path,
    ]


def _asset_matches_project_path(rel_typst_path: str, src_abs: str, root: str) -> bool:
    """Return True if src_abs is inside root at the exact root-relative POSIX path rel_typst_path."""
    if not _is_within_dir(src_abs, root):
        return False
    expected = "/" + rel_typst_path.lstrip("/").replace("\\", "/")
    try:
        return _to_typst_root_path(src_abs, root=root) == expected
    except ValueError:
        return False


def _resolve_extra_template_src(tpl_ref: str, project_root: str) -> str:
    """Resolve an extra template reference against project_root/templates or an explicit file path."""
    raw = str(tpl_ref or "").strip()
    if not raw:
        return ""
    if os.path.isabs(raw):
        return os.path.abspath(raw) if os.path.isfile(raw) else ""
    cand_in_templates = os.path.join(project_root, "templates", raw)
    if os.path.isfile(cand_in_templates):
        return os.path.abspath(cand_in_templates)
    cand_in_root = os.path.join(project_root, raw)
    if os.path.isfile(cand_in_root):
        return os.path.abspath(cand_in_root)
    return ""


@contextlib.contextmanager
def prepare_typst_compile(
    typ_path: str,
    pdf_path: str,
    entity: str,
    white_label: bool = False,
    creation_timestamp: int = 0,
    assets: dict[str, str] | None = None,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    extra_inputs: dict[str, str] | None = None,
    font_paths: list[str] | None = None,
    extra_templates: list[str] | None = None,
    brand_config: dict[str, str] | None = None,
) -> Iterator[list[str]]:
    """Yield a scoped `typst compile` argv, staging into a temp root if inputs or tenant logos lie outside _PROJECT_ROOT."""
    project_root = _typst_root_dir()
    brand = (
        brand_config
        if brand_config is not None
        else load_brand(
            entity,
            white_label=white_label,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
        )
    )
    effective_wl = bool(white_label) or brand.get("entity") == "it_whitelabel"
    logo_src = brand.get("logo_path", "")
    logo_abs = logo_src if logo_src and os.path.isfile(logo_src) else ""
    if effective_wl and logo_abs and _is_parent_logo_path(
        logo_abs,
        project_root=project_root,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
    ):
        logo_abs = ""
    if effective_wl and logo_abs and logo_abs.lower().endswith(".svg"):
        try:
            with open(logo_abs, "rb") as logo_fh:
                svg_content = logo_fh.read().decode("utf-8", errors="replace")
        except OSError as exc:
            _LOGGER.warning(
                "Dropping unreadable white-label SVG logo %r during Typst staging: %s",
                logo_abs,
                exc,
            )
            logo_abs = ""
        else:
            if contains_parent_brand(svg_content) or contains_parent_brand(
                html.unescape(svg_content)
            ):
                _LOGGER.warning(
                    "Dropping white-label SVG logo %r during Typst staging: parent-brand text detected",
                    logo_abs,
                )
                logo_abs = ""
    logo_inside_project = (not logo_abs) or _is_within_dir(logo_abs, project_root)
    asset_items = [
        (rel, src)
        for rel, src in (assets or {}).items()
        if rel and src and os.path.isfile(src)
    ]
    resolved_extra_templates = [
        src
        for src in (
            _resolve_extra_template_src(tpl, project_root)
            for tpl in (extra_templates or [])
        )
        if src
    ]
    templates_dir = os.path.join(project_root, "templates")
    all_inside_project = (
        _is_within_dir(typ_path, project_root)
        and logo_inside_project
        and not tenant_slug
        and all(_asset_matches_project_path(rel, src, project_root) for rel, src in asset_items)
        and all(_is_within_dir(tpl_src, templates_dir) for tpl_src in resolved_extra_templates)
    )
    if all_inside_project:
        yield typst_compile_cmd(
            typ_path,
            pdf_path,
            entity,
            white_label=white_label,
            creation_timestamp=creation_timestamp,
            root=project_root,
            logo_path_override=logo_abs,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            extra_inputs=extra_inputs,
            font_paths=font_paths,
            brand_config=brand_config,
        )
        return

    with tempfile.TemporaryDirectory(prefix="flightdeck_typst_") as stage_dir:
        stage_templates = os.path.join(stage_dir, "templates")
        os.makedirs(stage_templates, exist_ok=True)
        theme_src = os.path.join(project_root, "templates", "brand_theme.typ")
        theme_dst = os.path.join(stage_templates, "brand_theme.typ")
        shutil.copy2(theme_src, theme_dst)

        for tpl_src in resolved_extra_templates:
            tpl_dst = os.path.abspath(os.path.join(stage_templates, os.path.basename(tpl_src)))
            if not _is_within_dir(tpl_dst, stage_templates):
                raise ValueError(f"Staged Typst template path {tpl_src!r} escapes templates root")
            shutil.copy2(tpl_src, tpl_dst)

        staged_logo = ""
        if logo_abs:
            logo_dst = os.path.join(
                stage_templates,
                "assets",
                "brand",
                os.path.basename(logo_abs),
            )
            os.makedirs(os.path.dirname(logo_dst), exist_ok=True)
            shutil.copy2(logo_abs, logo_dst)
            staged_logo = logo_dst

        for rel_typst_path, src_abs_path in asset_items:
            rel_clean = rel_typst_path.lstrip("/").replace("\\", "/")
            dst_abs = os.path.abspath(os.path.join(stage_dir, rel_clean))
            if not _is_within_dir(dst_abs, stage_dir):
                raise ValueError(
                    f"Staged Typst asset path {rel_typst_path!r} escapes staging root"
                )
            os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
            shutil.copy2(src_abs_path, dst_abs)

        if _is_within_dir(typ_path, templates_dir):
            staged_typ = os.path.join(stage_templates, os.path.basename(typ_path))
        else:
            staged_typ = os.path.join(stage_dir, os.path.basename(typ_path))
        os.makedirs(os.path.dirname(staged_typ), exist_ok=True)
        shutil.copy2(typ_path, staged_typ)

        yield typst_compile_cmd(
            staged_typ,
            pdf_path,
            entity,
            white_label=white_label,
            creation_timestamp=creation_timestamp,
            root=stage_dir,
            logo_path_override=staged_logo,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            extra_inputs=extra_inputs,
            font_paths=font_paths,
            brand_config=brand_config,
        )


DYNAMIC_TEMPLATES: dict[str, dict[str, str]] = _template_catalog.build_dynamic_templates()

_PARENT_ASSET_TOKENS = ("spatialops", "slcreations", "defiant-fungi", "defiant_fungi")
_ASSET_KEYS = {"asset_path", "verified_stamp_path"}


def list_dynamic_templates() -> list[dict[str, str]]:
    """Return metadata for all registered dynamic Typst templates."""
    return [dict(meta) for meta in DYNAMIC_TEMPLATES.values()]


def _sanitize_template_value(value: Any, white_label: bool = False, key: str = "") -> Any:
    if isinstance(value, dict):
        return {
            str(k): _sanitize_template_value(v, white_label=white_label, key=str(k))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_template_value(item, white_label=white_label, key=key) for item in value]
    if isinstance(value, str):
        cleaned = _doc_helpers.strip_forbidden_markers(value)
        if key in _ASSET_KEYS:
            if white_label and any(tok in cleaned.lower() for tok in _PARENT_ASSET_TOKENS):
                return ""
            return cleaned.strip()
        if white_label:
            cleaned = scrub_parent_brands(cleaned)
        return cleaned
    return value


def sanitize_template_payload(payload: dict[str, Any], white_label: bool = False) -> dict[str, Any]:
    """Deep-sanitize a JSON payload, stripping forbidden markers and scrubbing parent marks."""
    if not isinstance(payload, dict):
        raise ValueError("Template payload must be a JSON object")
    return _sanitize_template_value(copy.deepcopy(payload), white_label=white_label)


def escape_typst_snippet(text: Any, white_label: bool = False) -> str:
    """Escape dynamic text for Typst content mode using doc_helpers.typst_escape."""
    raw = _doc_helpers.strip_forbidden_markers(str(text or ""))
    if white_label:
        raw = scrub_parent_brands(raw)
    return _doc_helpers.typst_escape(raw)


def format_typst_string_literal(text: Any, white_label: bool = False) -> str:
    """Return a safely quoted Typst string literal via doc_helpers.typst_str."""
    raw = _doc_helpers.strip_forbidden_markers(str(text or ""))
    if white_label:
        raw = scrub_parent_brands(raw)
    return _doc_helpers.typst_str(raw)


def render_markdown_section(md_text: str, white_label: bool = False) -> str:
    """Convert Markdown text into escaped Typst markup via doc_helpers.md_to_typst."""
    raw = _doc_helpers.strip_forbidden_markers(str(md_text or ""))
    if white_label:
        raw = scrub_parent_brands(raw)
    return _doc_helpers.md_to_typst(raw, drop_h1=True)


def render_csv_bom_section(csv_text: str, white_label: bool = False) -> str:
    """Convert CSV BOM text into a Typst brand_table via doc_helpers.csv_bom_to_typst_table."""
    raw = _doc_helpers.strip_forbidden_markers(str(csv_text or ""))
    if white_label:
        raw = scrub_parent_brands(raw)
    return _doc_helpers.csv_bom_to_typst_table(raw)


def _contains_parent_asset_token(path: str, *, base_dir: str | None = None) -> bool:
    """Return True if path (relative to base_dir when confined) contains any parent brand asset token."""
    if not path:
        return False
    check_str = path
    if base_dir and _is_within_dir(path, base_dir):
        try:
            check_str = os.path.relpath(os.path.realpath(path), os.path.realpath(base_dir))
        except ValueError:
            check_str = path
    lowered = check_str.lower()
    return any(tok in lowered for tok in _PARENT_ASSET_TOKENS)


def _strip_confined_logo_root(
    logo_path: str,
    *,
    project_root: str | None = None,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
) -> str:
    """Strip a confined tenant asset dir or project_root prefix from an absolute logo_path."""
    if not logo_path:
        return ""
    for tdir, _keys in _iter_tenant_asset_dirs(tenant_id=tenant_id, tenant_slug=tenant_slug):
        if _is_within_dir(logo_path, tdir):
            try:
                return os.path.relpath(
                    os.path.realpath(logo_path), os.path.realpath(tdir)
                ).replace("\\", "/")
            except ValueError:
                break
    eff_project_root = os.path.abspath(project_root or _PROJECT_ROOT)
    if eff_project_root and _is_within_dir(logo_path, eff_project_root):
        try:
            return os.path.relpath(
                os.path.realpath(logo_path), os.path.realpath(eff_project_root)
            ).replace("\\", "/")
        except ValueError:
            pass
    return os.path.basename(logo_path)


def _is_parent_logo_path(
    logo_path: str,
    *,
    project_root: str | None = None,
    root: str | None = None,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
) -> bool:
    """Return True if a resolved logo path references a parent-brand asset token within its store or root."""
    if not logo_path:
        return False
    for tdir, _keys in _iter_tenant_asset_dirs(tenant_id=tenant_id, tenant_slug=tenant_slug):
        if _is_within_dir(logo_path, tdir):
            return _contains_parent_asset_token(logo_path, base_dir=tdir)
    if root and _is_within_dir(logo_path, root):
        return _contains_parent_asset_token(logo_path, base_dir=root)
    if project_root and _is_within_dir(logo_path, project_root):
        return _contains_parent_asset_token(logo_path, base_dir=project_root)
    return _contains_parent_asset_token(os.path.basename(logo_path))


def _iter_tenant_asset_dirs(
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
) -> list[tuple[str, tuple[str, ...]]]:
    """Return ordered (directory_abs, allowed_prefix_keys) for the active tenant's partitioned stores only."""
    clean_slug = str(tenant_slug or "").strip().lower()
    clean_tid = str(tenant_id or "").strip()
    if not clean_slug and not clean_tid:
        return []

    db_mod = _get_db_module()
    slug = ""
    if clean_slug:
        try:
            slug = db_mod.validate_tenant_slug(clean_slug)
        except ValueError:
            slug = ""
    tid = ""
    if clean_tid:
        try:
            tid = db_mod.validate_tenant_id(clean_tid)
        except ValueError:
            tid = ""
    if not slug and not tid:
        return []

    tenants_root = os.path.abspath(os.path.join(db_mod.DATA_DIR, "tenants"))
    assets_root = get_tenant_assets_dir()
    legacy_store = _legacy_tenant_logos_dir()

    id_variants: list[str] = []
    for candidate_key in (tid, tid.lower() if tid else "", slug):
        if candidate_key and candidate_key not in id_variants:
            id_variants.append(candidate_key)
    keys = tuple(id_variants)

    dirs: list[tuple[str, tuple[str, ...]]] = []
    seen_dirs: set[str] = set()

    def _add(dir_path: str, parent_root: str) -> None:
        if not dir_path:
            return
        abs_dir = os.path.abspath(dir_path)
        if abs_dir in seen_dirs:
            return
        if _is_within_dir(abs_dir, parent_root):
            seen_dirs.add(abs_dir)
            dirs.append((abs_dir, keys))

    # 1. Primary tenant-partitioned logo store: data/tenants/<tenant_id>/logos/
    for key in keys:
        try:
            _add(_tenant_logos_dir(key), tenants_root)
        except ValueError:
            continue
    # 2. External tenant assets directory: FLIGHTDECK_TENANT_ASSETS_DIR/<tenant_id>/
    for key in keys:
        _add(os.path.join(assets_root, key), assets_root)
    # 3. Legacy read fallback: data/tenant_logos/<tenant_id>/
    for key in keys:
        _add(os.path.join(legacy_store, key), legacy_store)
    # 4. White-label tenant assets directory: data/tenants/<slug|tenant_id>/assets/
    for key in keys:
        _add(os.path.join(tenants_root, key, "assets"), tenants_root)

    return dirs


def resolve_confined_asset_path(
    configured_path: str,
    *,
    project_root: str | None = None,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    allow_tenant_store: bool = False,
    white_label: bool = False,
) -> str:
    """Resolve an asset path fail-closed inside project_root or the active tenant's partitioned stores.

    Rejects null bytes, control characters, backslashes, Windows drive prefixes, ``..``
    traversal segments, symlinks (leaf or intermediate), and targets outside allowed roots.
    Enforces ``_PARENT_ASSET_TOKENS`` scrubbing on both raw and resolved paths when
    ``white_label`` is True.
    """
    if configured_path is None:
        return ""
    raw_input = str(configured_path)
    if (
        "\x00" in raw_input
        or "\\" in raw_input
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_input)
    ):
        return ""
    raw = raw_input.strip()
    if not raw:
        return ""
    if re.match(r"^[A-Za-z]:", raw):
        return ""
    if ".." in raw.split("/"):
        return ""

    if white_label and not os.path.isabs(raw) and _contains_parent_asset_token(raw):
        return ""

    root = os.path.abspath(project_root or _PROJECT_ROOT)

    # 1. Active tenant's partitioned asset stores (only when explicitly enabled & tenant provided)
    if allow_tenant_store and (tenant_id or tenant_slug):
        for tdir, keys in _iter_tenant_asset_dirs(tenant_id=tenant_id, tenant_slug=tenant_slug):
            for key in keys:
                resolved = _resolve_confined_logo_in_dir(raw, tdir, key)
                if not resolved:
                    continue
                if os.path.islink(resolved) or _has_symlink_component(resolved, tdir):
                    continue
                if not _is_within_dir(resolved, tdir):
                    continue
                if white_label:
                    if _contains_parent_asset_token(raw, base_dir=tdir) or _contains_parent_asset_token(
                        resolved, base_dir=tdir
                    ):
                        return ""
                return resolved

    # 2. Scoped project_root
    candidates: list[str] = []
    if os.path.isabs(raw):
        candidates.append(raw)
        if raw.startswith("/") and not os.path.exists(raw):
            candidates.append(os.path.join(root, raw.lstrip("/")))
    else:
        candidates.append(os.path.join(root, raw))
        if "/" not in raw:
            candidates.append(os.path.join(root, "templates", "assets", "brand", raw))
            candidates.append(
                os.path.join(
                    root,
                    "stitch_spatialops_flightdeck_dashboard",
                    "assets",
                    "brand",
                    raw,
                )
            )

    for cand in candidates:
        if os.path.islink(cand) or _has_symlink_component(cand, root):
            continue
        if os.path.isfile(cand) and _is_within_dir(cand, root):
            resolved = os.path.realpath(cand)
            if not _is_within_dir(resolved, root):
                continue
            if white_label:
                if _contains_parent_asset_token(raw, base_dir=root) or _contains_parent_asset_token(
                    resolved, base_dir=root
                ):
                    return ""
            return resolved
    return ""


def _resolve_project_asset(configured_path: str, project_root: str) -> str:
    """Resolve an optional asset path strictly inside project_root if it exists."""
    return resolve_confined_asset_path(
        configured_path,
        project_root=project_root,
        allow_tenant_store=False,
        white_label=False,
    )


def resolve_verified_stamp_path(
    explicit_path: str = "",
    project_root: str | None = None,
    *,
    white_label: bool = False,
) -> str:
    """Locate stamp-verified-cyan.png (or an explicit stamp file) strictly inside project_root."""
    if white_label:
        return ""
    root = os.path.abspath(project_root or _PROJECT_ROOT)
    if explicit_path:
        return resolve_confined_asset_path(
            explicit_path,
            project_root=root,
            allow_tenant_store=False,
            white_label=False,
        )
    return resolve_confined_asset_path(
        "stamp-verified-cyan.png",
        project_root=root,
        allow_tenant_store=False,
        white_label=False,
    )


def _collect_typst_warnings(stderr: str) -> list[str]:
    warnings: list[str] = []
    for line in str(stderr or "").splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("warning:"):
            warnings.append(stripped)
    return warnings


def _prepare_payload_assets(
    template_name: str,
    payload_obj: dict[str, Any],
    project_root: str,
    white_label: bool,
    extra_assets: dict[str, str],
    *,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Resolve payload image paths into root-relative POSIX paths or confined tenant stageable maps."""
    staged_assets = dict(extra_assets)
    updated = copy.deepcopy(payload_obj)

    if template_name == "qa_audit_certificate":
        if white_label:
            updated["verified_stamp_path"] = ""
        else:
            status = str(updated.get("status", "VERIFIED")).strip().upper()
            raw_stamp = updated.get("verified_stamp_path", "")
            explicit_stamp = raw_stamp if isinstance(raw_stamp, str) else ""
            if status in ("VERIFIED", "PASSED"):
                stamp_abs = resolve_verified_stamp_path(
                    explicit_stamp,
                    project_root=project_root,
                    white_label=False,
                )
                if stamp_abs and os.path.isfile(stamp_abs) and _is_within_dir(stamp_abs, project_root):
                    rel = typst_asset_path(stamp_abs, root=project_root)
                    staged_assets[rel] = stamp_abs
                    updated["verified_stamp_path"] = rel
                else:
                    updated["verified_stamp_path"] = ""
            else:
                updated["verified_stamp_path"] = ""

    if template_name == "whitelabel_brand_kit":
        lockups = updated.get("logo_lockups")
        if isinstance(lockups, list):
            allow_tenant = bool(
                (tenant_id and str(tenant_id).strip())
                or (tenant_slug and str(tenant_slug).strip())
            )
            for idx, item in enumerate(lockups):
                if not isinstance(item, dict):
                    continue
                raw_val = item.get("asset_path", "")
                raw_asset = raw_val if isinstance(raw_val, str) else ""
                if not raw_asset.strip():
                    item["asset_path"] = ""
                    continue
                resolved = resolve_confined_asset_path(
                    raw_asset,
                    project_root=project_root,
                    tenant_id=tenant_id,
                    tenant_slug=tenant_slug,
                    allow_tenant_store=allow_tenant,
                    white_label=white_label,
                )
                if resolved and os.path.isfile(resolved):
                    if _is_within_dir(resolved, project_root):
                        rel = typst_asset_path(resolved, root=project_root)
                        staged_assets[rel] = resolved
                        item["asset_path"] = rel
                    elif allow_tenant:
                        rel = f"/assets/lockup_{idx}_{os.path.basename(resolved)}"
                        staged_assets[rel] = resolved
                        item["asset_path"] = rel
                    else:
                        item["asset_path"] = ""
                else:
                    item["asset_path"] = ""

    return updated, staged_assets


def compile_dynamic_template(
    template_name: str,
    pdf_path: str,
    entity: str,
    *,
    payload: dict[str, Any] | None = None,
    payload_file: str | None = None,
    brand_override: str | None = None,
    white_label: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    created_at: Any | None = None,
    creation_timestamp: Any | None = None,
    matter_id: str | None = None,
    assets: dict[str, str] | None = None,
    font_paths: list[str] | None = None,
    meta_path: str | None = None,
    use_payload_file_input: bool = False,
    build_log_path: str | None = None,
    strict_warnings: bool | None = None,
    binary: str = "typst",
) -> dict[str, Any]:
    """Compile one of the dynamic Typst 0.15.1 templates with scoped root, determinism & sidecar."""
    try:
        import typst_runner as _typst_runner
    except ImportError:  # pragma: no cover - package-style import fallback
        from backend import typst_runner as _typst_runner  # type: ignore[no-redef]

    if template_name not in DYNAMIC_TEMPLATES:
        raise ValueError(
            f"Unknown template {template_name!r}; expected one of {sorted(DYNAMIC_TEMPLATES)}"
        )
    spec = DYNAMIC_TEMPLATES[template_name]
    project_root = _typst_root_dir()
    template_abs = os.path.join(project_root, "templates", spec["filename"])
    if not os.path.isfile(template_abs):
        raise FileNotFoundError(f"Template source not found: {template_abs}")

    brand, effective_white_label = resolve_matter_brand(
        entity,
        brand_override=brand_override,
        white_label=white_label,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
    )
    effective_slug = brand.get("tenant_slug") or tenant_slug
    build_ts_iso, build_ts_epoch = resolve_build_timestamp(
        created_at,
        override=creation_timestamp,
    )

    raw_loaded: dict[str, Any] | None = None
    if payload is not None:
        raw_loaded = copy.deepcopy(payload)
    elif payload_file:
        with open(payload_file, "r", encoding="utf-8") as fh:
            raw_obj = json.load(fh)
        if not isinstance(raw_obj, dict):
            raise ValueError("Template payload must be a JSON object")
        raw_loaded = raw_obj

    if tenant_id or effective_slug:
        unified_payload = _doc_helpers.resolve_unified_template_payload(
            effective_slug or tenant_id,
            template_name,
            raw_loaded,
            fallback_tenant_id=tenant_id if effective_slug else None,
            white_label=effective_white_label,
        )
        if unified_payload or raw_loaded is not None:
            raw_loaded = unified_payload

    loaded_payload: dict[str, Any] | None = None
    if raw_loaded is not None:
        loaded_payload = sanitize_template_payload(raw_loaded, white_label=effective_white_label)

    extra_assets = dict(assets or {})
    if loaded_payload is not None:
        if effective_white_label:
            loaded_payload["white_label"] = True
        if not str(loaded_payload.get("timestamp", "") or "").strip():
            loaded_payload["timestamp"] = build_ts_iso
        if matter_id and not str(loaded_payload.get("matter_id", "") or "").strip():
            loaded_payload["matter_id"] = matter_id
        loaded_payload, extra_assets = _prepare_payload_assets(
            template_name,
            loaded_payload,
            project_root,
            effective_white_label,
            extra_assets,
            tenant_id=tenant_id,
            tenant_slug=effective_slug,
        )

    out_pdf_abs = os.path.abspath(pdf_path)
    os.makedirs(os.path.dirname(out_pdf_abs), exist_ok=True)
    out_meta_abs = os.path.abspath(
        meta_path or _typst_runner.sidecar_meta_path(out_pdf_abs)
    )
    default_build_log = (
        out_pdf_abs[:-4] + "_build_log.json"
        if out_pdf_abs.lower().endswith(".pdf")
        else out_pdf_abs + "_build_log.json"
    )
    out_build_log_abs = os.path.abspath(build_log_path or default_build_log)

    extra_inputs: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="flightdeck_tpl_payload_") as payload_tmp_dir:
        if loaded_payload is not None:
            if use_payload_file_input or payload_file:
                staged_payload_abs = os.path.join(payload_tmp_dir, "payload.json")
                with open(staged_payload_abs, "w", encoding="utf-8") as pfh:
                    json.dump(loaded_payload, pfh, indent=2, ensure_ascii=False, sort_keys=True)
                extra_assets["/payload.json"] = staged_payload_abs
                extra_inputs["payload_file"] = "/payload.json"
            else:
                extra_inputs["payload"] = json.dumps(
                    loaded_payload, ensure_ascii=False, sort_keys=True
                )

        extra_partials = [
            p
            for p in _template_catalog.get_template_partials(template_name)
            if p != "brand_theme.typ"
        ]
        compile_res = _typst_runner.compile_typst(
            template_abs,
            out_pdf_abs,
            brand["entity"],
            white_label=effective_white_label,
            build_log_path=out_build_log_abs,
            strict_warnings=strict_warnings,
            creation_timestamp=build_ts_epoch,
            binary=binary,
            assets=extra_assets or None,
            tenant_id=tenant_id,
            tenant_slug=effective_slug,
            extra_inputs=extra_inputs or None,
            font_paths=font_paths,
            extra_templates=extra_partials or None,
        )

    warnings = list(compile_res.warnings)
    pdf_bytes = compile_res.pdf_bytes
    pdf_sha256 = compile_res.pdf_sha256
    compiled_at = _db.utc_now()
    pdf_name = os.path.basename(out_pdf_abs)

    meta_payload = _typst_runner.build_sidecar_metadata(
        out_pdf_abs,
        pdf_bytes=pdf_bytes,
        pdf_sha256=pdf_sha256,
        typst_version=compile_res.typst_version,
        brand=brand["entity"],
        white_label=effective_white_label,
        tenant_id=tenant_id,
        matter_id=matter_id,
        compiled_at=compiled_at,
        build_timestamp=build_ts_iso,
        creation_timestamp=build_ts_epoch,
        extra={
            "template": spec["filename"],
            "warnings": warnings,
        },
    )
    _typst_runner.write_sidecar_metadata(out_meta_abs, meta_payload)

    return {
        "status": "PASS",
        "exit_code": 0,
        "template": spec["filename"],
        "template_name": template_name,
        "typst_version": compile_res.typst_version,
        "brand": brand["entity"],
        "white_label": effective_white_label,
        "pdf": pdf_name,
        "pdf_file": pdf_name,
        "pdf_path": out_pdf_abs,
        "meta_file": os.path.basename(out_meta_abs),
        "meta_path": out_meta_abs,
        "build_log": os.path.basename(out_build_log_abs),
        "build_log_path": out_build_log_abs,
        "pdf_bytes": pdf_bytes,
        "pdf_sha256": pdf_sha256,
        "compiled_at": compiled_at,
        "build_timestamp": build_ts_iso,
        "creation_timestamp": build_ts_epoch,
        "warnings": warnings,
        "stderr": (compile_res.stderr or "").strip(),
    }
