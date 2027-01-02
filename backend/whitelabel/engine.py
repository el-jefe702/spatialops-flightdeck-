#!/usr/bin/env python3
"""
Tenant-safe white-label visual asset architecture, WCAG AA token derivation,
parameterized geometric SVG generators, and strict asset upload sanitization.

Enforces fail-closed brand/avenue isolation: white-label tenants NEVER fall back
to SpatialOps, SLCreations, or Defiant Fungi names, copy, logos, or assets.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import json
import os
import re
import urllib.parse
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import brand_publisher
import branding
try:
    import color_utils
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import color_utils  # type: ignore[no-redef]
import db
import doc_helpers
try:
    import font_manifest
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import font_manifest  # type: ignore[no-redef]
import svg_sanitizer
import zola_runner
from doc_helpers import safe_join

TENANT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")

_RESERVED_PARENT_SLUGS = frozenset({
    "spatialops",
    "spatialops-llc",
    "slcreations",
    "slcreations-llc",
    "defiant-fungi",
    "defiantfungi",
    "flightdeck",
    "fieldit",
    "default",
    "system",
    "admin",
})

_PARENT_BRAND_LEAK_RE = re.compile(
    r"SpatialOps(?:\s*,?\s*LLC)?|SLCreations(?:\s*,?\s*LLC)?|Defiant[\s_-]*Fungi|FlightDeck|FieldIT",
    re.IGNORECASE,
)
_SCRIPT_TAG_RE = re.compile(r"<\s*/?\s*script\b|javascript\s*:", re.IGNORECASE)
_PAGE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
DEFAULT_SITE_MATTER_ID = "MAT-20260101-001"
DEFAULT_SITE_REVISION = "v1.0"
MAX_EXTRA_PAGES = 12


class SiteDisabledError(ValueError):
    """Raised when a site build or publish is requested for a tenant with site_enabled=False."""

ALLOWED_ASSET_SLOTS = frozenset({"logo", "mark", "hero_graphic", "card_motif"})
GENERATED_ASSET_SLOTS = frozenset({"emblem", "wordmark", "favicon", "hero_backdrop", "card_motif"})
ALLOWED_EMBLEM_STYLES = ("compass-grid", "hex-frame", "precision-monogram", "orbital-aperture", "isometric-cube")
ALLOWED_BACKDROP_STYLES = ("coordinate-grid", "blueprint-datum", "circuit-matrix")
ALLOWED_FONTS = font_manifest.get_allowed_studio_fonts()

RENDERABLE_DOCUMENT_SCHEMAS: tuple[dict[str, str], ...] = (
    {"id": "discovery_brief", "label": "Discovery Brief", "category": "Intake"},
    {"id": "quote_sow", "label": "Quote & Statement of Work", "category": "Commercial"},
    {"id": "field_runsheet", "label": "Field Runsheet", "category": "Operations"},
    {"id": "handoff_signoff", "label": "Handoff & Sign-Off", "category": "Closeout"},
    {"id": "qa_audit_certificate", "label": "QA Audit Certificate", "category": "Quality"},
    {"id": "letterhead", "label": "Branded Letterhead", "category": "Identity"},
    {"id": "whitelabel_brand_kit", "label": "White-Label Brand Kit Spec", "category": "Identity"},
    {"id": "print_pack_brochure", "label": "Print Pack — Brochure", "category": "Print Pack"},
    {"id": "print_pack_datasheet", "label": "Print Pack — Datasheet", "category": "Print Pack"},
    {"id": "print_pack_cards", "label": "Print Pack — Business Cards", "category": "Print Pack"},
    {"id": "print_pack_workbook", "label": "Print Pack — Field Workbook", "category": "Print Pack"},
)
ALLOWED_DOCUMENT_SCHEMA_IDS = frozenset(item["id"] for item in RENDERABLE_DOCUMENT_SCHEMAS)
DEFAULT_DOCUMENT_SCHEMAS = ("discovery_brief", "quote_sow", "field_runsheet", "handoff_signoff")

MAX_SVG_UPLOAD_BYTES = 512 * 1024  # 512 KiB
MAX_RASTER_UPLOAD_BYTES = 2 * 1024 * 1024  # 2 MiB

CURATED_PRESETS: list[dict[str, Any]] = [
    {
        "id": "arctic-telemetry",
        "name": "Arctic Telemetry",
        "description": "High-contrast obsidian canvas with crisp sky-cyan and indigo precision accents.",
        "canvas": "#0B0D14",
        "surface": "#111827",
        "primary": "#38BDF8",
        "secondary": "#818CF8",
        "emblem_style": "compass-grid",
        "backdrop_style": "coordinate-grid",
    },
    {
        "id": "emerald-avionics",
        "name": "Emerald Avionics",
        "description": "Instrument-grade charcoal slate with emerald telemetry green and cool teal.",
        "canvas": "#090E11",
        "surface": "#101B21",
        "primary": "#34D399",
        "secondary": "#2DD4BF",
        "emblem_style": "hex-frame",
        "backdrop_style": "blueprint-datum",
    },
    {
        "id": "amber-dispatch",
        "name": "Amber Dispatch",
        "description": "Industrial dark graphite paired with high-visibility avionics amber and ice blue.",
        "canvas": "#0C0D10",
        "surface": "#161922",
        "primary": "#F59E0B",
        "secondary": "#38BDF8",
        "emblem_style": "isometric-cube",
        "backdrop_style": "circuit-matrix",
    },
    {
        "id": "cobalt-precision",
        "name": "Cobalt Precision",
        "description": "Deep midnight blueprint surface with cobalt primary and soft violet secondary.",
        "canvas": "#0A0C16",
        "surface": "#12172A",
        "primary": "#60A5FA",
        "secondary": "#A78BFA",
        "emblem_style": "orbital-aperture",
        "backdrop_style": "coordinate-grid",
    },
    {
        "id": "crimson-ops",
        "name": "Crimson Operations",
        "description": "Tactical obsidian surface with coral-rose primary accent and crisp ice highlights.",
        "canvas": "#0D0A0F",
        "surface": "#19131F",
        "primary": "#FB7185",
        "secondary": "#7DD3FC",
        "emblem_style": "precision-monogram",
        "backdrop_style": "blueprint-datum",
    },
]

NEUTRAL_WHITELABEL_DEFAULT: dict[str, Any] = {
    "slug": "partner-ops",
    "identity": {
        "brand_name": "Field Operations Partner",
        "workspace_title": "OPERATIONS COMMAND",
        "tagline": "Deterministic Engineering Pipeline · White-Label Dispatch",
        "domain": "ops.partner.example",
        "footer_label": "Field Operations Partner · Private White-Label Workspace",
        "support_label": "support@partner.example",
        "industry": "",
        "address": "",
        "phone": "",
    },
    "theme": {
        "preset_id": "arctic-telemetry",
        "canvas": "#0B0D14",
        "surface": "#111827",
        "primary": "#38BDF8",
        "secondary": "#818CF8",
        "font_display": "Space Grotesk",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
    },
    "visuals": {
        "emblem_style": "compass-grid",
        "backdrop_style": "coordinate-grid",
        "custom_assets": {},
    },
    "website": {
        "website_enabled": False,
        "site_title": "",
        "site_description": "",
        "base_url": "",
        "index_body": "",
    },
}


def contains_parent_brand(text: Any) -> bool:
    """Return True if text contains any parent/sibling brand name."""
    if text is None:
        return False
    return _PARENT_BRAND_LEAK_RE.search(str(text)) is not None


def assert_no_parent_brands(value: Any, field_name: str) -> str:
    """Validate that a white-label text field contains zero parent-brand marks."""
    text = str(value or "").strip()
    if contains_parent_brand(text):
        raise ValueError(
            f"Field '{field_name}' contains a restricted parent-brand identifier and cannot be used in a white-label tenant."
        )
    return text


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def validate_website_base_url(value: Any, *, required: bool = False) -> str:
    """Validate an optional or required HTTPS base_url for a white-label Zola site."""
    text = assert_no_parent_brands(value, "base_url")
    if not text:
        if required:
            raise ValueError("Field 'base_url' must be a valid HTTPS URL.")
        return ""
    if len(text) > 200:
        raise ValueError("Field 'base_url' must be 200 characters or fewer.")
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ValueError("Field 'base_url' must not contain whitespace or control characters.")
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme.lower() != "https":
        raise ValueError("Field 'base_url' must use the https:// scheme.")
    if not parsed.netloc or "@" in parsed.netloc:
        raise ValueError("Field 'base_url' must include a valid host without credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("Field 'base_url' must not contain query parameters or fragments.")
    hostname = (parsed.hostname or "").lower()
    if not hostname or not DOMAIN_RE.fullmatch(hostname):
        raise ValueError(f"Invalid hostname in 'base_url': {hostname!r}")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("Field 'base_url' contains an invalid port.") from exc
    return text.rstrip("/")


def validate_website_config(raw_payload: dict[str, Any]) -> dict[str, Any]:
    """Validate opt-in static website settings for a white-label tenant brand kit."""
    raw_web_candidate = raw_payload.get("website")
    raw_web: dict[str, Any] = raw_web_candidate if isinstance(raw_web_candidate, dict) else {}

    def _pick(key: str, default: Any = "") -> Any:
        if key in raw_web:
            return raw_web[key]
        if key in raw_payload:
            return raw_payload[key]
        return default

    raw_enabled = _pick("website_enabled", None)
    if raw_enabled is None:
        raw_enabled = raw_web.get("enabled", False)
    website_enabled = _coerce_bool(raw_enabled)
    site_title = assert_no_parent_brands(_pick("site_title", ""), "site_title")
    if len(site_title) > 120:
        raise ValueError("Field 'site_title' must be 120 characters or fewer.")
    raw_desc = _pick("site_description", None)
    if raw_desc is None:
        raw_desc = raw_web.get("description", "")
    site_description = assert_no_parent_brands(raw_desc, "site_description")
    if len(site_description) > 240:
        raise ValueError("Field 'site_description' must be 240 characters or fewer.")
    base_url = validate_website_base_url(_pick("base_url", ""), required=False)
    index_body = assert_no_parent_brands(_pick("index_body", ""), "index_body")
    if len(index_body) > 4000:
        raise ValueError("Field 'index_body' must be 4000 characters or fewer.")
    contact_email = assert_no_parent_brands(
        raw_web.get("contact_email") or "", "website.contact_email"
    )[:120]

    return {
        "website_enabled": website_enabled,
        "enabled": website_enabled,
        "site_title": site_title,
        "site_description": site_description,
        "description": site_description,
        "base_url": base_url,
        "index_body": index_body,
        "contact_email": contact_email,
    }


def assert_no_script_tags(value: Any, field_name: str) -> str:
    """Reject raw <script> tags or javascript: URIs in tenant site Markdown or metadata."""
    text = str(value or "").strip()
    if _SCRIPT_TAG_RE.search(text):
        raise ValueError(
            f"Field '{field_name}' contains forbidden <script> or javascript: markup."
        )
    return text


def default_site_config(
    brand_name: str,
    slug: str,
    tagline: str = "",
    support_label: str = "",
) -> dict[str, Any]:
    """Return a clean, parent-brand-free default multi-page website configuration."""
    clean_name = branding.scrub_parent_brands(brand_name) or "Operations Partner"
    clean_tagline = branding.scrub_parent_brands(tagline) or "Deterministic Field Engineering Services"
    clean_support = branding.scrub_parent_brands(support_label) or f"support@{slug}.example"
    return {
        "enabled": False,
        "title": f"{clean_name} — Field Services",
        "description": clean_tagline,
        "base_url": "",
        "contact_email": "",
        "index_body": (
            f"## {clean_name}\n\n"
            f"{clean_tagline}.\n\n"
            "We deliver on-site infrastructure dispatch, structured cabling, and verifiable handoff documentation."
        ),
        "extra_pages": [
            {
                "slug": "services",
                "title": "Services",
                "description": "On-site infrastructure dispatch and engineering capabilities.",
                "body": (
                    "## Core Field Services\n\n"
                    "- Structured cabling and rack integration\n"
                    "- Network cutover and hardware staging\n"
                    "- As-built verification and handoff packages"
                ),
                "enabled": True,
            },
            {
                "slug": "contact",
                "title": "Contact",
                "description": "Dispatch desk and partner engineering inquiries.",
                "body": (
                    "## Dispatch & Support\n\n"
                    f"Reach our operations desk at **{clean_support}** for scheduling and dispatch requests."
                ),
                "enabled": True,
            },
            {
                "slug": "terms",
                "title": "Terms",
                "description": "Service terms, SLA scope, and data isolation policy.",
                "body": (
                    "## Terms of Service\n\n"
                    f"All engagements delivered by {clean_name} are governed by the signed Statement of Work "
                    "and client-isolated artifact retention policies."
                ),
                "enabled": True,
            },
        ],
        "preview_path": "/site/",
        "preview_url": f"https://{slug}.fieldit.app/site/",
    }


def validate_site_config(
    raw_site: Any,
    *,
    slug: str,
    brand_name: str,
    tagline: str = "",
    support_label: str = "",
    existing_site: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and sanitize tenant multi-page static website settings."""
    clean_slug = validate_tenant_slug(slug)
    defaults = default_site_config(brand_name, clean_slug, tagline=tagline, support_label=support_label)
    base = dict(defaults)
    if isinstance(existing_site, dict):
        for k in ("enabled", "title", "description", "base_url", "contact_email", "index_body", "extra_pages", "last_build"):
            if k in existing_site and existing_site[k] is not None:
                base[k] = existing_site[k]

    incoming = raw_site if isinstance(raw_site, dict) else {}

    enabled_raw = incoming.get("enabled", incoming.get("site_enabled", base.get("enabled", False)))
    if isinstance(enabled_raw, str):
        enabled = enabled_raw.strip().lower() in {"1", "true", "yes", "on"}
    else:
        enabled = bool(enabled_raw)

    title = assert_no_script_tags(
        assert_no_parent_brands(
            incoming.get("title", incoming.get("site_title", base.get("title", defaults["title"]))),
            "site.title",
        ),
        "site.title",
    )[:120]
    if not title:
        title = defaults["title"]

    description = assert_no_script_tags(
        assert_no_parent_brands(
            incoming.get(
                "description",
                incoming.get("site_description", base.get("description", defaults["description"])),
            ),
            "site.description",
        ),
        "site.description",
    )[:240]

    base_url = validate_website_base_url(
        incoming.get("base_url", base.get("base_url", "")),
        required=False,
    )

    contact_email = assert_no_script_tags(
        assert_no_parent_brands(
            incoming.get("contact_email", base.get("contact_email", "")),
            "site.contact_email",
        ),
        "site.contact_email",
    )[:120]

    index_body = assert_no_script_tags(
        assert_no_parent_brands(
            incoming.get("index_body", base.get("index_body", defaults["index_body"])),
            "site.index_body",
        ),
        "site.index_body",
    )[:20000]

    raw_pages = incoming.get("extra_pages", base.get("extra_pages", defaults["extra_pages"]))
    if not isinstance(raw_pages, list):
        raise ValueError("Field 'site.extra_pages' must be a list of page objects.")
    if len(raw_pages) > MAX_EXTRA_PAGES:
        raise ValueError(f"Field 'site.extra_pages' cannot exceed {MAX_EXTRA_PAGES} pages.")

    seen_slugs: set[str] = set()
    clean_pages: list[dict[str, Any]] = []
    for idx, page in enumerate(raw_pages, start=1):
        if not isinstance(page, dict):
            raise ValueError(f"site.extra_pages[{idx - 1}] must be an object.")
        raw_p_slug = str(page.get("slug") or f"page-{idx}").strip().lower()
        raw_p_slug = re.sub(r"[^a-z0-9_-]+", "-", raw_p_slug).strip("-")
        if not raw_p_slug or not _PAGE_SLUG_RE.fullmatch(raw_p_slug):
            raise ValueError(f"Invalid page slug in site.extra_pages[{idx - 1}]: {page.get('slug')!r}")
        if raw_p_slug in _RESERVED_PARENT_SLUGS or contains_parent_brand(raw_p_slug.replace("-", " ")):
            raise ValueError(f"Restricted page slug in site.extra_pages[{idx - 1}]: {raw_p_slug!r}")
        if raw_p_slug in seen_slugs:
            raise ValueError(f"Duplicate page slug in site.extra_pages: {raw_p_slug!r}")
        seen_slugs.add(raw_p_slug)

        p_title = assert_no_script_tags(
            assert_no_parent_brands(page.get("title") or raw_p_slug.title(), f"site.extra_pages[{raw_p_slug}].title"),
            f"site.extra_pages[{raw_p_slug}].title",
        )[:120]
        p_desc = assert_no_script_tags(
            assert_no_parent_brands(page.get("description") or "", f"site.extra_pages[{raw_p_slug}].description"),
            f"site.extra_pages[{raw_p_slug}].description",
        )[:240]
        p_body = assert_no_script_tags(
            assert_no_parent_brands(page.get("body") or "", f"site.extra_pages[{raw_p_slug}].body"),
            f"site.extra_pages[{raw_p_slug}].body",
        )[:20000]
        p_enabled_raw = page.get("enabled", True)
        if isinstance(p_enabled_raw, str):
            p_enabled = p_enabled_raw.strip().lower() in {"1", "true", "yes", "on"}
        else:
            p_enabled = bool(p_enabled_raw)

        clean_pages.append({
            "slug": raw_p_slug,
            "title": p_title,
            "description": p_desc,
            "body": p_body,
            "enabled": p_enabled,
        })

    result: dict[str, Any] = {
        "enabled": enabled,
        "title": title,
        "description": description,
        "base_url": base_url,
        "contact_email": contact_email,
        "index_body": index_body,
        "extra_pages": clean_pages,
        "preview_path": "/site/",
        "preview_url": f"https://{clean_slug}.fieldit.app/site/",
    }
    if isinstance(base.get("last_build"), dict):
        result["last_build"] = dict(base["last_build"])
    return result


