#!/usr/bin/env python3
"""
Canonical Typst 0.15.1 template catalog for SpatialOps FlightDeck.

Single source of truth for all 11 standalone Typst templates, shared partials,
example payload fixtures, dynamic compile specs, lifecycle specs, and
Commercial Print Pack definitions.
"""
from __future__ import annotations

import copy
from typing import Any

TEMPLATE_PARTIALS: frozenset[str] = frozenset(
    {
        "brand_theme.typ",
        "print_pack_helpers.typ",
    }
)

VALID_OUTPUT_MODES: tuple[str, ...] = ("digital", "print")
VALID_PAGE_SIZES: tuple[str, ...] = ("us-letter", "a4")
VALID_CARD_MODES: tuple[str, ...] = ("business_card", "rack_card", "reference_card")

CANONICAL_TEMPLATE_CATALOG: dict[str, dict[str, Any]] = {
    "letterhead": {
        "name": "letterhead",
        "title": "Executive Business Letterhead",
        "filename": "letterhead.typ",
        "path": "templates/letterhead.typ",
        "category": "correspondence",
        "description": (
            "Multi-brand executive business letterhead supporting dark masthead and clean "
            "light header styles, structured sections, callouts, tables, and signature blocks."
        ),
        "example_payload": "templates/examples/letterhead_sample.json",
        "example_payloads": ["templates/examples/letterhead_sample.json"],
        "output_stem": "Letterhead",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "header_styles": ["dark", "light"],
        "compile_endpoint": "/api/templates/letterhead/compile",
        "requires_partials": ("brand_theme.typ",),
    },
    "whitelabel_brand_kit": {
        "name": "whitelabel_brand_kit",
        "title": "White-Label Tenant Brand Kit & Styleguide Dossier",
        "filename": "whitelabel_brand_kit.typ",
        "path": "templates/whitelabel_brand_kit.typ",
        "category": "dynamic",
        "description": (
            "White-label tenant brand kit & styleguide dossier with WCAG palette swatches, "
            "bundled font specimens, logo lockup previews, and zero-parent-mark verification."
        ),
        "example_payload": "templates/examples/whitelabel_brand_kit.json",
        "example_payloads": ["templates/examples/whitelabel_brand_kit.json"],
        "output_stem": "BrandKit",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "compile_endpoint": "/api/templates/compile",
        "requires_partials": ("brand_theme.typ",),
    },
    "field_runsheet": {
        "name": "field_runsheet",
        "title": "FieldIT / White-Label Field Dispatch & Cutover Runsheet",
        "filename": "field_runsheet.typ",
        "path": "templates/field_runsheet.typ",
        "category": "dynamic",
        "description": (
            "FieldIT / white-label field dispatch and off-hours cutover runsheet with "
            "site/rack access, VLAN/IP plan, PoE+ switch port map, cutover checklist, "
            "and rollback sign-off."
        ),
        "example_payload": "templates/examples/field_runsheet.json",
        "example_payloads": ["templates/examples/field_runsheet.json"],
        "output_stem": "FieldRunsheet",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "compile_endpoint": "/api/templates/compile",
        "requires_partials": ("brand_theme.typ",),
    },
    "qa_audit_certificate": {
        "name": "qa_audit_certificate",
        "title": "Stage 05 QA, Isolation & Determinism Audit Certificate",
        "filename": "qa_audit_certificate.typ",
        "path": "templates/qa_audit_certificate.typ",
        "category": "dynamic",
        "description": (
            "Stage 05 QA, isolation, and SHA-256 deterministic build parity audit "
            "certificate with optional verified stamp and auditor sign-off."
        ),
        "example_payload": "templates/examples/qa_audit_certificate.json",
        "example_payloads": ["templates/examples/qa_audit_certificate.json"],
        "output_stem": "QAAuditCertificate",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "compile_endpoint": "/api/templates/compile",
        "requires_partials": ("brand_theme.typ",),
    },
    "discovery_brief": {
        "name": "discovery_brief",
        "title": "Stage 01 Discovery & Solution Architecture Brief",
        "filename": "discovery_brief.typ",
        "path": "templates/discovery_brief.typ",
        "category": "lifecycle",
        "stage": "01",
        "description": (
            "Stage 01 Discovery & Solution Architecture Brief with executive scope, "
            "SPEC-01..SPEC-04 Q&A, site constraints, architecture deliverables, risks, "
            "scope boundaries, and sign-off."
        ),
        "example_payload": "templates/examples/discovery_brief.sample.json",
        "example_payloads": ["templates/examples/discovery_brief.sample.json"],
        "output_stem": "DiscoveryBrief",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "compile_endpoint": "/api/stage01/discovery_brief",
        "requires_partials": ("brand_theme.typ",),
    },
    "quote_sow": {
        "name": "quote_sow",
        "title": "Stage 03-M1 Commercial Quote / SOW & Acceptance Proposal",
        "filename": "quote_sow.typ",
        "path": "templates/quote_sow.typ",
        "category": "lifecycle",
        "stage": "03-m1",
        "description": (
            "Stage 03-M1 Commercial Quote / SOW & Acceptance Proposal with scope tiers, "
            "itemized BOM + labor table, courtesy credits, totals, payment terms, "
            "acceptance sign-off, and verified status stamp."
        ),
        "example_payload": "templates/examples/quote_sow.sample.json",
        "example_payloads": ["templates/examples/quote_sow.sample.json"],
        "output_stem": "QuoteSOW",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "compile_endpoint": "/api/stage03m1/quote_sow",
        "requires_partials": ("brand_theme.typ",),
    },
    "handoff_signoff": {
        "name": "handoff_signoff",
        "title": "Stage 04 Client Handoff & Acceptance Sign-Off Pack",
        "filename": "handoff_signoff.typ",
        "path": "templates/handoff_signoff.typ",
        "category": "lifecycle",
        "stage": "04",
        "description": (
            "Stage 04 Client Handoff & Acceptance Sign-Off Pack with KPI summary, "
            "SHA-256 deliverable manifest, acceptance test verification, warranty/support "
            "window, and final acceptance sign-off."
        ),
        "example_payload": "templates/examples/handoff_signoff.sample.json",
        "example_payloads": ["templates/examples/handoff_signoff.sample.json"],
        "output_stem": "HandoffSignOff",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "compile_endpoint": "/api/stage04/handoff_signoff",
        "requires_partials": ("brand_theme.typ",),
    },
    "print_pack_datasheet": {
        "name": "print_pack_datasheet",
        "title": "2-Page Product / Service Spec & Sell Sheet",
        "filename": "print_pack_datasheet.typ",
        "path": "templates/print_pack_datasheet.typ",
        "category": "print_pack",
        "print_pack_key": "datasheet",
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
        "output_stem": "PrintPackDatasheet",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "supported_modes": list(VALID_OUTPUT_MODES),
        "supported_page_sizes": list(VALID_PAGE_SIZES),
        "compile_endpoint": "/api/print-pack/compile",
        "requires_partials": ("brand_theme.typ", "print_pack_helpers.typ"),
    },
    "print_pack_workbook": {
        "name": "print_pack_workbook",
        "title": "Printable Client Workbook / SOP Field Manual",
        "filename": "print_pack_workbook.typ",
        "path": "templates/print_pack_workbook.typ",
        "category": "print_pack",
        "print_pack_key": "workbook",
        "description": (
            "Cover page, table of contents, structured modules with printable checklists, "
            "ruled fill-in notes boxes, callouts, and numbered pages with running header/footer."
        ),
        "example_payload": "templates/examples/print_pack_workbook_digital.json",
        "example_payloads": [
            "templates/examples/print_pack_workbook_digital.json",
            "templates/examples/print_pack_workbook_print.json",
        ],
        "output_stem": "PrintPackWorkbook",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "supported_modes": list(VALID_OUTPUT_MODES),
        "supported_page_sizes": list(VALID_PAGE_SIZES),
        "compile_endpoint": "/api/print-pack/compile",
        "requires_partials": ("brand_theme.typ", "print_pack_helpers.typ"),
    },
    "print_pack_cards": {
        "name": "print_pack_cards",
        "title": "Business Card & Rack / Quick-Reference Card Imposition Sheet",
        "filename": "print_pack_cards.typ",
        "path": "templates/print_pack_cards.typ",
        "category": "print_pack",
        "print_pack_key": "cards",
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
        "output_stem": "PrintPackCards",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "supported_modes": list(VALID_OUTPUT_MODES),
        "supported_page_sizes": list(VALID_PAGE_SIZES),
        "supported_card_modes": list(VALID_CARD_MODES),
        "compile_endpoint": "/api/print-pack/compile",
        "requires_partials": ("brand_theme.typ", "print_pack_helpers.typ"),
    },
    "print_pack_brochure": {
        "name": "print_pack_brochure",
        "title": "Tri-Fold / Executive Overview Brochure",
        "filename": "print_pack_brochure.typ",
        "path": "templates/print_pack_brochure.typ",
        "category": "print_pack",
        "print_pack_key": "brochure",
        "description": (
            "Landscape 3-panel tri-fold layout with fold guides and bleed/trim marks in print mode, "
            "and a clean linear portrait reading layout in digital mode."
        ),
        "example_payload": "templates/examples/print_pack_brochure_digital.json",
        "example_payloads": [
            "templates/examples/print_pack_brochure_digital.json",
            "templates/examples/print_pack_brochure_print.json",
        ],
        "output_stem": "PrintPackBrochure",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "supported_modes": list(VALID_OUTPUT_MODES),
        "supported_page_sizes": list(VALID_PAGE_SIZES),
        "compile_endpoint": "/api/print-pack/compile",
        "requires_partials": ("brand_theme.typ", "print_pack_helpers.typ"),
    },
}

