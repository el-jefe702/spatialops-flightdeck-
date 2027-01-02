#!/usr/bin/env python3
"""
Atomic static brand bundle generator for FieldIT wildcard subdomains (*.fieldit.app).
Validates tenant_brands SQLite rows against backend/brands/brand.schema.json,
rejects unknown keys or parent-brand marks, and atomically publishes per-tenant
brand.css, site.webmanifest, favicon.svg, index.html, brand.json, and logo assets.
"""
from __future__ import annotations

from collections.abc import Iterator
import concurrent.futures
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import html
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import zlib
from typing import Any, BinaryIO

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(_SCRIPT_DIR))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import branding  # noqa: E402
try:
    import color_utils
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import color_utils  # type: ignore[no-redef]
import db  # noqa: E402
try:
    from request_helpers import extract_canonical_tenant_slug
except ImportError:
    from backend.request_helpers import extract_canonical_tenant_slug  # type: ignore[no-redef]
import zola_runner  # noqa: E402

DEFAULT_TENANTS_OUTPUT_DIR = os.environ.get(
    "FLIGHTDECK_TENANTS_DIR", "/usr/share/nginx/tenants"
)
DEFAULT_DASHBOARD_DIR = os.environ.get(
    "FLIGHTDECK_DASHBOARD_DIR",
    os.path.join(_PROJECT_ROOT, "stitch_spatialops_flightdeck_dashboard"),
)
DEFAULT_SUBDOMAIN_BASE = os.environ.get(
    "FLIGHTDECK_SUBDOMAIN_BASE", "fieldit.app"
).strip().lstrip(".") or "fieldit.app"

# Lightweight stdlib per-tenant lock registry keyed by validated tenant slug.
# Lock acquisition order invariant: callers MUST always acquire tenant_lock()
# OUTSIDE db.STATE_LOCK and NEVER acquire tenant_lock() while holding db.STATE_LOCK.
_TENANT_LOCKS_GUARD = threading.Lock()
_TENANT_LOCKS: dict[str, threading.Lock] = {}
_HELD_TENANT_LOCKS = threading.local()


def get_tenant_lock(subdomain_slug: str) -> threading.Lock:
    """Return the process-wide threading.Lock for a validated tenant slug."""
    slug = db.validate_tenant_slug(subdomain_slug)
    with _TENANT_LOCKS_GUARD:
        lock = _TENANT_LOCKS.get(slug)
        if lock is None:
            lock = threading.Lock()
            _TENANT_LOCKS[slug] = lock
        return lock


def _resolve_tenant_locks_dir(output_dir: str | None = None) -> str:
    """Resolve and create the per-tenant lockfile directory under the tenants root.

    Uses <tenants_root>/.locks whenever output_dir or FLIGHTDECK_TENANTS_DIR is
    configured or DEFAULT_TENANTS_OUTPUT_DIR is writable. Falls back to
    <db.DATA_DIR>/.locks only when the unconfigured default path is not writable
    (e.g. non-root unit tests that only isolate db.DATA_DIR).
    """
    explicit_dir = output_dir or os.environ.get("FLIGHTDECK_TENANTS_DIR")
    tenants_root = os.path.abspath(explicit_dir or DEFAULT_TENANTS_OUTPUT_DIR)
    locks_dir = os.path.join(tenants_root, ".locks")
    try:
        os.makedirs(locks_dir, exist_ok=True)
        return locks_dir
    except PermissionError:
        if explicit_dir:
            raise
        fallback_dir = os.path.join(os.path.abspath(db.DATA_DIR), ".locks")
        os.makedirs(fallback_dir, exist_ok=True)
        return fallback_dir


@contextmanager
def tenant_lock(
    subdomain_slug: str,
    *,
    output_dir: str | None = None,
) -> Iterator[str]:
    """Serialize mutating disk and publish operations for a single tenant across threads and processes.

    Acquires the in-process threading.Lock and an exclusive POSIX fcntl.flock on
    <tenants_root>/.locks/<slug>.lock, releasing both in reverse order on exit.
    Re-entrant per thread so nested operations (e.g. build_and_publish_tenant_site
    calling publish_tenant_site -> publish_tenant_brand, or approve_and_freeze_draft
    calling save_tenant_asset) never self-deadlock while concurrent threads and OS
    processes for the same tenant serialize cleanly and different tenants execute in
    parallel.
    """
    slug = db.validate_tenant_slug(subdomain_slug)
    held: set[str] | None = getattr(_HELD_TENANT_LOCKS, "slugs", None)
    if held is None:
        held = set()
        _HELD_TENANT_LOCKS.slugs = held
    if slug in held:
        yield slug
        return
    lock = get_tenant_lock(slug)
    lock.acquire()
    lock_fh: BinaryIO | None = None
    flock_acquired = False
    try:
        locks_dir = _resolve_tenant_locks_dir(output_dir)
        lock_path = os.path.join(locks_dir, f"{slug}.lock")
        lock_fh = open(lock_path, "a+b")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        flock_acquired = True
        held.add(slug)
        try:
            yield slug
        finally:
            held.discard(slug)
    finally:
        try:
            if lock_fh is not None:
                try:
                    if flock_acquired:
                        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_fh.close()
        finally:
            lock.release()


def get_tenants_output_dir() -> str:
    """Resolve the active static tenants directory, honoring runtime env overrides."""
    return os.environ.get("FLIGHTDECK_TENANTS_DIR") or DEFAULT_TENANTS_OUTPUT_DIR


def build_subdomain_url(slug: str) -> str:
    """Return the canonical HTTPS wildcard subdomain URL for a validated tenant slug."""
    base = (os.environ.get("FLIGHTDECK_SUBDOMAIN_BASE") or DEFAULT_SUBDOMAIN_BASE).strip().lstrip(".") or "fieldit.app"
    return f"https://{slug}.{base}"


def _format_utc_mtime(path: str) -> str:
    """Format a file's mtime as an ISO-8601 UTC timestamp."""
    ts = os.path.getmtime(path)
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_public_meta(
    slug: str,
    validated: dict[str, str],
    logo_url: str,
    tenant_id: str = "",
    *,
    site_enabled: bool = False,
    site_published: bool = False,
) -> dict[str, Any]:
    """Build the canonical brand.json public metadata dict for a tenant."""
    public_slug = extract_canonical_tenant_slug(slug) or slug
    return {
        "subdomain_slug": public_slug,
        "tenant_id": public_slug,
        "entity": "it_whitelabel",
        "white_label": True,
        "display_name": validated["display_name"],
        "tagline": validated["tagline"],
        "issuer_line": validated["issuer_line"],
        "logo_url": logo_url or "/favicon.svg",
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
        "site_enabled": site_enabled,
        "site_published": site_published,
        "site_preview_path": "/site/" if site_published else "",
    }


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()

TENANT_HTML_PAGES: tuple[str, ...] = (
    "index.html",
    "pipeline.html",
    "tma.html",
    "branding.html",
    "stage_00_intake_router_canonical_json/code.html",
    "stage_01_build_solution_planner_01b/code.html",
    "stage_02_build_doc_executor_02b/code.html",
    "stage_02c_pre_compile_qa_colab_status/code.html",
    "stage_03_rev_invoicer_mode_1_mode_2/code.html",
    "stage_04_drive_catalog_architect/code.html",
    "stage_05_self_improvement_architect/code.html",
)

TENANT_PWA_ICON_SIZES: dict[str, int] = {
    "apple-touch-icon.png": 180,
    "icon-192.png": 192,
    "icon-512.png": 512,
}

_CORE_BUNDLE_FILES: tuple[str, ...] = tuple(
    sorted(
        ("brand.css", "brand.json", "favicon.svg", "site.webmanifest")
        + TENANT_HTML_PAGES
    )
) + tuple(sorted(TENANT_PWA_ICON_SIZES.keys()))

_ALLOWED_LOGO_EXTS = frozenset({".png", ".svg", ".jpg", ".jpeg", ".webp", ".ico"})
_RASTER_LOGO_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_MIME_BY_EXT = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}
_SAFE_CSS_FONT_RE = re.compile(r"^[A-Za-z0-9 _-]+$")
_HARD_PARENT_BRAND_RE = re.compile(
    r"SpatialOps(?:\s*,?\s*LLC)?|SLCreations(?:\s*,?\s*LLC)?|Defiant[\s_-]*Fungi",
    re.IGNORECASE,
)
_INTERNAL_HOST_RE = re.compile(r"server726", re.IGNORECASE)
_SHARED_ASSET_PATH_RE = re.compile(
    r"/assets/flightdeck-[a-z0-9._-]+\.(?:js|css)(?:\?[^\"'\s>]*)?",
    re.IGNORECASE,
)
_TECHNICAL_HTML_ATTR_RE = re.compile(
    r'(?:value="FieldIT-WhiteLabel"|data-lp-entity="FieldIT-WhiteLabel"|data-entity="FieldIT"|id="tma-btn-fieldit-wo"|id="tab-fieldit-billing"|aria-controls="panel-fieldit-billing"|id="panel-fieldit-billing"|aria-labelledby="tab-fieldit-billing")',
)
_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL)