def validate_tenant_slug(slug: Any) -> str:
    """Validate a canonical lowercase tenant slug (fail-closed on reserved/invalid slugs)."""
    raw = str(slug or "").strip()
    if not raw or not TENANT_SLUG_RE.fullmatch(raw):
        raise ValueError(
            "Invalid tenant slug: must be 2-48 lowercase alphanumeric characters or hyphens (starting with a-z0-9)."
        )
    if raw in _RESERVED_PARENT_SLUGS or contains_parent_brand(raw.replace("-", " ")):
        raise ValueError(f"Tenant slug {raw!r} is reserved and cannot be used for white-label tenants.")
    return raw


def _validate_hex(color: Any, field_name: str) -> str:
    val = str(color or "").strip()
    if not HEX_COLOR_RE.fullmatch(val):
        raise ValueError(f"Invalid hex color for '{field_name}': expected #RRGGBB, got {val!r}")
    return val.upper()


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    rgb = color_utils.parse_hex_rgb(hex_color)
    if rgb is None:
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    return rgb


def _rgb_to_hex(r: float | int, g: float | int, b: float | int) -> str:
    return color_utils.rgb_to_hex((r, g, b))


def _mix_hex(hex_a: str, hex_b: str, weight_b: float) -> str:
    return color_utils.mix_hex(hex_a, hex_b, weight_b)


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.2 relative luminance for a #RRGGBB hex color."""
    return color_utils.relative_luminance(_hex_to_rgb(hex_color))


def contrast_ratio(
    fg_hex: str,
    bg_hex: str,
    *,
    round_digits: int | None = None,
) -> float:
    """Return WCAG 2.2 contrast ratio (1.0 to 21.0) between two #RRGGBB colors."""
    return color_utils.contrast_ratio(
        _hex_to_rgb(fg_hex),
        _hex_to_rgb(bg_hex),
        round_digits=round_digits,
    )


def _best_accessible_fg(bg_hex: str, dark_opt: str = "#0B0A10", light_opt: str = "#F8FAFC") -> str:
    c_dark = contrast_ratio(dark_opt, bg_hex)
    c_light = contrast_ratio(light_opt, bg_hex)
    return dark_opt if c_dark >= c_light else light_opt


def _ensure_min_contrast(fg_hex: str, bg_hex: str, target: float, toward_hex: str) -> str:
    """Nudge fg_hex toward toward_hex until it meets target WCAG 2.2 contrast against bg_hex."""
    if contrast_ratio(fg_hex, bg_hex) >= target:
        return fg_hex
    best = fg_hex
    for step in range(1, 21):
        cand = _mix_hex(fg_hex, toward_hex, step / 20.0)
        best = cand
        if contrast_ratio(cand, bg_hex) >= target:
            return cand
    return best


def derive_theme_tokens(
    primary: str = "#38BDF8",
    secondary: str = "#818CF8",
    canvas: str = "#0B0D14",
    surface: str = "#111827",
    font_display: str = "Space Grotesk",
    font_body: str = "Inter",
    font_mono: str = "JetBrains Mono",
) -> dict[str, str]:
    """Derive a complete Dark Engineering Minimalism token palette with WCAG AA contrast."""
    p = _validate_hex(primary, "primary")
    s = _validate_hex(secondary, "secondary")
    c = _validate_hex(canvas, "canvas")
    sf = _validate_hex(surface, "surface")

    f_disp = font_display if font_display in ALLOWED_FONTS["display"] else "Space Grotesk"
    f_body = font_body if font_body in ALLOWED_FONTS["body"] else "Inter"
    f_mono = font_mono if font_mono in ALLOWED_FONTS["mono"] else "JetBrains Mono"

    is_dark = relative_luminance(c) < 0.25
    text_primary = "#F8FAFC" if is_dark else "#0F172A"
    text_secondary_seed = "#CBD5E1" if is_dark else "#334155"
    text_muted_seed = "#94A3B8" if is_dark else "#475569"

    text_primary = _ensure_min_contrast(text_primary, sf, 7.0, "#FFFFFF" if is_dark else "#000000")
    text_secondary = _ensure_min_contrast(text_secondary_seed, sf, 4.5, "#FFFFFF" if is_dark else "#000000")
    text_muted = _ensure_min_contrast(text_muted_seed, sf, 4.5, "#FFFFFF" if is_dark else "#000000")

    surface_hover = _mix_hex(sf, "#FFFFFF" if is_dark else "#000000", 0.06)
    border_hairline = _mix_hex(sf, "#94A3B8" if is_dark else "#475569", 0.22)
    border_hover = _mix_hex(sf, "#CBD5E1" if is_dark else "#1E293B", 0.38)
    accent_ice = _ensure_min_contrast(_mix_hex(p, "#FFFFFF", 0.35), sf, 4.5, "#FFFFFF")

    on_primary = _best_accessible_fg(p)
    on_secondary = _best_accessible_fg(s)

    br, bg_g, bb = _hex_to_rgb(border_hairline)
    grid_line = f"rgba({br}, {bg_g}, {bb}, 0.30)"

    return {
        "bg_canvas": c,
        "bg_panel": sf,
        "bg_panel_hover": surface_hover,
        "border_hairline": border_hairline,
        "border_hover": border_hover,
        "accent_primary": p,
        "accent_secondary": s,
        "accent_ice": accent_ice,
        "text_primary": text_primary,
        "text_secondary": text_secondary,
        "text_muted": text_muted,
        "on_primary": on_primary,
        "on_secondary": on_secondary,
        "grid_line": grid_line,
        "font_display": f_disp,
        "font_body": f_body,
        "font_mono": f_mono,
    }


def evaluate_wcag_contrast(tokens: dict[str, str]) -> dict[str, Any]:
    """Evaluate WCAG 2.2 AA contrast ratios across key derived UI pairs."""
    pairs = [
        ("text_on_canvas", "Primary Text / Canvas", tokens["text_primary"], tokens["bg_canvas"], 4.5),
        ("text_on_panel", "Primary Text / Surface", tokens["text_primary"], tokens["bg_panel"], 4.5),
        ("secondary_on_panel", "Secondary Text / Surface", tokens["text_secondary"], tokens["bg_panel"], 4.5),
        ("muted_on_panel", "Muted Text / Surface", tokens["text_muted"], tokens["bg_panel"], 4.5),
        ("primary_on_panel", "Primary Accent / Surface", tokens["accent_primary"], tokens["bg_panel"], 3.0),
        ("secondary_accent_on_panel", "Secondary Accent / Surface", tokens["accent_secondary"], tokens["bg_panel"], 3.0),
        ("on_primary_btn", "Button Text / Primary Accent", tokens["on_primary"], tokens["accent_primary"], 4.5),
        ("on_secondary_btn", "Button Text / Secondary Accent", tokens["on_secondary"], tokens["accent_secondary"], 4.5),
    ]
    checks: list[dict[str, Any]] = []
    all_pass = True
    for key, label, fg, bg, threshold in pairs:
        raw_ratio = contrast_ratio(fg, bg)
        passed = raw_ratio >= threshold
        if not passed:
            all_pass = False
        checks.append({
            "key": key,
            "label": label,
            "fg": fg,
            "bg": bg,
            "ratio": round(raw_ratio, 2),
            "threshold": threshold,
            "pass_aa": passed,
            "grade": "AAA" if raw_ratio >= 7.0 else ("AA" if passed else "FAIL"),
        })
    return {
        "passes_aa": all_pass,
        "checks": checks,
    }