_PRINT_PACK_KEY_ORDER: tuple[str, ...] = ("datasheet", "workbook", "cards", "brochure")


def get_template_partials(template_name: str) -> tuple[str, ...]:
    """Return the shared partial filenames required to stage and compile a template."""
    spec = CANONICAL_TEMPLATE_CATALOG.get(template_name)
    if spec is None:
        return ("brand_theme.typ",)
    partials = spec.get("requires_partials")
    if isinstance(partials, (tuple, list)):
        return tuple(str(p) for p in partials)
    return ("brand_theme.typ",)


def build_template_registry() -> dict[str, dict[str, Any]]:
    """Build the discovery metadata dictionary consumed by doc_helpers.TEMPLATE_REGISTRY."""
    registry: dict[str, dict[str, Any]] = {}
    for name, spec in CANONICAL_TEMPLATE_CATALOG.items():
        entry: dict[str, Any] = {
            "name": spec["name"],
            "title": spec["title"],
            "filename": spec["filename"],
            "category": spec["category"],
            "description": spec["description"],
            "example_payload": spec["example_payload"],
            "example_payloads": list(spec["example_payloads"]),
            "output_stem": spec["output_stem"],
            "supports_payload_file": bool(spec["supports_payload_file"]),
            "supports_inline_payload": bool(spec["supports_inline_payload"]),
            "compile_endpoint": spec["compile_endpoint"],
        }
        for opt_key in (
            "stage",
            "header_styles",
            "print_pack_key",
            "supported_modes",
            "supported_page_sizes",
            "supported_card_modes",
        ):
            if opt_key in spec:
                entry[opt_key] = copy.deepcopy(spec[opt_key])
        registry[name] = entry
    return registry


