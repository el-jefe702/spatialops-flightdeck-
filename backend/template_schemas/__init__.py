"""Canonical Typst template catalog, JSON Schema loading/validation, and deterministic PDF preview."""
from __future__ import annotations

import base64
import copy
import datetime as dt
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.parse
from typing import Any

import branding
import db
import doc_helpers
try:
    import font_manifest
    import typst_runner
    from request_helpers import (
        FIELDIT_TENANT_ID_PREFIX,
        is_white_label_locked,
        resolve_brand_tenant_scope,
        resolve_effective_white_label,
    )
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import font_manifest  # type: ignore[no-redef]
    from backend import typst_runner  # type: ignore[no-redef]
    from backend.request_helpers import (  # type: ignore[no-redef]
        FIELDIT_TENANT_ID_PREFIX,
        is_white_label_locked,
        resolve_brand_tenant_scope,
        resolve_effective_white_label,
    )

from . import validator

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(os.path.dirname(_SCRIPT_DIR)))

TEMPLATE_PARTIALS: frozenset[str] = frozenset({"brand_theme.typ", "print_pack_helpers.typ"})
MAX_PREVIEW_PAYLOAD_BYTES = 256 * 1024
DEFAULT_PREVIEW_RATE_LIMIT = 10
DEFAULT_PREVIEW_RATE_WINDOW_SECONDS = 60.0
DEFAULT_PREVIEW_TIMEOUT_SECONDS = 20.0

_PREVIEW_RATE_LOCK = threading.Lock()
_PREVIEW_RATE_BUCKETS: dict[str, list[float]] = {}

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SAFE_FONT_NAMES = font_manifest.SAFE_FONT_NAMES