def tokens_to_css_vars(tokens: dict[str, str]) -> dict[str, str]:
    """Map derived tokens to FlightDeck CSS custom properties."""
    return {
        "--fd-bg-canvas": tokens["bg_canvas"],
        "--fd-bg-panel": tokens["bg_panel"],
        "--fd-bg-panel-hover": tokens["bg_panel_hover"],
        "--fd-border-hairline": tokens["border_hairline"],
        "--fd-border-hover": tokens["border_hover"],
        "--fd-accent-cyan": tokens["accent_primary"],
        "--fd-accent-magenta": tokens["accent_secondary"],
        "--fd-accent-ice": tokens["accent_ice"],
        "--fd-text-primary": tokens["text_primary"],
        "--fd-text-secondary": tokens["text_secondary"],
        "--fd-text-muted": tokens["text_muted"],
        "--fd-on-primary": tokens["on_primary"],
        "--fd-on-secondary": tokens["on_secondary"],
        "--fd-grid-line": tokens["grid_line"],
        "--fd-font-display": f"'{tokens['font_display']}', sans-serif",
        "--fd-font-body": f"'{tokens['font_body']}', sans-serif",
        "--fd-font-mono": f"'{tokens['font_mono']}', monospace",
    }


def _brand_monogram(brand_name: str) -> str:
    cleaned = branding.scrub_parent_brands(brand_name)
    words = [w for w in re.split(r"[^A-Za-z0-9]+", cleaned) if w]
    if not words:
        return "OP"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


def generate_emblem_svg(brand_name: str, tokens: dict[str, str], style: str = "compass-grid") -> str:
    """Generate a crisp, tenant-parameterized geometric SVG emblem (zero parent marks)."""
    safe_name = xml_escape(branding.scrub_parent_brands(brand_name) or "Operations Partner")
    mono = xml_escape(_brand_monogram(brand_name))
    p = tokens["accent_primary"]
    s = tokens["accent_secondary"]
    bg = tokens["bg_canvas"]
    bd = tokens["border_hairline"]
    bh = tokens["border_hover"]
    txt = tokens["text_primary"]

    if style == "hex-frame":
        inner = (
            f'<polygon points="32,4 56,18 56,46 32,60 8,46 8,18" fill="{bg}" stroke="{bd}" stroke-width="1.5"/>'
            f'<polygon points="32,11 49,21 49,43 32,53 15,43 15,21" fill="none" stroke="{p}" stroke-width="1.5"/>'
            f'<line x1="32" y1="4" x2="32" y2="11" stroke="{s}" stroke-width="1.5"/>'
            f'<line x1="32" y1="53" x2="32" y2="60" stroke="{s}" stroke-width="1.5"/>'
            f'<text x="32" y="36" text-anchor="middle" fill="{txt}" font-family="Space Grotesk, Inter, sans-serif" '
            f'font-size="14" font-weight="700" letter-spacing="1">{mono}</text>'
        )
    elif style == "precision-monogram":
        inner = (
            f'<rect x="5" y="5" width="54" height="54" rx="10" fill="{bg}" stroke="{bd}" stroke-width="1.5"/>'
            f'<path d="M5 17 V9 A4 4 0 0 1 9 5 H17" fill="none" stroke="{p}" stroke-width="2"/>'
            f'<path d="M47 5 H55 A4 4 0 0 1 59 9 V17" fill="none" stroke="{p}" stroke-width="2"/>'
            f'<path d="M5 47 V55 A4 4 0 0 0 9 59 H17" fill="none" stroke="{s}" stroke-width="2"/>'
            f'<path d="M47 59 H55 A4 4 0 0 0 59 55 V47" fill="none" stroke="{s}" stroke-width="2"/>'
            f'<text x="32" y="38" text-anchor="middle" fill="{txt}" font-family="Space Grotesk, Inter, sans-serif" '
            f'font-size="18" font-weight="700" letter-spacing="1.5">{mono}</text>'
        )
    elif style == "orbital-aperture":
        inner = (
            f'<circle cx="32" cy="32" r="27" fill="{bg}" stroke="{bd}" stroke-width="1.5"/>'
            f'<circle cx="32" cy="32" r="20" fill="none" stroke="{p}" stroke-width="1.5" stroke-dasharray="18 6"/>'
            f'<circle cx="32" cy="32" r="12" fill="none" stroke="{s}" stroke-width="1.5" stroke-dasharray="10 5"/>'
            f'<line x1="32" y1="2" x2="32" y2="10" stroke="{p}" stroke-width="1.5"/>'
            f'<line x1="32" y1="54" x2="32" y2="62" stroke="{p}" stroke-width="1.5"/>'
            f'<line x1="2" y1="32" x2="10" y2="32" stroke="{s}" stroke-width="1.5"/>'
            f'<line x1="54" y1="32" x2="62" y2="32" stroke="{s}" stroke-width="1.5"/>'
            f'<circle cx="32" cy="32" r="4" fill="{p}"/>'
        )
    elif style == "isometric-cube":
        inner = (
            f'<polygon points="32,6 56,19 56,45 32,58 8,45 8,19" fill="{bg}" stroke="{bd}" stroke-width="1.5"/>'
            f'<polygon points="32,10 52,21 32,32 12,21" fill="{p}" fill-opacity="0.22" stroke="{p}" stroke-width="1.5"/>'
            f'<polygon points="12,21 32,32 32,54 12,43" fill="{s}" fill-opacity="0.16" stroke="{s}" stroke-width="1.5"/>'
            f'<polygon points="52,21 32,32 32,54 52,43" fill="none" stroke="{bh}" stroke-width="1.5"/>'
            f'<circle cx="32" cy="32" r="2.5" fill="{txt}"/>'
        )
    else:  # compass-grid
        inner = (
            f'<circle cx="32" cy="32" r="28" fill="{bg}" stroke="{bd}" stroke-dasharray="3 3" stroke-width="1"/>'
            f'<circle cx="32" cy="32" r="20" fill="none" stroke="{bh}" stroke-width="1"/>'
            f'<line x1="32" y1="2" x2="32" y2="8" stroke="{p}" stroke-width="1.5"/>'
            f'<line x1="32" y1="56" x2="32" y2="62" stroke="{p}" stroke-width="1.5"/>'
            f'<line x1="2" y1="32" x2="8" y2="32" stroke="{s}" stroke-width="1.5"/>'
            f'<line x1="56" y1="32" x2="62" y2="32" stroke="{s}" stroke-width="1.5"/>'
            f'<polygon points="32,10 37,32 32,27 27,32" fill="{p}"/>'
            f'<polygon points="32,54 37,32 32,37 27,32" fill="none" stroke="{p}" stroke-width="1.25"/>'
            f'<polygon points="54,32 32,37 37,32 32,27" fill="{s}"/>'
            f'<polygon points="10,32 32,37 27,32 32,27" fill="none" stroke="{s}" stroke-width="1.25"/>'
            f'<circle cx="32" cy="32" r="2.5" fill="{bg}" stroke="{txt}" stroke-width="1.5"/>'
        )

    return (
        f'<svg xmlns="{svg_sanitizer._SVG_NS}" viewBox="0 0 64 64" width="64" height="64" role="img" aria-label="{safe_name} emblem">'
        f"{inner}</svg>"
    )


def generate_wordmark_svg(
    brand_name: str,
    workspace_title: str,
    tokens: dict[str, str],
    style: str = "compass-grid",
) -> str:
    """Generate a horizontal brand lockup SVG (emblem + brand name + workspace subtitle)."""
    safe_brand = xml_escape(branding.scrub_parent_brands(brand_name) or "Operations Partner")
    safe_sub = xml_escape(branding.scrub_parent_brands(workspace_title) or "OPERATIONS COMMAND")
    p = tokens["accent_primary"]
    s = tokens["accent_secondary"]
    bg = tokens["bg_canvas"]
    bd = tokens["border_hairline"]
    txt = tokens["text_primary"]
    mono = xml_escape(_brand_monogram(brand_name))

    return (
        f'<svg xmlns="{svg_sanitizer._SVG_NS}" viewBox="0 0 360 64" width="360" height="64" role="img" aria-label="{safe_brand} wordmark">'
        f'<rect x="1" y="1" width="358" height="62" rx="8" fill="{bg}" stroke="{bd}" stroke-width="1"/>'
        f'<rect x="12" y="12" width="40" height="40" rx="6" fill="none" stroke="{p}" stroke-width="1.5"/>'
        f'<path d="M12 20 V12 H20 M44 12 H52 V20 M12 44 V52 H20 M44 52 H52 V44" fill="none" stroke="{s}" stroke-width="2"/>'
        f'<text x="32" y="37" text-anchor="middle" fill="{txt}" font-family="Space Grotesk, Inter, sans-serif" font-size="14" font-weight="700">{mono}</text>'
        f'<text x="68" y="31" fill="{txt}" font-family="Space Grotesk, Inter, sans-serif" font-size="18" font-weight="700">{safe_brand[:28]}</text>'
        f'<text x="68" y="48" fill="{p}" font-family="JetBrains Mono, monospace" font-size="10" letter-spacing="2">{safe_sub[:34]}</text>'
        f"</svg>"
    )


def generate_favicon_svg(brand_name: str, tokens: dict[str, str], style: str = "compass-grid") -> str:
    """Generate a compact 32x32 geometric SVG favicon."""
    safe_name = xml_escape(branding.scrub_parent_brands(brand_name) or "Partner")
    mono = xml_escape(_brand_monogram(brand_name))
    p = tokens["accent_primary"]
    s = tokens["accent_secondary"]
    bg = tokens["bg_canvas"]
    txt = tokens["text_primary"]
    return (
        f'<svg xmlns="{svg_sanitizer._SVG_NS}" viewBox="0 0 32 32" width="32" height="32" role="img" aria-label="{safe_name} icon">'
        f'<rect x="1" y="1" width="30" height="30" rx="6" fill="{bg}" stroke="{p}" stroke-width="1.5"/>'
        f'<line x1="6" y1="27" x2="26" y2="27" stroke="{s}" stroke-width="1.5"/>'
        f'<text x="16" y="21" text-anchor="middle" fill="{txt}" font-family="Space Grotesk, Inter, sans-serif" font-size="12" font-weight="700">{mono}</text>'
        f"</svg>"
    )