def build_lifecycle_templates() -> dict[str, dict[str, str]]:
    """Build the 3-template lifecycle mapping consumed by doc_helpers.LIFECYCLE_TEMPLATES."""
    lifecycle: dict[str, dict[str, str]] = {}
    for name, spec in CANONICAL_TEMPLATE_CATALOG.items():
        if spec.get("category") != "lifecycle":
            continue
        lifecycle[name] = {
            "template_rel": spec["path"],
            "sample_rel": spec["example_payload"],
            "stage": str(spec["stage"]),
            "filename_prefix": spec["output_stem"],
        }
    return lifecycle


def build_dynamic_templates() -> dict[str, dict[str, str]]:
    """Build the 11-template compile map consumed by branding.DYNAMIC_TEMPLATES."""
    dynamic: dict[str, dict[str, str]] = {}
    for name, spec in CANONICAL_TEMPLATE_CATALOG.items():
        dynamic[name] = {
            "name": spec["name"],
            "title": spec["title"],
            "filename": spec["filename"],
            "example": spec["example_payload"],
            "output_stem": spec["output_stem"],
            "compile_endpoint": spec["compile_endpoint"],
        }
    return dynamic


def build_print_pack_templates() -> dict[str, dict[str, Any]]:
    """Build the 4-template Print Pack registry keyed by short alias in canonical order."""
    by_key: dict[str, dict[str, Any]] = {}
    for spec in CANONICAL_TEMPLATE_CATALOG.values():
        pp_key = spec.get("print_pack_key")
        if not pp_key:
            continue
        entry: dict[str, Any] = {
            "key": pp_key,
            "template_file": spec["path"],
            "title": spec["title"],
            "description": spec["description"],
            "supported_modes": list(spec["supported_modes"]),
            "supported_page_sizes": list(spec["supported_page_sizes"]),
            "example_payloads": list(spec["example_payloads"]),
        }
        if "supported_card_modes" in spec:
            entry["supported_card_modes"] = list(spec["supported_card_modes"])
        by_key[str(pp_key)] = entry
    return {k: by_key[k] for k in _PRINT_PACK_KEY_ORDER if k in by_key}


def build_print_pack_aliases() -> dict[str, str]:
    """Build the alias lookup mapping short keys, canonical names, and filenames to print pack keys."""
    aliases: dict[str, str] = {}
    for spec in CANONICAL_TEMPLATE_CATALOG.values():
        pp_key = spec.get("print_pack_key")
        if not pp_key:
            continue
        key_str = str(pp_key)
        aliases[key_str] = key_str
        aliases[str(spec["name"])] = key_str
        aliases[str(spec["filename"])] = key_str
    return aliases


def iter_example_fixtures() -> list[tuple[str, str]]:
    """Return sorted (template_name, example_rel_path) pairs for all catalog example payloads."""
    pairs: list[tuple[str, str]] = []
    for name in sorted(CANONICAL_TEMPLATE_CATALOG):
        for rel_path in CANONICAL_TEMPLATE_CATALOG[name]["example_payloads"]:
            pairs.append((name, str(rel_path)))
    return pairs