def css_font_token(font_name: str, fallback: str) -> str:
    cleaned = str(font_name or "").strip()
    if not cleaned or not _SAFE_CSS_FONT_RE.fullmatch(cleaned):
        return fallback
    return f"'{cleaned}', {fallback}"


def css_string_escape(val: str) -> str:
    return str(val or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", "")


_css_font_token = css_font_token
_css_string_escape = css_string_escape


def _assert_clean_output(content: str, label: str, *, html_mode: bool = False) -> None:
    if _INTERNAL_HOST_RE.search(content):
        raise ValueError(
            f"Refusing to publish {label}: detected forbidden internal hostname (server726) in rendered output"
        )
    if html_mode:
        if _HARD_PARENT_BRAND_RE.search(content):
            raise ValueError(
                f"Refusing to publish {label}: detected forbidden parent brand mark in rendered output"
            )
        scrubbed_for_check = _SCRIPT_BLOCK_RE.sub("", content)
        scrubbed_for_check = _SHARED_ASSET_PATH_RE.sub("/assets/shared-runtime", scrubbed_for_check)
        scrubbed_for_check = _TECHNICAL_HTML_ATTR_RE.sub("", scrubbed_for_check)
        if branding._PARENT_BRAND_RE.search(scrubbed_for_check):
            raise ValueError(
                f"Refusing to publish {label}: detected forbidden parent brand mark in rendered output"
            )
        return
    if branding._PARENT_BRAND_RE.search(content):
        raise ValueError(
            f"Refusing to publish {label}: detected forbidden parent brand mark in rendered output"
        )


_DEFAULT_CONTRAST_SURFACES = color_utils.DEFAULT_CONTRAST_SURFACES
_parse_hex_rgb = color_utils.parse_hex_rgb
_rgb_to_hex = color_utils.rgb_to_hex
relative_luminance = color_utils.relative_luminance
contrast_ratio = color_utils.contrast_ratio
_blend_rgb = color_utils.blend_rgb
ensure_aa_contrast = color_utils.ensure_aa_contrast


def render_brand_css(
    slug: str,
    brand: dict[str, str],
    logo_url: str = "",
    *,
    header_label: str = "Pre-rendered white-label brand variables for tenant",
    hide_internal_only: bool = True,
    assert_clean: bool = True,
) -> str:
    """Render shared --fd-* brand CSS custom properties and base typography rules."""
    heading_font = css_font_token(brand["font_heading"], "sans-serif")
    body_font = css_font_token(brand["font_body"], "sans-serif")
    mono_font = css_font_token(brand["font_mono"], "monospace")
    caption_font = css_font_token(brand["font_caption"], "sans-serif")
    esc_slug = css_string_escape(slug)
    esc_name = css_string_escape(brand["display_name"])
    logo_css = f'url("{css_string_escape(logo_url)}")' if logo_url else "none"

    surfaces = (brand.get("background", ""), brand.get("panel", ""))
    masthead_fallback = brand.get("masthead_text", "")
    link_text = ensure_aa_contrast(
        brand.get("primary", ""),
        surfaces,
        min_ratio=4.5,
        fallback_hex=masthead_fallback,
    )
    muted_text = ensure_aa_contrast(
        brand.get("muted", ""),
        surfaces,
        min_ratio=4.5,
        fallback_hex=masthead_fallback,
    )
    accent_text = ensure_aa_contrast(
        brand.get("accent", ""),
        surfaces,
        min_ratio=4.5,
        fallback_hex=masthead_fallback,
    )
    primary_rgb = _parse_hex_rgb(brand.get("primary", ""))
    surface_rgb_set = {
        rgb for s in surfaces if (rgb := _parse_hex_rgb(s)) is not None
    }
    focus_source = (
        brand.get("accent", "")
        if primary_rgb is None or primary_rgb in surface_rgb_set
        else brand.get("primary", "")
    )
    if not _parse_hex_rgb(focus_source):
        focus_source = brand.get("primary", "") or brand.get("accent", "")
    focus_ring = ensure_aa_contrast(
        focus_source,
        surfaces,
        min_ratio=4.5,
        fallback_hex=masthead_fallback,
    )

    css = (
        f"/* {header_label}: {slug} */\n"
        ":root {\n"
        f"  --fd-bg-canvas: {brand['background']};\n"
        f"  --fd-bg-panel: {brand['panel']};\n"
        f"  --fd-accent-cyan: {brand['primary']};\n"
        f"  --fd-accent-magenta: {brand['accent']};\n"
        f"  --fd-accent-ice: {brand['rule']};\n"
        f"  --fd-text-primary: {brand['masthead_text']};\n"
        f"  --fd-text-muted: {brand['muted']};\n"
        f"  --fd-brand-primary: {brand['primary']};\n"
        f"  --fd-brand-bg: {brand['background']};\n"
        f"  --fd-brand-accent: {brand['accent']};\n"
        f"  --fd-brand-panel: {brand['panel']};\n"
        f"  --fd-brand-masthead-text: {brand['masthead_text']};\n"
        f"  --fd-brand-rule: {brand['rule']};\n"
        f"  --fd-brand-muted: {brand['muted']};\n"
        f"  --fd-brand-text: {brand['text']};\n"
        f"  --fd-brand-link-text: {link_text};\n"
        f"  --fd-brand-muted-text: {muted_text};\n"
        f"  --fd-brand-accent-text: {accent_text};\n"
        f"  --fd-focus-ring: {focus_ring};\n"
        f"  --fd-font-heading: {heading_font};\n"
        f"  --fd-font-body: {body_font};\n"
        f"  --fd-font-mono: {mono_font};\n"
        f"  --fd-font-caption: {caption_font};\n"
        f'  --fd-tenant-slug: "{esc_slug}";\n'
        f'  --fd-tenant-name: "{esc_name}";\n'
        f"  --fd-tenant-logo-url: {logo_css};\n"
        "}\n\n"
        "body {\n"
        "  background-color: var(--fd-bg-canvas);\n"
        "  font-family: var(--fd-font-body);\n"
        "}\n\n"
        ".font-display,\n"
        ".fd-hero-title {\n"
        "  font-family: var(--fd-font-heading);\n"
        "}\n\n"
        ".font-mono {\n"
        "  font-family: var(--fd-font-mono);\n"
        "}\n"
    )
    if hide_internal_only:
        css += (
            "\n"
            '[data-internal-only="true"] {\n'
            "  display: none !important;\n"
            "}\n"
        )
    if assert_clean:
        _assert_clean_output(css, f"{slug}/brand.css")
    return css


def render_tenant_brand_css(
    slug: str,
    brand: dict[str, str],
    logo_url: str = "",
) -> str:
    """Render per-tenant CSS variable overrides loaded before body paint."""
    return render_brand_css(
        slug,
        brand,
        logo_url=logo_url,
        header_label="Pre-rendered white-label brand variables for tenant",
        hide_internal_only=True,
        assert_clean=True,
    )


def render_tenant_manifest(
    slug: str,
    brand: dict[str, str],
    logo_url: str = "",
) -> str:
    """Render pre-rendered site.webmanifest for the tenant subdomain."""
    display_name = brand["display_name"].strip()
    short_name = display_name[:24].strip() or "Operations Portal"
    description = (brand.get("tagline") or f"{display_name} Operations Portal").strip()
    icons: list[dict[str, str]] = []
    if logo_url:
        ext = os.path.splitext(logo_url)[1].lower()
        icons.append(
            {
                "src": logo_url,
                "sizes": "any" if ext == ".svg" else "512x512",
                "type": _MIME_BY_EXT.get(ext, "image/png"),
                "purpose": "any",
            }
        )
    icons.extend(
        [
            {
                "src": "/icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/favicon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
            },
        ]
    )
    manifest = {
        "name": f"{display_name} — Operations Portal",
        "short_name": short_name,
        "description": description,
        "start_url": "/",
        "display": "standalone",
        "background_color": brand["background"],
        "theme_color": brand["background"],
        "icons": icons,
    }
    raw = json.dumps(manifest, indent=2) + "\n"
    _assert_clean_output(raw, f"{slug}/site.webmanifest")
    return raw


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + chunk_type + data + struct.pack("!I", crc)


def _encode_geometric_png(
    size: int,
    bg_rgb: tuple[int, int, int],
    primary_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
) -> bytes:
    """Pure-stdlib RGBA PNG encoder producing a neutral geometric tenant emblem."""
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    outer_r2 = (size * 0.38) ** 2
    inner_r2 = (size * 0.24) ** 2
    dot_r2 = (size * 0.08) ** 2
    bg_px = bytes((bg_rgb[0], bg_rgb[1], bg_rgb[2], 255))
    pri_px = bytes((primary_rgb[0], primary_rgb[1], primary_rgb[2], 255))
    acc_px = bytes((accent_rgb[0], accent_rgb[1], accent_rgb[2], 255))

    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG filter type 0 (None)
        dy = y - cy
        dy2 = dy * dy
        for x in range(size):
            dx = x - cx
            d2 = dx * dx + dy2
            if d2 <= dot_r2:
                rows.extend(acc_px)
            elif inner_r2 <= d2 <= outer_r2:
                rows.extend(pri_px)
            else:
                rows.extend(bg_px)

    ihdr = struct.pack("!IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def render_tenant_pwa_icons(
    brand: dict[str, str],
    *,
    resolved_logo: str = "",
) -> dict[str, bytes]:
    """Generate tenant-branded PNG PWA icons (180, 192, 512) with zero parent assets."""
    bg_rgb = color_utils.parse_hex_rgb(brand.get("background", "")) or (11, 13, 20)
    primary_rgb = color_utils.parse_hex_rgb(brand.get("primary", "")) or (56, 189, 248)
    accent_rgb = color_utils.parse_hex_rgb(brand.get("accent", "")) or (148, 163, 184)
    panel_rgb = color_utils.parse_hex_rgb(brand.get("panel", "")) or (30, 41, 59)
    masthead_rgb = color_utils.parse_hex_rgb(brand.get("masthead_text", "")) or (248, 250, 252)

    icons: dict[str, bytes] = {}
    pil_image_mod: Any = None
    pil_draw_mod: Any = None
    try:
        from PIL import Image as _PilImage
        from PIL import ImageDraw as _PilImageDraw

        pil_image_mod = _PilImage
        pil_draw_mod = _PilImageDraw
    except ImportError:
        pil_image_mod = None
        pil_draw_mod = None

    use_raster_logo = bool(
        pil_image_mod is not None
        and resolved_logo
        and os.path.isfile(resolved_logo)
        and os.path.splitext(resolved_logo)[1].lower() in _RASTER_LOGO_EXTS
    )

    for filename, size in TENANT_PWA_ICON_SIZES.items():
        if pil_image_mod is not None:
            canvas = pil_image_mod.new("RGBA", (size, size), (*bg_rgb, 255))
            rendered_logo = False
            if use_raster_logo:
                try:
                    with pil_image_mod.open(resolved_logo) as src_img:
                        logo_rgba = src_img.convert("RGBA")
                        pad = max(8, int(size * 0.14))
                        max_dim = max(1, size - (2 * pad))
                        logo_rgba.thumbnail((max_dim, max_dim))
                        ox = (size - logo_rgba.width) // 2
                        oy = (size - logo_rgba.height) // 2
                        canvas.alpha_composite(logo_rgba, (ox, oy))
                        rendered_logo = True
                except (OSError, ValueError) as exc:
                    print(
                        f"[brand-publisher] Falling back to geometric icon for {filename}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                    rendered_logo = False
            if not rendered_logo and pil_draw_mod is not None:
                draw = pil_draw_mod.Draw(canvas)
                m_outer = int(size * 0.125)
                m_inner = int(size * 0.25)
                stroke_w = max(2, size // 32)
                draw.ellipse(
                    (m_outer, m_outer, size - m_outer, size - m_outer),
                    outline=(*panel_rgb, 255),
                    width=stroke_w,
                )
                draw.ellipse(
                    (m_inner, m_inner, size - m_inner, size - m_inner),
                    outline=(*primary_rgb, 255),
                    width=stroke_w,
                )
                mid = size // 2
                draw.polygon(
                    [
                        (mid, int(size * 0.16)),
                        (int(size * 0.59), mid),
                        (mid, int(size * 0.42)),
                        (int(size * 0.41), mid),
                    ],
                    fill=(*primary_rgb, 255),
                )
                draw.polygon(
                    [
                        (mid, int(size * 0.84)),
                        (int(size * 0.59), mid),
                        (mid, int(size * 0.58)),
                        (int(size * 0.41), mid),
                    ],
                    outline=(*accent_rgb, 255),
                )
                dot_r = max(3, size // 22)
                draw.ellipse(
                    (mid - dot_r, mid - dot_r, mid + dot_r, mid + dot_r),
                    fill=(*masthead_rgb, 255),
                )
            buf = io.BytesIO()
            canvas.save(buf, format="PNG", optimize=True)
            icons[filename] = buf.getvalue()
        else:
            icons[filename] = _encode_geometric_png(size, bg_rgb, primary_rgb, accent_rgb)
    return icons


def render_tenant_favicon_svg(slug: str, brand: dict[str, str]) -> str:
    """Render a neutral geometric tenant emblem SVG colored with tenant tokens."""
    esc_name = html.escape(brand["display_name"], quote=True)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="{esc_name} Emblem">\n'
        f'  <rect width="64" height="64" rx="14" fill="{brand["background"]}"/>\n'
        f'  <circle cx="32" cy="32" r="24" fill="none" stroke="{brand["panel"]}" stroke-width="2"/>\n'
        f'  <circle cx="32" cy="32" r="16" fill="none" stroke="{brand["rule"]}" stroke-width="1.5" stroke-dasharray="4 3"/>\n'
        f'  <polygon points="32,10 38,32 32,27 26,32" fill="{brand["primary"]}"/>\n'
        f'  <polygon points="32,54 38,32 32,37 26,32" fill="none" stroke="{brand["accent"]}" stroke-width="1.5"/>\n'
        f'  <circle cx="32" cy="32" r="3" fill="{brand["masthead_text"]}"/>\n'
        "</svg>\n"
    )
    _assert_clean_output(svg, f"{slug}/favicon.svg")
    return svg


def _scrub_page_title(page_name: str, esc_name: str, original_title: str) -> str:
    if page_name == "index.html":
        return f"<title>{esc_name} — Operations Portal</title>"
    if page_name == "pipeline.html":
        return f"<title>{esc_name} — Pipeline Rail</title>"
    if page_name == "tma.html":
        return f"<title>{esc_name} — Mobile Command</title>"
    if page_name == "branding.html":
        return f"<title>{esc_name} — Branding Studio</title>"
    inner = re.sub(r"</?title[^>]*>", "", original_title, flags=re.IGNORECASE | re.DOTALL).strip()
    inner = re.sub(
        r"\s*[—-]\s*(?:SpatialOps\s+)?Flight\s*Deck(?:\s+Command)?",
        "",
        inner,
        flags=re.IGNORECASE,
    ).strip()
    inner = branding.scrub_parent_brands(inner).strip(" —-")
    if inner:
        return f"<title>{inner} — {esc_name}</title>"
    return f"<title>{esc_name} — Operations Portal</title>"


def render_tenant_html(
    slug: str,
    brand: dict[str, str],
    template_html: str,
    *,
    logo_url: str = "",
    tenant_id: str = "",
    page_name: str = "index.html",
) -> str:
    """Pre-render any portal HTML page for a tenant subdomain with zero parent-brand marks."""
    public_slug = extract_canonical_tenant_slug(slug) or slug
    esc_slug = html.escape(public_slug, quote=True)
    esc_tid = esc_slug
    esc_name = html.escape(brand["display_name"], quote=True)
    esc_upper_name = html.escape(brand["display_name"].upper(), quote=True)
    esc_tagline = html.escape(
        (brand.get("tagline") or "OPERATIONS PORTAL · VERIFIED DELIVERY").strip(),
        quote=True,
    )
    esc_bg = html.escape(brand["background"], quote=True)
    esc_logo = html.escape(logo_url or "/favicon.svg", quote=True)

    out = template_html

    # Inject tenant metadata attributes (including data-tenant-id) on <html> before any JS runs
    out = re.sub(
        r"<html\b([^>]*)>",
        (
            f'<html\\1 data-tenant-slug="{esc_slug}" '
            f'data-tenant-id="{esc_tid}" '
            f'data-tenant-name="{esc_name}" '
            f'data-tenant-logo="{esc_logo}">'
        ),
        out,
        count=1,
    )

    # Update theme-color and <title>
    out = re.sub(
        r'<meta\s+name="theme-color"\s+content="[^"]*"\s*/?>',
        f'<meta name="theme-color" content="{esc_bg}" />',
        out,
        count=1,
    )
    out = re.sub(
        r"<title[^>]*>.*?</title>",
        lambda m: _scrub_page_title(page_name, esc_name, m.group(0)),
        out,
        count=1,
        flags=re.DOTALL,
    )

    # Populate brand slots pre-paint across index, pipeline, and all 7 stage pages
    out = re.sub(
        r'(<span[^>]*data-brand-slot="(?:header_title|topbar-title)"[^>]*>).*?(</span>)',
        rf"\1{esc_upper_name} // OPERATIONS\2",
        out,
        flags=re.DOTALL,
    )
    out = re.sub(
        r'(<span[^>]*data-brand-slot="hub_label"[^>]*>).*?(</span>)',
        rf"\1{esc_upper_name}\2",
        out,
        flags=re.DOTALL,
    )
    out = re.sub(
        r'(<span[^>]*data-brand-slot="display_name"[^>]*>).*?(</span>)',
        rf"\1{esc_upper_name}\2",
        out,
        flags=re.DOTALL,
    )
    out = re.sub(
        r'(<h1[^>]*data-brand-slot="hero_title"[^>]*>).*?(</h1>)',
        rf"\1{esc_name}\2",
        out,
        flags=re.DOTALL,
    )
    out = re.sub(
        r'(<span[^>]*data-brand-slot="hero_subtitle"[^>]*>).*?(</span>)',
        r"\1OPERATIONS PORTAL\2",
        out,
        flags=re.DOTALL,
    )
    out = re.sub(
        r'(<p[^>]*data-brand-slot="tagline"[^>]*>).*?(</p>)',
        rf"\1{esc_tagline}\2",
        out,
        flags=re.DOTALL,
    )

    if logo_url:
        emblem_img = (
            f'<img src="{esc_logo}" alt="{esc_name}" '
            'class="fd-hero-compass object-contain rounded-full" width="64" height="64" />'
        )
        out = re.sub(
            r'(<div[^>]*id="brand-hero-emblem"[^>]*>).*?(</div>)',
            rf"\1{emblem_img}\2",
            out,
            count=1,
            flags=re.DOTALL,
        )

    # Replace parent brand PNG logos (e.g. tma.html header icon) with tenant logo
    out = re.sub(
        r'/assets/brand/spatialops-[^"\'\s>]+',
        esc_logo,
        out,
        flags=re.IGNORECASE,
    )

    # Strip internal-only UI notices and parent entity options/chips
    out = re.sub(
        r'\s*<span[^>]*data-internal-only="true"[^>]*>.*?</span>',
        "",
        out,
        flags=re.DOTALL,
    )
    for internal_val in ("SpatialOps", "SLCreations", "Defiant Fungi", "FieldIT"):
        out = re.sub(
            rf'\s*<option\s+value="{re.escape(internal_val)}"[^>]*>.*?</option>',
            "",
            out,
            flags=re.DOTALL,
        )
        out = re.sub(
            rf'\s*<button[^>]*data-lp-entity="{re.escape(internal_val)}"[^>]*>.*?</button>',
            "",
            out,
            flags=re.DOTALL,
        )
    for internal_val in ("SpatialOps", "SLCreations", "Defiant Fungi"):
        out = re.sub(
            rf'\s*<button[^>]*data-entity="{re.escape(internal_val)}"[^>]*>.*?</button>',
            "",
            out,
            flags=re.DOTALL,
        )

    # Relabel remaining white-label entity controls to the tenant's display name
    out = re.sub(
        r'(<option\s+value="FieldIT-WhiteLabel"[^>]*>).*?(</option>)',
        rf"\1{esc_name} (White-Label)\2",
        out,
        flags=re.DOTALL,
    )
    out = re.sub(
        r'(<button[^>]*data-lp-entity="FieldIT-WhiteLabel"[^>]*>).*?(</button>)',
        rf"\1{esc_name}\2",
        out,
        flags=re.DOTALL,
    )
    out = re.sub(
        r'(<button[^>]*data-entity="FieldIT"[^>]*>.*?<span[^>]*>).*?(</span>.*?</button>)',
        rf"\1{esc_name}\2",
        out,
        flags=re.DOTALL,
    )

    # Scrub HTML comments so no parent brand strings remain in markup
    out = re.sub(
        r"<!--(.*?)-->",
        lambda m: f"<!-- {branding.scrub_parent_brands(m.group(1)).strip() or 'Portal Section'} -->",
        out,
        flags=re.DOTALL,
    )

    # Rewrite internal route/storage identifiers and inline script defaults
    out = out.replace("/spatialops_flight_deck/code.html", "/")
    out = out.replace("spatialops_flightdeck_state_v1", f"portal_{slug}_state_v1")
    out = out.replace("spatialops_flightdeck_onboarding_v1", f"portal_{slug}_onboarding_v1")
    out = out.replace(
        "['SpatialOps', 'SLCreations', 'Defiant Fungi', 'FieldIT', 'FieldIT-WhiteLabel']",
        "['FieldIT-WhiteLabel']",
    )
    out = out.replace(
        "spatialops_flightdeck_billing_panel_hidden_v1",
        f"portal_{slug}_billing_panel_hidden_v1",
    )
    out = re.sub(
        r"\s*SpatialOps:\s*'SpatialOps, LLC',\s*",
        "\n",
        out,
    )
    out = re.sub(
        r"\s*SLCreations:\s*'SLCreations, LLC',\s*",
        "\n",
        out,
    )
    out = re.sub(
        r"\s*'Defiant Fungi':\s*'Defiant Fungi \(DBA\)',\s*",
        "\n",
        out,
    )
    out = out.replace("'SpatialOps, LLC'", f"'{esc_name}'")
    out = out.replace("'SpatialOps'", "'FieldIT-WhiteLabel'")
    out = out.replace("&quot;SpatialOps&quot;", "&quot;FieldIT-WhiteLabel&quot;")
    out = out.replace("&#34;SpatialOps, LLC&#34;", f"&#34;{esc_name}&#34;")
    out = out.replace("&#34;SpatialOps&#34;", f"&#34;{esc_name}&#34;")
    out = out.replace("mcp://spatialops-router/ingest", "mcp://portal-router/ingest")

    # Scrub internal server726 hostnames across HTML text, comments, and inline scripts
    out = re.sub(
        r"https?://n8n\.server726\.local/webhook/intake",
        "/webhook/intake",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r"n8n\.server726\.local/webhook/intake",
        "/webhook/intake",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"server726-n8n-worker", "portal-automation-worker", out, flags=re.IGNORECASE)
    out = re.sub(r"server726\s*/\s*n8n", "Automation / n8n", out, flags=re.IGNORECASE)

    # Scrub visible parent/sibling/product brand strings across all 11 pages
    out = re.sub(
        r"SpatialOps\s*//\s*Flight\s*Deck",
        lambda _: esc_upper_name,
        out,
        flags=re.IGNORECASE,
    )
    out = out.replace("SpatialOps FlightDeck", esc_name)
    out = out.replace("SpatialOps Flight Deck", esc_name)
    out = out.replace("FlightDeck Mobile Command", "Operations Mobile Command")
    out = out.replace("Open Full Desktop FlightDeck", "Open Full Desktop Portal")
    out = out.replace("FlightDeck API", "Operations API")
    out = out.replace("<strong>/flightdeck</strong>", "<strong>/portal</strong>")
    out = out.replace("FieldIT Work Order (00b)", "Field Work Order (00b)")
    out = out.replace("https://fd.spatialops.llc/tma", "/tma")
    out = out.replace("https://flightdeck.spatialops.llc/tma", "/tma")
    out = out.replace("https://fd.defiantfungi.com/tma", "/tma")
    out = out.replace("https://flightdeck.defiantfungi.com/tma", "/tma")
    out = out.replace("Workspace Onboarding &amp; FieldIT Billing", "Workspace Onboarding &amp; Billing")
    out = out.replace("Workspace Onboarding and FieldIT Billing", "Workspace Onboarding and Billing")
    out = out.replace("Onboarding Checklist and FieldIT Billing Quotas", "Onboarding Checklist and Workspace Quotas")
    out = out.replace("FieldIT Billing", "Workspace Billing")
    out = out.replace("(including FieldIT White-Label)", "(White-Label Workspace)")
    out = out.replace("FieldIT Plan and Quota Status", "Workspace Plan and Quota Status")
    out = out.replace("FieldIT Plan:", "Workspace Plan:")
    out = out.replace("FieldIT Subscription Plans", "Workspace Subscription Plans")
    out = out.replace(
        "Internal avenues (SpatialOps, SLCreations, Defiant Fungi) bypass Stripe gates",
        "Enterprise workspaces manage quotas via account administration",
    )
    out = out.replace("FieldIT-WhiteLabel isolation defaults", "White-label isolation defaults")
    out = out.replace("Select a FieldIT plan", "Select a workspace plan")
    out = out.replace("Active FieldIT subscription required", "Active workspace subscription required")
    out = out.replace(" — Flightdeck Command", " — Operations Portal")
    out = out.replace("SpatialOps, LLC · EIN-BOUND", f"{esc_name} · ISOLATED")
    out = out.replace("Entity &amp; Firewall: SpatialOps, LLC", f"Entity &amp; Firewall: {esc_name}")
    out = out.replace("Subject: [SpatialOps] Invoice", f"Subject: [{esc_name}] Invoice")
    out = out.replace(">SpatialOps, LLC<", f">{esc_name}<")
    out = out.replace(">SpatialOps<", f">{esc_name}<")

    # Neutralize default subdomain-live-link and site-preview-link placeholders in branding.html
    out = re.sub(
        r'(<a[^>]*id="subdomain-live-link"[^>]*\bhref=")[^"]*("[^>]*>).*?(</a>)',
        rf'\1/\2{esc_name} Portal\3',
        out,
        flags=re.DOTALL,
    )
    out = re.sub(
        r'(<a[^>]*id="site-preview-link"[^>]*\bhref=")[^"]*("[^>]*>).*?(</a>)',
        rf'\1/site/\2{esc_name} Site\3',
        out,
        flags=re.DOTALL,
    )
    out = out.replace("https://your-slug.fieldit.app/site/", "/site/")
    out = out.replace("<slug>.fieldit.app/site/", "/site/")
    out = out.replace(".fieldit.app/site/", "/site/")

    # Neutralize any remaining aria-label or title references
    out = re.sub(
        r'aria-label="[^"]*(?:SpatialOps|SLCreations|Defiant[\s_-]*Fungi|Flight\s*Deck|FieldIT)[^"]*"',
        f'aria-label="{esc_name} Portal"',
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r'title="[^"]*(?:SpatialOps|SLCreations|Defiant[\s_-]*Fungi|Flight\s*Deck|FieldIT)[^"]*"',
        f'title="{esc_name} Portal"',
        out,
        flags=re.IGNORECASE,
    )

    _assert_clean_output(out, f"{slug}/{page_name}", html_mode=True)
    return out


def render_tenant_index_html(
    slug: str,
    brand: dict[str, str],
    template_html: str,
    logo_url: str = "",
    tenant_id: str = "",
) -> str:
    """Pre-render index.html for a tenant subdomain with zero parent-brand marks."""
    return render_tenant_html(
        slug,
        brand,
        template_html,
        logo_url=logo_url,
        tenant_id=tenant_id,
        page_name="index.html",
    )


def _atomic_swap_symlink(target_dir: str, release_dir: str) -> None:
    """Atomically point target_dir symlink to release_dir (POSIX rename)."""
    parent = os.path.dirname(os.path.abspath(target_dir))
    rel_target = os.path.relpath(release_dir, parent)
    tmp_link = os.path.join(
        parent,
        f".swap-{os.path.basename(target_dir)}-{os.getpid()}-{hashlib.sha256(release_dir.encode('utf-8')).hexdigest()[:8]}",
    )
    try:
        if os.path.lexists(tmp_link):
            os.unlink(tmp_link)
        os.symlink(rel_target, tmp_link)
        if os.path.isdir(target_dir) and not os.path.islink(target_dir):
            backup_dir = f"{target_dir}.legacy-{os.getpid()}"
            os.replace(target_dir, backup_dir)
            try:
                os.replace(tmp_link, target_dir)
            except Exception:
                os.replace(backup_dir, target_dir)
                raise
            shutil.rmtree(backup_dir, ignore_errors=True)
        else:
            os.replace(tmp_link, target_dir)
    finally:
        if os.path.lexists(tmp_link):
            try:
                os.unlink(tmp_link)
            except OSError as exc:
                print(
                    f"[brand-publisher] Failed to remove temp symlink {tmp_link}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )


def _collect_live_symlink_targets(tenants_root: str) -> set[str]:
    """Return canonical realpaths currently targeted by symlinks in tenants_root."""
    targets: set[str] = set()
    if not os.path.isdir(tenants_root):
        return targets
    for entry in os.listdir(tenants_root):
        if entry in {".releases", ".locks"}:
            continue
        link_path = os.path.join(tenants_root, entry)
        try:
            if os.path.islink(link_path):
                targets.add(os.path.realpath(link_path))
        except OSError:
            continue
    return targets


def _prune_old_releases(
    releases_root: str,
    slug: str,
    keep_name: str,
    *,
    tenants_root: str | None = None,
) -> None:
    if not os.path.isdir(releases_root):
        return

    tenant_releases_dir = os.path.join(releases_root, slug)
    if os.path.isdir(tenant_releases_dir):
        for entry in os.listdir(tenant_releases_dir):
            if entry == keep_name or entry.startswith(".staging-"):
                continue
            entry_path = os.path.join(tenant_releases_dir, entry)
            if os.path.isdir(entry_path) and not os.path.islink(entry_path):
                shutil.rmtree(entry_path, ignore_errors=True)

    resolved_tenants_root = (
        os.path.abspath(tenants_root)
        if tenants_root is not None
        else os.path.dirname(os.path.abspath(releases_root))
    )
    live_targets = _collect_live_symlink_targets(resolved_tenants_root)
    legacy_pattern = re.compile(
        rf"^{re.escape(slug)}-[0-9a-f]{{12}}-[0-9]+-[0-9a-f]{{8}}$"
    )
    for entry in os.listdir(releases_root):
        if not legacy_pattern.match(entry):
            continue
        entry_path = os.path.join(releases_root, entry)
        if not os.path.isdir(entry_path) or os.path.islink(entry_path):
            continue
        entry_real = os.path.realpath(entry_path)
        if any(
            target == entry_real or target.startswith(entry_real + os.sep)
            for target in live_targets
        ):
            continue
        shutil.rmtree(entry_path, ignore_errors=True)


_SITE_BRAND_HASH_FILE = ".brand-hash"
_PUBLISH_META_FILE = ".publish-meta.json"
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _read_publish_meta(target_path: str) -> dict[str, Any] | None:
    """Read and validate the immutable .publish-meta.json sidecar if present."""
    meta_path = os.path.join(target_path, _PUBLISH_META_FILE)
    if os.path.islink(meta_path) or not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    sha256 = data.get("sha256")
    files = data.get("files")
    site_published = data.get("site_published")
    logo_sha256 = data.get("logo_sha256")
    site_brand_hash = data.get("site_brand_hash", "")
    if not isinstance(sha256, str) or not _SHA256_HEX_RE.fullmatch(sha256):
        return None
    if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
        return None
    if not isinstance(site_published, bool):
        return None
    if logo_sha256 is not None:
        if not isinstance(logo_sha256, str) or (
            logo_sha256 != "" and not _SHA256_HEX_RE.fullmatch(logo_sha256)
        ):
            return None
    if not isinstance(site_brand_hash, str):
        return None
    return data


def _compute_site_brand_fingerprint(
    css_content: str,
    *,
    resolved_logo: str = "",
    logo_bytes: bytes | None = None,
    validated: dict[str, str] | None = None,
    row: dict[str, Any] | None = None,
) -> str:
    """Compute a deterministic SHA-256 fingerprint of brand CSS, logo bytes, and site config inputs."""
    digest = hashlib.sha256()
    digest.update(b"css\0")
    digest.update(css_content.encode("utf-8"))
    digest.update(b"\0logo\0")
    if logo_bytes is not None:
        digest.update(logo_bytes)
    elif resolved_logo and os.path.isfile(resolved_logo):
        with open(resolved_logo, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                digest.update(chunk)

    site_cfg_raw = row.get("site_config") if isinstance(row, dict) else None
    site_cfg = site_cfg_raw if isinstance(site_cfg_raw, dict) else {}
    studio_kit: dict[str, Any] = {}
    if isinstance(row, dict) and isinstance(row.get("studio_kit_json"), str) and row["studio_kit_json"].strip():
        try:
            parsed_kit = json.loads(row["studio_kit_json"])
            if isinstance(parsed_kit, dict):
                studio_kit = parsed_kit
        except (ValueError, TypeError):
            studio_kit = {}

    kit_schemas_raw = studio_kit.get("schemas")
    kit_schemas: dict[str, Any] = kit_schemas_raw if isinstance(kit_schemas_raw, dict) else {}
    kit_web_raw = studio_kit.get("website")
    kit_web: dict[str, Any] = kit_web_raw if isinstance(kit_web_raw, dict) else {}
    kit_site_raw = studio_kit.get("site")
    kit_site: dict[str, Any] = kit_site_raw if isinstance(kit_site_raw, dict) else {}

    contact_email = str(
        site_cfg.get("contact_email")
        or kit_site.get("contact_email")
        or kit_web.get("contact_email")
        or ""
    ).strip()
    site_cta = str(kit_schemas.get("site_cta") or "").strip()

    extra_pages_raw = site_cfg.get("extra_pages")
    extra_pages: list[dict[str, Any]] = []
    if isinstance(extra_pages_raw, list):
        for p in extra_pages_raw:
            if isinstance(p, dict):
                extra_pages.append(
                    {
                        "slug": str(p.get("slug") or ""),
                        "title": str(p.get("title") or ""),
                        "description": str(p.get("description") or ""),
                        "body": str(p.get("body") or ""),
                        "enabled": bool(p.get("enabled", True)),
                    }
                )

    site_inputs = {
        "display_name": str((validated or {}).get("display_name") or ""),
        "tagline": str((validated or {}).get("tagline") or ""),
        "issuer_line": str((validated or {}).get("issuer_line") or ""),
        "site_title": str(site_cfg.get("title") or (row.get("site_title") if isinstance(row, dict) else "") or ""),
        "site_description": str(
            site_cfg.get("description") or (row.get("site_description") if isinstance(row, dict) else "") or ""
        ),
        "base_url": str(site_cfg.get("base_url") or (row.get("base_url") if isinstance(row, dict) else "") or ""),
        "index_body": str(site_cfg.get("index_body") or (row.get("index_body") if isinstance(row, dict) else "") or ""),
        "contact_email": contact_email,
        "site_cta": site_cta,
        "extra_pages": extra_pages,
    }
    digest.update(b"\0site_inputs\0")
    digest.update(json.dumps(site_inputs, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return digest.hexdigest()


def _read_site_brand_hash(site_dir: str) -> str:
    """Read the stamped site/.brand-hash file if present and not a symlink."""
    hash_path = os.path.join(site_dir, _SITE_BRAND_HASH_FILE)
    if not os.path.isfile(hash_path) or os.path.islink(hash_path):
        return ""
    try:
        with open(hash_path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _stage_validated_site_tree(
    source_dir: str,
    dest_site_dir: str,
    bundle_hash: Any,
    *,
    skip_names: frozenset[str] = frozenset(),
    extra_root_files: dict[str, bytes] | None = None,
) -> list[str]:
    """Validate a compiled Zola output tree (zero-JS, zero parent marks, no symlinks) and copy into stage_dir/site."""
    if not source_dir or os.path.islink(source_dir) or not os.path.isdir(source_dir):
        raise ValueError(f"Invalid compiled site directory: {source_dir!r}")

    violations = zola_runner.validate_compiled_site(source_dir, white_label=True)
    if violations:
        raise ValueError(
            "Compiled tenant site failed white-label/zero-JS validation: "
            + "; ".join(violations)
        )

    abs_src = os.path.abspath(source_dir)
    if not os.path.isfile(os.path.join(abs_src, "index.html")):
        raise ValueError(f"Compiled tenant site missing index.html: {source_dir!r}")

    extra_root = dict(extra_root_files or {})
    staged_rel_files: list[str] = []
    os.makedirs(dest_site_dir, exist_ok=True)
    for root, dirs, files in os.walk(abs_src, followlinks=False):
        dirs.sort()
        is_root = root == abs_src
        merged_names = sorted(
            set(files) | (set(extra_root.keys()) if is_root else set())
        )
        for dname in dirs:
            dpath = os.path.join(root, dname)
            if os.path.islink(dpath):
                raise ValueError(f"Symlink directory not allowed in compiled site: {dname!r}")
        for fname in merged_names:
            if is_root and fname in extra_root:
                rel = fname
                raw = extra_root[fname]
            else:
                fpath = os.path.join(root, fname)
                if os.path.islink(fpath):
                    raise ValueError(f"Symlink file not allowed in compiled site: {fname!r}")
                rel = os.path.relpath(fpath, abs_src).replace("\\", "/")
                if rel in skip_names:
                    continue
                if rel.startswith("..") or os.path.isabs(rel):
                    raise ValueError(f"Illegal path in compiled site: {rel!r}")
                with open(fpath, "rb") as src_fh:
                    raw = src_fh.read()
            dst = os.path.join(dest_site_dir, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            bundle_hash.update(f"site/{rel}".encode("utf-8"))
            bundle_hash.update(raw)
            with open(dst, "wb") as dst_fh:
                dst_fh.write(raw)
                dst_fh.flush()
                os.fsync(dst_fh.fileno())
            staged_rel_files.append(f"site/{rel}")

    return sorted(staged_rel_files)


DEFAULT_PUBLISH_MAX_WORKERS = 4


def _resolve_publish_workers(workers: int | None) -> int:
    """Resolve and validate the worker thread count for batch tenant reconciliation."""
    if workers is None:
        return min(DEFAULT_PUBLISH_MAX_WORKERS, max(1, os.cpu_count() or 2))
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError(f"workers must be a positive integer, got {workers!r}")
    return workers


def _load_page_templates(dashboard_dir: str | None = None) -> dict[str, str]:
    """Read all TENANT_HTML_PAGES templates from dashboard_dir once."""
    dash_root = os.path.abspath(dashboard_dir or DEFAULT_DASHBOARD_DIR)
    page_templates: dict[str, str] = {}
    for rel_page in TENANT_HTML_PAGES:
        tpl_path = os.path.join(dash_root, rel_page)
        with open(tpl_path, "r", encoding="utf-8") as fh:
            page_templates[rel_page] = fh.read()
    return page_templates


def publish_tenant_brand(
    subdomain_slug: str,
    *,
    output_dir: str | None = None,
    dashboard_dir: str | None = None,
    site_source_dir: str | None = None,
    row: dict[str, Any] | None = None,
    page_templates: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate a tenant_brands row and atomically publish its static Nginx bundle."""
    slug = db.validate_tenant_slug(extract_canonical_tenant_slug(subdomain_slug) or subdomain_slug)
    with tenant_lock(slug, output_dir=output_dir):
        if row is None:
            with db.STATE_LOCK:
                row = db.get_tenant_brand(slug)
        if row is None:
            raise LookupError(f"Tenant brand not found in database: {slug!r}")

        tenant_id = str(row.get("tenant_id") or slug).strip() or slug
        validated = branding.validate_tenant_brand_config(
            slug, row, source=f"tenant_brands:{slug}"
        )
        resolved_logo = branding._resolve_logo_path(validated["logo_path"], tenant_slug=slug)
        if validated["logo_path"] and not resolved_logo:
            raise ValueError(
                f"Configured tenant logo {validated['logo_path']!r} not found inside tenant upload store"
            )

        site_enabled = bool(row.get("site_enabled"))
        if site_source_dir is not None and not site_enabled:
            raise ValueError(
                f"Static website is disabled for tenant {slug!r}; enable site_enabled before publishing."
            )

        tenants_root = os.path.abspath(output_dir or get_tenants_output_dir())
        releases_root = os.path.join(tenants_root, ".releases")
        tenant_releases_dir = os.path.join(releases_root, slug)
        os.makedirs(tenant_releases_dir, exist_ok=True)

        templates = (
            page_templates
            if page_templates is not None
            else _load_page_templates(dashboard_dir)
        )

        stage_dir = tempfile.mkdtemp(prefix=f".staging-{slug}-", dir=tenant_releases_dir)
        release_dir = ""
        swapped = False
        try:
            logo_url = ""
            logo_sha256: str | None = None
            if resolved_logo:
                ext = os.path.splitext(resolved_logo)[1].lower()
                if ext not in _ALLOWED_LOGO_EXTS:
                    raise ValueError(f"Unsupported tenant logo extension: {ext!r}")
                logo_name = f"logo{ext}"
                brand_assets_dir = os.path.join(stage_dir, "brand")
                os.makedirs(brand_assets_dir, exist_ok=True)
                shutil.copy2(resolved_logo, os.path.join(brand_assets_dir, logo_name))
                logo_sha256 = _file_sha256(resolved_logo)
                logo_url = f"/brand/{logo_name}"

            css_content = render_tenant_brand_css(slug, validated, logo_url=logo_url)
            expected_brand_hash = _compute_site_brand_fingerprint(
                css_content,
                resolved_logo=resolved_logo,
                validated=validated,
                row=row,
            )

            bundle_hash = hashlib.sha256()
            site_files: list[str] = []
            site_stale = False
            stamped_site_brand_hash = ""
            effective_site_src = site_source_dir
            if effective_site_src is None and site_enabled:
                existing_site_dir = os.path.join(tenants_root, slug, "site")
                if os.path.isdir(existing_site_dir) and not os.path.islink(existing_site_dir):
                    effective_site_src = existing_site_dir
            if effective_site_src is not None:
                dest_site_dir = os.path.join(stage_dir, "site")
                if site_source_dir is not None:
                    hash_bytes = (expected_brand_hash + "\n").encode("utf-8")
                    site_files = _stage_validated_site_tree(
                        effective_site_src,
                        dest_site_dir,
                        bundle_hash,
                        skip_names=frozenset({_SITE_BRAND_HASH_FILE}),
                        extra_root_files={_SITE_BRAND_HASH_FILE: hash_bytes},
                    )
                    stamped_site_brand_hash = expected_brand_hash
                    site_stale = False
                else:
                    site_files = _stage_validated_site_tree(
                        effective_site_src,
                        dest_site_dir,
                        bundle_hash,
                    )
                    existing_brand_hash = _read_site_brand_hash(effective_site_src)
                    stamped_site_brand_hash = existing_brand_hash
                    site_stale = existing_brand_hash != expected_brand_hash

            manifest_content = render_tenant_manifest(slug, validated, logo_url=logo_url)
            favicon_svg = render_tenant_favicon_svg(slug, validated)
            pwa_icons = render_tenant_pwa_icons(validated, resolved_logo=resolved_logo)
            public_meta = _build_public_meta(
                slug,
                validated,
                logo_url,
                tenant_id=slug,
                site_enabled=site_enabled,
                site_published=bool(site_files),
            )
            meta_json = json.dumps(public_meta, indent=2) + "\n"
            _assert_clean_output(meta_json, f"{slug}/brand.json")

            files_to_write: dict[str, str] = {
                "brand.css": css_content,
                "site.webmanifest": manifest_content,
                "favicon.svg": favicon_svg,
                "brand.json": meta_json,
            }
            for rel_page, tpl_html in templates.items():
                files_to_write[rel_page] = render_tenant_html(
                    slug,
                    validated,
                    tpl_html,
                    logo_url=logo_url,
                    tenant_id=slug,
                    page_name=rel_page,
                )
            for rel_name, text in sorted(files_to_write.items()):
                encoded = text.encode("utf-8")
                bundle_hash.update(rel_name.encode("utf-8"))
                bundle_hash.update(encoded)
                out_path = os.path.join(stage_dir, rel_name)
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                with open(out_path, "wb") as out_fh:
                    out_fh.write(encoded)
                    out_fh.flush()
                    os.fsync(out_fh.fileno())

            for icon_name, icon_bytes in sorted(pwa_icons.items()):
                bundle_hash.update(icon_name.encode("utf-8"))
                bundle_hash.update(icon_bytes)
                icon_path = os.path.join(stage_dir, icon_name)
                with open(icon_path, "wb") as icon_fh:
                    icon_fh.write(icon_bytes)
                    icon_fh.flush()
                    os.fsync(icon_fh.fileno())

            published_files = sorted(
                list(files_to_write.keys())
                + list(pwa_icons.keys())
                + ([logo_url.lstrip("/")] if logo_url else [])
                + site_files
            )
            bundle_sha256 = bundle_hash.hexdigest()
            publish_meta_payload: dict[str, Any] = {
                "sha256": bundle_sha256,
                "files": published_files,
                "site_published": bool(site_files),
                "logo_sha256": logo_sha256,
                "site_brand_hash": stamped_site_brand_hash,
            }
            publish_meta_json = json.dumps(publish_meta_payload, sort_keys=True) + "\n"
            _assert_clean_output(publish_meta_json, f"{slug}/{_PUBLISH_META_FILE}")
            publish_meta_path = os.path.join(stage_dir, _PUBLISH_META_FILE)
            with open(publish_meta_path, "wb") as pm_fh:
                pm_fh.write(publish_meta_json.encode("utf-8"))
                pm_fh.flush()
                os.fsync(pm_fh.fileno())

            release_name = f"{slug}-{bundle_sha256[:12]}-{os.getpid()}-{os.urandom(4).hex()}"
            release_dir = os.path.join(tenant_releases_dir, release_name)
            os.chmod(stage_dir, 0o755)
            os.rename(stage_dir, release_dir)
            stage_dir = ""

            target_link = os.path.join(tenants_root, slug)
            _atomic_swap_symlink(target_link, release_dir)
            swapped = True
            try:
                _prune_old_releases(
                    releases_root,
                    slug,
                    release_name,
                    tenants_root=tenants_root,
                )
            except OSError as exc:
                print(
                    f"[brand-publisher] Warning: failed to prune old releases for {slug!r}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
            published_at = _format_utc_mtime(os.path.join(target_link, "brand.css"))

            return {
                "status": "published",
                "published": True,
                "subdomain_slug": slug,
                "tenant_id": tenant_id,
                "subdomain_url": build_subdomain_url(slug),
                "bundle_path": target_link,
                "release_path": release_dir,
                "logo_url": logo_url or "/favicon.svg",
                "files": published_files,
                "site_published": bool(site_files),
                "site_stale": site_stale,
                "site_files": site_files,
                "site_preview_path": "/site/" if site_files else "",
                "sha256": bundle_sha256,
                "published_at": published_at,
            }
        except Exception:
            if stage_dir and os.path.isdir(stage_dir):
                shutil.rmtree(stage_dir, ignore_errors=True)
            if not swapped and release_dir and os.path.isdir(release_dir):
                shutil.rmtree(release_dir, ignore_errors=True)
            raise


def publish_tenant_site(
    subdomain_slug: str,
    site_source_dir: str,
    *,
    output_dir: str | None = None,
    dashboard_dir: str | None = None,
) -> dict[str, Any]:
    """Validate and atomically publish a compiled Zola static site under <slug>.fieldit.app/site/."""
    return publish_tenant_brand(
        subdomain_slug,
        output_dir=output_dir,
        dashboard_dir=dashboard_dir,
        site_source_dir=site_source_dir,
    )


def get_tenant_publish_status(
    subdomain_slug: str,
    *,
    output_dir: str | None = None,
    row: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect the published Nginx bundle for a tenant and compare against SQLite state."""
    slug = db.validate_tenant_slug(extract_canonical_tenant_slug(subdomain_slug) or subdomain_slug)
    subdomain_url = build_subdomain_url(slug)
    tenants_root = os.path.abspath(output_dir or get_tenants_output_dir())
    target_path = os.path.join(tenants_root, slug)
    brand_css_path = os.path.join(target_path, "brand.css")

    if not os.path.isfile(brand_css_path):
        return {
            "status": "unpublished",
            "published": False,
            "subdomain_slug": slug,
            "subdomain_url": subdomain_url,
            "published_at": None,
            "sha256": None,
            "files": [],
            "site_stale": False,
        }

    published_at = _format_utc_mtime(brand_css_path)
    site_dir = os.path.join(target_path, "site")
    publish_meta = _read_publish_meta(target_path)

    cached_css_bytes: bytes | None = None
    cached_json_bytes: bytes | None = None
    meta_logo_sha256 = ""

    if publish_meta is not None:
        bundle_sha256 = str(publish_meta["sha256"])
        published_files = list(publish_meta["files"])
        site_published = bool(publish_meta["site_published"])
        meta_logo_sha256 = str(publish_meta.get("logo_sha256") or "")
    else:
        bundle_hash = hashlib.sha256()
        published_files = []
        site_files: list[str] = []
        if os.path.isdir(site_dir) and not os.path.islink(site_dir):
            abs_site = os.path.abspath(site_dir)
            for root, dirs, files in os.walk(abs_site, followlinks=False):
                dirs.sort()
                files.sort()
                for fname in files:
                    fpath = os.path.join(root, fname)
                    if os.path.isfile(fpath) and not os.path.islink(fpath):
                        rel = os.path.relpath(fpath, abs_site).replace("\\", "/")
                        with open(fpath, "rb") as sfh:
                            raw = sfh.read()
                        bundle_hash.update(f"site/{rel}".encode("utf-8"))
                        bundle_hash.update(raw)
                        site_files.append(f"site/{rel}")

        for rel_name in _CORE_BUNDLE_FILES:
            fpath = os.path.join(target_path, rel_name)
            if os.path.isfile(fpath):
                published_files.append(rel_name)
                with open(fpath, "rb") as fh:
                    raw = fh.read()
                if rel_name == "brand.css":
                    cached_css_bytes = raw
                elif rel_name == "brand.json":
                    cached_json_bytes = raw
                bundle_hash.update(rel_name.encode("utf-8"))
                bundle_hash.update(raw)

        brand_dir = os.path.join(target_path, "brand")
        if os.path.isdir(brand_dir):
            for entry in sorted(os.listdir(brand_dir)):
                if os.path.isfile(os.path.join(brand_dir, entry)):
                    published_files.append(f"brand/{entry}")
        published_files = sorted(published_files + site_files)
        bundle_sha256 = bundle_hash.hexdigest()
        site_published = bool(site_files)

    status = "stale"
    site_stale = site_published
    if row is None:
        with db.STATE_LOCK:
            row = db.get_tenant_brand(slug)
    if row is not None:
        try:
            validated = branding.validate_tenant_brand_config(
                slug, row, source=f"tenant_brands:{slug}"
            )
            resolved_logo = branding._resolve_logo_path(
                validated["logo_path"], tenant_slug=slug
            )
            logo_ok = True
            logo_url = ""
            resolved_logo_bytes: bytes | None = None
            if validated["logo_path"]:
                if not resolved_logo:
                    logo_ok = False
                else:
                    ext = os.path.splitext(resolved_logo)[1].lower()
                    if ext not in _ALLOWED_LOGO_EXTS:
                        logo_ok = False
                    else:
                        logo_url = f"/brand/logo{ext}"
                        with open(resolved_logo, "rb") as lfh:
                            resolved_logo_bytes = lfh.read()
                        uploaded_logo_sha256 = hashlib.sha256(resolved_logo_bytes).hexdigest()
                        if publish_meta is not None:
                            if (
                                not meta_logo_sha256
                                or meta_logo_sha256 != uploaded_logo_sha256
                                or f"brand/logo{ext}" not in published_files
                            ):
                                logo_ok = False
                        else:
                            published_logo_path = os.path.join(target_path, "brand", f"logo{ext}")
                            if not os.path.isfile(published_logo_path) or _file_sha256(
                                published_logo_path
                            ) != uploaded_logo_sha256:
                                logo_ok = False

            if logo_ok:
                expected_css = render_tenant_brand_css(slug, validated, logo_url=logo_url)
                if site_published:
                    expected_brand_hash = _compute_site_brand_fingerprint(
                        expected_css,
                        resolved_logo=resolved_logo,
                        logo_bytes=resolved_logo_bytes,
                        validated=validated,
                        row=row,
                    )
                    if publish_meta is not None and "site_brand_hash" in publish_meta:
                        hash_path = os.path.join(site_dir, _SITE_BRAND_HASH_FILE)
                        disk_brand_hash = (
                            str(publish_meta["site_brand_hash"])
                            if (os.path.isfile(hash_path) and not os.path.islink(hash_path))
                            else ""
                        )
                        site_stale = disk_brand_hash != expected_brand_hash
                    else:
                        site_stale = _read_site_brand_hash(site_dir) != expected_brand_hash
                if cached_css_bytes is not None:
                    disk_css = cached_css_bytes.decode("utf-8")
                else:
                    with open(brand_css_path, "r", encoding="utf-8") as fh:
                        disk_css = fh.read()
                brand_json_path = os.path.join(target_path, "brand.json")
                if disk_css == expected_css and (
                    cached_json_bytes is not None or os.path.isfile(brand_json_path)
                ):
                    if cached_json_bytes is not None:
                        disk_meta = json.loads(cached_json_bytes.decode("utf-8"))
                    else:
                        with open(brand_json_path, "r", encoding="utf-8") as fh:
                            disk_meta = json.load(fh)
                    expected_meta = _build_public_meta(
                        slug,
                        validated,
                        logo_url,
                        tenant_id=slug,
                        site_enabled=bool(row.get("site_enabled")),
                        site_published=site_published,
                    )
                    if disk_meta == expected_meta:
                        status = "published"
        except (ValueError, OSError, json.JSONDecodeError, UnicodeDecodeError):
            status = "stale"
            site_stale = site_published

    return {
        "status": status,
        "published": status == "published",
        "subdomain_slug": slug,
        "subdomain_url": subdomain_url,
        "published_at": published_at,
        "sha256": bundle_sha256,
        "files": published_files,
        "site_stale": site_stale,
    }


def _load_whitelabel_engine() -> Any:
    """Lazily import whitelabel.engine to avoid circular imports with brand_publisher."""
    try:
        from whitelabel import engine as whitelabel_engine
    except ImportError:
        from backend.whitelabel import engine as whitelabel_engine
    return whitelabel_engine


def publish_all_tenant_brands(
    *,
    output_dir: str | None = None,
    dashboard_dir: str | None = None,
    skip_unchanged: bool = True,
    recover_sites: bool = True,
    isolate_errors: bool = True,
    workers: int | None = None,
) -> list[dict[str, Any]]:
    """Reconcile static bundles (and missing Zola /site/ trees) for all tenant_brands rows."""
    resolved_workers = _resolve_publish_workers(workers)
    tenants_root = os.path.abspath(output_dir or get_tenants_output_dir())
    with db.STATE_LOCK:
        rows = db.list_tenant_brands()
    if not rows:
        return []

    preloaded_templates: dict[str, str] | None = None
    try:
        preloaded_templates = _load_page_templates(dashboard_dir)
    except OSError:
        preloaded_templates = None

    def _reconcile_row(row: dict[str, Any]) -> dict[str, Any]:
        raw_slug = str(row.get("subdomain_slug") or "").strip()
        try:
            slug = db.validate_tenant_slug(raw_slug)
            with tenant_lock(slug, output_dir=output_dir):
                with db.STATE_LOCK:
                    fresh_row = db.get_tenant_brand(slug)
                if fresh_row is None:
                    return {
                        "status": "skipped",
                        "published": False,
                        "skipped": True,
                        "subdomain_slug": slug,
                        "subdomain_url": build_subdomain_url(slug),
                    }
                status_info = get_tenant_publish_status(
                    slug, output_dir=output_dir, row=fresh_row
                )
                site_enabled = bool(fresh_row.get("site_enabled"))
                site_dir = os.path.join(tenants_root, slug, "site")
                site_index_path = os.path.join(site_dir, "index.html")
                has_site_index = (
                    os.path.isdir(site_dir)
                    and not os.path.islink(site_dir)
                    and os.path.isfile(site_index_path)
                )
                site_missing = site_enabled and not has_site_index

                if skip_unchanged and status_info.get("status") == "published" and not site_missing:
                    skipped_entry = dict(status_info)
                    skipped_entry["status"] = "skipped"
                    skipped_entry["published"] = True
                    skipped_entry["skipped"] = True
                    skipped_entry["site_published"] = has_site_index
                    return skipped_entry

                if recover_sites and site_missing:
                    whitelabel_engine = _load_whitelabel_engine()
                    raw_site_cfg = fresh_row.get("site_config")
                    site_overrides: dict[str, Any] = {"enabled": True}
                    if isinstance(raw_site_cfg, dict):
                        for key in ("title", "description", "index_body", "extra_pages"):
                            if key in raw_site_cfg:
                                site_overrides[key] = raw_site_cfg[key]
                    site_result = whitelabel_engine.build_and_publish_tenant_site(
                        slug,
                        site_overrides,
                        output_dir=output_dir,
                        dashboard_dir=dashboard_dir,
                    )
                    published_bundle = site_result.get("published")
                    if isinstance(published_bundle, dict):
                        entry = dict(published_bundle)
                        entry["site_recovered"] = True
                        return entry
                    return {
                        "status": "published",
                        "published": True,
                        "subdomain_slug": slug,
                        "site_published": True,
                        "site_recovered": True,
                    }

                return publish_tenant_brand(
                    slug,
                    output_dir=output_dir,
                    dashboard_dir=dashboard_dir,
                    row=fresh_row,
                    page_templates=preloaded_templates,
                )
        except Exception as exc:
            if not isolate_errors:
                raise
            print(
                f"[brand-publisher] ERROR: failed to reconcile tenant {raw_slug!r}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            return {
                "status": "error",
                "published": False,
                "subdomain_slug": raw_slug,
                "error": str(exc),
            }

    effective_workers = min(resolved_workers, len(rows))
    if effective_workers <= 1:
        return [_reconcile_row(row) for row in rows]

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=effective_workers,
        thread_name_prefix="brand-reconcile",
    ) as executor:
        futures = [executor.submit(_reconcile_row, row) for row in rows]
        return [fut.result() for fut in futures]


def reload_nginx() -> tuple[bool, str]:
    """Validate Nginx config and trigger a graceful reload."""
    try:
        subprocess.run(
            ["nginx", "-t"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        subprocess.run(
            ["nginx", "-s", "reload"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return True, "nginx reloaded"
    except FileNotFoundError:
        return False, "nginx binary not found"
    except subprocess.CalledProcessError as exc:
        return False, (exc.stderr or exc.stdout or str(exc)).strip()