def generate_hero_backdrop_svg(tokens: dict[str, str], pattern: str = "coordinate-grid") -> str:
    """Generate a high-level schematic SVG backdrop for the Launchpad hero."""
    bg = tokens["bg_canvas"]
    bd = tokens["border_hairline"]
    p = tokens["accent_primary"]
    s = tokens["accent_secondary"]

    lines: list[str] = [
        f'<rect width="960" height="220" fill="{bg}"/>',
        f'<defs><pattern id="fd-grid" width="32" height="32" patternUnits="userSpaceOnUse">'
        f'<path d="M 32 0 L 0 0 0 32" fill="none" stroke="{bd}" stroke-width="0.75" opacity="0.55"/>'
        f"</pattern></defs>",
        '<rect width="960" height="220" fill="url(#fd-grid)"/>',
    ]
    if pattern == "blueprint-datum":
        lines.extend([
            f'<line x1="0" y1="110" x2="960" y2="110" stroke="{bd}" stroke-width="1" stroke-dasharray="6 4"/>',
            f'<line x1="480" y1="0" x2="480" y2="220" stroke="{bd}" stroke-width="1" stroke-dasharray="6 4"/>',
            f'<circle cx="480" cy="110" r="78" fill="none" stroke="{p}" stroke-width="1" opacity="0.35"/>',
            f'<circle cx="480" cy="110" r="118" fill="none" stroke="{s}" stroke-width="1" stroke-dasharray="4 6" opacity="0.3"/>',
            f'<path d="M24 24 H56 M24 24 V56 M936 24 H904 M936 24 V56 M24 196 H56 M24 196 V164 M936 196 H904 M936 196 V164" fill="none" stroke="{p}" stroke-width="1.5" opacity="0.65"/>',
        ])
    elif pattern == "circuit-matrix":
        lines.extend([
            f'<path d="M0 44 H140 L172 76 H320 M960 44 H820 L788 76 H640" fill="none" stroke="{p}" stroke-width="1.25" opacity="0.45"/>',
            f'<path d="M0 176 H180 L212 144 H350 M960 176 H780 L748 144 H610" fill="none" stroke="{s}" stroke-width="1.25" opacity="0.4"/>',
            f'<circle cx="320" cy="76" r="3" fill="{p}" opacity="0.7"/>',
            f'<circle cx="640" cy="76" r="3" fill="{p}" opacity="0.7"/>',
            f'<circle cx="350" cy="144" r="3" fill="{s}" opacity="0.7"/>',
            f'<circle cx="610" cy="144" r="3" fill="{s}" opacity="0.7"/>',
        ])
    else:  # coordinate-grid
        lines.extend([
            f'<line x1="32" y1="24" x2="928" y2="24" stroke="{bd}" stroke-width="1"/>',
            f'<line x1="32" y1="196" x2="928" y2="196" stroke="{bd}" stroke-width="1"/>',
            f'<path d="M32 36 V24 H44 M916 24 H928 V36" fill="none" stroke="{p}" stroke-width="1.5"/>',
            f'<path d="M32 184 V196 H44 M916 196 H928 V184" fill="none" stroke="{s}" stroke-width="1.5"/>',
            f'<rect x="380" y="36" width="200" height="148" rx="4" fill="none" stroke="{p}" stroke-width="0.9" stroke-dasharray="4 4" opacity="0.35"/>',
        ])

    return (
        f'<svg xmlns="{svg_sanitizer._SVG_NS}" viewBox="0 0 960 220" width="960" height="220" role="img" aria-label="Workspace schematic backdrop">'
        + "".join(lines)
        + "</svg>"
    )


def generate_card_motif_svg(tokens: dict[str, str], variant: str = "primary") -> str:
    """Generate a Launchpad card precision schematic motif SVG."""
    accent = tokens["accent_primary"] if variant == "primary" else tokens["accent_secondary"]
    bd = tokens["border_hairline"]
    return (
        f'<svg xmlns="{svg_sanitizer._SVG_NS}" viewBox="0 0 240 24" width="240" height="24" role="img" aria-label="Card schematic motif">'
        f'<line x1="0" y1="12" x2="180" y2="12" stroke="{bd}" stroke-width="1"/>'
        f'<line x1="0" y1="12" x2="64" y2="12" stroke="{accent}" stroke-width="2"/>'
        f'<rect x="190" y="8" width="8" height="8" rx="1" fill="none" stroke="{accent}" stroke-width="1.25"/>'
        f'<line x1="204" y1="12" x2="224" y2="12" stroke="{bd}" stroke-width="1"/>'
        f'<circle cx="232" cy="12" r="3" fill="{accent}"/>'
        f"</svg>"
    )


def generate_svg_asset_pack(
    identity: dict[str, str],
    tokens: dict[str, str],
    emblem_style: str = "compass-grid",
    backdrop_style: str = "coordinate-grid",
) -> dict[str, str]:
    """Generate the complete parameterized SVG visual pack for a white-label tenant."""
    brand_name = identity.get("brand_name") or "Operations Partner"
    workspace_title = identity.get("workspace_title") or "OPERATIONS COMMAND"
    return {
        "emblem": generate_emblem_svg(brand_name, tokens, style=emblem_style),
        "wordmark": generate_wordmark_svg(brand_name, workspace_title, tokens, style=emblem_style),
        "favicon": generate_favicon_svg(brand_name, tokens, style=emblem_style),
        "hero_backdrop": generate_hero_backdrop_svg(tokens, pattern=backdrop_style),
        "card_motif": generate_card_motif_svg(tokens, variant="primary"),
    }


def sanitize_brand_svg(raw_bytes: bytes) -> bytes:
    """Strictly sanitize an uploaded SVG, stripping scripts, handlers, external refs, and XXE."""
    if not raw_bytes:
        raise ValueError("Empty SVG payload.")
    if len(raw_bytes) > MAX_SVG_UPLOAD_BYTES:
        raise ValueError(f"SVG exceeds maximum allowed size of {MAX_SVG_UPLOAD_BYTES} bytes.")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("SVG must be valid UTF-8 text.") from exc
    return branding.validate_and_sanitize_brand_svg(text).encode("utf-8")


def validate_uploaded_asset(
    slot: str,
    filename: str,
    content_type: str,
    raw_bytes: bytes,
) -> tuple[str, str, bytes]:
    """Validate slot, MIME/magic-bytes, size, and sanitize SVG for tenant asset upload.

    Returns (canonical_ext, canonical_content_type, sanitized_bytes).
    """
    clean_slot = str(slot or "").strip().lower()
    if clean_slot not in ALLOWED_ASSET_SLOTS:
        raise ValueError(f"Invalid asset slot {slot!r}. Allowed: {', '.join(sorted(ALLOWED_ASSET_SLOTS))}.")

    if not raw_bytes:
        raise ValueError("Asset file is empty.")

    ctype = str(content_type or "").split(";", 1)[0].strip().lower()
    ext = os.path.splitext(str(filename or "").strip())[1].lower()

    is_svg = ctype == "image/svg+xml" or ext == ".svg"
    is_png = ctype == "image/png" or ext == ".png"
    is_webp = ctype == "image/webp" or ext == ".webp"

    if is_svg:
        sanitized = sanitize_brand_svg(raw_bytes)
        return ".svg", "image/svg+xml", sanitized

    if is_png:
        if len(raw_bytes) > MAX_RASTER_UPLOAD_BYTES:
            raise ValueError(f"PNG asset exceeds maximum size of {MAX_RASTER_UPLOAD_BYTES} bytes.")
        if not raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("File does not match PNG magic header.")
        return ".png", "image/png", raw_bytes

    if is_webp:
        if len(raw_bytes) > MAX_RASTER_UPLOAD_BYTES:
            raise ValueError(f"WebP asset exceeds maximum size of {MAX_RASTER_UPLOAD_BYTES} bytes.")
        if len(raw_bytes) < 12 or raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WEBP":
            raise ValueError("File does not match WebP magic header.")
        return ".webp", "image/webp", raw_bytes

    raise ValueError("Unsupported asset format. Allowed formats: SVG, PNG, WebP.")


def decode_base64_asset(b64_payload: str) -> bytes:
    """Decode a raw or data-URI base64 string into bytes."""
    raw = str(b64_payload or "").strip()
    if "," in raw and raw.lower().startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid base64 asset payload.") from exc


def _tenants_root() -> str:
    return os.path.join(db.DATA_DIR, "tenants")


def _tenant_dir(slug: str) -> str:
    clean = validate_tenant_slug(slug)
    return safe_join(_tenants_root(), clean)


def _parse_isolation_mode_value(raw_mode: Any) -> bool | None:
    """Return True if mode signals isolated, False if explicitly STANDARD/INTERNAL, None if omitted/blank."""
    if raw_mode is None:
        return None
    text = str(raw_mode).strip()
    if not text:
        return None
    norm = re.sub(r"^\[+|\]+$", "", text).strip().upper()
    norm = re.sub(r"[\s_-]+", "-", norm)
    if norm in ("STANDARD", "INTERNAL"):
        return False
    return True


def _parse_isolated_flag_value(raw_flag: Any) -> bool | None:
    """Return True/False if explicitly provided, or None if omitted/None/blank string."""
    if raw_flag is None:
        return None
    if isinstance(raw_flag, bool):
        return raw_flag
    if isinstance(raw_flag, int):
        return raw_flag != 0
    if isinstance(raw_flag, str):
        s = raw_flag.strip().lower()
        if not s:
            return None
        if s in ("false", "0", "no", "n"):
            return False
        return True
    return bool(raw_flag)


def _resolve_brand_isolation(
    raw_payload: dict[str, Any],
    existing_isolated: bool = False,
) -> tuple[bool, str]:
    """Resolve (isolated, isolation_mode) preserving existing_isolated when omitted from partial updates."""
    flag_val = _parse_isolated_flag_value(raw_payload.get("isolated"))
    mode_val = _parse_isolation_mode_value(raw_payload.get("isolation_mode"))
    class_val = _parse_isolation_mode_value(raw_payload.get("classification"))

    explicit_values = [v for v in (flag_val, mode_val, class_val) if v is not None]
    if not explicit_values:
        is_iso = bool(existing_isolated)
    elif any(explicit_values):
        is_iso = True
    else:
        is_iso = False
    return is_iso, ("CLIENT-ISOLATED" if is_iso else "STANDARD")


def resolve_persisted_tenant_isolation_state(slug: str) -> tuple[bool, bool]:
    """Return (persisted, isolated) distinguishing unsaved rows from persisted CLIENT-ISOLATED or corrupt records.

    - Missing row (LookupError) -> (False, False)
    - Corrupt/unreadable record (ValueError, OSError, JSONDecodeError, non-dict) -> fail closed as (True, True)
    - Persisted record -> (True, <is_isolated>)
    """
    try:
        persisted = load_tenant_brand(slug)
    except LookupError:
        return False, False
    except (ValueError, OSError, json.JSONDecodeError):
        return True, True
    if not isinstance(persisted, dict):
        return True, True
    is_iso, _ = _resolve_brand_isolation(persisted, existing_isolated=False)
    if is_iso:
        return True, True
    for flag_key in ("client_isolated", "is_client_isolated"):
        if _parse_isolated_flag_value(persisted.get(flag_key)) is True:
            return True, True
    if _parse_isolation_mode_value(persisted.get("isolation")) is True:
        return True, True
    return True, False


def resolve_persisted_tenant_isolation(slug: str) -> bool:
    """Fail-closed check returning True if the persisted tenant brand is missing, unreadable, or CLIENT-ISOLATED."""
    persisted, isolated = resolve_persisted_tenant_isolation_state(slug)
    return (not persisted) or isolated