CANONICAL_TEMPLATES: dict[str, dict[str, Any]] = {
    "discovery_brief": {
        "name": "discovery_brief",
        "title": "Stage 01 Discovery & Solution Architecture Brief",
        "filename": "discovery_brief.typ",
        "path": "templates/discovery_brief.typ",
        "category": "lifecycle",
        "stage": "01",
        "filename_prefix": "DiscoveryBrief",
        "description": (
            "Stage 01 Discovery & Solution Architecture Brief with executive scope, "
            "SPEC-01..SPEC-04 Q&A, site constraints, architecture deliverables, risks, "
            "scope boundaries, and sign-off."
        ),
        "example_payload": "templates/examples/discovery_brief.sample.json",
        "example_payloads": ["templates/examples/discovery_brief.sample.json"],
        "schema_path": "templates/schemas/discovery_brief.schema.json",
        "schema_url": "/api/templates/discovery_brief/schema",
        "preview_endpoint": "/api/templates/discovery_brief/preview",
        "compile_endpoint": "/api/stage01/discovery_brief",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "field_runsheet": {
        "name": "field_runsheet",
        "title": "Field Dispatch & Cutover Runsheet",
        "filename": "field_runsheet.typ",
        "path": "templates/field_runsheet.typ",
        "category": "dynamic",
        "output_stem": "FieldRunsheet",
        "description": (
            "FieldIT / white-label field dispatch and off-hours cutover runsheet with "
            "site/rack access, VLAN/IP plan, PoE+ switch port map, cutover checklist, "
            "and rollback sign-off."
        ),
        "example_payload": "templates/examples/field_runsheet.json",
        "example_payloads": ["templates/examples/field_runsheet.json"],
        "schema_path": "templates/schemas/field_runsheet.schema.json",
        "schema_url": "/api/templates/field_runsheet/schema",
        "preview_endpoint": "/api/templates/field_runsheet/preview",
        "compile_endpoint": "/api/templates/compile",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "handoff_signoff": {
        "name": "handoff_signoff",
        "title": "Stage 04 Client Handoff & Acceptance Sign-Off Pack",
        "filename": "handoff_signoff.typ",
        "path": "templates/handoff_signoff.typ",
        "category": "lifecycle",
        "stage": "04",
        "filename_prefix": "HandoffSignOff",
        "description": (
            "Stage 04 Client Handoff & Acceptance Sign-Off Pack with KPI summary, "
            "SHA-256 deliverable manifest, acceptance test verification, "
            "warranty/support window, and final acceptance sign-off."
        ),
        "example_payload": "templates/examples/handoff_signoff.sample.json",
        "example_payloads": ["templates/examples/handoff_signoff.sample.json"],
        "schema_path": "templates/schemas/handoff_signoff.schema.json",
        "schema_url": "/api/templates/handoff_signoff/schema",
        "preview_endpoint": "/api/templates/handoff_signoff/preview",
        "compile_endpoint": "/api/stage04/handoff_signoff",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "letterhead": {
        "name": "letterhead",
        "title": "Executive Business Letterhead",
        "filename": "letterhead.typ",
        "path": "templates/letterhead.typ",
        "category": "correspondence",
        "header_styles": ["dark", "light"],
        "description": (
            "Multi-brand executive business letterhead supporting dark masthead and "
            "clean light header styles, structured sections, callouts, tables, and "
            "signature blocks."
        ),
        "example_payload": "templates/examples/letterhead_sample.json",
        "example_payloads": ["templates/examples/letterhead_sample.json"],
        "schema_path": "templates/schemas/letterhead.schema.json",
        "schema_url": "/api/templates/letterhead/schema",
        "preview_endpoint": "/api/templates/letterhead/preview",
        "compile_endpoint": "/api/templates/letterhead/compile",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "print_pack_brochure": {
        "name": "print_pack_brochure",
        "title": "Tri-Fold / Executive Overview Brochure",
        "filename": "print_pack_brochure.typ",
        "path": "templates/print_pack_brochure.typ",
        "category": "print_pack",
        "print_pack_key": "brochure",
        "supported_modes": ["digital", "print"],
        "supported_page_sizes": ["us-letter", "a4"],
        "description": (
            "Landscape 3-panel tri-fold layout with fold guides and bleed/trim marks "
            "in print mode, and a clean linear portrait reading layout in digital mode."
        ),
        "example_payload": "templates/examples/print_pack_brochure_digital.json",
        "example_payloads": [
            "templates/examples/print_pack_brochure_digital.json",
            "templates/examples/print_pack_brochure_print.json",
        ],
        "schema_path": "templates/schemas/print_pack_brochure.schema.json",
        "schema_url": "/api/templates/print_pack_brochure/schema",
        "preview_endpoint": "/api/templates/print_pack_brochure/preview",
        "compile_endpoint": "/api/print-pack/compile",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "print_pack_cards": {
        "name": "print_pack_cards",
        "title": "Business Card & Rack / Quick-Reference Card Imposition Sheet",
        "filename": "print_pack_cards.typ",
        "path": "templates/print_pack_cards.typ",
        "category": "print_pack",
        "print_pack_key": "cards",
        "supported_modes": ["digital", "print"],
        "supported_page_sizes": ["us-letter", "a4"],
        "supported_card_modes": ["business_card", "rack_card", "reference_card"],
        "description": (
            "US Letter / A4 imposition grid with cut/crop marks supporting 10-up business cards "
            "(3.5x2 in), 2-up rack cards (4x9 in), and 4-up quick-reference cards (3.5x5 in) "
            "with front and duplex-aligned back sheets."
        ),
        "example_payload": "templates/examples/print_pack_cards_business_print.json",
        "example_payloads": [
            "templates/examples/print_pack_cards_business_print.json",
            "templates/examples/print_pack_cards_rack_digital.json",
        ],
        "schema_path": "templates/schemas/print_pack_cards.schema.json",
        "schema_url": "/api/templates/print_pack_cards/schema",
        "preview_endpoint": "/api/templates/print_pack_cards/preview",
        "compile_endpoint": "/api/print-pack/compile",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "print_pack_datasheet": {
        "name": "print_pack_datasheet",
        "title": "2-Page Product / Service Spec & Sell Sheet",
        "filename": "print_pack_datasheet.typ",
        "path": "templates/print_pack_datasheet.typ",
        "category": "print_pack",
        "print_pack_key": "datasheet",
        "supported_modes": ["digital", "print"],
        "supported_page_sizes": ["us-letter", "a4"],
        "description": (
            "Hero masthead, KPI highlights, value propositions, technical specification "
            "& tier comparison table, pricing/SKU callout, and QR/CTA contact footer."
        ),
        "example_payload": "templates/examples/print_pack_datasheet_digital.json",
        "example_payloads": [
            "templates/examples/print_pack_datasheet_digital.json",
            "templates/examples/print_pack_datasheet_print.json",
            "templates/examples/print_pack_whitelabel_fieldit.json",
        ],
        "schema_path": "templates/schemas/print_pack_datasheet.schema.json",
        "schema_url": "/api/templates/print_pack_datasheet/schema",
        "preview_endpoint": "/api/templates/print_pack_datasheet/preview",
        "compile_endpoint": "/api/print-pack/compile",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "print_pack_workbook": {
        "name": "print_pack_workbook",
        "title": "Printable Client Workbook / SOP Field Manual",
        "filename": "print_pack_workbook.typ",
        "path": "templates/print_pack_workbook.typ",
        "category": "print_pack",
        "print_pack_key": "workbook",
        "supported_modes": ["digital", "print"],
        "supported_page_sizes": ["us-letter", "a4"],
        "description": (
            "Cover page, table of contents, structured modules with printable checklists, "
            "ruled fill-in notes boxes, callouts, and numbered pages with running header/footer."
        ),
        "example_payload": "templates/examples/print_pack_workbook_digital.json",
        "example_payloads": [
            "templates/examples/print_pack_workbook_digital.json",
            "templates/examples/print_pack_workbook_print.json",
        ],
        "schema_path": "templates/schemas/print_pack_workbook.schema.json",
        "schema_url": "/api/templates/print_pack_workbook/schema",
        "preview_endpoint": "/api/templates/print_pack_workbook/preview",
        "compile_endpoint": "/api/print-pack/compile",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "qa_audit_certificate": {
        "name": "qa_audit_certificate",
        "title": "Stage 05 QA, Isolation & Determinism Audit Certificate",
        "filename": "qa_audit_certificate.typ",
        "path": "templates/qa_audit_certificate.typ",
        "category": "dynamic",
        "output_stem": "QAAuditCertificate",
        "description": (
            "Stage 05 QA, isolation, and SHA-256 deterministic build parity audit "
            "certificate with optional verified stamp and auditor sign-off."
        ),
        "example_payload": "templates/examples/qa_audit_certificate.json",
        "example_payloads": ["templates/examples/qa_audit_certificate.json"],
        "schema_path": "templates/schemas/qa_audit_certificate.schema.json",
        "schema_url": "/api/templates/qa_audit_certificate/schema",
        "preview_endpoint": "/api/templates/qa_audit_certificate/preview",
        "compile_endpoint": "/api/templates/compile",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "quote_sow": {
        "name": "quote_sow",
        "title": "Stage 03-M1 Commercial Quote / SOW & Acceptance Proposal",
        "filename": "quote_sow.typ",
        "path": "templates/quote_sow.typ",
        "category": "lifecycle",
        "stage": "03-m1",
        "filename_prefix": "QuoteSOW",
        "description": (
            "Stage 03-M1 Commercial Quote / SOW & Acceptance Proposal with scope tiers, "
            "itemized BOM + labor table, courtesy credits, totals, payment terms, "
            "acceptance sign-off, and verified status stamp."
        ),
        "example_payload": "templates/examples/quote_sow.sample.json",
        "example_payloads": ["templates/examples/quote_sow.sample.json"],
        "schema_path": "templates/schemas/quote_sow.schema.json",
        "schema_url": "/api/templates/quote_sow/schema",
        "preview_endpoint": "/api/templates/quote_sow/preview",
        "compile_endpoint": "/api/stage03m1/quote_sow",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
    "whitelabel_brand_kit": {
        "name": "whitelabel_brand_kit",
        "title": "White-Label Tenant Brand Kit & Styleguide Dossier",
        "filename": "whitelabel_brand_kit.typ",
        "path": "templates/whitelabel_brand_kit.typ",
        "category": "dynamic",
        "output_stem": "BrandKit",
        "description": (
            "White-label tenant brand kit & styleguide dossier with WCAG palette swatches, "
            "bundled font specimens, logo lockup previews, and zero-parent-mark verification."
        ),
        "example_payload": "templates/examples/whitelabel_brand_kit.json",
        "example_payloads": ["templates/examples/whitelabel_brand_kit.json"],
        "schema_path": "templates/schemas/whitelabel_brand_kit.schema.json",
        "schema_url": "/api/templates/whitelabel_brand_kit/schema",
        "preview_endpoint": "/api/templates/whitelabel_brand_kit/preview",
        "compile_endpoint": "/api/templates/compile",
        "supports_payload_file": True,
        "supports_inline_payload": True,
    },
}

_PRINT_PACK_KEY_TO_CANONICAL: dict[str, str] = {
    "datasheet": "print_pack_datasheet",
    "workbook": "print_pack_workbook",
    "cards": "print_pack_cards",
    "brochure": "print_pack_brochure",
}


def project_root_dir() -> str:
    return os.path.abspath(os.environ.get("FLIGHTDECK_ROOT", _PROJECT_ROOT))


def resolve_canonical_template_name(raw_name: str) -> str:
    """Resolve a template name (or print-pack shorthand) to its canonical name (fail-closed)."""
    clean = str(raw_name or "").strip().lower()
    if clean.startswith("templates/"):
        clean = clean[len("templates/") :]
    if clean.endswith(".typ"):
        clean = clean[:-4]
    if clean in _PRINT_PACK_KEY_TO_CANONICAL:
        clean = _PRINT_PACK_KEY_TO_CANONICAL[clean]
    if clean not in CANONICAL_TEMPLATES:
        raise ValueError(
            f"Unknown template {raw_name!r}; expected one of {sorted(CANONICAL_TEMPLATES)}"
        )
    return clean


def get_template_spec(template_name: str) -> dict[str, Any]:
    canonical = resolve_canonical_template_name(template_name)
    return copy.deepcopy(CANONICAL_TEMPLATES[canonical])


def list_canonical_templates(templates_dir: str | None = None) -> list[dict[str, Any]]:
    """Return canonical metadata for all renderable Typst templates, omitting partials."""
    tdir = templates_dir or os.path.join(project_root_dir(), "templates")
    if not os.path.isdir(tdir):
        return []
    discovered: list[dict[str, Any]] = []
    for fname in sorted(os.listdir(tdir)):
        if not fname.endswith(".typ") or fname in TEMPLATE_PARTIALS:
            continue
        full_path = os.path.join(tdir, fname)
        if not os.path.isfile(full_path):
            continue
        stem = os.path.splitext(fname)[0]
        if stem in CANONICAL_TEMPLATES:
            entry = copy.deepcopy(CANONICAL_TEMPLATES[stem])
        else:
            entry = {
                "name": stem,
                "title": stem.replace("_", " ").title(),
                "filename": fname,
                "path": f"templates/{fname}",
                "category": "custom",
                "description": f"Dynamic Typst template ({fname}).",
                "example_payload": "",
                "schema_path": f"templates/schemas/{stem}.schema.json",
                "schema_url": f"/api/templates/{stem}/schema",
                "preview_endpoint": f"/api/templates/{stem}/preview",
                "supports_payload_file": True,
                "supports_inline_payload": True,
            }
        discovered.append(entry)
    return discovered


def load_template_schema(template_name: str) -> dict[str, Any]:
    """Load the Draft-07 JSON Schema for a canonical template."""
    spec = get_template_spec(template_name)
    schema_abs = os.path.join(project_root_dir(), spec["schema_path"])
    if not os.path.isfile(schema_abs):
        raise FileNotFoundError(f"Template schema not found: {schema_abs}")
    with open(schema_abs, "r", encoding="utf-8") as fh:
        schema = json.load(fh)
    if not isinstance(schema, dict):
        raise ValueError(f"Template schema {schema_abs} must be a JSON object")
    return schema


def load_example_payload(template_name: str) -> dict[str, Any]:
    """Load the primary example JSON payload for a canonical template."""
    spec = get_template_spec(template_name)
    rel = str(spec.get("example_payload") or "").strip()
    if not rel:
        return {}
    abs_path = os.path.join(project_root_dir(), rel)
    if not os.path.isfile(abs_path):
        return {}
    with open(abs_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, dict) else {}


def validate_template_payload(template_name: str, payload: Any) -> list[dict[str, str]]:
    """Validate payload against the template's Draft-07 JSON Schema."""
    schema = load_template_schema(template_name)
    return validator.validate_payload(schema, payload)


def deep_merge_payload(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge overrides onto base (dicts merge recursively; scalars and lists replace)."""
    merged = copy.deepcopy(base)
    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = deep_merge_payload(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def load_merged_tenant_payload(
    tenant_id: str | None,
    template_name: str,
    explicit_payload: dict[str, Any] | None,
    *,
    base_payload: dict[str, Any] | None = None,
    fallback_tenant_id: str | None = None,
) -> dict[str, Any]:
    """Merge base_payload -> saved tenant_template_defaults -> explicit_payload."""
    canonical = resolve_canonical_template_name(template_name)
    merged: dict[str, Any] = copy.deepcopy(base_payload) if isinstance(base_payload, dict) else {}
    saved: dict[str, Any] | None = None
    if tenant_id:
        saved = db.get_tenant_template_default(tenant_id, canonical)
    if (
        saved is None
        and fallback_tenant_id
        and fallback_tenant_id != tenant_id
        and fallback_tenant_id not in (db.DEFAULT_TENANT_ID, "spatialops-internal")
    ):
        saved = db.get_tenant_template_default(fallback_tenant_id, canonical)
    if saved and saved.get("enabled", True):
        saved_defaults = saved.get("defaults")
        if isinstance(saved_defaults, dict) and saved_defaults:
            merged = deep_merge_payload(merged, saved_defaults)
    if isinstance(explicit_payload, dict) and explicit_payload:
        merged = deep_merge_payload(merged, explicit_payload)
    return merged


def _check_preview_rate_limit(bucket_key: str) -> tuple[bool, int]:
    """Enforce sliding-window rate limit for onboarding PDF previews."""
    try:
        max_reqs = int(
            os.environ.get("FLIGHTDECK_PREVIEW_RATE_LIMIT", str(DEFAULT_PREVIEW_RATE_LIMIT))
        )
    except ValueError:
        max_reqs = DEFAULT_PREVIEW_RATE_LIMIT
    try:
        window = float(
            os.environ.get(
                "FLIGHTDECK_PREVIEW_RATE_WINDOW_SECONDS",
                str(DEFAULT_PREVIEW_RATE_WINDOW_SECONDS),
            )
        )
    except ValueError:
        window = DEFAULT_PREVIEW_RATE_WINDOW_SECONDS

    if max_reqs <= 0:
        return True, 0

    now = time.monotonic()
    cutoff = now - max(1.0, window)
    with _PREVIEW_RATE_LOCK:
        hits = [ts for ts in _PREVIEW_RATE_BUCKETS.get(bucket_key, []) if ts >= cutoff]
        if len(hits) >= max_reqs:
            _PREVIEW_RATE_BUCKETS[bucket_key] = hits
            retry_after = max(1, int(window - (now - hits[0])) + 1)
            return False, retry_after
        hits.append(now)
        _PREVIEW_RATE_BUCKETS[bucket_key] = hits
    return True, 0


def reset_preview_rate_limits() -> None:
    """Clear in-memory preview rate-limit buckets (for testing)."""
    with _PREVIEW_RATE_LOCK:
        _PREVIEW_RATE_BUCKETS.clear()


def _extract_warnings(stderr_text: str) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    missing_fonts: list[str] = []
    for line in str(stderr_text or "").splitlines():
        s = line.strip()
        low = s.lower()
        if low.startswith("warning:") or "unknown font family" in low:
            warnings.append(s)
            if "unknown font family" in low:
                missing_fonts.append(s)
    return warnings, missing_fonts


def _apply_draft_brand_preview(
    brand: dict[str, str],
    draft_brand: dict[str, Any] | None,
    *,
    white_label: bool,
) -> dict[str, str]:
    """Apply validated draft brand tokens from onboarding UI without leaking parent marks."""
    if not isinstance(draft_brand, dict) or not draft_brand:
        return brand
    updated = dict(brand)
    text_fields = {
        "display_name": ("display_name", "brand_name"),
        "tagline": ("tagline",),
        "issuer_line": ("issuer_line", "footer_label"),
    }
    for target_key, aliases in text_fields.items():
        for alias in aliases:
            raw = draft_brand.get(alias)
            if isinstance(raw, str) and raw.strip():
                cleaned = doc_helpers.strip_forbidden_markers(raw.strip())
                if white_label:
                    cleaned = branding.scrub_parent_brands(cleaned)
                if cleaned:
                    updated[target_key] = cleaned
                break

    color_fields = {
        "primary": ("primary", "primary_color"),
        "background": ("background", "background_color", "canvas"),
        "accent": ("accent", "accent_color", "secondary"),
        "panel": ("panel", "panel_color", "surface"),
        "masthead_text": ("masthead_text", "masthead_text_color"),
        "rule": ("rule", "rule_color"),
        "muted": ("muted", "muted_color"),
        "text": ("text", "text_color"),
    }
    for target_key, aliases in color_fields.items():
        for alias in aliases:
            raw = draft_brand.get(alias)
            if isinstance(raw, str) and _HEX_COLOR_RE.fullmatch(raw.strip()):
                updated[target_key] = raw.strip().upper()
                break

    font_fields = {
        "font_heading": ("font_heading", "font_display"),
        "font_body": ("font_body",),
        "font_mono": ("font_mono",),
        "font_caption": ("font_caption",),
    }
    for target_key, aliases in font_fields.items():
        for alias in aliases:
            raw = draft_brand.get(alias)
            if isinstance(raw, str) and raw.strip() in _SAFE_FONT_NAMES:
                updated[target_key] = raw.strip()
                break

    return updated


_PREVIEW_IMAGE_FIELDS: tuple[str, ...] = (
    "signature_image",
    "watermark_image",
    "stamp_image",
    "verified_stamp_path",
)


def _has_symlink_component(path: str, base_dir: str) -> bool:
    """Return True if path or any intermediate component below base_dir is a symlink."""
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


def _resolve_preview_image_asset(
    raw_path: str,
    root_dir: str,
    *,
    white_label: bool,
) -> tuple[str, str]:
    """Resolve a payload image asset strictly inside root_dir without following symlinks.

    Returns ``(root_relative_posix_path, resolved_abs_path)`` or ``("", "")`` if
    missing, out-of-root, traversing, symlinked, or disallowed under white-label mode.
    """
    raw = str(raw_path or "").strip()
    if not raw or "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        return "", ""

    normalized = raw.replace("\\", "/")
    if ".." in normalized.split("/"):
        return "", ""

    if white_label and any(tok in raw.lower() for tok in branding._PARENT_ASSET_TOKENS):
        return "", ""

    if os.path.isabs(raw):
        if os.path.islink(raw):
            return "", ""
        root_rel_cand = os.path.join(root_dir, raw.lstrip("/"))
        if os.path.islink(root_rel_cand) or (
            os.path.exists(root_rel_cand) and _has_symlink_component(root_rel_cand, root_dir)
        ):
            return "", ""
        if os.path.exists(raw):
            if not branding._is_within_dir(raw, root_dir):
                return "", ""
            if _has_symlink_component(raw, root_dir):
                return "", ""
    else:
        rel_cand = os.path.join(root_dir, raw)
        if os.path.islink(rel_cand) or (
            os.path.exists(rel_cand) and _has_symlink_component(rel_cand, root_dir)
        ):
            return "", ""

    resolved = branding._resolve_project_asset(raw, root_dir)
    if (
        not resolved
        or not os.path.isfile(resolved)
        or os.path.islink(resolved)
        or not branding._is_within_dir(resolved, root_dir)
    ):
        return "", ""

    try:
        rel_posix = branding.typst_asset_path(resolved, root=root_dir)
    except ValueError:
        return "", ""
    if not rel_posix:
        return "", ""

    # Reject if the matched file inside root_dir was reached through a symlink
    matched_inside_root = os.path.join(root_dir, rel_posix.lstrip("/"))
    if _has_symlink_component(matched_inside_root, root_dir):
        return "", ""

    if white_label and any(tok in rel_posix.lower() for tok in branding._PARENT_ASSET_TOKENS):
        return "", ""

    return rel_posix, resolved


def _stage_preview_payload_assets(
    payload: dict[str, Any],
    root_dir: str,
    *,
    white_label: bool,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Inspect payload image fields, stage valid project-confined assets, and clear invalid paths."""
    updated = copy.deepcopy(payload)
    staged_assets: dict[str, str] = {}

    for field in _PREVIEW_IMAGE_FIELDS:
        if field in updated and isinstance(updated[field], str):
            raw_val = updated[field].strip()
            if not raw_val:
                updated[field] = ""
                continue
            rel_posix, abs_path = _resolve_preview_image_asset(
                raw_val, root_dir, white_label=white_label
            )
            if rel_posix and abs_path:
                staged_assets[rel_posix] = abs_path
                updated[field] = rel_posix
            else:
                updated[field] = ""

    lockups = updated.get("logo_lockups")
    if isinstance(lockups, list):
        for item in lockups:
            if not isinstance(item, dict) or not isinstance(item.get("asset_path"), str):
                continue
            raw_val = item["asset_path"].strip()
            if not raw_val:
                item["asset_path"] = ""
                continue
            rel_posix, abs_path = _resolve_preview_image_asset(
                raw_val, root_dir, white_label=white_label
            )
            if rel_posix and abs_path:
                staged_assets[rel_posix] = abs_path
                item["asset_path"] = rel_posix
            else:
                item["asset_path"] = ""

    return updated, staged_assets


def _sanitize_for_preview(value: Any, *, white_label: bool) -> Any:
    """Sanitize preview payload strings (strip markers, scrub parent marks on white-label)."""
    sanitized = doc_helpers.sanitize_payload(value, white_label=white_label)
    if white_label and isinstance(sanitized, dict):
        # Remove any inline brand override that could re-inject parent marks
        inline_brand = sanitized.get("brand")
        if isinstance(inline_brand, dict):
            sanitized["brand"] = doc_helpers.sanitize_payload(inline_brand, white_label=True)
    return sanitized


def compile_template_preview(
    template_name: str,
    *,
    payload_overrides: dict[str, Any] | None = None,
    entity: str = "it_whitelabel",
    brand_override: str | None = None,
    white_label: bool = True,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    draft_brand: dict[str, Any] | None = None,
    creation_timestamp: Any | None = 0,
    typst_bin: str = "typst",
    timeout_seconds: float | None = None,
    strict_warnings: bool | None = None,
    build_log_path: str | None = None,
) -> dict[str, Any]:
    """Compile a deterministic onboarding preview PDF + .meta.json sidecar in an isolated temp root."""
    canonical = resolve_canonical_template_name(template_name)
    spec = CANONICAL_TEMPLATES[canonical]
    root_dir = project_root_dir()
    template_src = os.path.join(root_dir, spec["path"])
    if not os.path.isfile(template_src):
        raise FileNotFoundError(f"Template source not found: {template_src}")

    clean_slug = str(tenant_slug or "").strip().lower() or None
    effective_tenant_id = str(tenant_id or clean_slug or "").strip() or None

    # Resolve brand fail-closed. If clean_slug is not yet saved in tenant_brands and draft_brand
    # is supplied, resolve base it_whitelabel and overlay validated draft tokens.
    try:
        brand, effective_wl = branding.resolve_matter_brand(
            entity or "it_whitelabel",
            brand_override=brand_override,
            white_label=white_label,
            tenant_id=effective_tenant_id,
            tenant_slug=clean_slug,
        )
    except LookupError:
        if draft_brand:
            brand, effective_wl = branding.resolve_matter_brand(
                entity or "it_whitelabel",
                brand_override=brand_override,
                white_label=True,
                tenant_id=None,
                tenant_slug=None,
            )
            if clean_slug:
                brand["tenant_slug"] = clean_slug
        else:
            raise

    brand = _apply_draft_brand_preview(brand, draft_brand, white_label=effective_wl)

    # Merge example payload -> saved tenant defaults -> draft overrides
    base_example = load_example_payload(canonical)
    merged = load_merged_tenant_payload(
        effective_tenant_id,
        canonical,
        payload_overrides,
        base_payload=base_example,
    )

    # Validate merged payload against Draft-07 JSON Schema
    validation_errors = validate_template_payload(canonical, merged)
    if validation_errors:
        raise SchemaValidationError(canonical, validation_errors)

    # Sanitize & scrub parent marks
    sanitized = _sanitize_for_preview(merged, white_label=effective_wl)
    if effective_wl:
        sanitized["white_label"] = True
        if canonical == "whitelabel_brand_kit":
            sanitized["tenant_name"] = brand["display_name"]
            sanitized["tenant_tagline"] = brand["tagline"]
            sanitized["tenant_issuer"] = brand["issuer_line"]
            sanitized["zero_parent_mark_verified"] = True
            sanitized["parent_marks_found"] = 0
        if canonical == "qa_audit_certificate":
            sanitized["verified_stamp_path"] = ""
        if canonical == "quote_sow":
            sanitized["stamp_image"] = ""

    build_ts_iso, build_ts_epoch = branding.resolve_build_timestamp(
        None,
        override=0 if creation_timestamp is None else creation_timestamp,
    )
    if "timestamp" in sanitized and not str(sanitized.get("timestamp") or "").strip():
        sanitized["timestamp"] = build_ts_iso

    sanitized, staged_payload_assets = _stage_preview_payload_assets(
        sanitized, root_dir, white_label=effective_wl
    )

    # Enforce serialized payload size bound
    serialized_payload = json.dumps(sanitized, ensure_ascii=False, sort_keys=True)
    if len(serialized_payload.encode("utf-8")) > MAX_PREVIEW_PAYLOAD_BYTES:
        raise PayloadTooLargeError(
            f"Preview payload exceeds {MAX_PREVIEW_PAYLOAD_BYTES} bytes limit"
        )

    eff_timeout = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else float(
            os.environ.get(
                "FLIGHTDECK_PREVIEW_TIMEOUT_SECONDS",
                str(DEFAULT_PREVIEW_TIMEOUT_SECONDS),
            )
        )
    )

    with tempfile.TemporaryDirectory(prefix="flightdeck_preview_") as stage_dir:
        payload_file_abs = os.path.join(stage_dir, "payload.json")
        with open(payload_file_abs, "w", encoding="utf-8") as pf:
            pf.write(serialized_payload)

        assets = dict(staged_payload_assets)
        assets["/payload.json"] = payload_file_abs

        out_pdf_abs = os.path.join(stage_dir, f"{canonical}_preview.pdf")
        out_meta_abs = typst_runner.sidecar_meta_path(out_pdf_abs)
        out_build_log_abs = (
            os.path.abspath(build_log_path)
            if build_log_path
            else os.path.join(stage_dir, f"{canonical}_preview_build_log.json")
        )

        extra_inputs = {
            "payload_file": "/payload.json",
            "white_label": "true" if effective_wl else "false",
        }
        extra_templates = sorted(TEMPLATE_PARTIALS - {"brand_theme.typ"})

        compile_res = typst_runner.compile_typst(
            template_src,
            out_pdf_abs,
            brand["entity"],
            white_label=effective_wl,
            build_log_path=out_build_log_abs,
            strict_warnings=strict_warnings,
            creation_timestamp=build_ts_epoch,
            binary=typst_bin,
            assets=assets,
            tenant_id=effective_tenant_id,
            tenant_slug=clean_slug,
            extra_inputs=extra_inputs,
            extra_templates=extra_templates,
            brand_config=brand,
            timeout=max(1.0, eff_timeout),
        )

        _, missing_font_warnings = _extract_warnings(compile_res.stderr)
        warnings = list(compile_res.warnings)
        with open(out_pdf_abs, "rb") as pdf_fh:
            pdf_raw = pdf_fh.read()
        pdf_bytes = compile_res.pdf_bytes
        pdf_sha256 = compile_res.pdf_sha256
        compiled_at = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        pdf_name = os.path.basename(out_pdf_abs)
        meta_name = os.path.basename(out_meta_abs)
        build_log_name = os.path.basename(out_build_log_abs)

        meta_payload: dict[str, Any] = {
            "template": spec["path"],
            "template_name": canonical,
            "pdf": pdf_name,
            "pdf_file": pdf_name,
            "pdf_bytes": pdf_bytes,
            "pdf_sha256": pdf_sha256,
            "compiled_at": compiled_at,
            "build_timestamp": build_ts_iso,
            "creation_timestamp": build_ts_epoch,
            "brand": brand["entity"],
            "tenant_id": effective_tenant_id or "",
            "tenant_slug": clean_slug or "",
            "white_label": effective_wl,
            "typst_version": compile_res.typst_version,
            "warnings": warnings,
        }
        with open(out_meta_abs, "w", encoding="utf-8") as mf:
            json.dump(meta_payload, mf, indent=2)

    return {
        "status": "PASS",
        "exit_code": 0,
        "template": canonical,
        "template_path": spec["path"],
        "typst_version": compile_res.typst_version,
        "brand": brand["entity"],
        "brand_display_name": brand["display_name"],
        "tenant_id": effective_tenant_id or "",
        "tenant_slug": clean_slug or "",
        "white_label": effective_wl,
        "creation_timestamp": build_ts_epoch,
        "build_timestamp": build_ts_iso,
        "compiled_at": compiled_at,
        "pdf_file": pdf_name,
        "meta_file": meta_name,
        "build_log": build_log_name,
        "pdf_bytes": pdf_bytes,
        "pdf_sha256": pdf_sha256,
        "warnings": warnings,
        "warning_count": len(warnings),
        "missing_font_warnings": missing_font_warnings,
        "meta": meta_payload,
        "pdf_base64": base64.b64encode(pdf_raw).decode("ascii"),
    }


class SchemaValidationError(ValueError):
    """Raised when a template payload fails Draft-07 JSON Schema validation."""

    def __init__(self, template_name: str, errors: list[dict[str, str]]) -> None:
        self.template_name = template_name
        self.errors = errors
        super().__init__(
            f"Payload validation failed for template {template_name!r}: {len(errors)} error(s)"
        )


class PayloadTooLargeError(ValueError):
    """Raised when a preview payload exceeds MAX_PREVIEW_PAYLOAD_BYTES."""


def _resolve_defaults_tenant_scope(
    handler: Any,
    *,
    qs: dict[str, list[str]] | None = None,
    body: dict[str, Any] | None = None,
    send_body: bool = True,
) -> tuple[bool, str | None, str | None]:
    """Resolve (ok, verified_tenant_id, verified_tenant_slug) with principal authorization.

    Fails closed with HTTP 403 FORBIDDEN_TENANT_SCOPE on non-admin cross-tenant requests
    before any DB or Typst call, and raises ValueError on invalid tenant syntax.
    """
    ok_scope, scoped_slug, _brand_tid = resolve_brand_tenant_scope(
        handler,
        body,
        query=qs,
        send_body=send_body,
    )
    if not ok_scope:
        return False, None, None

    validated_slug = str(db.validate_tenant_slug(scoped_slug)) if scoped_slug else None
    principal = db.get_handler_principal(handler)
    if principal.is_admin():
        if validated_slug:
            existing_brand = db.get_tenant_brand(validated_slug)
            if existing_brand is not None and str(existing_brand.get("tenant_id") or "").strip():
                return True, str(existing_brand["tenant_id"]).strip(), validated_slug
            if validated_slug.startswith("tenant-"):
                return True, validated_slug, validated_slug
            return True, f"{FIELDIT_TENANT_ID_PREFIX}{validated_slug}", validated_slug
        resolved_tid = str(db.resolve_request_tenant_id(handler, query=qs, body=body))
        return True, resolved_tid, None

    resolved_tid = str(db.resolve_request_tenant_id(handler, query=qs, body=body))
    return True, resolved_tid, validated_slug


def _preview_bucket_key(handler: Any, verified_tenant_id: str) -> str:
    client = getattr(handler, "client_address", None)
    ip = str(client[0]) if isinstance(client, tuple) and client else "local"
    return f"{verified_tenant_id}:{ip}"


def handle_get_template_schemas(
    handler: Any,
    path: str,
    qs: dict[str, list[str]],
    send_body: bool = True,
) -> bool:
    """Handle GET /api/templates/<name>/schema and /api/templates[/<name>]/defaults."""
    if path == "/api/templates/defaults":
        try:
            ok_scope, tenant_id, _tenant_slug = _resolve_defaults_tenant_scope(
                handler, qs=qs, send_body=send_body
            )
        except ValueError as exc:
            handler._send_json(
                400, {"error": "invalid_tenant_id", "detail": str(exc)}, send_body=send_body
            )
            return True
        if not ok_scope or not tenant_id:
            return True
        with db.STATE_LOCK:
            rows = db.list_tenant_template_defaults(tenant_id)
        by_template = {row["template_name"]: row for row in rows}
        handler._send_json(
            200,
            {"tenant_id": tenant_id, "count": len(rows), "defaults": by_template},
            send_body=send_body,
        )
        return True

    if not path.startswith("/api/templates/"):
        return False

    parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
    # ["api", "templates", name, "schema" | "defaults"]
    if len(parts) != 4:
        return False

    raw_name, resource = parts[2], parts[3]
    if resource == "schema":
        try:
            canonical = resolve_canonical_template_name(raw_name)
            schema = load_template_schema(canonical)
        except ValueError as exc:
            handler._send_json(
                404,
                {
                    "error": "unknown_template",
                    "template": raw_name,
                    "detail": str(exc),
                    "allowed": sorted(CANONICAL_TEMPLATES.keys()),
                },
                send_body=send_body,
            )
            return True
        except FileNotFoundError as exc:
            handler._send_json(
                404,
                {"error": "schema_not_found", "template": raw_name, "detail": str(exc)},
                send_body=send_body,
            )
            return True
        handler._send_json(200, schema, send_body=send_body)
        return True

    if resource == "defaults":
        try:
            canonical = resolve_canonical_template_name(raw_name)
        except ValueError as exc:
            handler._send_json(
                404,
                {"error": "unknown_template", "template": raw_name, "detail": str(exc)},
                send_body=send_body,
            )
            return True
        try:
            ok_scope, tenant_id, _tenant_slug = _resolve_defaults_tenant_scope(
                handler, qs=qs, send_body=send_body
            )
        except ValueError as exc:
            handler._send_json(
                400, {"error": "invalid_tenant_id", "detail": str(exc)}, send_body=send_body
            )
            return True
        if not ok_scope or not tenant_id:
            return True
        with db.STATE_LOCK:
            record = db.get_tenant_template_default(tenant_id, canonical)
        if record is None:
            record = {
                "tenant_id": tenant_id,
                "template_name": canonical,
                "enabled": True,
                "defaults": {},
                "updated_at": "",
            }
        handler._send_json(200, record, send_body=send_body)
        return True

    return False


def handle_post_put_template_schemas(
    handler: Any,
    path: str,
    body: dict[str, Any],
    *,
    method: str = "POST",
) -> bool:
    """Handle PUT/POST /api/templates/<name>/defaults and POST /api/templates/<name>/preview."""
    if not path.startswith("/api/templates/"):
        return False

    parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
    if len(parts) != 4:
        return False

    raw_name, resource = parts[2], parts[3]

    if resource == "defaults" and method in ("PUT", "POST"):
        if not db.require_write(handler):
            return True
        try:
            canonical = resolve_canonical_template_name(raw_name)
        except ValueError as exc:
            handler._send_json(
                404, {"error": "unknown_template", "template": raw_name, "detail": str(exc)}
            )
            return True
        try:
            ok_scope, tenant_id, tenant_slug = _resolve_defaults_tenant_scope(handler, body=body)
        except ValueError as exc:
            handler._send_json(400, {"error": "invalid_tenant_id", "detail": str(exc)})
            return True
        if not ok_scope or not tenant_id:
            return True

        locked_wl = is_white_label_locked(
            handler,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            entity=str(body.get("entity") or "").strip() or None,
        )
        raw_entity = str(body.get("entity") or "").strip()
        effective_entity = raw_entity or (
            "it_whitelabel" if (locked_wl or tenant_id != db.DEFAULT_TENANT_ID) else "SpatialOps"
        )
        if not db.require_avenue_access(handler, effective_entity):
            return True

        raw_defaults = body.get("defaults")
        if raw_defaults is None:
            raw_defaults = {}
        if not isinstance(raw_defaults, dict):
            handler._send_json(
                400, {"error": "invalid_defaults", "detail": "'defaults' must be a JSON object"}
            )
            return True
        enabled = bool(body.get("enabled", True))
        white_label = resolve_effective_white_label(
            handler,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            entity=effective_entity,
            requested_white_label=body.get("white_label"),
            default_white_label=(tenant_id != db.DEFAULT_TENANT_ID),
        )

        sanitized_defaults = doc_helpers.sanitize_payload(raw_defaults, white_label=white_label)
        errors = validate_template_payload(canonical, sanitized_defaults)
        if errors:
            handler._send_json(
                422,
                {
                    "status": "ERROR",
                    "error": "schema_validation_failed",
                    "template": canonical,
                    "errors": errors,
                },
            )
            return True

        with db.STATE_LOCK:
            saved = db.upsert_tenant_template_default(
                tenant_id,
                canonical,
                sanitized_defaults,
                enabled=enabled,
            )
        handler._send_json(200, {"ok": True, **saved})
        return True

    if resource == "preview" and method == "POST":
        try:
            canonical = resolve_canonical_template_name(raw_name)
        except ValueError as exc:
            handler._send_json(
                404, {"error": "unknown_template", "template": raw_name, "detail": str(exc)}
            )
            return True

        raw_serialized = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if len(raw_serialized) > MAX_PREVIEW_PAYLOAD_BYTES:
            handler._send_json(
                413,
                {
                    "status": "ERROR",
                    "error": "payload_too_large",
                    "max_bytes": MAX_PREVIEW_PAYLOAD_BYTES,
                },
            )
            return True

        try:
            ok_scope, tenant_id, tenant_slug = _resolve_defaults_tenant_scope(handler, body=body)
        except ValueError as exc:
            handler._send_json(400, {"error": "invalid_tenant_id", "detail": str(exc)})
            return True
        if not ok_scope or not tenant_id:
            return True

        entity = str(body.get("entity") or "it_whitelabel").strip() or "it_whitelabel"
        if not db.require_avenue_access(handler, entity):
            return True
        brand_override = body.get("brand_override")
        if brand_override is not None and str(brand_override).strip():
            if not db.require_avenue_access(handler, str(brand_override).strip()):
                return True

        allowed, retry_after = _check_preview_rate_limit(_preview_bucket_key(handler, tenant_id))
        if not allowed:
            handler._send_json(
                429,
                {
                    "status": "ERROR",
                    "error": "rate_limit_exceeded",
                    "retry_after_seconds": retry_after,
                    "detail": f"Too many preview compiles; retry after {retry_after}s.",
                },
            )
            return True

        payload_overrides = body.get("payload")
        if payload_overrides is None:
            payload_overrides = body.get("defaults")
        if payload_overrides is not None and not isinstance(payload_overrides, dict):
            handler._send_json(
                400,
                {"status": "ERROR", "error": "invalid_payload", "detail": "payload must be a JSON object"},
            )
            return True

        draft_brand = body.get("brand_preview") or body.get("brand_kit")
        if draft_brand is not None and not isinstance(draft_brand, dict):
            draft_brand = None

        white_label = resolve_effective_white_label(
            handler,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            entity=entity,
            requested_white_label=body.get("white_label"),
            default_white_label=True,
        )
        creation_ts = body.get("creation_timestamp", 0)

        try:
            result = compile_template_preview(
                canonical,
                payload_overrides=payload_overrides,
                entity=entity,
                brand_override=str(brand_override) if brand_override is not None else None,
                white_label=white_label,
                tenant_id=tenant_id,
                tenant_slug=tenant_slug,
                draft_brand=draft_brand,
                creation_timestamp=creation_ts,
            )
        except SchemaValidationError as exc:
            handler._send_json(
                422,
                {
                    "status": "ERROR",
                    "error": "schema_validation_failed",
                    "template": canonical,
                    "errors": exc.errors,
                },
            )
            return True
        except PayloadTooLargeError as exc:
            handler._send_json(
                413,
                {
                    "status": "ERROR",
                    "error": "payload_too_large",
                    "max_bytes": MAX_PREVIEW_PAYLOAD_BYTES,
                    "detail": str(exc),
                },
            )
            return True
        except LookupError as exc:
            handler._send_json(404, {"status": "ERROR", "error": "tenant_not_found", "detail": str(exc)})
            return True
        except ValueError as exc:
            handler._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
            return True
        except TimeoutError as exc:
            handler._send_json(504, {"status": "ERROR", "error": "preview_timeout", "detail": str(exc)})
            return True
        except typst_runner.TypstError as exc:
            print(
                f"[flightdeck-api] POST /api/templates/{canonical}/preview typst error: {exc}",
                file=sys.stderr,
                flush=True,
            )
            handler._send_json(500, exc.to_error_payload())
            return True
        except Exception as exc:
            print(
                f"[flightdeck-api] POST /api/templates/{canonical}/preview failed: {exc}",
                file=sys.stderr,
                flush=True,
            )
            handler._send_json(500, {"status": "ERROR", "error": str(exc)})
            return True

        handler._send_json(200, result)
        return True

    return False