def build_brand_kit_payload(
    slug: str,
    raw_payload: dict[str, Any],
    existing_custom_assets: dict[str, Any] | None = None,
    existing_site: dict[str, Any] | None = None,
    existing_isolated: bool = False,
) -> dict[str, Any]:
    """Validate inputs, derive WCAG-checked tokens, and assemble a complete white-label brand kit."""
    clean_slug = validate_tenant_slug(slug)

    raw_id_candidate = raw_payload.get("identity")
    raw_id: dict[str, Any] = raw_id_candidate if isinstance(raw_id_candidate, dict) else raw_payload
    brand_name = assert_no_parent_brands(
        raw_id.get("brand_name") or raw_payload.get("brand_name") or "", "brand_name"
    )
    if not brand_name:
        raise ValueError("Field 'brand_name' is required.")
    if len(brand_name) > 80:
        raise ValueError("Field 'brand_name' must be 80 characters or fewer.")

    workspace_title = assert_no_parent_brands(
        raw_id.get("workspace_title") or raw_payload.get("workspace_title") or "OPERATIONS COMMAND",
        "workspace_title",
    )[:64]
    tagline = assert_no_parent_brands(
        raw_id.get("tagline") or raw_payload.get("tagline") or "Deterministic Engineering Pipeline",
        "tagline",
    )[:140]
    domain = assert_no_parent_brands(
        raw_id.get("domain") or raw_payload.get("domain") or "",
        "domain",
    ).lower()
    if domain and not DOMAIN_RE.fullmatch(domain):
        raise ValueError(f"Invalid domain format: {domain!r}")

    footer_label = assert_no_parent_brands(
        raw_id.get("footer_label") or raw_payload.get("footer_label") or f"{brand_name} · Private Workspace",
        "footer_label",
    )[:120]
    support_label = assert_no_parent_brands(
        raw_id.get("support_label") or raw_payload.get("support_label") or "",
        "support_label",
    )[:120]
    legal_entity = assert_no_parent_brands(
        raw_id.get("legal_entity") or raw_payload.get("legal_entity") or "",
        "legal_entity",
    )[:120]
    raw_street_address = assert_no_parent_brands(
        raw_id.get("street_address") or raw_payload.get("street_address") or "",
        "street_address",
    )
    raw_address = assert_no_parent_brands(
        raw_id.get("address") or raw_payload.get("address") or "",
        "address",
    )
    address = (raw_address or raw_street_address)[:160]
    street_address = (raw_street_address or raw_address)[:200]
    phone = assert_no_parent_brands(
        raw_id.get("phone") or raw_payload.get("phone") or "",
        "phone",
    )[:40]
    industry = assert_no_parent_brands(
        raw_id.get("industry") or raw_payload.get("industry") or "",
        "industry",
    )[:80]
    core_services = assert_no_parent_brands(
        raw_id.get("core_services") or raw_payload.get("core_services") or "",
        "core_services",
    )[:300]
    brand_tone = assert_no_parent_brands(
        raw_id.get("brand_tone") or raw_payload.get("brand_tone") or "",
        "brand_tone",
    )[:80]

    identity = {
        "brand_name": brand_name,
        "workspace_title": workspace_title,
        "tagline": tagline,
        "domain": domain,
        "footer_label": footer_label,
        "support_label": support_label,
        "legal_entity": legal_entity,
        "address": address,
        "street_address": street_address,
        "phone": phone,
        "industry": industry,
        "core_services": core_services,
        "brand_tone": brand_tone,
    }

    raw_schemas = raw_payload.get("document_schemas")
    if isinstance(raw_schemas, list):
        document_schemas = [
            str(s).strip()
            for s in raw_schemas
            if isinstance(s, str) and str(s).strip() in ALLOWED_DOCUMENT_SCHEMA_IDS
        ]
    else:
        document_schemas = list(DEFAULT_DOCUMENT_SCHEMAS)

    raw_theme_candidate = raw_payload.get("theme")
    raw_theme: dict[str, Any] = raw_theme_candidate if isinstance(raw_theme_candidate, dict) else raw_payload
    preset_id = str(raw_theme.get("preset_id") or "").strip()
    preset_match = next((p for p in CURATED_PRESETS if p["id"] == preset_id), None)

    primary = raw_theme.get("primary") or (preset_match["primary"] if preset_match else "#38BDF8")
    secondary = raw_theme.get("secondary") or (preset_match["secondary"] if preset_match else "#818CF8")
    canvas = raw_theme.get("canvas") or (preset_match["canvas"] if preset_match else "#0B0D14")
    surface = raw_theme.get("surface") or (preset_match["surface"] if preset_match else "#111827")
    font_display = str(raw_theme.get("font_display") or "Space Grotesk")
    font_body = str(raw_theme.get("font_body") or "Inter")
    font_mono = str(raw_theme.get("font_mono") or "JetBrains Mono")

    tokens = derive_theme_tokens(
        primary=primary,
        secondary=secondary,
        canvas=canvas,
        surface=surface,
        font_display=font_display,
        font_body=font_body,
        font_mono=font_mono,
    )
    wcag = evaluate_wcag_contrast(tokens)
    css_vars = tokens_to_css_vars(tokens)

    raw_visuals_candidate = raw_payload.get("visuals")
    raw_visuals: dict[str, Any] = raw_visuals_candidate if isinstance(raw_visuals_candidate, dict) else raw_payload
    emblem_style = str(
        raw_visuals.get("emblem_style")
        or (preset_match["emblem_style"] if preset_match else "compass-grid")
    ).strip()
    if emblem_style not in ALLOWED_EMBLEM_STYLES:
        emblem_style = "compass-grid"

    backdrop_style = str(
        raw_visuals.get("backdrop_style")
        or (preset_match["backdrop_style"] if preset_match else "coordinate-grid")
    ).strip()
    if backdrop_style not in ALLOWED_BACKDROP_STYLES:
        backdrop_style = "coordinate-grid"

    svg_pack = generate_svg_asset_pack(
        identity=identity,
        tokens=tokens,
        emblem_style=emblem_style,
        backdrop_style=backdrop_style,
    )

    custom_assets = dict(existing_custom_assets or {})
    asset_urls = {
        slot: f"/api/tenants/{clean_slug}/assets/{slot}"
        for slot in sorted(custom_assets.keys())
    }
    generated_urls = {
        slot: f"/api/tenants/{clean_slug}/assets/{slot}?generated=1"
        for slot in sorted(GENERATED_ASSET_SLOTS)
    }

    dossier_val = raw_payload.get("dossier")
    raw_dossier: dict[str, Any] = dossier_val if isinstance(dossier_val, dict) else {}
    dossier = {
        "legal_entity": assert_no_parent_brands(
            raw_dossier.get("legal_entity") or raw_payload.get("legal_entity") or "",
            "legal_entity",
        )[:120],
        "industry": assert_no_parent_brands(
            raw_dossier.get("industry") or raw_payload.get("industry") or industry,
            "industry",
        )[:80],
        "phone": assert_no_parent_brands(
            raw_dossier.get("phone") or raw_payload.get("phone") or phone,
            "phone",
        )[:40],
        "address": assert_no_parent_brands(
            raw_dossier.get("address") or raw_payload.get("address") or address,
            "address",
        )[:160],
        "services": assert_no_parent_brands(
            raw_dossier.get("services") or raw_payload.get("services") or "",
            "services",
        )[:500],
        "brand_tone": assert_no_parent_brands(
            raw_dossier.get("brand_tone") or raw_payload.get("brand_tone") or "Technical Precision",
            "brand_tone",
        )[:60],
    }

    schemas_val = raw_payload.get("schemas")
    raw_schemas: dict[str, Any] = schemas_val if isinstance(schemas_val, dict) else {}
    schemas = {
        "website_url": assert_no_parent_brands(
            raw_schemas.get("website_url") or raw_payload.get("website_url") or "",
            "website_url",
        )[:200],
        "doc_issuer": assert_no_parent_brands(
            raw_schemas.get("doc_issuer") or raw_payload.get("doc_issuer") or footer_label,
            "doc_issuer",
        )[:140],
        "doc_template": assert_no_parent_brands(
            raw_schemas.get("doc_template") or raw_payload.get("doc_template") or "whitelabel_brand_kit",
            "doc_template",
        )[:60],
        "doc_footer_note": assert_no_parent_brands(
            raw_schemas.get("doc_footer_note") or raw_payload.get("doc_footer_note") or "",
            "doc_footer_note",
        )[:200],
        "site_cta": assert_no_parent_brands(
            raw_schemas.get("site_cta") or raw_payload.get("site_cta") or "",
            "site_cta",
        )[:80],
    }

    isolated_flag, isolation_mode = _resolve_brand_isolation(
        raw_payload,
        existing_isolated=existing_isolated,
    )

    website = validate_website_config(raw_payload)
    has_explicit_website = isinstance(raw_payload.get("website"), dict) or "website_enabled" in raw_payload
    raw_site = dict(raw_payload["site"]) if isinstance(raw_payload.get("site"), dict) else {}
    has_explicit_site = bool(raw_site) or "site_enabled" in raw_payload
    if not raw_site and ("site_enabled" in raw_payload or "extra_pages" in raw_payload):
        raw_site = {
            k: raw_payload[k]
            for k in (
                "site_enabled",
                "site_title",
                "site_description",
                "base_url",
                "contact_email",
                "index_body",
                "extra_pages",
            )
            if k in raw_payload
        }
    if has_explicit_website and not has_explicit_site:
        raw_site.setdefault("enabled", website["website_enabled"])
        if website["site_title"]:
            raw_site.setdefault("title", website["site_title"])
        if website["site_description"]:
            raw_site.setdefault("description", website["site_description"])
        if website["base_url"]:
            raw_site.setdefault("base_url", website["base_url"])
        if website["contact_email"]:
            raw_site.setdefault("contact_email", website["contact_email"])
        if website["index_body"]:
            raw_site.setdefault("index_body", website["index_body"])
    site_cfg = validate_site_config(
        raw_site,
        slug=clean_slug,
        brand_name=brand_name,
        tagline=tagline,
        support_label=support_label,
        existing_site=existing_site,
    )
    if has_explicit_site:
        # Canonical `site` is authoritative whenever provided, including when both
        # `site` and legacy `website` keys arrive in the same brand kit payload.
        website["website_enabled"] = bool(site_cfg.get("enabled", False))
        website["enabled"] = website["website_enabled"]
        if site_cfg.get("title"):
            website["site_title"] = str(site_cfg["title"])
        if "description" in raw_site or "site_description" in raw_site or not website["site_description"]:
            website["site_description"] = str(site_cfg.get("description") or "")
            website["description"] = website["site_description"]
        if "base_url" in raw_site or not website["base_url"]:
            website["base_url"] = str(site_cfg.get("base_url") or "")
        elif website["base_url"] and not site_cfg.get("base_url"):
            site_cfg["base_url"] = website["base_url"]
        if "contact_email" in raw_site or not website["contact_email"]:
            website["contact_email"] = str(site_cfg.get("contact_email") or "")
        elif website["contact_email"] and not site_cfg.get("contact_email"):
            site_cfg["contact_email"] = website["contact_email"]
        if "index_body" in raw_site or not website["index_body"]:
            website["index_body"] = str(site_cfg.get("index_body") or "")[:4000]

    legacy_website_url = str(schemas.get("website_url") or "").strip()
    if legacy_website_url:
        if not website.get("base_url"):
            website["base_url"] = legacy_website_url
        if not site_cfg.get("base_url"):
            site_cfg["base_url"] = legacy_website_url
    elif website.get("base_url") and not schemas.get("website_url"):
        schemas["website_url"] = str(website["base_url"])[:200]

    now_iso = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema_version": "1.0",
        "white_label": True,
        "slug": clean_slug,
        "isolated": isolated_flag,
        "isolation_mode": isolation_mode,
        "identity": identity,
        "dossier": dossier,
        "schemas": schemas,
        "theme": {
            "preset_id": preset_id,
            "canvas": tokens["bg_canvas"],
            "surface": tokens["bg_panel"],
            "primary": tokens["accent_primary"],
            "secondary": tokens["accent_secondary"],
            "font_display": tokens["font_display"],
            "font_body": tokens["font_body"],
            "font_mono": tokens["font_mono"],
        },
        "tokens": tokens,
        "css_variables": css_vars,
        "wcag_contrast": wcag,
        "visuals": {
            "emblem_style": emblem_style,
            "backdrop_style": backdrop_style,
            "custom_assets": custom_assets,
            "asset_urls": asset_urls,
            "generated_urls": generated_urls,
        },
        "website": website,
        "website_enabled": website["website_enabled"],
        "site_title": website["site_title"],
        "site_description": website["site_description"],
        "base_url": website["base_url"],
        "index_body": website["index_body"],
        "document_schemas": document_schemas,
        "site": site_cfg,
        "generated_svgs": svg_pack,
        "updated_at": now_iso,
    }


def _tenant_assets_dir(slug: str) -> str:
    """Return the canonical tenant-isolated asset directory under FLIGHTDECK_TENANT_ASSETS_DIR."""
    clean = validate_tenant_slug(slug)
    return safe_join(branding.get_tenant_assets_dir(), clean)


def _kit_to_brand_config(
    slug: str,
    kit: dict[str, Any],
    existing_logo_path: str = "",
) -> dict[str, str]:
    """Map a Studio brand kit payload to the canonical brand.schema.json tenant_brands fields."""
    ident = kit.get("identity") or {}
    tokens = kit.get("tokens") or {}
    brand_name = str(ident.get("brand_name") or slug).strip()
    footer_label = str(ident.get("footer_label") or "").strip()
    legacy_doc_issuer = str((kit.get("schemas") or {}).get("doc_issuer") or "").strip()
    issuer_line = footer_label or legacy_doc_issuer or f"{brand_name} · Technical Dispatch Operations"
    return {
        "entity": "it_whitelabel",
        "display_name": brand_name,
        "tagline": str(ident.get("tagline") or ""),
        "issuer_line": issuer_line,
        "logo_path": str(existing_logo_path or ""),
        "primary": str(tokens.get("accent_primary") or "#38BDF8"),
        "background": str(tokens.get("bg_canvas") or "#0B0D14"),
        "accent": str(tokens.get("accent_secondary") or "#818CF8"),
        "panel": str(tokens.get("bg_panel") or "#111827"),
        "masthead_text": str(tokens.get("text_primary") or "#F8FAFC"),
        "rule": str(tokens.get("accent_primary") or "#38BDF8"),
        "muted": str(tokens.get("text_muted") or "#94A3B8"),
        "text": "#0F172A",
        "font_heading": str(tokens.get("font_display") or "Space Grotesk"),
        "font_body": str(tokens.get("font_body") or "Inter"),
        "font_mono": str(tokens.get("font_mono") or "JetBrains Mono"),
        "font_caption": str(tokens.get("font_body") or "Inter"),
    }


def _attach_website_fields(kit: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """Ensure a hydrated Studio brand kit includes both nested and top-level website fields."""
    raw_web_candidate = kit.get("website")
    raw_web: dict[str, Any] = raw_web_candidate if isinstance(raw_web_candidate, dict) else {}
    website_enabled = bool(
        row["website_enabled"]
        if "website_enabled" in row
        else raw_web.get("website_enabled", raw_web.get("enabled", kit.get("website_enabled", False)))
    )
    site_desc = str(
        row["site_description"]
        if ("site_description" in row and row["site_description"] != "")
        else (
            raw_web.get("site_description")
            or raw_web.get("description")
            or kit.get("site_description")
            or row.get("site_description")
            or ""
        )
    )
    website = {
        "website_enabled": website_enabled,
        "enabled": website_enabled,
        "site_title": str(
            row["site_title"]
            if ("site_title" in row and row["site_title"] != "")
            else (raw_web.get("site_title") or kit.get("site_title") or row.get("site_title") or "")
        ),
        "site_description": site_desc,
        "description": site_desc,
        "base_url": str(
            row["base_url"]
            if ("base_url" in row and row["base_url"] != "")
            else (
                raw_web.get("base_url")
                or kit.get("base_url")
                or (kit.get("schemas") or {}).get("website_url")
                or row.get("base_url")
                or ""
            )
        ),
        "index_body": str(
            row["index_body"]
            if ("index_body" in row and row["index_body"] != "")
            else (raw_web.get("index_body") or kit.get("index_body") or row.get("index_body") or "")
        ),
        "contact_email": str(raw_web.get("contact_email") or ""),
    }
    kit["website"] = website
    kit["website_enabled"] = website["website_enabled"]
    kit["site_title"] = website["site_title"]
    kit["site_description"] = website["site_description"]
    kit["base_url"] = website["base_url"]
    kit["index_body"] = website["index_body"]
    if isinstance(kit.get("site"), dict) and not kit["site"].get("base_url") and website["base_url"]:
        kit["site"]["base_url"] = website["base_url"]
    return kit


def _row_to_studio_kit(clean_slug: str, row: dict[str, Any]) -> dict[str, Any]:
    """Hydrate a Studio brand kit from a tenant_brands row (using studio_kit_json or columns)."""
    row_site_cfg = dict(row.get("site_config") or {}) if isinstance(row.get("site_config"), dict) else {}
    if row_site_cfg and "enabled" not in row_site_cfg:
        row_site_cfg["enabled"] = bool(row.get("site_enabled"))

    raw_kit = str(row.get("studio_kit_json") or "").strip()
    if raw_kit:
        try:
            parsed = json.loads(raw_kit)
            if isinstance(parsed, dict):
                ident_obj = parsed.get("identity")
                if isinstance(ident_obj, dict):
                    dossier_obj = parsed.get("dossier") if isinstance(parsed.get("dossier"), dict) else {}
                    ident_obj.setdefault("industry", str(dossier_obj.get("industry") or "")[:80])
                    ident_obj.setdefault(
                        "address",
                        str(ident_obj.get("street_address") or dossier_obj.get("address") or "")[:160],
                    )
                    ident_obj.setdefault("phone", str(dossier_obj.get("phone") or "")[:40])
                if row_site_cfg:
                    parsed["site"] = row_site_cfg
                elif "site" not in parsed or not isinstance(parsed.get("site"), dict):
                    ident = parsed.get("identity") or {}
                    parsed["site"] = validate_site_config(
                        {"enabled": bool(row.get("site_enabled"))},
                        slug=clean_slug,
                        brand_name=str(ident.get("brand_name") or row.get("display_name") or clean_slug),
                        tagline=str(ident.get("tagline") or row.get("tagline") or ""),
                        support_label=str(ident.get("support_label") or ""),
                    )
                if row.get("updated_at"):
                    parsed["updated_at"] = row["updated_at"]
                return _attach_website_fields(parsed, row)
        except json.JSONDecodeError as exc:
            print(f"[tenant-branding] invalid studio_kit_json for {clean_slug}: {exc}", flush=True)

    reconstructed_input: dict[str, Any] = {
        "identity": {
            "brand_name": row.get("display_name") or clean_slug,
            "tagline": row.get("tagline") or "",
            "footer_label": row.get("issuer_line") or "",
        },
        "theme": {
            "primary": row.get("primary") or "#38BDF8",
            "secondary": row.get("accent") or "#818CF8",
            "canvas": row.get("background") or "#0B0D14",
            "surface": row.get("panel") or "#111827",
            "font_display": row.get("font_heading") or "Space Grotesk",
            "font_body": row.get("font_body") or "Inter",
            "font_mono": row.get("font_mono") or "JetBrains Mono",
        },
        "website": {
            "website_enabled": bool(row.get("website_enabled", False)),
            "site_title": str(row.get("site_title") or ""),
            "site_description": str(row.get("site_description") or ""),
            "base_url": str(row.get("base_url") or ""),
            "index_body": str(row.get("index_body") or ""),
        },
    }
    existing_site = row_site_cfg or {"enabled": bool(row.get("site_enabled"))}
    kit = build_brand_kit_payload(clean_slug, reconstructed_input, existing_site=existing_site)
    if row.get("updated_at"):
        kit["updated_at"] = row["updated_at"]
    return kit


_UNSET: Any = object()


def save_tenant_brand_with_row(
    slug: str,
    raw_payload: dict[str, Any],
    *,
    tenant_id: str | None = None,
    existing_row: Any = _UNSET,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate and persist a tenant brand kit to db.tenant_brands, returning (kit, saved_row)."""
    clean_slug = validate_tenant_slug(slug)

    if existing_row is _UNSET:
        resolved_existing = db.get_tenant_brand(tenant_id or clean_slug)
        if resolved_existing is None and tenant_id:
            resolved_existing = db.get_tenant_brand(clean_slug)
    else:
        resolved_existing = existing_row if isinstance(existing_row, dict) else None
    existing_assets: dict[str, Any] = {}
    existing_site: dict[str, Any] | None = None
    existing_isolated = False
    existing_logo_path = ""
    existing_logo_mime: str | None = None
    if resolved_existing is not None:
        existing_logo_path = str(resolved_existing.get("logo_path") or "")
        if resolved_existing.get("logo_mime"):
            existing_logo_mime = str(resolved_existing["logo_mime"])
        if isinstance(resolved_existing.get("site_config"), dict) and resolved_existing["site_config"]:
            existing_site = dict(resolved_existing["site_config"])
            if "enabled" not in existing_site:
                existing_site["enabled"] = bool(resolved_existing.get("site_enabled"))
        raw_prev_kit = str(resolved_existing.get("studio_kit_json") or "").strip()
        if raw_prev_kit:
            try:
                prev = json.loads(raw_prev_kit)
                if isinstance(prev, dict):
                    existing_isolated, _ = _resolve_brand_isolation(prev, existing_isolated=False)
                    if isinstance(prev.get("visuals"), dict):
                        prev_assets = prev["visuals"].get("custom_assets")
                        if isinstance(prev_assets, dict):
                            existing_assets = dict(prev_assets)
                    if existing_site is None and isinstance(prev.get("site"), dict):
                        existing_site = dict(prev["site"])
            except json.JSONDecodeError as exc:
                existing_isolated = True
                print(f"[tenant-branding] failed parsing existing studio_kit_json for {clean_slug}: {exc}", flush=True)

    kit = build_brand_kit_payload(
        clean_slug,
        raw_payload,
        existing_custom_assets=existing_assets,
        existing_site=existing_site,
        existing_isolated=existing_isolated,
    )
    brand_cfg = _kit_to_brand_config(clean_slug, kit, existing_logo_path=existing_logo_path)
    validated = branding.validate_tenant_brand_config(
        clean_slug, brand_cfg, source=f"studio:{clean_slug}"
    )
    website = kit.get("website") or {}
    site_cfg = kit.get("site") if isinstance(kit.get("site"), dict) else {}
    db_payload: dict[str, Any] = {
        **validated,
        "website_enabled": bool(website.get("website_enabled", False)),
        "site_title": str(website.get("site_title") or ""),
        "site_description": str(website.get("site_description") or ""),
        "base_url": str(website.get("base_url") or ""),
        "index_body": str(website.get("index_body") or ""),
    }
    saved = db.upsert_tenant_brand(
        clean_slug,
        db_payload,
        logo_mime=existing_logo_mime,
        studio_kit_json=json.dumps(kit),
        tenant_id=tenant_id,
        site_enabled=bool(site_cfg.get("enabled", False)),
        site_config=site_cfg,
    )
    if saved.get("updated_at"):
        kit["updated_at"] = saved["updated_at"]
    return kit, saved


def save_tenant_brand(
    slug: str,
    raw_payload: dict[str, Any],
    *,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Validate and persist a tenant brand kit to db.tenant_brands (single source of truth)."""
    kit, _ = save_tenant_brand_with_row(slug, raw_payload, tenant_id=tenant_id)
    return kit


def load_tenant_brand_with_row(slug: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fail-closed load of a persisted tenant brand kit and its raw tenant_brands row."""
    clean_slug = validate_tenant_slug(slug)
    row = db.get_tenant_brand(clean_slug)
    if row is None:
        raise LookupError(f"Tenant brand kit not found: {clean_slug}")
    return _row_to_studio_kit(clean_slug, row), row


def load_tenant_brand(slug: str) -> dict[str, Any]:
    """Fail-closed load of a persisted tenant brand kit from db.tenant_brands."""
    kit, _ = load_tenant_brand_with_row(slug)
    return kit


def list_tenant_brands(tenant_id: str | None = None) -> list[dict[str, Any]]:
    """List saved white-label tenant summaries from db.tenant_brands."""
    rows = db.list_tenant_brands(tenant_id=tenant_id)
    out: list[dict[str, Any]] = []
    for row in rows:
        slug = str(row.get("subdomain_slug") or "")
        if not TENANT_SLUG_RE.fullmatch(slug):
            continue
        ident: dict[str, Any] = {}
        theme: dict[str, Any] = {}
        raw_kit = str(row.get("studio_kit_json") or "").strip()
        if raw_kit:
            try:
                parsed = json.loads(raw_kit)
                if isinstance(parsed, dict):
                    ident = parsed.get("identity") or {}
                    theme = parsed.get("theme") or {}
            except json.JSONDecodeError as exc:
                print(f"[tenant-branding] skipping invalid studio_kit_json for {slug}: {exc}", flush=True)
        out.append({
            "slug": slug,
            "brand_name": ident.get("brand_name") or row.get("display_name") or slug,
            "workspace_title": ident.get("workspace_title", ""),
            "primary": theme.get("primary") or row.get("primary") or "#38BDF8",
            "secondary": theme.get("secondary") or row.get("accent") or "#818CF8",
            "updated_at": row.get("updated_at", ""),
        })
    return out


def save_tenant_asset(
    slug: str,
    slot: str,
    filename: str,
    content_type: str,
    raw_bytes: bytes,
) -> dict[str, Any]:
    """Validate, sanitize, and store a tenant-scoped custom visual asset in FLIGHTDECK_TENANT_ASSETS_DIR."""
    clean_slug = validate_tenant_slug(slug)
    ext, canonical_ctype, clean_bytes = validate_uploaded_asset(slot, filename, content_type, raw_bytes)
    clean_slot = str(slot).strip().lower()
    logo_defaults = (
        branding.load_static_brand_defaults("it_whitelabel")
        if clean_slot == "logo"
        else None
    )

    with brand_publisher.tenant_lock(clean_slug):
        assets_dir = _tenant_assets_dir(clean_slug)
        os.makedirs(assets_dir, exist_ok=True)

        # Remove any prior extension for the same slot so resolution is deterministic
        for old_ext in (".svg", ".png", ".webp"):
            old_path = safe_join(assets_dir, f"{clean_slot}{old_ext}")
            if os.path.isfile(old_path):
                os.remove(old_path)

        dst_path = safe_join(assets_dir, f"{clean_slot}{ext}")
        tmp_path = f"{dst_path}.tmp.{os.getpid()}"
        with open(tmp_path, "wb") as fh:
            fh.write(clean_bytes)
        os.replace(tmp_path, dst_path)

        digest = hashlib.sha256(clean_bytes).hexdigest()
        meta = {
            "slot": clean_slot,
            "filename": f"{clean_slot}{ext}",
            "content_type": canonical_ctype,
            "bytes": len(clean_bytes),
            "sha256": digest,
            "url": f"/api/tenants/{clean_slug}/assets/{clean_slot}",
            "updated_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

        with db.STATE_LOCK:
            existing_row = db.get_tenant_brand(clean_slug)
            updated_kit_json: str | None = None
            if existing_row is not None:
                try:
                    kit = _row_to_studio_kit(clean_slug, existing_row)
                    visuals = kit.setdefault("visuals", {})
                    custom_assets = visuals.setdefault("custom_assets", {})
                    custom_assets[clean_slot] = meta
                    asset_urls = visuals.setdefault("asset_urls", {})
                    asset_urls[clean_slot] = meta["url"]
                    updated_kit_json = json.dumps(kit)
                except (ValueError, TypeError) as exc:
                    print(f"[tenant-branding] failed syncing asset metadata into studio_kit_json: {exc}", flush=True)

            existing_tid = (
                str(existing_row.get("tenant_id") or "").strip() or None
                if existing_row is not None
                else None
            )
            if clean_slot == "logo":
                rel_logo_path = f"{clean_slug}/{clean_slot}{ext}"
                db.update_tenant_brand_logo(
                    clean_slug,
                    rel_logo_path,
                    canonical_ctype,
                    fallback_config=logo_defaults,
                    studio_kit_json=updated_kit_json,
                    owner_tenant_id=existing_tid,
                )
            elif existing_row is not None and updated_kit_json is not None:
                validated = branding.validate_tenant_brand_config(
                    clean_slug, existing_row, source=f"studio:{clean_slug}"
                )
                db.upsert_tenant_brand(
                    clean_slug,
                    validated,
                    logo_mime=existing_row.get("logo_mime") or None,
                    studio_kit_json=updated_kit_json,
                    tenant_id=existing_tid,
                )

    return meta


def resolve_tenant_asset(slug: str, slot: str, generated: bool = False) -> tuple[bytes, str, str]:
    """Resolve a tenant's uploaded or generated visual asset (fail-closed LookupError if absent).

    Returns (raw_bytes, content_type, filename).
    """
    clean_slug = validate_tenant_slug(slug)
    clean_slot = str(slot or "").strip().lower()

    if generated or clean_slot in (GENERATED_ASSET_SLOTS - ALLOWED_ASSET_SLOTS):
        if clean_slot not in GENERATED_ASSET_SLOTS:
            raise LookupError(f"Unknown generated asset slot: {clean_slot}")
        with db.STATE_LOCK:
            kit = load_tenant_brand(clean_slug)
        svgs = kit.get("generated_svgs") or {}
        svg_text = svgs.get(clean_slot)
        if not svg_text:
            raise LookupError(f"Generated asset not available: {clean_slot}")
        return svg_text.encode("utf-8"), "image/svg+xml", f"{clean_slug}-{clean_slot}.svg"

    if clean_slot not in ALLOWED_ASSET_SLOTS:
        raise LookupError(f"Unknown asset slot: {clean_slot}")

    assets_dir = _tenant_assets_dir(clean_slug)
    for ext, ctype in ((".svg", "image/svg+xml"), (".png", "image/png"), (".webp", "image/webp")):
        cand = safe_join(assets_dir, f"{clean_slot}{ext}")
        if os.path.isfile(cand):
            with open(cand, "rb") as fh:
                return fh.read(), ctype, f"{clean_slug}-{clean_slot}{ext}"

    raise LookupError(f"Asset '{clean_slot}' not uploaded for tenant '{clean_slug}'.")


def remove_tenant_asset(slug: str, slot: str) -> dict[str, Any]:
    """Remove a tenant's uploaded asset for a slot so it reverts to generated SVG."""
    clean_slug = validate_tenant_slug(slug)
    clean_slot = str(slot or "").strip().lower()
    if clean_slot not in ALLOWED_ASSET_SLOTS:
        raise ValueError(f"Invalid asset slot {slot!r}. Allowed: {', '.join(sorted(ALLOWED_ASSET_SLOTS))}.")

    with brand_publisher.tenant_lock(clean_slug):
        assets_dir = _tenant_assets_dir(clean_slug)
        removed_files = 0
        if os.path.isdir(assets_dir):
            for ext in (".svg", ".png", ".webp"):
                cand = safe_join(assets_dir, f"{clean_slot}{ext}")
                if os.path.isfile(cand):
                    os.remove(cand)
                    removed_files += 1

        with db.STATE_LOCK:
            existing_row = db.get_tenant_brand(clean_slug)
            if existing_row is not None:
                try:
                    kit = _row_to_studio_kit(clean_slug, existing_row)
                    visuals = kit.get("visuals")
                    if isinstance(visuals, dict):
                        custom_assets = visuals.get("custom_assets")
                        if isinstance(custom_assets, dict):
                            custom_assets.pop(clean_slot, None)
                        asset_urls = visuals.get("asset_urls")
                        if isinstance(asset_urls, dict):
                            asset_urls.pop(clean_slot, None)
                    updated_kit_json = json.dumps(kit)
                    updated_row = dict(existing_row)
                    logo_mime = existing_row.get("logo_mime") or None
                    if clean_slot == "logo":
                        updated_row["logo_path"] = ""
                        logo_mime = None
                    validated = branding.validate_tenant_brand_config(
                        clean_slug, updated_row, source=f"studio:{clean_slug}"
                    )
                    db.upsert_tenant_brand(
                        clean_slug,
                        validated,
                        logo_mime=logo_mime,
                        studio_kit_json=updated_kit_json,
                        tenant_id=str(existing_row.get("tenant_id") or "").strip() or None,
                    )
                except (LookupError, ValueError, TypeError, json.JSONDecodeError) as exc:
                    print(f"[tenant-branding] failed syncing asset removal into tenant_brands: {exc}", flush=True)

    return {"slot": clean_slot, "removed": True, "files_removed": removed_files}


def build_onboarding_assist_fallback(
    slug: str,
    summary: str = "",
    brand_name: str = "",
    industry: str = "",
) -> dict[str, Any]:
    """Return deterministic, parent-brand-free onboarding dossier suggestions."""
    clean_slug = validate_tenant_slug(slug)
    derived_name = brand_name.strip() or " ".join(part.capitalize() for part in clean_slug.split("-") if part)
    if not derived_name or contains_parent_brand(derived_name):
        derived_name = "Operations Partner"
    clean_industry = industry.strip() if industry and not contains_parent_brand(industry) else "Field Engineering & Managed Infrastructure"
    summary_clean = summary.strip()
    if summary_clean and not contains_parent_brand(summary_clean):
        services_text = summary_clean[:240]
    else:
        services_text = "On-site technical dispatch, infrastructure commissioning, and compliance documentation"

    return {
        "brand_name": derived_name[:80],
        "workspace_title": "OPERATIONS COMMAND",
        "tagline": f"{clean_industry[:60]} · Isolated Partner Dispatch"[:140],
        "footer_label": f"{derived_name[:70]} · Private White-Label Workspace"[:120],
        "support_label": f"support@{clean_slug}.example"[:120],
        "legal_entity": f"{derived_name[:80]}, LLC"[:120],
        "industry": clean_industry[:80],
        "core_services": services_text[:300],
        "brand_tone": "Technical & Precise",
        "recommended_preset": "arctic-telemetry",
        "recommended_schemas": list(DEFAULT_DOCUMENT_SCHEMAS),
    }


def sanitize_onboarding_suggestions(
    raw_suggestions: dict[str, Any],
    fallback: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Fail-closed sanitizer for LLM-generated onboarding suggestions.

    Any field containing a restricted parent-brand identifier is rejected and replaced
    with its clean fallback value.
    """
    string_limits: dict[str, int] = {
        "brand_name": 80,
        "workspace_title": 64,
        "tagline": 140,
        "footer_label": 120,
        "support_label": 120,
        "legal_entity": 120,
        "street_address": 200,
        "phone": 40,
        "industry": 80,
        "core_services": 300,
        "brand_tone": 80,
    }
    cleaned: dict[str, Any] = dict(fallback)
    rejected_fields: list[str] = []

    for key, max_len in string_limits.items():
        val = raw_suggestions.get(key)
        if not isinstance(val, str):
            continue
        text = val.strip()[:max_len]
        if not text:
            continue
        if contains_parent_brand(text):
            rejected_fields.append(key)
            continue
        cleaned[key] = text

    preset_ids = {p["id"] for p in CURATED_PRESETS}
    raw_preset = raw_suggestions.get("recommended_preset")
    if isinstance(raw_preset, str) and raw_preset.strip() in preset_ids:
        cleaned["recommended_preset"] = raw_preset.strip()

    raw_schemas = raw_suggestions.get("recommended_schemas")
    if isinstance(raw_schemas, list):
        valid_schemas = [
            str(s).strip()
            for s in raw_schemas
            if isinstance(s, str) and str(s).strip() in ALLOWED_DOCUMENT_SCHEMA_IDS
        ]
        if valid_schemas:
            cleaned["recommended_schemas"] = valid_schemas

    return cleaned, rejected_fields


def validate_brand_dossier_draft(
    raw_obj: dict[str, Any],
    slug: str,
) -> tuple[dict[str, Any], list[str]]:
    """Validate and scrub an Ollama brand dossier JSON object against a deterministic schema.

    Returns (draft_dict, scrubbed_fields). Every string is checked via assert_no_parent_brands;
    any field containing a parent-brand term is dropped and recorded in scrubbed_fields.
    """
    if not isinstance(raw_obj, dict):
        raise ValueError("Dossier response must be a JSON object.")

    clean_slug = validate_tenant_slug(slug)
    raw_ident = raw_obj.get("identity") if isinstance(raw_obj.get("identity"), dict) else {}
    raw_theme = raw_obj.get("theme") if isinstance(raw_obj.get("theme"), dict) else {}

    def _pick_ident(key: str, *aliases: str) -> Any:
        for k in (key, *aliases):
            if k in raw_ident and raw_ident[k] is not None:
                return raw_ident[k]
            if k in raw_obj and raw_obj[k] is not None:
                return raw_obj[k]
        return None

    def _pick_theme(key: str, *aliases: str) -> Any:
        for k in (key, *aliases):
            if k in raw_theme and raw_theme[k] is not None:
                return raw_theme[k]
            if k in raw_obj and raw_obj[k] is not None:
                return raw_obj[k]
        return None

    identity_limits: tuple[tuple[str, int, tuple[str, ...]], ...] = (
        ("brand_name", 80, ()),
        ("workspace_title", 64, ()),
        ("tagline", 140, ()),
        ("footer_label", 120, ()),
        ("support_label", 120, ()),
        ("industry", 80, ()),
        ("address", 160, ("street_address",)),
        ("phone", 40, ()),
    )

    scrubbed_fields: list[str] = []
    identity: dict[str, str] = {}

    for field_name, max_len, aliases in identity_limits:
        raw_val = _pick_ident(field_name, *aliases)
        if not isinstance(raw_val, str):
            continue
        candidate = raw_val.strip()[:max_len]
        if not candidate:
            continue
        try:
            identity[field_name] = assert_no_parent_brands(candidate, field_name)
        except ValueError:
            scrubbed_fields.append(field_name)

    raw_domain = _pick_ident("domain")
    if isinstance(raw_domain, str) and raw_domain.strip():
        cand_domain = raw_domain.strip().lower()[:100]
        try:
            clean_domain = assert_no_parent_brands(cand_domain, "domain")
            if DOMAIN_RE.fullmatch(clean_domain):
                identity["domain"] = clean_domain
        except ValueError:
            scrubbed_fields.append("domain")

    preset_ids = {p["id"] for p in CURATED_PRESETS}
    theme: dict[str, str] = {}

    raw_preset = _pick_theme("preset_id", "recommended_preset")
    if isinstance(raw_preset, str) and raw_preset.strip() in preset_ids:
        theme["preset_id"] = raw_preset.strip()

    for font_key, role in (
        ("font_display", "display"),
        ("font_body", "body"),
        ("font_mono", "mono"),
    ):
        raw_font = _pick_theme(font_key)
        if isinstance(raw_font, str) and raw_font.strip() in ALLOWED_FONTS[role]:
            theme[font_key] = raw_font.strip()

    draft: dict[str, Any] = {
        "slug": clean_slug,
        "identity": identity,
        "theme": theme,
    }
    # Fail-closed belt-and-suspenders verification across the full serialized draft.
    assert_no_parent_brands(json.dumps(draft), "draft")
    return draft, scrubbed_fields


def build_export_manifest(slug: str) -> dict[str, Any]:
    """Build a portable, parent-brand-free white-label brand kit manifest JSON."""
    with db.STATE_LOCK:
        kit = load_tenant_brand(slug)
    manifest = {
        "manifest_type": "flightdeck-whitelabel-brand-kit",
        "schema_version": kit.get("schema_version", "1.0"),
        "white_label": True,
        "slug": kit["slug"],
        "identity": kit["identity"],
        "theme": kit["theme"],
        "tokens": kit["tokens"],
        "css_variables": kit["css_variables"],
        "wcag_contrast": kit["wcag_contrast"],
        "visuals": kit["visuals"],
        "website": kit.get("website") or {
            "website_enabled": False,
            "enabled": False,
            "site_title": "",
            "site_description": "",
            "description": "",
            "base_url": "",
            "index_body": "",
            "contact_email": "",
        },
        "document_schemas": kit.get("document_schemas", list(DEFAULT_DOCUMENT_SCHEMAS)),
        "site": kit.get("site")
        or default_site_config(
            str((kit.get("identity") or {}).get("brand_name") or kit["slug"]),
            kit["slug"],
        ),
        "generated_svgs": kit["generated_svgs"],
        "exported_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    audit_payload = {k: v for k, v in manifest.items() if k != "manifest_type"}
    if isinstance(audit_payload.get("site"), dict):
        site_audit = dict(audit_payload["site"])
        canonical_prefix = f"https://{kit['slug']}.fieldit.app/"
        if isinstance(site_audit.get("preview_url"), str) and site_audit["preview_url"].startswith(canonical_prefix):
            site_audit["preview_url"] = "/site/"
        if isinstance(site_audit.get("last_build"), dict):
            lb_audit = dict(site_audit["last_build"])
            if isinstance(lb_audit.get("preview_url"), str) and lb_audit["preview_url"].startswith(canonical_prefix):
                lb_audit["preview_url"] = "/site/"
            site_audit["last_build"] = lb_audit
        audit_payload["site"] = site_audit
    serialized = json.dumps(audit_payload)
    if contains_parent_brand(serialized):
        raise ValueError("Refusing to export white-label manifest containing parent-brand identifiers.")
    return manifest


def build_and_publish_tenant_site(
    slug: str,
    raw_overrides: dict[str, Any] | None = None,
    *,
    output_dir: str | None = None,
    dashboard_dir: str | None = None,
    expected_version: str | None = None,
    source_date_epoch: int | None = None,
    run_cmd: Any | None = None,
) -> dict[str, Any]:
    """Compile a tenant's multi-page Zola site, persist via store_matter_site_tree(), and atomically publish."""
    import tempfile

    clean_slug = validate_tenant_slug(slug)
    overrides = raw_overrides if isinstance(raw_overrides, dict) else {}

    with brand_publisher.tenant_lock(clean_slug):
        kit: dict[str, Any] | None = None
        with db.STATE_LOCK:
            try:
                kit = load_tenant_brand(clean_slug)
            except LookupError:
                kit = None
            db_row = db.get_tenant_brand(clean_slug)
        if kit is None and db_row is None:
            raise LookupError(f"Tenant brand not found: {clean_slug}")

        if kit is not None:
            ident = kit.get("identity") or {}
            brand_name = str(ident.get("brand_name") or clean_slug)
            tagline = str(ident.get("tagline") or "")
            support_label = str(ident.get("support_label") or "")
            existing_site = kit.get("site") if isinstance(kit.get("site"), dict) else None
        else:
            assert db_row is not None
            brand_name = str(db_row.get("display_name") or clean_slug)
            tagline = str(db_row.get("tagline") or "")
            support_label = ""
            existing_site = dict(db_row.get("site_config") or {})
            if "enabled" not in existing_site:
                existing_site["enabled"] = bool(db_row.get("site_enabled"))

        site_override = overrides.get("site") if isinstance(overrides.get("site"), dict) else {}
        merged_override = dict(site_override)
        web_override = overrides.get("website") if isinstance(overrides.get("website"), dict) else {}
        for k in ("website_enabled", "site_title", "site_description", "base_url", "contact_email", "index_body"):
            if k in web_override and k not in merged_override:
                merged_override[k] = web_override[k]
        for k in ("enabled", "site_enabled", "website_enabled", "title", "site_title", "description", "site_description", "contact_email", "index_body", "extra_pages"):
            if k in overrides and k not in merged_override:
                merged_override[k] = overrides[k]
        if "enabled" not in merged_override and "site_enabled" not in merged_override and "website_enabled" in merged_override:
            merged_override["enabled"] = _coerce_bool(merged_override["website_enabled"])

        if isinstance(existing_site, dict):
            if not existing_site.get("enabled") and db_row and db_row.get("website_enabled"):
                existing_site = {**existing_site, "enabled": True}
            if not existing_site.get("contact_email") and isinstance(kit, dict):
                kit_web = kit.get("website") if isinstance(kit.get("website"), dict) else {}
                if kit_web.get("contact_email"):
                    existing_site = {**existing_site, "contact_email": kit_web["contact_email"]}

        schemas_override = overrides.get("schemas") if isinstance(overrides.get("schemas"), dict) else {}
        kit_schemas = kit.get("schemas") if isinstance(kit, dict) and isinstance(kit.get("schemas"), dict) else {}
        raw_site_cta = (
            schemas_override.get("site_cta")
            if "site_cta" in schemas_override
            else (
                overrides.get("site_cta")
                if "site_cta" in overrides
                else kit_schemas.get("site_cta", "")
            )
        )
        site_cta = assert_no_script_tags(
            assert_no_parent_brands(raw_site_cta or "", "schemas.site_cta"),
            "schemas.site_cta",
        )[:120]

        site_cfg = validate_site_config(
            merged_override,
            slug=clean_slug,
            brand_name=brand_name,
            tagline=tagline,
            support_label=support_label,
            existing_site=existing_site,
        )
        if not site_cfg["enabled"]:
            raise SiteDisabledError(
                f"Static website is disabled for tenant '{clean_slug}'. Enable the website toggle before building."
            )

        eff_source_date_epoch = source_date_epoch
        if eff_source_date_epoch is None and overrides.get("source_date_epoch") is not None:
            try:
                eff_source_date_epoch = max(0, int(overrides["source_date_epoch"]))
            except (TypeError, ValueError) as exc:
                raise ValueError("Field 'source_date_epoch' must be a non-negative integer.") from exc

        # Ensure tenant_brands DB row exists and reflects site_enabled=True before compiling/publishing.
        resolved_tenant_id = (
            str(db_row.get("tenant_id") or "").strip() or None
            if db_row is not None
            else (str(kit.get("tenant_id") or "").strip() or None if isinstance(kit, dict) else None)
        )
        if db_row is None and kit is not None:
            validated = branding.validate_tenant_brand_config(
                clean_slug,
                _kit_to_brand_config(clean_slug, kit),
                source=f"studio:{clean_slug}",
            )
            serialized_kit = json.dumps(kit)
            with db.STATE_LOCK:
                persisted_row = db.upsert_tenant_brand(
                    clean_slug,
                    validated,
                    studio_kit_json=serialized_kit,
                    tenant_id=resolved_tenant_id,
                    site_enabled=True,
                    site_config=site_cfg,
                )
                resolved_tenant_id = str(persisted_row.get("tenant_id") or "").strip() or resolved_tenant_id
        else:
            with db.STATE_LOCK:
                db.update_tenant_site_settings(
                    clean_slug,
                    site_enabled=True,
                    site_config=site_cfg,
                    tenant_id=resolved_tenant_id,
                )

        matter_id = doc_helpers.validate_matter_id(
            overrides.get("matter_id") or DEFAULT_SITE_MATTER_ID
        )
        revision = doc_helpers.validate_revision(
            overrides.get("revision") or DEFAULT_SITE_REVISION
        )
        raw_base_url = (
            overrides.get("base_url")
            or web_override.get("base_url")
            or (db_row.get("base_url") if db_row else "")
            or ""
        )
        if str(raw_base_url).strip():
            base_url = validate_website_base_url(raw_base_url, required=True)
        else:
            base_url = "https://example.invalid"
        active_pages = [
            {
                "slug": p["slug"],
                "title": p["title"],
                "description": p.get("description", ""),
                "body": p.get("body", ""),
            }
            for p in site_cfg.get("extra_pages", [])
            if p.get("enabled", True)
        ]

        publish_flag = overrides.get("publish", True)
        should_publish = publish_flag if isinstance(publish_flag, bool) else str(publish_flag).lower() in {"1", "true", "yes"}

        # Run Zola subprocess, matter site tree storage, and static bundle publishing
        # OUTSIDE db.STATE_LOCK (serialized per tenant via brand_publisher.tenant_lock).
        with tempfile.TemporaryDirectory(prefix=f"flightdeck_tenant_site_{clean_slug}_") as tmp_dir:
            out_dir = os.path.join(tmp_dir, "public")
            log_path = os.path.join(tmp_dir, "zola_build_log.json")
            build_res = zola_runner.build_zola_site(
                out_dir,
                "it_whitelabel",
                white_label=True,
                site_title=site_cfg["title"],
                site_description=site_cfg["description"],
                index_body=site_cfg["index_body"],
                base_url=base_url,
                contact_email=site_cfg["contact_email"],
                site_cta=site_cta,
                extra_pages=active_pages,
                build_log_path=log_path,
                expected_version=expected_version or zola_runner.REQUIRED_ZOLA_VERSION,
                source_date_epoch=eff_source_date_epoch,
                tenant_id=clean_slug,
                tenant_slug=clean_slug,
                run_cmd=run_cmd,
            )
            stored_tree = doc_helpers.store_matter_site_tree(
                matter_id,
                revision,
                out_dir,
                tenant_id=clean_slug,
                isolated=True,
                classification="CLIENT-ISOLATED",
            )
            published: dict[str, Any] | None = None
            if should_publish:
                published = brand_publisher.publish_tenant_site(
                    clean_slug,
                    out_dir,
                    output_dir=output_dir,
                    dashboard_dir=dashboard_dir,
                )

        last_build = {
            "built_at": build_res.timestamp,
            "zola_version": build_res.zola_version,
            "manifest_sha256": build_res.manifest_sha256,
            "file_count": build_res.file_count,
            "total_bytes": build_res.total_bytes,
            "matter_id": matter_id,
            "revision": revision,
            "site_manifest_name": stored_tree["manifest_name"],
            "pages": [p["slug"] for p in active_pages],
            "published": bool(published and published.get("site_published")),
            "preview_path": "/site/",
            "preview_url": f"https://{clean_slug}.fieldit.app/site/",
        }
        site_cfg["last_build"] = last_build
        updated_kit_json: str | None = None
        if kit is not None:
            kit["site"] = site_cfg
            kit["updated_at"] = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            updated_kit_json = json.dumps(kit)
        with db.STATE_LOCK:
            db.update_tenant_site_settings(
                clean_slug,
                site_enabled=True,
                site_config=site_cfg,
                studio_kit_json=updated_kit_json,
                tenant_id=resolved_tenant_id,
            )

        return {
            "ok": True,
            "status": "PASS",
            "slug": clean_slug,
            "entity": build_res.entity,
            "white_label": build_res.white_label,
            "base_url": base_url,
            "zola_version": build_res.zola_version,
            "manifest_sha256": build_res.manifest_sha256,
            "index_sha256": build_res.index_sha256,
            "file_count": build_res.file_count,
            "total_bytes": build_res.total_bytes,
            "source_date_epoch": build_res.source_date_epoch,
            "warnings": build_res.warnings,
            "warning_count": build_res.warning_count,
            "built_at": build_res.timestamp,
            "pages": [p["slug"] for p in active_pages],
            "site_manifest_name": stored_tree["manifest_name"],
            "site_manifest": stored_tree["manifest"],
            "published": published,
            "preview_path": "/site/",
            "preview_url": f"https://{clean_slug}.fieldit.app/site/",
            "site": site_cfg,
        }
